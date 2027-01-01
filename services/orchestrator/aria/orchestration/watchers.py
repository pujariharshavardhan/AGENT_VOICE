"""The watcher service (§5.6) — what makes AYRA resident rather than reactive. It holds standing interests,
evaluates them against incoming domain events and decides whether to speak.

Interruption policy — four gates before AYRA speaks unprompted:
  relevance  does it match a standing interest the user actually set?
  timing     is the user in a meeting or in focus mode? → downgrade speak → notify
  channel    speak aloud, notify silently, or add to the morning brief
  budget     hard cap on proactive interruptions per day (default 3) → overflow goes to the brief
Default every new proactive behaviour to the quietest channel and let the user promote it."""
from __future__ import annotations

import logging
import re
import sys
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from ..config import get_settings
from ..db import CalendarEvent, HomeState, Note, Watcher, as_utc, db, iso, new_id, utcnow
from ..events.bus import bus
from ..security import audit
from .common import say, user_emitter

log = logging.getLogger("aria.watchers")
_s = get_settings()


def watcher_dict(w: Watcher) -> dict[str, Any]:
    out = {"id": w.id, "subject": w.subject, "description": w.description, "trigger": w.trigger,
           "channel": w.channel, "enabled": w.enabled, "firedCount": w.fired_count,
           "lastFiredAt": iso(w.last_fired_at), "createdAt": iso(w.created_at)}
    if (w.trigger or {}).get("event") == "news.topic":
        # the topic poller keeps the last headline it saw; only consulted once that module is loaded
        ts = sys.modules.get("aria.orchestration.topic_sources")
        out["topic"] = (w.trigger or {}).get("topic") or ((w.trigger or {}).get("match") or {}).get("topic")
        out["lastHeadline"] = ts.last_seen(w.id) if ts else None
    return out


def create(subject: str, description: str, trigger: dict[str, Any], channel: str = "brief") -> Watcher:
    w = Watcher(id=new_id("w"), subject=subject, description=description[:300], trigger=trigger,
                channel=channel if channel in {"speak", "notify", "brief"} else "brief")
    with db() as s:
        s.add(w)
    return w


def _event_matches(want: Any, etype: str) -> bool:
    if want in (etype, "any"):
        return True
    # a family wildcard such as "system.*" covers system.pressure, system.battery_low, …
    return isinstance(want, str) and want.endswith(".*") and etype.startswith(want[:-1])


def matches(trigger: dict[str, Any], etype: str, payload: dict[str, Any]) -> bool:
    if not _event_matches(trigger.get("event"), etype):
        return False
    for k, v in (trigger.get("match") or {}).items():
        if k == "below":
            if not (isinstance(payload.get("price"), (int, float)) and payload["price"] < v):
                return False
        elif k.endswith("_contains"):
            field = k[: -len("_contains")]
            if str(v).lower() not in str(payload.get(field, "")).lower():
                return False
        elif str(payload.get(k, "")).lower() != str(v).lower():
            return False
    return True


def _in_meeting_or_focus(user_id: str) -> str | None:
    now = utcnow()
    with db() as s:
        scene = s.get(HomeState, "scene")
        if scene and scene.value.get("scene") == "focus":
            return "focus mode"
        ev = s.execute(select(CalendarEvent).where(CalendarEvent.owner == user_id,
                                                   CalendarEvent.starts_at <= now,
                                                   CalendarEvent.ends_at > now)).scalar_one_or_none()
        return f"in “{ev.title}”" if ev else None


def _in_quiet_hours(prefs: dict, user_id: str) -> bool:
    f, t = prefs.get("quietHoursFrom") or "", prefs.get("quietHoursTo") or ""
    if not (re.fullmatch(r"\d{2}:\d{2}", f) and re.fullmatch(r"\d{2}:\d{2}", t)):
        return False
    from .common import load_user, tool_ctx
    now = tool_ctx(load_user(user_id)).now().strftime("%H:%M")
    return (f <= now < t) if f < t else (now >= f or now < t)       # handles overnight windows


def _fired_today(user_id: str) -> int:
    start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    with db() as s:
        return s.execute(select(func.count()).select_from(Note).where(
            Note.owner == user_id, Note.kind == "proactive", Note.created_at >= start)).scalar_one()


