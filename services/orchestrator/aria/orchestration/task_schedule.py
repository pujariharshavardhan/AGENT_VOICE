"""Scheduled background tasks: "run the research on X at 7 every morning".

A `ScheduledTask` row says *what* to start (kind, goal, args) and *when* (run_at, optionally repeating daily or
weekly). The `run()` ticker wakes every 15 seconds, claims rows that are due and hands each one to the durable
TaskRunner, which owns everything after that (steps, budgets, approvals, reporting back).

Delivery is at-most-once per occurrence: a row is claimed (one-shots marked "fired", repeats advanced to their next
occurrence) and committed *before* the runner is called, so a crash never starts the same occurrence twice.
Missed occurrences of a repeating schedule (the PC was off) are skipped, not replayed in a burst.

The clock is injectable (`tick(now=...)`, `now_fn`) and the runner is looked up lazily (`get_runner`) so the module
imports cleanly before the tool gateway exists and tests can drive it with a frozen clock and a fake runner."""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import JSON, DateTime, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, as_utc, db, engine, iso, new_id, utcnow

log = logging.getLogger("aria.task_schedule")

TICK_SECONDS = 15.0
REPEATS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
LIVE = "scheduled"


class ScheduledTask(Base):
    __tablename__ = "scheduled_tasks"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(64), default="research")
    goal: Mapped[str] = mapped_column(Text)
    args: Mapped[dict] = mapped_column(JSON, default=dict)            # {agent?, minutes?, ...} handed to the runner
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)   # next occurrence, UTC
    repeat: Mapped[str | None] = mapped_column(String(16), nullable=True)           # None | daily | weekly
    status: Mapped[str] = mapped_column(String(16), default=LIVE, index=True)       # scheduled|fired|cancelled|failed
    last_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


_table_ready = False


def ensure_table() -> None:
    """`init_db()` creates the table when this module is imported first; this covers every other import order."""
    global _table_ready
    if not _table_ready:
        ScheduledTask.__table__.create(engine, checkfirst=True)
        _table_ready = True


# ------------------------------------------------------------------------------------------------ time parsing
class ScheduleError(ValueError):
    pass


_CLOCK = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?$", re.I)
_RELATIVE = re.compile(r"^in\s+(\d{1,4})\s*(m|min|mins|minutes?|h|hr|hrs|hours?)$", re.I)


def zone_of(name: str | None) -> tzinfo:
    try:
        return ZoneInfo(name or "Asia/Kolkata")
    except Exception:
        return timezone(timedelta(hours=5, minutes=30))


def parse_at(at: str, now: datetime) -> datetime:
    """Resolve a spoken/typed time against `now` (an aware datetime in the user's zone).

    Accepts "HH:MM" (24h), "7", "7pm", "7:30 a.m.", "in 20 minutes", "in 2 hours", or an ISO-8601 timestamp (naive
    values are read in the user's zone). A clock time that has already passed today rolls to tomorrow; an ISO time
    in the past by less than a day rolls forward a day, anything older is rejected rather than guessed at."""
    if now.tzinfo is None:
        raise ScheduleError("now must be timezone-aware")
    raw = (at or "").strip()
    if not raw:
        raise ScheduleError("a time is required")
    m = _RELATIVE.match(raw)
    if m:
        n = int(m.group(1))
        delta = timedelta(hours=n) if m.group(2).lower().startswith("h") else timedelta(minutes=n)
        if delta <= timedelta(0):
            raise ScheduleError("the delay must be positive")
        return now + delta
    m = _CLOCK.match(raw)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        ampm = (m.group(3) or "").lower().replace(".", "")
        if ampm:
            if not 1 <= hour <= 12:
                raise ScheduleError(f"{raw!r} is not a valid time")
            hour = hour % 12 + (12 if ampm == "pm" else 0)
        elif m.group(2) is None:
            raise ScheduleError(f"{raw!r} is ambiguous — use HH:MM")
        if hour > 23 or minute > 59:
            raise ScheduleError(f"{raw!r} is not a valid time")
        when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if when <= now:
            when += timedelta(days=1)
        return when
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as e:
        raise ScheduleError(f"cannot read the time {raw!r}; use HH:MM or ISO-8601") from e
    when = when.replace(tzinfo=now.tzinfo) if when.tzinfo is None else when.astimezone(now.tzinfo)
    if when <= now:
        if now - when < timedelta(days=1):
            when += timedelta(days=1)
        else:
            raise ScheduleError(f"{raw} is in the past")
    return when


