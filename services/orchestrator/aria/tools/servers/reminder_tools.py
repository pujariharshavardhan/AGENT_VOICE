"""Voice management of reminders and timers: list, cancel (by id or fuzzy description), snooze and update.

Fuzzy matching ("my 5pm reminder", "the dentist one") scores each pending reminder/timer on the time it names
and the words it shares with the reminder's text. One clear hit is acted on; several comparable hits come back
as `choices` so the assistant can ask which one — nothing is cancelled on a guess."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select

from ...db import Note, as_utc, db, new_id, utcnow
from ...orchestration import note_series
from .base import ToolContext, ToolError, ToolResult, parse_local, spoken_time, tool

_STOP = {"my", "the", "a", "an", "reminder", "reminders", "timer", "timers", "remind", "me", "to", "at", "for",
         "about", "on", "cancel", "delete", "remove", "stop", "one", "that", "this", "please", "o'clock", "oclock",
         "today", "tomorrow", "of", "and", "set", "snooze", "move", "change", "pm", "am", "p.m.", "a.m.",
         "series", "whole", "all", "repeating", "recurring", "every"}
_TIME = re.compile(r"\b(?P<h>[01]?\d|2[0-3])(?::|\.)?(?P<m>[0-5]\d)?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?(?=\W|$)", re.I)
TIE_MARGIN = 0.15


# ------------------------------------------------------------------ matching

def parse_time_hint(text: str) -> tuple[int, int | None] | None:
    """(hour 0-23, minute or None) for the first clock time named in `text` ('5pm', '17:30', 'at 9'),
    or None. A bare number only counts when it follows 'at' or carries am/pm, so '2 reminders' is not 2 o'clock."""
    low = text.lower()
    for m in _TIME.finditer(low):
        h, mins, ap = int(m.group("h")), m.group("m"), (m.group("ap") or "").replace(".", "")
        before = low[: m.start()].rstrip()
        if not (ap or mins or before.endswith("at")):
            continue
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        elif not ap and not mins and 1 <= h <= 7:
            h += 12                              # 'at 5' in conversation almost always means 5 pm
        return h, (int(mins) if mins else None)
    return None


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if w not in _STOP and not w.isdigit()]


def _word_score(query: list[str], target: str) -> float:
    if not query:
        return 0.0
    tw = _words(target)
    if not tw:
        return 0.0
    hit = 0.0
    for q in query:
        best = max(SequenceMatcher(None, q, t).ratio() for t in tw)
        if best >= 0.8 or any(t.startswith(q) or q.startswith(t) for t in tw if min(len(t), len(q)) >= 3):
            hit += 1
    return hit / len(query)


def score(match: str, text: str, due_local: datetime | None) -> float | None:
    """Score one candidate against a spoken description; None = ruled out."""
    t = parse_time_hint(match)
    total = 0.0
    if t is not None:
        if due_local is None:
            return None
        h, m = t
        same_hour = due_local.hour == h or (due_local.hour % 12 == h % 12 and not re.search(r"[ap]\.?m", match, re.I))
        if not same_hour or (m is not None and due_local.minute != m):
            return None
        total += 1.0
    words = _words(re.sub(_TIME, " ", match) if t else match)
    if words:
        ws = _word_score(words, text)
        if ws < 0.5:
            return None
        total += ws
    return total if (t is not None or words) else 0.0


def _pending(user_id: str) -> list[Note]:
    with db() as s:
        rows = s.execute(select(Note).where(Note.owner == user_id, Note.kind.in_(["reminder", "timer"]),
                                            Note.deleted.is_(False), Note.fired_at.is_(None),
                                            Note.due_at.is_not(None)).order_by(Note.due_at)).scalars().all()
    return list(rows)


def _view(n: Note, ctx: ToolContext, series: dict[str, dict] | None = None) -> dict[str, Any]:
    due = as_utc(n.due_at).astimezone(ctx.zone) if n.due_at else None
    info = (series or {}).get(n.id)
    v = {"note_id": n.id, "text": n.text, "kind": n.kind, "dueAt": due.isoformat() if due else None,
         "spokenTime": spoken_time(due) if due else None, "day": due.strftime("%A") if due else None}
    if info:
        v["series_id"], v["repeat"] = info["seriesId"], info["repeat"]
    return v


