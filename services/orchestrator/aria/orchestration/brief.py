"""The morning brief — the quietest proactive channel (§5.6). Everything a watcher routed to "brief", plus the day's
commitments, what is waiting on the user and which memories need review, composed into one spoken paragraph
(voice persona: answer first, no lists read aloud) and a structured card for the screen."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from ..db import CalendarEvent, Memory, Note, Task, User, as_utc, db, iso, utcnow
from ..tools.servers.base import spoken_time
from . import approvals, watchers
from .common import tool_ctx
from .scheduler import note_dict
from .tasks import task_dict

log = logging.getLogger("aria.brief")

# ---------------------------------------------------------------- optional sections (each may silently drop out)
NEWS_BUDGET_S = 4.0            # the brief never waits longer than this for headlines
NEWS_TTL_S = 30 * 60           # headlines fetched for a brief stay fresh for half an hour
LAST_SESSION_MAX_AGE = timedelta(days=14)
_headlines: dict[str, tuple[float, list[dict[str, str]]]] = {}     # topic -> (fetched monotonic, top items)
NewsFn = Callable[[str], Awaitable[dict[str, Any]]]


def _topic(prefs: dict[str, Any]) -> str:
    return (prefs.get("briefNewsTopic") or "").strip() or "India"


def _cached_headlines(topic: str) -> list[dict[str, str]]:
    hit = _headlines.get(topic.lower())
    if hit and time.monotonic() - hit[0] < NEWS_TTL_S:
        return hit[1]
    return []


async def refresh_headlines(topic: str, news: NewsFn | None = None, budget: float = NEWS_BUDGET_S
                            ) -> list[dict[str, str]]:
    """Fetch the top three headlines for `topic` within `budget` seconds. Any failure (offline, timeout, parse
    error, no results) yields [] — the brief simply goes without the section."""
    if news is None:
        if os.environ.get("ARIA_WEB_OFFLINE", "").lower() in {"1", "true", "on"}:
            return []
        from ..web import news as news               # the shared news.search implementation, used as-is
    try:
        res = await asyncio.wait_for(news(topic), timeout=budget)
        items = [{"title": str(it.get("title", "")).strip(), "source": str(it.get("source", "") or "").strip(),
                  "url": str(it.get("url", "") or "")}
                 for it in ((res or {}).get("card") or {}).get("items", []) if it.get("title")][:3]
    except Exception as e:                            # noqa: BLE001 — optional section, never breaks the brief
        log.info("brief headlines skipped: %s", e)
        return []
    if items:
        _headlines[topic.lower()] = (time.monotonic(), items)
    return items


def _headline_section(prefs: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    if not prefs.get("briefIncludeNews"):
        return None
    items = _cached_headlines(_topic(prefs))
    if not items:
        return None
    lines = [f"{it['title']} ({it['source']})" if it["source"] else it["title"] for it in items]
    topic = _topic(prefs)
    lead = "In the news" if topic == "India" else f"On {topic}"
    return {"title": "Headlines", "lines": lines, "items": items}, f"{lead}: " + "; ".join(it["title"] for it in items) + "."


def last_session_summary(user_id: str) -> Memory | None:
    """The newest episodic memory written as a session summary (attrs.type == 'session_summary'), if recent."""
    since = as_utc(utcnow() - LAST_SESSION_MAX_AGE)
    with db() as s:
        rows = s.execute(select(Memory).where(Memory.subject == user_id, Memory.kind == "episodic",
                                              Memory.valid_to.is_(None), Memory.created_at >= since)
                         .order_by(Memory.created_at.desc()).limit(200)).scalars().all()
    for m in rows:
        if (m.attrs or {}).get("type") == "session_summary" and (m.content or "").strip():
            return m
    return None


def _last_session_section(user_id: str, prefs: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    if not prefs.get("briefLastSession", True):
        return None
    try:
        m = last_session_summary(user_id)
    except Exception as e:                            # noqa: BLE001 — optional section
        log.info("brief last-session section skipped: %s", e)
        return None
    if m is None:
        return None
    text = " ".join(m.content.split())
    short = text if len(text) <= 220 else text[:217].rsplit(" ", 1)[0] + "…"
    spoken = short if short.lower().startswith(("last time", "since we last")) else f"Since we last spoke: {short}"
    if spoken[-1:] not in ".!?…":
        spoken += "."
    return {"title": "Since we last spoke", "lines": [text], "at": iso(m.created_at)}, spoken


async def build_async(user: User, *, news: NewsFn | None = None, budget: float = NEWS_BUDGET_S) -> dict[str, Any]:
    """The brief with every optional section given its chance: headlines are fetched (bounded by `budget`) when
    the user asked for them, then the brief is composed. Never raises because of an optional section."""
    from .. import preferences
    prefs = preferences.get(user.id)
    if prefs.get("briefIncludeNews") and not _cached_headlines(_topic(prefs)):
        await refresh_headlines(_topic(prefs), news, budget)
    return build(user)


def _missed_section(user_id: str, zone) -> tuple[dict[str, Any], str] | None:
    """Reminders that came due while nobody was connected (recorded by the scheduler's grace window)."""
    from datetime import datetime

    from .note_series import missed_since
    missed = missed_since(user_id, utcnow() - timedelta(hours=24))
    if not missed:
        return None
    lines = []
    for m in missed[-6:]:
        when = ""
        try:
            when = spoken_time(datetime.fromisoformat(str(m["dueAt"]).replace("Z", "+00:00")).astimezone(zone))
        except Exception:                             # noqa: BLE001 — a bad timestamp only loses the time
            pass
        lines.append(f"{m['text']}" + (f" (was due {when})" if when else ""))
    n = len(missed)
    return ({"title": "Missed while away", "lines": lines},
            f"You missed {n} reminder{'s' if n != 1 else ''} while you were away: {missed[-1]['text']}.")


def build(user: User) -> dict[str, Any]:
    ctx = tool_ctx(user)
    now = ctx.now()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    horizon = day_start + timedelta(days=1) if now.hour < 17 else day_start + timedelta(days=2)
    label = "today" if now.hour < 17 else "today and tomorrow"
    with db() as s:
        evs = s.execute(select(CalendarEvent).where(CalendarEvent.owner == user.id,
                                                    CalendarEvent.starts_at >= as_utc(now),
                                                    CalendarEvent.starts_at < as_utc(horizon))
                        .order_by(CalendarEvent.starts_at)).scalars().all()
        rems = s.execute(select(Note).where(Note.owner == user.id, Note.kind.in_(["reminder", "timer"]),
                                            Note.deleted.is_(False), Note.fired_at.is_(None))
                         .order_by(Note.due_at)).scalars().all()
        tasks = s.execute(select(Task).where(Task.user_id == user.id, Task.status.in_(["running", "waiting", "queued"]))
                          ).scalars().all()
        review = s.execute(select(Memory).where(Memory.subject == user.id, Memory.status == "review",
                                                Memory.valid_to.is_(None))).scalars().all()
    pend = approvals.pending_for(user.id)
    queued = watchers.morning_brief(user.id)

    cal = [{"title": e.title, "at": as_utc(e.starts_at).astimezone(ctx.zone).isoformat(), "where": e.location,
            "spoken": spoken_time(as_utc(e.starts_at).astimezone(ctx.zone))} for e in evs]
    sections = []
    spoken: list[str] = []
    part = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"
    greeting = f"{part}, {user.name}."
    if cal:
        sections.append({"title": f"Calendar · {label}", "lines": [f"{c['spoken']} — {c['title']}"
                                                                    + (f" · {c['where']}" if c['where'] else "") for c in cal]})
        first = cal[0]
        spoken.append(f"You have {len(cal)} meeting{'s' if len(cal) != 1 else ''} coming up; the next is "
                      f"{first['title']} at {first['spoken']}.")
    else:
        spoken.append(f"Your calendar is clear {label}.")
    if pend:
        sections.append({"title": "Waiting on you", "lines": [a.effect for a in pend]})
        spoken.append(f"{len(pend)} action{'s are' if len(pend) != 1 else ' is'} waiting for your confirmation.")
    if tasks:
        sections.append({"title": "Background tasks", "lines": [f"{t.title} · {t.status}" for t in tasks]})
        spoken.append(f"{len(tasks)} background task{'s are' if len(tasks) != 1 else ' is'} in progress.")
    if rems:
        sections.append({"title": "Reminders & timers", "lines": [
            f"{spoken_time(as_utc(n.due_at).astimezone(ctx.zone)) if n.due_at else ''} — {n.text}" for n in rems]})
        spoken.append(f"You have {len(rems)} reminder{'s' if len(rems) != 1 else ''} set.")
    if queued:
        sections.append({"title": "Held for your brief", "lines": [q["text"] for q in queued]})
        spoken.append(f"While you were busy: {queued[0]['text']}" + (f" — plus {len(queued) - 1} more on screen."
                                                                     if len(queued) > 1 else ""))
    if review:
        sections.append({"title": "Memories to review", "lines": [m.content for m in review]})
        spoken.append(f"{len(review)} thing{'s' if len(review) != 1 else ''} I inferred about you need a quick review.")
    extra: list[tuple[dict[str, Any], str]] = []
    try:
        from .. import preferences
        prefs = preferences.get(user.id)
        for make in (lambda: _missed_section(user.id, ctx.zone), lambda: _last_session_section(user.id, prefs),
                     lambda: _headline_section(prefs)):
            try:
                got = make()
            except Exception as e:                    # noqa: BLE001 — optional section
                log.info("brief section skipped: %s", e)
                got = None
            if got:
                extra.append(got)
    except Exception as e:                            # noqa: BLE001 — preferences unavailable → core brief only
        log.info("brief optional sections skipped: %s", e)
    for section, line in extra:
        sections.append(section)
        spoken.append(line)
    return {"greeting": greeting, "date": now.strftime("%A %d %B"), "spoken": " ".join([greeting, *spoken]),
            "sections": sections, "calendar": cal, "reminders": [note_dict(n) for n in rems],
            "approvals": [approvals.approval_dict(a) for a in pend], "tasks": [task_dict(t) for t in tasks],
            "brief": queued, "review": [{"id": m.id, "content": m.content, "confidence": m.confidence,
                                         "createdAt": iso(m.created_at)} for m in review]}
