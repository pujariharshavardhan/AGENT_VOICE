"""Audit (§10.5): every tool invocation writes an immutable record — who asked, which agent acted, which
tool, with what arguments, the policy decision, who approved it, what came back, and the trace ID.

Append-only and tamper-evident: each record's hash covers its content plus the previous record's hash, so
editing or deleting any row breaks `verify_chain()`."""
from __future__ import annotations

import hashlib
import json
import threading

from sqlalchemy import select

from ..db import AuditRecord, db, iso, new_id, utcnow

GENESIS = "0" * 64
_lock = threading.Lock()


def _digest(prev: str, body: dict) -> str:
    return hashlib.sha256((prev + json.dumps(body, sort_keys=True, default=str)).encode()).hexdigest()


def write(*, actor: str, agent: str, tool: str, args: dict, decision: str, rule_id: str = "",
          approved_by: str | None = None, ok: bool | None = None, result_summary: str = "",
          trace_id: str = "") -> str:
    with _lock, db() as s:
        last = s.execute(select(AuditRecord).order_by(AuditRecord.seq.desc()).limit(1)).scalar_one_or_none()
        prev = last.hash if last else GENESIS
        rid, ts = new_id("au"), utcnow()
        body = {"id": rid, "ts": iso(ts), "actor": actor, "agent": agent, "tool": tool, "args": args,
                "decision": decision, "rule_id": rule_id, "approved_by": approved_by, "ok": ok,
                "result_summary": result_summary[:500], "trace_id": trace_id}
        s.add(AuditRecord(id=rid, ts=ts, actor=actor, agent=agent, tool=tool, args=args, decision=decision,
                          rule_id=rule_id, approved_by=approved_by, ok=ok, result_summary=result_summary[:500],
                          trace_id=trace_id, prev_hash=prev, hash=_digest(prev, body)))
        return rid


def verify_chain() -> tuple[bool, int]:
    """Returns (intact, records_checked)."""
    with db() as s:
        rows = s.execute(select(AuditRecord).order_by(AuditRecord.seq)).scalars().all()
    prev = GENESIS
    for r in rows:
        body = {"id": r.id, "ts": iso(r.ts), "actor": r.actor, "agent": r.agent, "tool": r.tool, "args": r.args,
                "decision": r.decision, "rule_id": r.rule_id, "approved_by": r.approved_by, "ok": r.ok,
                "result_summary": r.result_summary, "trace_id": r.trace_id}
        if r.prev_hash != prev or r.hash != _digest(prev, body):
            return False, len(rows)
        prev = r.hash
    return True, len(rows)


def to_dict(r: AuditRecord) -> dict:
    return {"id": r.id, "ts": iso(r.ts), "actor": r.actor, "agent": r.agent, "tool": r.tool, "args": r.args,
            "decision": r.decision, "ruleId": r.rule_id, "approvedBy": r.approved_by, "ok": r.ok,
            "summary": r.result_summary, "traceId": r.trace_id, "hash": r.hash, "prevHash": r.prev_hash}
