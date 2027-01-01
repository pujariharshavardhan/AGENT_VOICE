"""Per-stage voice latency trace (where the time goes between "the user stopped talking" and "AYRA is audible").

The web client marks each stage of a spoken turn with `performance.now()` and posts the marks once the first audio
plays. Marks are stored relative to the earliest one, so the absolute client clock never matters. GET returns
p50/p95 per stage over the user's last N turns, both as "time since the turn started" and as "time spent in the
segment ending at this stage" (the waterfall the Diagnostics panel draws).

Read-only telemetry: no tool, no host effect, tier 0."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, Integer, String, delete, select
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, User, db, engine, iso, utcnow
from .deps import current_user

router = APIRouter(prefix="/v1/voice", tags=["voice"])

#: Canonical order of a spoken turn's stages (client clock). Unknown names are dropped.
STAGES: tuple[str, ...] = ("speechEnd", "finalTranscript", "sent", "firstToken", "firstClauseQueued",
                           "ttsRequest", "ttsBytes", "playbackStart")
MAX_STAGE_MS = 120_000.0          # anything later than two minutes after the first mark is not a latency, it's a bug
KEEP_PER_USER = 2000              # rolling window kept in the database per user


class VoiceLatency(Base):
    __tablename__ = "voice_latency"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    turn_id: Mapped[str] = mapped_column(String(64), default="")
    engine_name: Mapped[str] = mapped_column(String(32), default="")
    marks: Mapped[dict] = mapped_column(JSON, default=dict)          # stage → ms since the earliest mark
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


_table_ready = False


def ensure_table() -> None:
    """Create the table on first use, so the router works before main.py imports it ahead of init_db()."""
    global _table_ready
    if not _table_ready:
        VoiceLatency.__table__.create(engine, checkfirst=True)
        _table_ready = True


# ------------------------------------------------------------------------------------------------ pure maths
def percentile(values: list[float], p: float) -> float | None:
    """Linear-interpolated percentile (p in 0..1) of the finite values; None when there are none."""
    xs = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not xs:
        return None
    p = min(1.0, max(0.0, float(p)))
    pos = (len(xs) - 1) * p
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(xs[lo], 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (pos - lo), 1)


def normalize_marks(raw: dict[str, Any] | None) -> dict[str, float]:
    """Keep known stages with finite values; rebase so the earliest mark is 0; drop absurd outliers."""
    clean: dict[str, float] = {}
    for k, v in (raw or {}).items():
        if k not in STAGES or isinstance(v, bool):
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            clean[k] = f
    if not clean:
        return {}
    origin = min(clean.values())
    out = {k: round(v - origin, 1) for k, v in clean.items() if v - origin <= MAX_STAGE_MS}
    return {k: out[k] for k in STAGES if k in out}


def segments(marks: dict[str, float]) -> dict[str, float]:
    """Time spent reaching each stage from the previous stage present in this turn (canonical order)."""
    out: dict[str, float] = {}
    prev: float | None = None
    for st in STAGES:
        if st not in marks:
            continue
        if prev is not None:
            out[st] = round(max(0.0, marks[st] - prev), 1)
        prev = marks[st]
    return out


def summarize(turns: list[dict[str, float]]) -> dict[str, Any]:
    """p50/p95 per stage over normalised mark dicts (one per turn)."""
    stages = []
    for st in STAGES:
        at = [t[st] for t in turns if st in t]
        seg = [s[st] for s in (segments(t) for t in turns) if st in s]
        stages.append({"stage": st, "n": len(at),
                       "p50": percentile(at, 0.5), "p95": percentile(at, 0.95),
                       "segP50": percentile(seg, 0.5), "segP95": percentile(seg, 0.95)})
    totals = [t["playbackStart"] - t["speechEnd"] for t in turns if "playbackStart" in t and "speechEnd" in t]
    return {"turns": len(turns), "stages": stages,
            "total": {"n": len(totals), "p50": percentile(totals, 0.5), "p95": percentile(totals, 0.95)}}


# ------------------------------------------------------------------------------------------------ HTTP
class LatencyIn(BaseModel):
    turnId: str = Field(default="", max_length=64)
    engine: str = Field(default="", max_length=32)
    # Any: a NaN mark serialises as null in JSON — normalize_marks drops it instead of the whole post failing (422)
    marks: dict[str, Any] = Field(default_factory=dict, max_length=32)


@router.post("/latency")
async def post_latency(body: LatencyIn, user: User = Depends(current_user)) -> dict[str, Any]:
    marks = normalize_marks(body.marks)
    if len(marks) < 2:            # a single mark carries no interval
        return {"ok": False, "stored": False, "reason": "need at least two known stages"}
    ensure_table()
    with db() as s:
        row = VoiceLatency(user_id=user.id, turn_id=body.turnId[:64], engine_name=body.engine[:32], marks=marks)
        s.add(row)
        s.flush()
        rid = row.id
        # rolling window: drop the oldest rows beyond KEEP_PER_USER
        cutoff = s.execute(select(VoiceLatency.id).where(VoiceLatency.user_id == user.id)
                           .order_by(VoiceLatency.id.desc()).offset(KEEP_PER_USER).limit(1)).scalar()
        if cutoff is not None:
            s.execute(delete(VoiceLatency).where(VoiceLatency.user_id == user.id, VoiceLatency.id <= cutoff))
    return {"ok": True, "stored": True, "id": rid, "marks": marks, "segments": segments(marks)}


@router.get("/latency")
async def get_latency(n: int = Query(100, ge=1, le=1000), user: User = Depends(current_user)) -> dict[str, Any]:
    ensure_table()
    with db() as s:
        rows = s.execute(select(VoiceLatency).where(VoiceLatency.user_id == user.id)
                         .order_by(VoiceLatency.id.desc()).limit(n)).scalars().all()
        turns = [dict(r.marks or {}) for r in rows]
        last = iso(rows[0].created_at) if rows else None
    out = summarize(turns)
    out.update({"window": n, "lastAt": last, "order": list(STAGES)})
    return out
