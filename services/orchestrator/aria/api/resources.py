"""Read models and governance endpoints (Appendix B.1): approvals, traces, memory, knowledge, skills, tasks,
watchers, tool activity, audit, metrics, system status and the ambient screen. Anything the UI can do, the API can
do, because the UI uses only the API (§7.7)."""
from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ..config import get_settings
from ..db import (AuditRecord, CalendarEvent, Chunk, Memory, SkillState, Task, ToolCall, Turn, User, Watcher, as_utc,
                  db, iso, utcnow)
from ..knowledge.ingest import corpora_summary, ingest_corpora
from ..memory import store
from ..orchestration import approvals, watchers
from ..orchestration.common import tool_ctx, user_emitter
from ..orchestration.tasks import runner, task_dict
from ..orchestration.turn import portfolio
from ..perception.adapters import PerceptionStatus
from ..security import audit
from ..session.manager import sessions
from ..telemetry.tracing import percentile
from ..tools.gateway import activity_dict, gateway
from ..tools.registry import registry
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["resources"])
_s = get_settings()


# ------------------------------------------------------------------------------------------- approvals
class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    note: str | None = None


@router.post("/approvals/{aid}")
async def decide(aid: str, body: DecisionIn, user: User = Depends(current_user)):
    res = await approvals.resolve(aid, body.decision, user.id, channel="ui", note=body.note)
    if res.get("status") == "not_found":
        raise HTTPException(404, "approval not found")
    return res


@router.get("/approvals")
async def list_approvals(status: str | None = None, user: User = Depends(current_user)):
    from ..db import Approval
    with db() as s:
        stmt = select(Approval).where(Approval.user_id == user.id)
        if status:
            stmt = stmt.where(Approval.status == status)
        rows = s.execute(stmt.order_by(Approval.created_at.desc()).limit(50)).scalars().all()
    return [approvals.approval_dict(a) for a in rows]


# ------------------------------------------------------------------------------------------- traces
@router.get("/turns/{tid}/trace")
async def trace(tid: str, user: User = Depends(current_user)):
    with db() as s:
        t = s.get(Turn, tid)
    if not t or t.user_id != user.id:
        raise HTTPException(404, "turn not found")
    return {"turnId": t.id, "text": t.user_text, "reply": t.reply_text, "tier": t.tier, "routeReason": t.route_reason,
            "firstAudioMs": t.first_audio_ms, "firstTokenMs": t.first_token_ms, "spans": t.spans}


@router.get("/turns")
async def recent_turns(limit: int = Query(20, le=100), user: User = Depends(current_user)):
    with db() as s:
        rows = s.execute(select(Turn).where(Turn.user_id == user.id).order_by(Turn.created_at.desc()).limit(limit)).scalars()
        return [{"id": t.id, "text": t.user_text, "reply": t.reply_text, "tier": t.tier, "ok": t.ok,
                 "interrupted": t.interrupted, "firstAudioMs": t.first_audio_ms, "createdAt": iso(t.created_at)}
                for t in rows]


# ------------------------------------------------------------------------------------------- memory
class MemoryPatch(BaseModel):
    status: str | None = Field(default=None, pattern="^(kept|review)$")
    content: str | None = Field(default=None, max_length=2000)


class ForgetIn(BaseModel):
    subject: str


@router.get("/memory")
async def get_memory(subject: str | None = None, type: str | None = None, q: str | None = None,
                     user: User = Depends(current_user)):
    if subject and subject != user.id:   # memory is scoped by subject; nobody reads another person's
        raise HTTPException(403, "you can only inspect your own memories")
    return {"items": [store.memory_to_dict(m) for m in store.list_memories(user.id, type, q, include_invalid=True)]}


@router.patch("/memory/{mid}")
async def patch_memory(mid: str, body: MemoryPatch, user: User = Depends(current_user)):
    m = store.update_memory(mid, user.id, status=body.status, content=body.content)
    if not m:
        raise HTTPException(404, "memory not found")
    await user_emitter(user.id)({"t": "memory", "op": "update", "summary": m.content, "confidence": m.confidence,
                                 "memoryId": m.id, "kind": m.kind})
    return store.memory_to_dict(m)