def describe(etype: str, p: dict[str, Any]) -> str:
    if etype == "calendar.changed":
        return f"Heads up — {p.get('title', 'a meeting')} moved from {p.get('from', '?')} to {p.get('to', '?')}."
    if etype == "ticket.created":
        return f"A {p.get('priority', '')} ticket was just opened on {p.get('service', 'a service')}: {p.get('title', '')}."
    if etype == "mail.received":
        return f"New reply from {p.get('from', 'someone')}: “{p.get('subject', '')}”."
    if etype == "price.changed":
        return f"The {p.get('route', p.get('item', 'item'))} {p.get('item', '')} you're watching dropped to ₹{p.get('price'):,}."
    if etype == "news.topic":
        return _describe_news(p)
    if etype.startswith("system."):
        return _describe_system(etype, p)
    return f"Event: {etype}."


def _clip(v: Any, n: int = 200) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _describe_news(p: dict[str, Any]) -> str:
    # the headline is fetched text: it is quoted verbatim (clipped), never paraphrased into an instruction
    topic, title, source = _clip(p.get("topic"), 80), _clip(p.get("title")), _clip(p.get("source"), 60)
    if not title:
        return f"There's fresh coverage on {topic or 'a topic you follow'}."
    by = f", via {source}" if source else ""
    return f"Something new on {topic or 'a topic you follow'}: “{title}”{by}."


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _pct(v: Any) -> str:
    n = _num(v)
    return f"{n:.0f}%" if n is not None else ""


def _top_process(p: dict[str, Any]) -> str:
    top = p.get("topProcess") or p.get("top_process") or p.get("process")
    if isinstance(top, dict):
        name = _clip(top.get("name") or top.get("exe") or "", 60)
        share = _pct(top.get("percent") or top.get("cpu") or top.get("memoryPercent"))
        return f"{name} ({share})" if name and share else name
    return _clip(top, 60) if top else ""


def _describe_system(etype: str, p: dict[str, Any]) -> str:
    top = _top_process(p)
    hog = f" The biggest user right now is {top}." if top else ""
    if etype == "system.pressure":
        res = _clip(p.get("resource") or p.get("kind") or "memory", 20).lower()
        label = {"cpu": "The processor", "memory": "Memory", "ram": "Memory", "gpu": "The graphics card"}.get(
            res, res.capitalize())
        level = _pct(p.get("percent") if p.get("percent") is not None else p.get("value"))
        return f"{label} is under heavy load{f' at {level}' if level else ''}.{hog}"
    if etype == "system.battery_low":
        level = _pct(p.get("percent") if p.get("percent") is not None else p.get("level"))
        plug = " Worth plugging in soon." if not p.get("plugged") else ""
        return f"Battery is running low{f' — {level} left' if level else ''}.{plug}{hog}"
    if etype == "system.disk_low":
        drive = _clip(p.get("drive") or p.get("mount") or p.get("path") or "your main drive", 40)
        free = _num(p.get("freeGb") if p.get("freeGb") is not None else p.get("free_gb"))
        room = f" with only {free:.1f} GB free" if free is not None else ""
        return f"Space is getting tight on {drive}{room}.{hog}"
    return f"System notice: {etype.removeprefix('system.').replace('_', ' ')}.{hog}"


SYSTEM_WATCHER_DESCRIPTION = "Tell me when this PC is struggling (load, battery, disk)"


def seed_system_watcher(user_id: str) -> Watcher | None:
    """Every user gets one 'system.*' watcher, disabled until they switch it on. Never duplicated."""
    with db() as s:
        rows = s.execute(select(Watcher).where(Watcher.subject == user_id)).scalars().all()
        if any(str((w.trigger or {}).get("event", "")).startswith("system.") for w in rows):
            return None
        w = Watcher(id=new_id("w"), subject=user_id, description=SYSTEM_WATCHER_DESCRIPTION,
                    trigger={"event": "system.*", "match": {}}, channel="brief", enabled=False)
        s.add(w)
    return w


def seed_system_watchers() -> int:
    from ..db import User
    with db() as s:
        ids = [u.id for u in s.execute(select(User)).scalars().all()]
    return sum(1 for uid in ids if seed_system_watcher(uid))


