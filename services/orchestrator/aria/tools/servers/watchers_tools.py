"""Watcher tools: let the user set up, review and remove standing interests by voice.

  watchers.create  "keep an eye on Tesla news"      -> a news.topic watcher polled in the background
                   "tell me if my battery gets low" -> an event watcher (e.g. system.battery_low)
  watchers.list    "what are you watching for me?"
  watchers.delete  "stop watching Tesla"

New watchers default to the quietest channel (the morning brief); the user can promote one to a notification or
to speech. Alerts never bypass the watcher service's gates (quiet hours, focus/meetings, daily budget)."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select

from ...db import Watcher, db
from ...orchestration import watchers as watcher_service
from .base import ToolContext, ToolError, ToolResult, tool

NEWS_EVENT = "news.topic"
CHANNELS = {"speak", "notify", "brief"}
_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*(\.\*)?$")
_FILLER = re.compile(r"^(?:the|any|all|latest|new)\s+|\s+(?:news|headlines|stories|updates|coverage)$", re.I)

_EVENT_LABELS = {
    "system.*": "this PC's health", "system.pressure": "heavy load on this PC",
    "system.battery_low": "a low battery", "system.disk_low": "low disk space",
    "calendar.changed": "calendar changes", "mail.received": "new mail", "ticket.created": "new tickets",
    "price.changed": "price drops",
}


def clean_topic(raw: Any) -> str:
    t = re.sub(r"\s+", " ", str(raw or "")).strip(" .,!?\"'“”")
    prev = None
    while prev != t:                     # "the latest Tesla news" -> "Tesla"
        prev, t = t, _FILLER.sub("", t).strip()
    return t[:120]


def _topic(w: Watcher) -> str:
    tr = w.trigger or {}
    return str(tr.get("topic") or ((tr.get("match") or {}).get("topic")) or "")


def _every(raw: Any) -> int | None:
    """Optional news check interval in minutes, clamped to 60..10080 (one week). None when absent or unreadable."""
    if raw in (None, "", 0):
        return None
    try:
        n = int(float(raw))
    except (TypeError, ValueError):
        raise ToolError("the check interval must be a number of minutes") from None
    return max(60, min(10080, n))


def _channel(raw: Any) -> str:
    c = str(raw or "brief").lower()
    return c if c in CHANNELS else "brief"


def _summary_row(w: Watcher) -> dict[str, Any]:
    d = watcher_service.watcher_dict(w)
    return {"id": d["id"], "description": d["description"], "event": (w.trigger or {}).get("event"),
            "topic": _topic(w) or None, "channel": d["channel"], "enabled": d["enabled"],
            "firedCount": d["firedCount"], "lastFiredAt": d["lastFiredAt"], "lastHeadline": d.get("lastHeadline")}


def _owned(user_id: str) -> list[Watcher]:
    with db() as s:
        return list(s.execute(select(Watcher).where(Watcher.subject == user_id)
                              .order_by(Watcher.created_at)).scalars().all())


def create_watcher(user_id: str, args: dict[str, Any]) -> tuple[Watcher, bool]:
    """Shared by the tool and (after integration) the orchestrator's internal watchers.create.
    Returns (watcher, created) — an existing watcher on the same topic is reused rather than duplicated."""
    channel = _channel(args.get("channel"))
    topic = clean_topic(args.get("topic"))
    event = str(args.get("event") or "").strip().lower()
    legacy = args.get("trigger") if isinstance(args.get("trigger"), dict) else None
    if not topic and not event and legacy and legacy.get("event") == NEWS_EVENT:
        topic = clean_topic(legacy.get("topic") or (legacy.get("match") or {}).get("topic"))
    if topic:
        if len(topic) < 2:
            raise ToolError("tell me which topic to keep an eye on")
        every = _every(args.get("every_minutes"))
        for w in _owned(user_id):
            if (w.trigger or {}).get("event") == NEWS_EVENT and _topic(w).lower() == topic.lower():
                with db() as s:
                    row = s.get(Watcher, w.id)
                    row.enabled = True
                    if args.get("channel"):
                        row.channel = channel
                    if every:
                        row.trigger = {**(row.trigger or {}), "every_minutes": every}
                return row, False
        trigger: dict[str, Any] = {"event": NEWS_EVENT, "topic": topic, "match": {"topic": topic}}
        if every:
            trigger["every_minutes"] = every
        desc = str(args.get("description") or f"News about {topic}")
        return watcher_service.create(user_id, desc, trigger, channel), True
    if not event and legacy:
        event = str(legacy.get("event") or "").strip().lower()
    if not event:
        raise ToolError("say what to watch: a news topic, or an event such as system.battery_low")
    if not _EVENT_RE.match(event) or (event == "any" and legacy is None):   # "any" only via the legacy shape
        raise ToolError(f"{event!r} is not an event I can watch")
    match = args.get("match") if isinstance(args.get("match"), dict) else (legacy or {}).get("match") or {}
    desc = str(args.get("description") or f"Tell me about {_EVENT_LABELS.get(event, event)}")
    return watcher_service.create(user_id, desc, {"event": event, "match": match}, channel), True


def _spoken_channel(c: str) -> str:
    return {"brief": "I'll put it in your morning brief", "notify": "I'll send you a quiet notification",
            "speak": "I'll tell you out loud"}[c]


@tool("watchers.create")
async def watchers_create(args, ctx: ToolContext) -> ToolResult:
    w, created = create_watcher(ctx.user_id, args)
    topic = _topic(w)
    what = f"news about {topic}" if topic else _EVENT_LABELS.get((w.trigger or {}).get("event", ""), "that")
    if topic:
        spoken = (f"{'Done' if created else 'Already on it'} — I'll keep an eye on {what} and only flag headlines "
                  f"I haven't seen before. {_spoken_channel(w.channel)}.")
    else:
        spoken = f"Done — I'll watch for {what}. {_spoken_channel(w.channel)}."
    return ToolResult(summary=f"watcher {'armed' if created else 'already armed'} · {what} · {w.channel}",
                      data={"watcherId": w.id, "created": created, "channel": w.channel, "topic": topic or None,
                            "event": (w.trigger or {}).get("event"), "spoken": spoken},
                      compensation={"watcher_id": w.id} if created else None)


@tool("watchers.list")
async def watchers_list(args, ctx: ToolContext) -> ToolResult:
    rows = [_summary_row(w) for w in _owned(ctx.user_id)]
    if not args.get("include_disabled", True):
        rows = [r for r in rows if r["enabled"]]
    active = [r for r in rows if r["enabled"]]
    if not active:
        spoken = "You don't have any active watchers right now."
    else:
        names = [f"news about {r['topic']}" if r["topic"] else r["description"] for r in active[:5]]
        more = f", and {len(active) - 5} more" if len(active) > 5 else ""
        spoken = f"I'm watching {len(active)} thing{'s' if len(active) != 1 else ''}: " + "; ".join(names) + more + "."
    return ToolResult(summary=f"{len(active)} active · {len(rows)} watchers", data={"watchers": rows, "spoken": spoken})


@tool("watchers.delete")
async def watchers_delete(args, ctx: ToolContext) -> ToolResult:
    wid = str(args.get("watcher_id") or "").strip()
    query = clean_topic(args.get("topic") or args.get("query") or "").lower()
    mine = _owned(ctx.user_id)
    if wid:
        hits = [w for w in mine if w.id == wid]
    elif query:
        hits = [w for w in mine if _topic(w).lower() == query] or \
               [w for w in mine if query in _topic(w).lower() or query in (w.description or "").lower()]
    else:
        raise ToolError("say which watcher to remove")
    if not hits:
        raise ToolError("I couldn't find a watcher like that")
    if len(hits) > 1 and not wid:
        raise ToolError("more than one watcher matches: " + "; ".join(w.description for w in hits[:5]))
    w = hits[0]
    with db() as s:
        row = s.get(Watcher, w.id)
        if row is not None and row.subject == ctx.user_id:
            s.delete(row)
    try:
        from ...orchestration import topic_sources
        topic_sources.forget(w.id)
    except Exception:
        pass
    label = f"news about {_topic(w)}" if _topic(w) else w.description
    return ToolResult(summary=f"watcher removed · {label}",
                      data={"ok": True, "watcherId": w.id, "spoken": f"Okay, I've stopped watching {label}."})