@router.delete("/memory/{mid}")
async def delete_memory(mid: str, user: User = Depends(current_user)):
    if not store.delete_memory(mid, user.id):
        raise HTTPException(404, "memory not found")
    await user_emitter(user.id)({"t": "memory", "op": "forget", "summary": "1 memory deleted", "confidence": 1.0,
                                 "memoryId": mid})
    return {"ok": True}


@router.post("/memory/forget")
async def forget(body: ForgetIn, user: User = Depends(current_user)):
    if body.subject != user.id:
        raise HTTPException(403, "right to forget applies to your own data")
    res = store.forget_subject(user.id)
    audit.write(actor=user.id, agent="human", tool="memory.forget", args={"subject": user.id}, decision="allow",
                rule_id="right_to_forget", ok=True, result_summary=str(res["counts"]))
    await user_emitter(user.id)({"t": "memory", "op": "forget", "summary": "All memories about you were deleted",
                                 "confidence": 1.0})
    return {"ok": True, **res}


@router.get("/memory/graph")
async def memory_graph(at: str | None = None, user: User = Depends(current_user)):
    when = as_utc(datetime.fromisoformat(at.replace("Z", "+00:00"))) if at else None
    g = store.graph_at(user.id, when)
    g["history"] = store.graph_history(user.id)
    return g


# ------------------------------------------------------------------------------------------- knowledge
@router.get("/knowledge/corpora")
async def corpora(user: User = Depends(current_user)):
    out = corpora_summary()
    for c in out:
        c["accessible"] = bool(set(c["acl"]) & set(user.groups or []))
    return out


@router.post("/knowledge/reindex")
async def reindex(user: User = Depends(current_user)):
    """Change feed: re-reads sources; only documents whose checksum changed are re-chunked and re-embedded."""
    return {"changed": ingest_corpora(_s.corpus_dir)}


# ------------------------------------------------------------------------------------------- skills & tools
class SkillPatch(BaseModel):
    enabled: bool | None = None
    alwaysConfirm: bool | None = None


@router.get("/skills")
async def skills(user: User = Depends(current_user)):
    return [registry.to_dict(m) for m in sorted(registry.skills.values(), key=lambda m: (m.risk_tier, m.name))]


@router.patch("/skills/{name}")
async def patch_skill(name: str, body: SkillPatch, user: User = Depends(current_user)):
    m = registry.get(name)
    if not m:
        raise HTTPException(404, "skill not found")
    with db() as s:
        st = s.get(SkillState, m.name)
        if body.enabled is not None:
            st.enabled = body.enabled
        if body.alwaysConfirm is not None:
            st.always_confirm = body.alwaysConfirm
    audit.write(actor=user.id, agent="human", tool="skills.configure", args={"skill": m.name, **body.model_dump()},
                decision="allow", rule_id="skill_admin", ok=True)
    return registry.to_dict(m)


@router.get("/tools/activity")
async def tool_activity(limit: int = Query(30, le=200), user: User = Depends(current_user)):
    with db() as s:
        rows = s.execute(select(ToolCall).where(ToolCall.user_id == user.id).order_by(ToolCall.created_at.desc())
                         .limit(limit)).scalars().all()
    return [activity_dict(r) for r in rows]


@router.post("/tools/{call_id}/undo")
async def undo(call_id: str, user: User = Depends(current_user)):
    out = await gateway.undo(call_id, tool_ctx(user), list(user.scopes or []), user_emitter(user.id))
    if out is None:
        raise HTTPException(409, "not undoable (outside the undo window, not reversible, or not yours)")
    return {"ok": out.ok, "summary": out.summary}


@router.get("/audit")
async def audit_log(limit: int = Query(50, le=500), user: User = Depends(current_user)):
    with db() as s:
        rows = s.execute(select(AuditRecord).order_by(AuditRecord.seq.desc()).limit(limit)).scalars().all()
    intact, n = audit.verify_chain()
    return {"chainIntact": intact, "records": n, "items": [audit.to_dict(r) for r in rows]}


# ------------------------------------------------------------------------------------------- tasks & watchers
class TaskIn(BaseModel):
    title: str | None = None
    goal: str = Field(min_length=3, max_length=2000)
    kind: str = Field(default="research", pattern="^(research|ticket_analysis|agent|research_web)$")
    channel: str | None = Field(default=None, pattern="^#[a-z0-9-]{2,40}$")
    agent: str | None = Field(default=None, max_length=80)
    minutes: int | None = Field(default=None, ge=1, le=120)
    rounds: int | None = Field(default=None, ge=1, le=200)
    deliver: str | None = Field(default=None, pattern="^(speak|silent)$")
    depth: str | None = Field(default=None, pattern="^(quick|standard|deep)$")


