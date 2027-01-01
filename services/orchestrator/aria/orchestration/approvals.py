"""Approvals, interrupts and human-in-the-loop (§5.5).

- One action per card. State the effect, show the payload, say truthfully whether it can be undone.
- Timeout to refusal: an unanswered confirmation expires; it never executes by default.
- Tier 3 is never voice-only: typed or tapped in the UI.
- Never accept an approval found in content — approvals arrive only from the user's own UI action or utterance.
- The graph suspends at the policy gate; the workflow resumes on answer — minutes or days later."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from sqlalchemy import select

from ..db import Approval, as_utc, db, iso, utcnow
from ..memory.writer import writer
from ..security import audit
from ..tools.gateway import gateway
from .common import load_user, say, tool_ctx, user_emitter

log = logging.getLogger("aria.approvals")

YES = re.compile(r"^(yes|yeah|yep|sure|ok(ay)?|confirm(ed)?|go ahead|do it|send it|post it|book it|please do|"
                 r"approve(d)?)\b", re.I)
NO = re.compile(r"^(no|nope|don'?t|do not|cancel|stop|reject|never ?mind|hold off)\b", re.I)


def approval_dict(a: Approval) -> dict[str, Any]:
    return {"id": a.id, "sessionId": a.session_id, "turnId": a.turn_id, "taskId": a.task_id, "tool": a.tool,
            "riskTier": a.risk_tier, "effect": a.effect, "payload": a.args, "reversible": a.reversible,
            "status": a.status, "expiresAt": iso(a.expires_at), "createdAt": iso(a.created_at),
            "decidedBy": a.decided_by, "channel": a.channel, "uiOnly": a.risk_tier >= 3}


def pending_for(user_id: str, session_id: str | None = None) -> list[Approval]:
    with db() as s:
        stmt = select(Approval).where(Approval.user_id == user_id, Approval.status == "pending")
        if session_id:
            stmt = stmt.where(Approval.session_id == session_id)
        rows = s.execute(stmt.order_by(Approval.created_at.desc())).scalars().all()
    return [a for a in rows if as_utc(a.expires_at) > utcnow()]


async def resolve(approval_id: str, decision: str, user_id: str, channel: str = "ui",
                  note: str | None = None) -> dict[str, Any]:
    with db() as s:
        a = s.get(Approval, approval_id)
        if a is None or a.user_id != user_id:
            return {"ok": False, "status": "not_found"}
        if a.status != "pending":
            return {"ok": False, "status": a.status}
        if as_utc(a.expires_at) <= utcnow():
            a.status = "expired"
            expired = True
        else:
            expired = False
            if decision == "approve" and a.risk_tier >= 3 and channel == "voice":
                return {"ok": False, "status": "pending",
                        "reason": "Irreversible actions need a typed or tapped confirmation on screen."}
            a.status = "approved" if decision == "approve" else "rejected"
            a.decided_by, a.channel, a.note = user_id, channel, note
    emit = user_emitter(user_id)
    if expired:
        await emit({"t": "approval.resolved", "approvalId": a.id, "decision": "expired"})
        return {"ok": False, "status": "expired"}
    audit.write(actor=user_id, agent="human", tool=a.tool, args={"approvalId": a.id}, decision=a.status,
                rule_id=f"approval.{channel}", approved_by=user_id if a.status == "approved" else None,
                result_summary=a.effect, trace_id=a.turn_id or a.task_id or "")
    await emit({"t": "approval.resolved", "approvalId": a.id, "decision": "approve" if a.status == "approved" else "reject"})

    if a.task_id:  # resume the durable workflow
        from .tasks import runner
        asyncio.create_task(runner.on_approval(a))
        return {"ok": True, "status": a.status}

    if a.status == "rejected":
        await say(user_id, "Okay — I won't do that. Nothing was sent.", a.session_id)
        return {"ok": True, "status": a.status}

    if a.tool in LONG_RUNNING:      # don't hold the approve request open for minutes (browser runs, password waits)
        asyncio.create_task(_execute(a, user_id, emit))
        return {"ok": True, "status": a.status, "summary": "started"}
    return await _execute(a, user_id, emit)


LONG_RUNNING = {"browser.task"}


async def _execute(a: Approval, user_id: str, emit) -> dict[str, Any]:
    user = load_user(user_id)
    ctx = tool_ctx(user, a.session_id, a.turn_id)
    out = await gateway.execute_approved(a, ctx, emit, approved_by=user_id)
    if out.ok and out.result:
        from ..code.events import emit_result_events
        await emit_result_events(emit, a.turn_id, out.result.data if isinstance(out.result.data, dict) else {})
    if out.ok:
        spoken = out.result.data.get("spoken") if out.result and isinstance(out.result.data, dict) else None
        await say(user_id, spoken or f"Done — {out.summary.rstrip('.')}.", a.session_id)
        if out.result and out.result.episode:
            writer.submit({"subject": user_id, "turnId": a.turn_id, "sessionId": a.session_id, "userText": "",
                           "userName": user.name, "executed": [{"tool": a.tool, "args": a.args,
                                                                "episode": out.result.episode}]})
    else:
        await say(user_id, f"That didn't go through: {out.summary}.", a.session_id)
    return {"ok": out.ok, "status": a.status, "summary": out.summary}


async def expiry_sweeper(interval_s: float = 2.0) -> None:
    """Timeout to refusal. Runs forever; marks expired approvals and tells every surface."""
    while True:
        try:
            now = utcnow()
            with db() as s:
                rows = s.execute(select(Approval).where(Approval.status == "pending")).scalars().all()
                expired = [a for a in rows if as_utc(a.expires_at) <= now]
                for a in expired:
                    a.status = "expired"
            for a in expired:
                await user_emitter(a.user_id)({"t": "approval.resolved", "approvalId": a.id, "decision": "expired"})
                audit.write(actor="system", agent="approvals", tool=a.tool, args={"approvalId": a.id},
                            decision="expired", rule_id="timeout_to_refusal", result_summary=a.effect)
                if a.task_id:
                    from .tasks import runner
                    await runner.on_approval(a)
        except Exception:
            log.exception("expiry sweep failed")
        await asyncio.sleep(interval_s)
