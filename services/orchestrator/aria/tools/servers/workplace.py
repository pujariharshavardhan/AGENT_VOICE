"""Workplace servers: core, calendar, knowledge, mail, chat, notes, bookings."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from ...db import Booking, CalendarEvent, Note, Outbox, as_utc, db, new_id
from ...memory.retrieval import retrieve
from .base import ToolContext, ToolError, ToolResult, parse_local, resolve_day, spoken_time, tool


@tool("time.now")
async def time_now(args, ctx: ToolContext) -> ToolResult:
    now = ctx.now()
    spoken = f"It's {spoken_time(now)} on {now.strftime('%A')}, {now.day} {now.strftime('%B')}."
    return ToolResult(summary=now.strftime("%H:%M %a %d %b"), data={"iso": now.isoformat(), "spoken": spoken})


@tool("calendar.read")
async def calendar_read(args, ctx: ToolContext) -> ToolResult:
    day = resolve_day(args.get("date"), ctx)
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    with db() as s:
        rows = s.execute(select(CalendarEvent).where(
            CalendarEvent.owner == ctx.user_id,
            CalendarEvent.starts_at >= as_utc(start), CalendarEvent.starts_at < as_utc(end))
            .order_by(CalendarEvent.starts_at)).scalars().all()
    events = [{"id": e.id, "title": e.title, "startsAt": as_utc(e.starts_at).astimezone(ctx.zone).isoformat(),
               "endsAt": as_utc(e.ends_at).astimezone(ctx.zone).isoformat(), "location": e.location,
               "attendees": e.attendees, "spokenTime": spoken_time(as_utc(e.starts_at).astimezone(ctx.zone))}
              for e in rows]
    if args.get("first_only"):
        events = events[:1]
    delta = (start.date() - ctx.now().date()).days
    label = {0: "today", 1: "tomorrow", -1: "yesterday"}.get(delta, start.strftime("%A %d %b"))
    return ToolResult(summary=f"{len(events)} event{'s' if len(events) != 1 else ''} · {label}",
                      data={"day": start.date().isoformat(), "label": label, "events": events})


@tool("documents.search")
async def documents_search(args, ctx: ToolContext) -> ToolResult:
    r = retrieve(args["query"], subject=ctx.user_id, groups=ctx.groups, working={}, now=ctx.now(),
                 want_docs=True, want_memory=False)
    limit = int(args.get("limit", 5))
    hits = [{"id": c["id"], "title": c["title"], "locator": c["locator"], "uri": c["uri"],
             "snippet": c["text"].split("\n", 1)[-1][:600], "score": c["score"]} for c in r.chunks[:limit]]
    security = [{"kind": "injection", "detail": f"Instruction-like text in “{q['title']}” was quarantined and ignored.",
                 "quote": q["quote"]} for q in r.quarantined]
    return ToolResult(
        summary=f"{r.candidates} hits → {len(hits)} kept after rerank" +
                (f" · {len(r.quarantined)} quarantined" if r.quarantined else ""),
        data={"hits": hits, "restricted": r.restricted_matches, "tainted": sorted(r.tainted),
              "timings": r.timings},
        citations=[{"id": h["id"], "title": h["title"], "locator": h["locator"], "uri": h["uri"],
                    "snippet": h["snippet"][:280]} for h in hits],
        security=security)


@tool("mail.draft")
async def mail_draft(args, ctx: ToolContext) -> ToolResult:
    d = Outbox(id=new_id("dr"), owner=ctx.user_id, kind="mail", to=args["to"], subject=args["subject"],
               body=args["body"], status="draft")
    with db() as s:
        s.add(d)
    return ToolResult(summary=f"1 draft to {args['to']}", data={"draft_id": d.id},
                      compensation={"draft_id": d.id})


@tool("mail.discard_draft")
async def mail_discard(args, ctx: ToolContext) -> ToolResult:
    with db() as s:
        d = s.get(Outbox, args["draft_id"])
        if not d or d.owner != ctx.user_id or d.status != "draft":
            raise ToolError("draft not found")
        d.status = "discarded"
    return ToolResult(summary="draft discarded", data={"ok": True})


@tool("mail.send")
async def mail_send(args, ctx: ToolContext) -> ToolResult:
    m = Outbox(id=new_id("msg"), owner=ctx.user_id, kind="mail", to=args["to"], subject=args["subject"],
               body=args["body"], status="sent")
    with db() as s:
        s.add(m)
    return ToolResult(summary=f"sent to {args['to']}", data={"message_id": m.id},
                      episode=f"Emailed {args['to']} — “{args['subject']}”")


@tool("chat.post")
async def chat_post(args, ctx: ToolContext) -> ToolResult:
    p = Outbox(id=new_id("post"), owner=ctx.user_id, kind="chat", to=args["channel"], body=args["text"], status="sent")
    with db() as s:
        s.add(p)
    return ToolResult(summary=f"posted to {args['channel']}", data={"post_id": p.id},
                      episode=f"Posted to {args['channel']}: {args['text'][:90]}")


@tool("notes.create")
async def notes_create(args, ctx: ToolContext) -> ToolResult:
    n = Note(id=new_id("n"), owner=ctx.user_id, text=args["text"])
    with db() as s:
        s.add(n)
    return ToolResult(summary="note saved", data={"note_id": n.id}, compensation={"note_id": n.id})


@tool("reminders.set")
async def reminders_set(args, ctx: ToolContext) -> ToolResult:
    at = parse_local(args["at"], ctx)
    repeat = args.get("repeat")
    if repeat and repeat.get("type") != "once":
        return await _reminders_set_repeating(args["text"], at, repeat, ctx)
    n = Note(id=new_id("n"), owner=ctx.user_id, text=args["text"], kind="reminder", due_at=as_utc(at))
    with db() as s:
        s.add(n)
    return ToolResult(summary=f"reminder at {spoken_time(at)} {at.strftime('%a %d %b')}",
                      data={"note_id": n.id, "spokenTime": spoken_time(at), "day": at.strftime("%A")},
                      compensation={"note_id": n.id})


async def _reminders_set_repeating(text: str, at, repeat: dict, ctx: ToolContext) -> ToolResult:
    """A repeating reminder: a NoteSeries plus its first occurrence — the first time the rule fires at or after
    `at` (or now, if `at` has passed). The scheduler adds each next occurrence as one fires."""
    from datetime import datetime as _dt

    from ...orchestration import note_series, recurrence
    try:
        rule = recurrence.validate_rule(repeat)
    except ValueError as e:
        raise ToolError(f"I couldn't understand that repeat: {e}") from e
    start = max(at, ctx.now())
    if rule["type"] == "every" and not rule.get("window"):
        first = start
    else:
        first = recurrence.next_occurrence(rule, start - timedelta(seconds=1), ctx.tz)
    if first is None:
        raise ToolError("that repeat never comes round")
    first = first.astimezone(ctx.zone) if isinstance(first, _dt) else first
    sid, nid = note_series.create_series(ctx.user_id, rule, text, "reminder", first)
    desc = recurrence.describe_rule(rule)
    return ToolResult(summary=f"repeating reminder · {desc} · first {spoken_time(first)} {first.strftime('%a %d %b')}",
                      data={"note_id": nid, "series_id": sid, "repeat": desc, "spokenTime": spoken_time(first),
                            "day": first.strftime("%A"), "firstAt": first.isoformat()},
                      compensation={"note_id": nid})


@tool("notes.delete")
async def notes_delete(args, ctx: ToolContext) -> ToolResult:
    with db() as s:
        n = s.get(Note, args["note_id"])
        if not n or n.owner != ctx.user_id:
            raise ToolError("note not found")
        n.deleted = True
    _cancel_unstarted_series(ctx.user_id, n.id)
    return ToolResult(summary="removed", data={"ok": True})


def _cancel_unstarted_series(owner: str, note_id: str) -> None:
    """Undo of a repeating reminders.set deletes its first occurrence: when that was the series' only occurrence
    (it never fired), stop the series too, so no inactive-looking but still 'active' series row is left behind."""
    try:
        from sqlalchemy import func, select

        from ...orchestration import note_series
        info = note_series.series_info([note_id]).get(note_id)
        if not info:
            return
        with db() as s:
            count = s.execute(select(func.count()).select_from(note_series.NoteSeriesLink)
                              .where(note_series.NoteSeriesLink.series_id == info["seriesId"])).scalar_one()
        if count == 1:
            note_series.cancel_series(owner, info["seriesId"])
    except Exception:  # never fail a delete over series bookkeeping
        import logging
        logging.getLogger("aria.tools.workplace").debug("series cleanup failed", exc_info=True)


@tool("bookings.create")
async def bookings_create(args, ctx: ToolContext) -> ToolResult:
    at = parse_local(args["at"], ctx)
    if at < ctx.now() - timedelta(minutes=5):
        raise ToolError("cannot book in the past")
    b = Booking(id=new_id("bk"), owner=ctx.user_id, place=args["place"], area=args.get("area", ""),
                at=as_utc(at), party=int(args.get("party", 2)))
    with db() as s:
        s.add(b)
    when = f"{at.strftime('%A')} {at.day} {at.strftime('%b')} at {spoken_time(at)}"
    return ToolResult(summary=f"booked {args['place']} · {when}", data={"booking_id": b.id, "when": when},
                      episode=f"Booked {args['place']}{', ' + args['area'] if args.get('area') else ''} for "
                              f"{b.party} on {when}",
                      compensation={"booking_id": b.id})


@tool("bookings.cancel")
async def bookings_cancel(args, ctx: ToolContext) -> ToolResult:
    with db() as s:
        b = s.get(Booking, args["booking_id"])
        if not b or b.owner != ctx.user_id:
            raise ToolError("booking not found")
        b.status = "cancelled"
    return ToolResult(summary="booking cancelled", data={"ok": True})



def _span(seconds: int) -> str:
    if seconds % 3600 == 0:
        h = seconds // 3600
        return f"{h} hour{'s' if h != 1 else ''}"
    if seconds % 60 == 0:
        m = seconds // 60
        return f"{m} minute{'s' if m != 1 else ''}"
    return f"{seconds} seconds"


@tool("timers.set")
async def timers_set(args, ctx: ToolContext) -> ToolResult:
    secs = int(args["seconds"])
    label = (args.get("label") or "").strip()
    due = ctx.now() + timedelta(seconds=secs)
    n = Note(id=new_id("n"), owner=ctx.user_id, text=label or f"{_span(secs)} timer", kind="timer", due_at=as_utc(due))
    with db() as s:
        s.add(n)
    return ToolResult(summary=f"timer · {_span(secs)}" + (f" · {label}" if label else ""),
                      data={"note_id": n.id, "due_at": due.isoformat(), "span": _span(secs), "label": label},
                      compensation={"note_id": n.id})