def next_occurrence(run_at: datetime, repeat: str | None, now: datetime) -> datetime | None:
    """The first occurrence strictly after `now` (missed ones are skipped), or None for a one-shot."""
    step = REPEATS.get(repeat or "")
    if step is None:
        return None
    nxt = as_utc(run_at) + step
    now = as_utc(now)
    if nxt <= now:
        nxt += step * ((now - nxt) // step + 1)
    return nxt


# ------------------------------------------------------------------------------------------------ CRUD
def schedule_dict(r: ScheduledTask, tz: tzinfo | None = None) -> dict[str, Any]:
    run_at = as_utc(r.run_at)
    return {"id": r.id, "kind": r.kind, "goal": r.goal, "args": r.args or {}, "runAt": iso(run_at),
            "localRunAt": run_at.astimezone(tz).isoformat() if (tz and run_at) else None,
            "repeat": r.repeat, "status": r.status, "lastTaskId": r.last_task_id, "lastError": r.last_error,
            "createdAt": iso(r.created_at)}


def create(owner: str, *, kind: str, goal: str, run_at: datetime, repeat: str | None = None,
           args: dict[str, Any] | None = None) -> ScheduledTask:
    if repeat and repeat not in REPEATS:
        raise ScheduleError("repeat must be daily or weekly")
    if not goal.strip():
        raise ScheduleError("a goal is required")
    ensure_table()
    row = ScheduledTask(id=new_id("sched"), owner=owner, kind=kind or "research", goal=goal.strip()[:2000],
                        args=dict(args or {}), run_at=as_utc(run_at), repeat=repeat or None, status=LIVE)
    with db() as s:
        s.add(row)
    return row


def list_for(owner: str, include_done: bool = False) -> list[ScheduledTask]:
    ensure_table()
    with db() as s:
        stmt = select(ScheduledTask).where(ScheduledTask.owner == owner)
        if not include_done:
            stmt = stmt.where(ScheduledTask.status == LIVE)
        return list(s.execute(stmt.order_by(ScheduledTask.run_at).limit(100)).scalars())


def get(owner: str, sid: str) -> ScheduledTask | None:
    ensure_table()
    with db() as s:
        r = s.get(ScheduledTask, sid)
    return r if r and r.owner == owner else None


def cancel(owner: str, sid: str) -> bool:
    ensure_table()
    with db() as s:
        r = s.get(ScheduledTask, sid)
        if not r or r.owner != owner or r.status != LIVE:
            return False
        r.status = "cancelled"
    return True


# ------------------------------------------------------------------------------------------------ firing
def get_runner():
    """The process-wide TaskRunner, imported lazily (tasks → gateway → tool servers would be a cycle at import)."""
    from .tasks import runner
    return runner


now_fn: Callable[[], datetime] = utcnow


async def start_task(owner: str, kind: str, goal: str, args: dict[str, Any], session_id: str | None = None):
    """Start one background task. Optional budget hints (agent, minutes) go as keyword arguments when this
    TaskRunner accepts them, and always ride along in params so an older runner still sees them."""
    runner = get_runner()
    params = {"quarter": "last", **{k: v for k, v in (args or {}).items() if v is not None}}
    kw: dict[str, Any] = {"kind": kind, "goal": goal, "user_id": owner, "session_id": session_id, "params": params}
    try:
        accepted = inspect.signature(runner.start).parameters
        extra = {k: params[k] for k in ("agent", "minutes") if k in params and k in accepted}
    except (TypeError, ValueError):
        extra = {}
    return await runner.start(**kw, **extra)


async def _fire(row_id: str, owner: str, kind: str, goal: str, args: dict[str, Any], one_shot: bool) -> str | None:
    try:
        t = await start_task(owner, kind, goal, args)
    except Exception as e:  # the runner refused or crashed: record it, never retry this occurrence
        log.warning("scheduled task %s failed to start: %s", row_id, e)
        with db() as s:
            r = s.get(ScheduledTask, row_id)
            if r:
                r.last_error = str(e)[:300]
                if one_shot:
                    r.status = "failed"
        return None
    tid = getattr(t, "id", None)
    with db() as s:
        r = s.get(ScheduledTask, row_id)
        if r:
            r.last_task_id, r.last_error = tid, None
    try:
        from ..security import audit
        audit.write(actor=owner, agent="scheduler", tool="tasks.schedule.fire", args={"schedule": row_id, "kind": kind},
                    decision="allow", rule_id="scheduled_task", ok=True, result_summary=goal[:200], trace_id=tid or "")
    except Exception:  # audit must never block a fire
        log.debug("audit write failed for %s", row_id, exc_info=True)
    return tid


async def tick(now: datetime | None = None) -> list[str]:
    """Fire every due schedule. Returns the ids of the tasks started."""
    ensure_table()
    now = as_utc(now or now_fn())
    claimed: list[tuple[str, str, str, str, dict, bool]] = []
    with db() as s:
        due = s.execute(select(ScheduledTask).where(ScheduledTask.status == LIVE,
                                                    ScheduledTask.run_at <= now)).scalars().all()
        for r in due:
            nxt = next_occurrence(r.run_at, r.repeat, now)
            if nxt is None:
                r.status = "fired"
            else:
                r.run_at = nxt
            claimed.append((r.id, r.owner, r.kind, r.goal, dict(r.args or {}), nxt is None))
    started = []
    for row_id, owner, kind, goal, args, one_shot in claimed:
        tid = await _fire(row_id, owner, kind, goal, args, one_shot)
        if tid:
            started.append(tid)
    return started


async def run_now(owner: str, sid: str) -> str | None:
    """Start a schedule immediately. A one-shot is consumed; a repeating one keeps its next occurrence."""
    ensure_table()
    with db() as s:
        r = s.get(ScheduledTask, sid)
        if not r or r.owner != owner or r.status != LIVE:
            return None
        one_shot = not r.repeat
        if one_shot:
            r.status = "fired"
        data = (r.id, r.owner, r.kind, r.goal, dict(r.args or {}))
    return await _fire(*data, one_shot)


async def run(interval_s: float = TICK_SECONDS) -> None:
    while True:
        try:
            await tick()
        except Exception:
            log.exception("task schedule tick failed")
        await asyncio.sleep(interval_s)