def find_matches(match: str, ctx: ToolContext) -> list[Note]:
    """Pending reminders/timers that best fit `match`: one note when it is a clear winner, several on a tie,
    none when nothing fits."""
    scored: list[tuple[float, Note]] = []
    for n in _pending(ctx.user_id):
        due = as_utc(n.due_at).astimezone(ctx.zone) if n.due_at else None
        sc = score(match, n.text, due)
        if sc is not None:
            scored.append((sc, n))
    if not scored:
        return []
    scored.sort(key=lambda x: -x[0])
    top = scored[0][0]
    return [n for sc, n in scored if sc >= top - TIE_MARGIN]


def _resolve(args: dict, ctx: ToolContext) -> tuple[Note | None, list[dict] | None]:
    """(note, None) on a single target, (None, choices) when ambiguous. Raises ToolError when nothing fits."""
    if args.get("note_id"):
        with db() as s:
            n = s.get(Note, args["note_id"])
        if not n or n.owner != ctx.user_id or n.deleted or n.kind not in ("reminder", "timer"):
            raise ToolError("reminder not found")
        return n, None
    match = (args.get("match") or "").strip()
    if not match:
        raise ToolError("say which reminder — its time or what it's about")
    hits = find_matches(match, ctx)
    if not hits:
        raise ToolError(f"no pending reminder matches “{match}”")
    if len(hits) > 1:
        info = note_series.series_info([n.id for n in hits])
        return None, [_view(n, ctx, info) for n in hits]
    return hits[0], None


def _choices_result(choices: list[dict], verb: str) -> ToolResult:
    lines = "; ".join(f"{c['text']} at {c['spokenTime']} {c['day']}" for c in choices[:5])
    return ToolResult(summary=f"{len(choices)} reminders match — ask which one to {verb}",
                      data={"ambiguous": True, "choices": choices,
                            "say": f"I found {len(choices)} that match: {lines}. Which one should I {verb}?"})


# ------------------------------------------------------------------ tools

@tool("reminders.list")
async def reminders_list(args, ctx: ToolContext) -> ToolResult:
    kind = args.get("kind") or "all"
    rows = [n for n in _pending(ctx.user_id) if kind == "all" or n.kind == kind]
    limit = int(args.get("limit", 10))
    info = note_series.series_info([n.id for n in rows])
    items = [_view(n, ctx, info) for n in rows[:limit]]
    missed: list[dict] = []
    if args.get("include_missed", True):
        missed = note_series.missed_since(ctx.user_id, utcnow() - timedelta(hours=24))
    summary = f"{len(rows)} pending" + (f" · {len(missed)} missed today" if missed else "")
    return ToolResult(summary=summary, data={"items": items, "total": len(rows), "missed": missed})


@tool("reminders.cancel")
async def reminders_cancel(args, ctx: ToolContext) -> ToolResult:
    note, choices = _resolve(args, ctx)
    if choices:
        return _choices_result(choices, "cancel")
    assert note is not None
    info = note_series.series_info([note.id]).get(note.id)
    if args.get("series") and info:
        removed = note_series.cancel_series(ctx.user_id, info["seriesId"])
        return ToolResult(summary=f"stopped repeating reminder “{note.text}” ({info['repeat']})",
                          data={"note_id": note.id, "series_id": info["seriesId"], "series": True,
                                "removed": removed})
    with db() as s:
        n = s.get(Note, note.id)
        n.deleted = True
        nxt = note_series.schedule_next(s, n.id, max(as_utc(n.due_at) or utcnow(), utcnow()), ctx.tz) \
            if (info and n.fired_at is None) else None      # a fired occurrence already scheduled its next one
    data: dict[str, Any] = {"note_id": note.id, "text": note.text, "series": False}
    summary = f"cancelled “{note.text}”"
    if info:
        data.update(series_id=info["seriesId"], repeat=info["repeat"],
                    say_hint="Only this one was cancelled; it still repeats " + info["repeat"] +
                             ". Say 'cancel the whole series' to stop it.")
        if nxt is not None:
            data["next_note_id"] = nxt.id
        summary += f" (this one; still repeats {info['repeat']})"
    return ToolResult(summary=summary, data=data)