@router.post("/tasks")
async def start_task(body: TaskIn, user: User = Depends(current_user)):
    extra = {k: v for k, v in {"agent": body.agent, "minutes": body.minutes, "rounds": body.rounds,
                               "deliver": body.deliver, "depth": body.depth}.items() if v is not None}
    t = await runner.start(kind=body.kind, goal=body.goal, user_id=user.id, session_id=None,
                           params={"channel": body.channel, "quarter": "last", **extra})
    return task_dict(t)


@router.get("/tasks")
async def tasks(user: User = Depends(current_user)):
    with db() as s:
        rows = s.execute(select(Task).where(Task.user_id == user.id).order_by(Task.created_at.desc()).limit(30)).scalars().all()
    return [task_dict(t) for t in rows]


@router.get("/tasks/{tid}")
async def task(tid: str, user: User = Depends(current_user)):
    with db() as s:
        t = s.get(Task, tid)
    if not t or t.user_id != user.id:
        raise HTTPException(404, "task not found")
    return task_dict(t)


@router.post("/tasks/{tid}/cancel")
async def cancel_task(tid: str, user: User = Depends(current_user)):
    return {"ok": await runner.cancel(tid, user.id)}


class WatcherIn(BaseModel):
    description: str = Field(min_length=3, max_length=300)
    trigger: dict[str, Any]
    channel: str = Field(default="brief", pattern="^(speak|notify|brief)$")


class WatcherPatch(BaseModel):
    enabled: bool | None = None
    channel: str | None = Field(default=None, pattern="^(speak|notify|brief)$")


@router.get("/watchers")
async def list_watchers(user: User = Depends(current_user)):
    with db() as s:
        rows = s.execute(select(Watcher).where(Watcher.subject == user.id).order_by(Watcher.created_at)).scalars().all()
    return [watchers.watcher_dict(w) for w in rows]


@router.post("/watchers")
async def create_watcher(body: WatcherIn, user: User = Depends(current_user)):
    return watchers.watcher_dict(watchers.create(user.id, body.description, body.trigger, body.channel))


@router.patch("/watchers/{wid}")
async def patch_watcher(wid: str, body: WatcherPatch, user: User = Depends(current_user)):
    with db() as s:
        w = s.get(Watcher, wid)
        if not w or w.subject != user.id:
            raise HTTPException(404, "watcher not found")
        if body.enabled is not None:
            w.enabled = body.enabled
        if body.channel:
            w.channel = body.channel
    return watchers.watcher_dict(w)


@router.delete("/watchers/{wid}")
async def delete_watcher(wid: str, user: User = Depends(current_user)):
    with db() as s:
        w = s.get(Watcher, wid)
        if not w or w.subject != user.id:
            raise HTTPException(404, "watcher not found")
        s.delete(w)
    return {"ok": True}


@router.get("/watchers/dry-run")
async def dry_run(event: str, user: User = Depends(current_user)):
    """What would have fired: replays the event type against armed watchers without notifying anyone."""
    with db() as s:
        rows = s.execute(select(Watcher).where(Watcher.subject == user.id, Watcher.enabled.is_(True))).scalars().all()
    return [{"watcher": w.description, "wouldFire": watchers.matches(w.trigger, event, {}) or
             w.trigger.get("event") == event} for w in rows]


# ------------------------------------------------------------------------------------------- metrics & system
@router.get("/metrics/latency")
async def latency(minutes: int = Query(60, ge=1, le=7 * 24 * 60), user: User = Depends(current_user)):
    since = utcnow() - timedelta(minutes=minutes)
    with db() as s:
        rows = s.execute(select(Turn.created_at, Turn.first_audio_ms, Turn.first_token_ms)
                         .where(Turn.created_at >= since).order_by(Turn.created_at)).all()
    client = [r[1] for r in rows if r[1] is not None]
    return {"p50": percentile(client, 0.5), "p95": percentile(client, 0.95), "budgetMs": _s.latency_budget_ms,
            "targets": {"p50": _s.latency_p50_target_ms, "p95": _s.latency_p95_target_ms},
            "measured": "client", "samples": len(client),
            "serverFirstToken": {"p50": percentile([r[2] for r in rows if r[2] is not None], 0.5)},
            "points": [{"ts": iso(r[0]), "ms": r[1]} for r in rows if r[1] is not None]}


