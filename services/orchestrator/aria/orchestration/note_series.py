"""Repeating reminders, missed fires and "the last one" — persisted beside `notes` without touching db.py.

  NoteSeries      one repeating reminder: its rule (see recurrence.py), text and kind; `active` is false once the
                  user cancels the whole series.
  NoteSeriesLink  which Note row is an occurrence of which series (one row per occurrence).
  NoteMissed      a reminder/timer that came due while it could not be delivered within its grace window; it is
                  marked fired without being spoken, and surfaced later ("missed while you were away").

The tables share db.Base, so importing this module before init_db() lets create_all() build them. Each public
helper also creates them lazily (checkfirst) so the module works on its own, e.g. in tests."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, Note, as_utc, db, engine, iso, new_id, utcnow
from . import recurrence

TS = DateTime(timezone=True)
GRACE = {"timer": timedelta(minutes=10), "reminder": timedelta(hours=2)}


class NoteSeries(Base):
    __tablename__ = "note_series"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64), index=True)
    rule: Mapped[dict] = mapped_column(JSON, default=dict)
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16), default="reminder")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class NoteSeriesLink(Base):
    __tablename__ = "note_series_links"
    note_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    series_id: Mapped[str] = mapped_column(String(64), index=True)


class NoteMissed(Base):
    __tablename__ = "note_missed"
    note_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64), index=True)
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16), default="reminder")
    due_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(TS, default=utcnow, index=True)


_TABLES = [NoteSeries.__table__, NoteSeriesLink.__table__, NoteMissed.__table__]
_ready = False
_last_fired: dict[str, str] = {}          # user → note id of the most recently delivered reminder/timer


def ensure_tables() -> None:
    global _ready
    if not _ready:
        Base.metadata.create_all(engine, tables=_TABLES, checkfirst=True)
        _ready = True


# ------------------------------------------------------------------ series

def user_tz(user_id: str) -> str:
    from ..db import User
    with db() as s:
        u = s.get(User, user_id)
        return (u.timezone if u and u.timezone else "Asia/Kolkata")


def create_series(owner: str, rule: dict, text: str, kind: str, first_due: datetime) -> tuple[str, str]:
    """Create a series and its first occurrence. Returns (series_id, note_id)."""
    ensure_tables()
    rule = recurrence.validate_rule(rule)
    sid, nid = new_id("ns"), new_id("n")
    with db() as s:
        s.add(NoteSeries(id=sid, owner=owner, rule=rule, text=text, kind=kind, active=True))
        s.add(Note(id=nid, owner=owner, text=text, kind=kind, due_at=as_utc(first_due)))
        s.add(NoteSeriesLink(note_id=nid, series_id=sid))
    return sid, nid


def series_of(note_id: str) -> NoteSeries | None:
    ensure_tables()
    with db() as s:
        link = s.get(NoteSeriesLink, note_id)
        return s.get(NoteSeries, link.series_id) if link else None


def series_info(note_ids: list[str]) -> dict[str, dict[str, Any]]:
    """note id → {seriesId, rule, repeat} for the notes that belong to an active series."""
    ensure_tables()
    if not note_ids:
        return {}
    with db() as s:
        rows = s.execute(select(NoteSeriesLink, NoteSeries)
                         .join(NoteSeries, NoteSeries.id == NoteSeriesLink.series_id)
                         .where(NoteSeriesLink.note_id.in_(note_ids))).all()
    return {link.note_id: {"seriesId": ser.id, "rule": ser.rule, "repeat": recurrence.describe_rule(ser.rule)}
            for link, ser in rows if ser.active}


def schedule_next(s, note_id: str, after: datetime, tz: str | None = None) -> Note | None:
    """Inside an open DB session: if `note_id` is an occurrence of an active series, add the next occurrence
    (strictly after `after`) and its link. Returns the new Note, or None."""
    link = s.get(NoteSeriesLink, note_id)
    if not link:
        return None
    ser = s.get(NoteSeries, link.series_id)
    if not ser or not ser.active:
        return None
    nxt = recurrence.next_occurrence(ser.rule, as_utc(after), tz or user_tz(ser.owner))
    if nxt is None:
        ser.active = False
        return None
    n = Note(id=new_id("n"), owner=ser.owner, text=ser.text, kind=ser.kind, due_at=as_utc(nxt))
    s.add(n)
    s.add(NoteSeriesLink(note_id=n.id, series_id=ser.id))
    return n


def cancel_series(owner: str, series_id: str) -> int:
    """Stop a series and remove its pending occurrences. Returns how many pending notes were removed."""
    ensure_tables()
    removed = 0
    with db() as s:
        ser = s.get(NoteSeries, series_id)
        if not ser or ser.owner != owner:
            return 0
        ser.active = False
        ids = [l.note_id for l in s.execute(select(NoteSeriesLink).where(
            NoteSeriesLink.series_id == series_id)).scalars()]
        if ids:
            for n in s.execute(select(Note).where(Note.id.in_(ids), Note.fired_at.is_(None),
                                                  Note.deleted.is_(False))).scalars():
                n.deleted = True
                removed += 1
    return removed


def detach(s, note_id: str) -> None:
    """Inside an open DB session: make a note a one-off (e.g. after a snooze) so firing it spawns nothing."""
    link = s.get(NoteSeriesLink, note_id)
    if link:
        s.delete(link)


# ------------------------------------------------------------------ missed + last fired

def record_missed(s, note: Note) -> None:
    """Inside an open DB session."""
    if s.get(NoteMissed, note.id) is None:
        s.add(NoteMissed(note_id=note.id, owner=note.owner, text=note.text, kind=note.kind,
                         due_at=as_utc(note.due_at), recorded_at=utcnow()))


def missed_since(user_id: str, since: datetime) -> list[dict[str, Any]]:
    """Reminders/timers that fired while undeliverable, recorded at or after `since`, oldest first."""
    ensure_tables()
    with db() as s:
        rows = s.execute(select(NoteMissed).where(NoteMissed.owner == user_id,
                                                  NoteMissed.recorded_at >= as_utc(since))
                         .order_by(NoteMissed.due_at)).scalars().all()
    return [{"noteId": r.note_id, "text": r.text, "kind": r.kind, "dueAt": iso(r.due_at),
             "recordedAt": iso(r.recorded_at)} for r in rows]


def is_missed(note_id: str) -> bool:
    ensure_tables()
    with db() as s:
        return s.get(NoteMissed, note_id) is not None


def set_last_fired(user_id: str, note_id: str) -> None:
    _last_fired[user_id] = note_id


def last_fired(user_id: str) -> str | None:
    """The note most recently delivered to this user; falls back to the database after a restart."""
    nid = _last_fired.get(user_id)
    if nid:
        return nid
    ensure_tables()
    missed = select(NoteMissed.note_id).where(NoteMissed.owner == user_id)
    with db() as s:
        n = s.execute(select(Note).where(Note.owner == user_id, Note.kind.in_(["reminder", "timer"]),
                                         Note.fired_at.is_not(None), Note.id.not_in(missed))
                      .order_by(Note.fired_at.desc()).limit(1)).scalar_one_or_none()
    return n.id if n else None


def reset_for_tests() -> None:
    _last_fired.clear()