@tool("reminders.snooze")
async def reminders_snooze(args, ctx: ToolContext) -> ToolResult:
    minutes = int(args.get("minutes") or 10)
    if not 1 <= minutes <= 24 * 60:
        raise ToolError("snooze between 1 minute and 24 hours")
    target = args.get("note_id") or "last"
    if target == "last":
        nid = note_series.last_fired(ctx.user_id)
        if not nid:
            raise ToolError("nothing has gone off yet to snooze")
    else:
        nid = target
    return snooze_note(ctx.user_id, nid, minutes, ctx)


def snooze_note(user_id: str, note_id: str, minutes: int, ctx: ToolContext | None = None) -> ToolResult:
    """Push a pending note back, or re-arm a fired one as a fresh one-off copy. Shared with the REST route."""
    due = utcnow() + timedelta(minutes=minutes)
    with db() as s:
        n = s.get(Note, note_id)
        if not n or n.owner != user_id or n.deleted or n.kind not in ("reminder", "timer"):
            raise ToolError("reminder not found")
        if n.fired_at is None:
            n.due_at = due
            if _has_pending_sibling(s, n.id):
                note_series.detach(s, n.id)
            out_id, text, kind = n.id, n.text, n.kind
            copied = False
        else:
            copy = Note(id=new_id("n"), owner=user_id, text=n.text, kind=n.kind, due_at=due)
            s.add(copy)
            out_id, text, kind = copy.id, n.text, n.kind
            copied = True
    when = due.astimezone(ctx.zone) if ctx else due
    return ToolResult(summary=f"snoozed {minutes} min · “{text}”",
                      data={"note_id": out_id, "snoozed_from": note_id, "minutes": minutes, "kind": kind,
                            "dueAt": when.isoformat(), "spokenTime": spoken_time(when)},
                      # undo removes only a re-armed copy; deleting a moved original would lose the reminder
                      compensation={"note_id": out_id} if copied else None)


def _has_pending_sibling(s, note_id: str) -> bool:
    """A snoozed series occurrence normally keeps its link so firing it schedules the next one; it is detached
    only if another pending occurrence already exists (never two upcoming copies of the same series)."""
    from ...orchestration.note_series import NoteSeriesLink
    link = s.get(NoteSeriesLink, note_id)
    if not link:
        return False
    sibling_ids = [l.note_id for l in s.execute(select(NoteSeriesLink).where(
        NoteSeriesLink.series_id == link.series_id, NoteSeriesLink.note_id != note_id)).scalars()]
    if not sibling_ids:
        return False
    return s.execute(select(Note.id).where(Note.id.in_(sibling_ids), Note.fired_at.is_(None),
                                           Note.deleted.is_(False)).limit(1)).first() is not None


@tool("reminders.update")
async def reminders_update(args, ctx: ToolContext) -> ToolResult:
    if not args.get("at") and not args.get("text"):
        raise ToolError("say the new time or the new text")
    note, choices = _resolve(args, ctx)
    if choices:
        return _choices_result(choices, "change")
    assert note is not None
    new_at = parse_local(args["at"], ctx) if args.get("at") else None
    if new_at is not None and new_at < ctx.now() - timedelta(minutes=1):
        raise ToolError("that time has already passed")
    with db() as s:
        n = s.get(Note, note.id)
        if n.fired_at is not None:
            raise ToolError("that reminder has already gone off — set a new one instead")
        if args.get("text"):
            n.text = str(args["text"])[:500]
        if new_at is not None:
            n.due_at = as_utc(new_at)
        due = as_utc(n.due_at).astimezone(ctx.zone) if n.due_at else None
        text = n.text
    return ToolResult(summary=f"updated “{text}”" + (f" · {spoken_time(due)} {due.strftime('%a %d %b')}" if due else ""),
                      data={"note_id": note.id, "text": text, "dueAt": due.isoformat() if due else None,
                            "spokenTime": spoken_time(due) if due else None})
