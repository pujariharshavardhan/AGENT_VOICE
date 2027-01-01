"""Reminder management over REST: snooze, delete one occurrence or a whole series, upcoming with repeat info.

DELETE /v1/notes/{id} also exists in api/extras.py (plain delete). This router handles that case identically and
adds ?series=true, so include it before extras' router for the series form to take effect."""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select

from ..db import Note, User, as_utc, db, utcnow
from ..orchestration import note_series
from ..orchestration.scheduler import note_dict
from ..security import audit
from ..tools.servers.base import ToolError
from ..tools.servers.reminder_tools import snooze_note
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["reminders"])


@router.get("/reminders")
async def upcoming(include_missed: bool = False, user: User = Depends(current_user)):
    """Pending reminders and timers, soonest first, each with seriesId/repeat when it repeats."""
    with db() as s:
        rows = s.execute(select(Note).where(Note.owner == user.id, Note.kind.in_(["reminder", "timer"]),
                                            Note.deleted.is_(False), Note.fired_at.is_(None))
                         .order_by(Note.due_at).limit(100)).scalars().all()
    info = note_series.series_info([n.id for n in rows])
    out: dict = {"items": [note_dict(n, info.get(n.id)) for n in rows]}
    if include_missed:
        out["missed"] = note_series.missed_since(user.id, utcnow() - timedelta(hours=24))
    return out


@router.post("/notes/{nid}/snooze")
async def snooze(nid: str, minutes: int | None = Query(None, ge=1, le=1440),
                 body: dict | None = Body(None), user: User = Depends(current_user)):
    mins = minutes or int((body or {}).get("minutes") or 10)
    if not 1 <= mins <= 1440:
        raise HTTPException(422, "minutes must be between 1 and 1440")
    try:
        r = snooze_note(user.id, nid, mins)
    except ToolError as e:
        raise HTTPException(404, str(e))
    audit.write(actor=user.id, agent="human", tool="reminders.snooze", args={"note": nid, "minutes": mins},
                decision="allow", rule_id="rest", ok=True, result_summary=r.summary)
    return {"ok": True, "noteId": r.data["note_id"], "dueAt": as_utc_iso(r.data["dueAt"]), "minutes": mins}


def as_utc_iso(value: str) -> str:
    from datetime import datetime
    return as_utc(datetime.fromisoformat(value)).isoformat()


@router.delete("/notes/{nid}")
async def delete_note(nid: str, series: bool = False, user: User = Depends(current_user)):
    info = note_series.series_info([nid]).get(nid)
    with db() as s:
        n = s.get(Note, nid)
        if not n or n.owner != user.id:
            raise HTTPException(404, "note not found")
        n.deleted = True
        nxt = None
        if info and not series and n.fired_at is None:   # keep the series going past the skipped occurrence
            nxt = note_series.schedule_next(s, n.id, max(as_utc(n.due_at) or utcnow(), utcnow()))
    removed = note_series.cancel_series(user.id, info["seriesId"]) if (info and series) else 0
    return {"ok": True, "series": bool(info and series), "removed": removed + 1,
            "nextNoteId": nxt.id if nxt is not None else None}
