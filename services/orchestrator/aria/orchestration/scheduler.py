"""Reminders and timers that actually fire (§1.3 Presence; §5.6 interruption policy).

Missed-fire grace and offline hold live in fire_due (see its docstring); repeating series in note_series.py.

A due reminder or timer is delivered through the same gates as watchers: a timer the user explicitly started
always speaks; a reminder speaks unless the user is in a meeting or in focus mode, in which case it is delivered
as a quiet notification. Delivery is at-most-once: `fired_at` is committed before the user is told."""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select

from ..db import Note, as_utc, db, utcnow
from ..security import audit
from . import note_series
from .common import user_emitter
from .watchers import _in_meeting_or_focus

log = logging.getLogger("aria.scheduler")


def note_dict(n: Note, series: dict | None = None) -> dict:
    """REST shape of a note. `series` (from note_series.series_info) adds seriesId/repeat for repeating ones."""
    from ..db import iso
    d = {"id": n.id, "text": n.text, "kind": n.kind, "dueAt": iso(n.due_at), "firedAt": iso(n.fired_at),
         "createdAt": iso(n.created_at)}
    if series:
        d["seriesId"], d["repeat"], d["rule"] = series["seriesId"], series["repeat"], series["rule"]
    return d


def has_live_connection(user_id: str) -> bool:
    """True when at least one of the user's sessions has a subscribed event stream (an open WebSocket)."""
    from ..session.manager import sessions
    return any(sess.queues for sess in sessions.for_user(user_id))


def _grace(kind: str):
    return note_series.GRACE.get(kind, note_series.GRACE["reminder"])


async def fire_due() -> int:
    """Deliver due reminders and timers. Returns how many were spoken or notified.

    - Overdue past the grace window (timer 10 min, reminder 2 h): marked fired silently and recorded as missed.
    - Due but the owner has no live connection: held (left pending) until one connects or the grace runs out.
    - An occurrence of a repeating series schedules its next occurrence as soon as it fires or is missed."""
    now = utcnow()
    note_series.ensure_tables()
    online: dict[str, bool] = {}
    fired: list[tuple[str, str, str, str]] = []
    missed: list[tuple[str, str, str]] = []
    with db() as s:
        due = s.execute(select(Note).where(Note.kind.in_(["reminder", "timer"]), Note.deleted.is_(False),
                                           Note.fired_at.is_(None), Note.due_at.is_not(None),
                                           Note.due_at <= now)).scalars().all()
        for n in due:
            due_at = as_utc(n.due_at)
            if now - due_at > _grace(n.kind):
                n.fired_at = now
                note_series.record_missed(s, n)
                missed.append((n.id, n.owner, n.kind))
            else:
                if n.owner not in online:
                    online[n.owner] = has_live_connection(n.owner)
                if not online[n.owner]:
                    continue                                   # hold: nobody is listening yet
                n.fired_at = now
                fired.append((n.id, n.owner, n.kind, n.text))
            # the next occurrence is computed from now, so a long absence never replays a backlog
            note_series.schedule_next(s, n.id, max(due_at, now))
    for nid, owner, kind in missed:
        audit.write(actor="system", agent="scheduler", tool=f"{kind}s.fire", args={"note": nid}, decision="missed",
                    rule_id="grace_window", ok=True, result_summary="overdue past the grace window; not spoken")
    for nid, owner, kind, text in fired:
        note_series.set_last_fired(owner, nid)
        if kind == "timer":
            channel, msg = "speak", f"Your {text} is done." if "timer" in text else f"Timer done: {text}."
        else:
            busy = _in_meeting_or_focus(owner)
            channel = "notify" if busy else "speak"
            msg = f"Reminder: {text}." + (f" (Held to a quiet notification — you're {busy}.)" if busy else "")
        audit.write(actor="system", agent="scheduler", tool=f"{kind}s.fire", args={"note": nid}, decision=channel,
                    rule_id="interruption_policy", ok=True, result_summary=msg)
        # One message: the client shows the proactive line and speaks it (chime + voice) on the "speak" channel.
        # (A second AYRA-initiated chat turn with the same text used to duplicate it on screen.)
        await user_emitter(owner)({"t": "proactive", "watcherId": nid, "text": msg, "channel": channel,
                                   "source": kind})
    return len(fired)


async def run(interval_s: float = 1.0) -> None:
    while True:
        try:
            await fire_due()
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(interval_s)