async def on_domain_event(topic: str, payload: dict[str, Any]) -> None:
    etype = topic.removeprefix("domain.")
    user_id = payload.get("userId")
    with db() as s:
        ws = s.execute(select(Watcher).where(Watcher.enabled.is_(True),
                                             *([Watcher.subject == user_id] if user_id else []))).scalars().all()
    for w in ws:
        if not matches(w.trigger, etype, payload):            # gate 1: relevance
            continue
        channel, why = w.channel, ""
        busy = _in_meeting_or_focus(w.subject)
        if channel == "speak" and busy:                       # gate 2: timing
            channel, why = "notify", f" (downgraded: {busy})"
        from .. import preferences
        prefs = preferences.get(w.subject)
        if channel in {"speak", "notify"} and not prefs["proactiveEnabled"]:
            channel, why = "brief", " (proactive interruptions are off)"
        if channel in {"speak", "notify"} and _in_quiet_hours(prefs, w.subject):
            channel, why = "brief", " (quiet hours)"
        if channel in {"speak", "notify"} and _fired_today(w.subject) >= prefs["proactiveDailyCap"]:
            channel, why = "brief", " (daily interruption budget reached)"   # gate 4: budget
        text = describe(etype, payload)
        with db() as s:
            row = s.get(Watcher, w.id)
            row.fired_count += 1
            row.last_fired_at = utcnow()
            s.add(Note(id=new_id("n"), owner=w.subject, text=text, kind="proactive" if channel != "brief" else "brief"))
        audit.write(actor="system", agent="watcher", tool="watchers.fire", args={"watcher": w.id, "event": etype},
                    decision=channel, rule_id="interruption_policy", ok=True, result_summary=text + why)
        await user_emitter(w.subject)({"t": "proactive", "watcherId": w.id, "text": text + why, "channel": channel})
        if channel == "speak":                                # gate 3: channel
            await say(w.subject, text)


def morning_brief(user_id: str) -> list[dict[str, Any]]:
    since = utcnow() - timedelta(days=1)
    with db() as s:
        rows = s.execute(select(Note).where(Note.owner == user_id, Note.kind == "brief", Note.created_at >= since)
                         .order_by(Note.created_at.desc())).scalars().all()
    return [{"text": n.text, "at": iso(n.created_at)} for n in rows]


async def simulate(etype: str, user_id: str, payload: dict[str, Any] | None) -> dict[str, Any]:
    """Dev tool: mutate the demo systems as if the event really happened, then publish it."""
    p = dict(payload or {})
    if etype == "calendar.changed":
        with db() as s:
            ev = s.execute(select(CalendarEvent).where(CalendarEvent.owner == user_id,
                                                       CalendarEvent.starts_at > utcnow())
                           .order_by(CalendarEvent.starts_at)).scalars().first()
            if ev:
                from ..tools.servers.base import spoken_time
                from .common import load_user, tool_ctx
                tz = tool_ctx(load_user(user_id)).zone
                old = as_utc(ev.starts_at)
                ev.starts_at = old + timedelta(hours=1)
                ev.ends_at = as_utc(ev.ends_at) + timedelta(hours=1)
                p.setdefault("title", ev.title)
                p.setdefault("from", spoken_time(old.astimezone(tz)))
                p.setdefault("to", spoken_time(as_utc(ev.starts_at).astimezone(tz)))
    elif etype == "ticket.created":
        from ..db import Ticket
        with db() as s:
            n = s.execute(select(func.count()).select_from(Ticket)).scalar_one()
            key = f"PAY-{2000 + n}"
            p.setdefault("priority", "P1")
            p.setdefault("service", "payments-api")
            p.setdefault("title", "Card tokenisation failing for 3% of requests")
            s.add(Ticket(id=key, project="PAY", title=p["title"], category="payment failures",
                         priority=p["priority"], status="open", service=p["service"], created_at=utcnow()))
            p["id"] = key
    elif etype == "mail.received":
        p.setdefault("from", "legal@nexus-edge.example")
        p.setdefault("subject", "Re: SLA credits for the September incident")
    elif etype == "price.changed":
        p.setdefault("item", "flight")
        p.setdefault("route", "DEL–BLR")
        p.setdefault("price", 6120)
    p["userId"] = user_id
    await bus.publish(f"domain.{etype}", p)
    return p


def install() -> None:
    bus.subscribe("domain.*", on_domain_event)
    try:
        seed_system_watchers()
    except Exception:  # pragma: no cover - seeding is a convenience, never a boot blocker
        log.warning("could not seed default system watchers", exc_info=True)