_gpu_cache: dict[str, Any] = {}


def _gpu() -> str | None:
    if "v" in _gpu_cache:
        return _gpu_cache["v"]
    val = None
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,utilization.gpu",
                                  "--format=csv,noheader"], capture_output=True, text=True, timeout=2)
            val = "; ".join(line.strip() for line in out.stdout.splitlines() if line.strip()) or None
        except Exception:
            val = None
    _gpu_cache["v"] = val
    return val


def _voice_status() -> dict:
    from ..perception import tts
    st = tts.status()
    v = PerceptionStatus()
    if st["voices"]:
        v.mode = "hybrid"
        v.tts = f"Piper neural (local) · {st['default']} · {st['voices']} voices"
    return v.to_dict()


@router.get("/system/status")
async def status(user: User = Depends(current_user)):
    with db() as s:
        facts = s.execute(select(func.count()).select_from(Memory).where(Memory.subject == user.id,
                                                                         Memory.valid_to.is_(None))).scalar_one()
        episodes = s.execute(select(func.count()).select_from(Memory).where(Memory.subject == user.id,
                                                                            Memory.kind == "episodic")).scalar_one()
        chunks = s.execute(select(func.count()).select_from(Chunk)).scalar_one()
        enabled = s.execute(select(func.count()).select_from(SkillState).where(SkillState.enabled.is_(True))).scalar_one()
        watchers_on = s.execute(select(func.count()).select_from(Watcher).where(
            Watcher.subject == user.id, Watcher.enabled.is_(True))).scalar_one()
        lat = [r[0] for r in s.execute(select(Turn.first_audio_ms).where(
            Turn.first_audio_ms.is_not(None), Turn.created_at >= utcnow() - timedelta(hours=1))).all()]
    inf = await portfolio.status()
    inf["gpu"] = _gpu()
    intact, n = audit.verify_chain()
    return {"version": _s.version, "env": _s.env, "voice": _voice_status(), "inference": inf,
            "memory": {"facts": facts, "episodes": episodes, "chunks": chunks,
                       "workingStore": "redis" if _s.redis_url else "in-process",
                       "vectorStore": "qdrant" if _s.qdrant_url else "in-process hybrid (dense + BM25)"},
            "skills": {"connected": len(registry.skills), "enabled": enabled},
            "approvalsPending": len(approvals.pending_for(user.id)), "watchersActive": watchers_on,
            "latency": {"p50": percentile(lat, 0.5), "p95": percentile(lat, 0.95)},
            "audit": {"chainIntact": intact, "records": n},
            "sessionsLive": len(sessions.sessions), "budgets": {"stepBudget": _s.step_budget,
                                                                 "approvalTtlS": _s.approval_ttl_s}}


@router.get("/ambient")
async def ambient(user: User = Depends(current_user)):
    now = utcnow()
    with db() as s:
        ev = s.execute(select(CalendarEvent).where(CalendarEvent.owner == user.id, CalendarEvent.starts_at > now)
                       .order_by(CalendarEvent.starts_at).limit(1)).scalar_one_or_none()
    nxt = None
    if ev:
        local = as_utc(ev.starts_at).astimezone(tool_ctx(user).zone)
        nxt = {"title": ev.title, "at": local.isoformat(), "where": ev.location}
    return {"next": nxt, "brief": watchers.morning_brief(user.id),
            "suggestions": ["What's my first meeting tomorrow?", "What did we agree with Nexus on the SLA penalty?",
                            "Pull last quarter's tickets, find the top five issues and post a summary to #platform",
                            "Book the same place as last time"]}


# ------------------------------------------------------------------------------------------- dev tools
class SimIn(BaseModel):
    type: str = Field(pattern="^(calendar.changed|ticket.created|mail.received|price.changed)$")
    payload: dict[str, Any] | None = None


@router.post("/dev/events")
async def simulate(body: SimIn, user: User = Depends(current_user)):
    if _s.env == "prod":
        raise HTTPException(403, "dev tools are disabled in production")
    return {"ok": True, "event": await watchers.simulate(body.type, user.id, body.payload)}
