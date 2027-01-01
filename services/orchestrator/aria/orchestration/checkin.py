"""Proactive presence: the automatic morning brief on the first connect of the day, and the idle check-in.

Both are opt-in (Settings → Notifications) and both sit behind the same interruption policy as watchers:

  auto brief   autoBrief == "first_connect_of_day" → the first session opened after 04:00 local time gets the
               brief spoken once a voice client is attached — unless the user starts talking first (5 s grace)
               or no client attaches within 3 minutes.
  check-in     after `checkinIdleMinutes` of silence, one short spoken sentence. Gates, all of which must pass:
               checkinEnabled · proactiveEnabled · a connected, visible client · not in a meeting or focus mode ·
               outside quiet hours · daily interruption budget left · idle long enough · cooldown elapsed.
               The sentence comes from a cheap model call over a compact context; an empty reply means silence.

Activity is fed by `note_activity(user_id)` (the turn loop and the session socket call it). Clocks, the model
call and the speaker are injectable so every gate is testable without a network or a live socket."""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import func, select

from ..db import CalendarEvent, HomeState, Note, Task, as_utc, db, new_id, utcnow

log = logging.getLogger("aria.checkin")

BRIEF_DAY_STARTS_AT_HOUR = 4          # "today" for the auto brief begins at 04:00 local time
BRIEF_GRACE_S = 5.0                   # the user gets this long to speak first before the brief starts
BRIEF_READY_TIMEOUT_S = 180.0         # give up if no speech-ready client attaches within 3 minutes
TICK_S = 60.0
MAX_LINE = 220

Clock = Callable[[], float]
LLM = Callable[[str, str], Awaitable[str]]          # (system, user) -> one line ("" = stay silent)
Speaker = Callable[[str, str, str | None], Awaitable[Any]]

# per-process state (a restart simply starts the idle clock again — the safe direction)
_activity: dict[str, float] = {}       # user_id -> epoch seconds of the last thing the user said or typed
_visible: dict[str, bool] = {}         # user_id -> last visibility reported by a client (absent = assume visible)
_last_checkin: dict[str, float] = {}   # user_id -> epoch seconds of the last check-in spoken
_focus_idx: dict[str, int] = {}        # user_id -> rotating focus index
_claim_lock = threading.Lock()
_running: set[asyncio.Task] = set()    # strong refs to scheduled auto-brief deliveries

_HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


# ======================================================================= activity / presence

def note_activity(user_id: str, at: float | None = None) -> None:
    """Record that the user just did something (spoke, typed, interrupted)."""
    if user_id:
        _activity[user_id] = time.time() if at is None else at


def last_activity(user_id: str) -> float | None:
    return _activity.get(user_id)


def note_presence(user_id: str, visible: bool) -> None:
    """A client reports whether its window is visible (page visibility). Without reports, connected = visible."""
    _visible[user_id] = bool(visible)


def reset(user_id: str | None = None) -> None:
    """Forget in-memory state (tests, account deletion)."""
    for d in (_activity, _visible, _last_checkin, _focus_idx):
        if user_id is None:
            d.clear()
        else:
            d.pop(user_id, None)


def _connected_sessions(user_id: str) -> list[Any]:
    from ..session.manager import sessions
    return [s for s in sessions.for_user(user_id) if s.queues]


def client_ready(user_id: str, session_id: str | None = None) -> bool:
    """A client is attached to the event stream (the socket that carries speech to the speaker)."""
    from ..session.manager import sessions
    if session_id:
        s = sessions.sessions.get(session_id)
        return bool(s and s.queues)
    return bool(_connected_sessions(user_id))


def client_visible(user_id: str) -> bool:
    return client_ready(user_id) and _visible.get(user_id, True)


# ======================================================================= time helpers

def parse_hhmm(v: str | None) -> tuple[int, int] | None:
    m = _HHMM.fullmatch((v or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def in_quiet_hours(start: str | None, end: str | None, now_local: datetime) -> bool:
    """True inside [start, end); windows may wrap midnight (23:00 → 07:00). Invalid or empty → never quiet."""
    a, b = parse_hhmm(start), parse_hhmm(end)
    if not a or not b or a == b:
        return False
    cur = now_local.hour * 60 + now_local.minute
    lo, hi = a[0] * 60 + a[1], b[0] * 60 + b[1]
    return lo <= cur < hi if lo < hi else (cur >= lo or cur < hi)


def brief_day(now_local: datetime) -> str:
    """The 'day' an auto brief belongs to: it rolls over at 04:00 local time, not midnight."""
    return (now_local - timedelta(hours=BRIEF_DAY_STARTS_AT_HOUR)).date().isoformat()


def part_of_day(now_local: datetime) -> str:
    h = now_local.hour
    return "early morning" if h < 6 else "morning" if h < 12 else "afternoon" if h < 17 else \
        "evening" if h < 21 else "late night"


def _local_now(user: Any) -> datetime:
    from .common import tool_ctx
    return tool_ctx(user).now()


# ======================================================================= auto brief

def claim_auto_brief(user: Any, now_local: datetime | None = None) -> bool:
    """Atomically decide whether this connect is the first since 04:00 with the auto brief on; if so, stamp
    lastAutoBriefDate so a second connect (another tab, a reconnect) does not brief again."""
    from .. import preferences
    now_local = now_local or _local_now(user)
    day = brief_day(now_local)
    with _claim_lock:
        prefs = preferences.get(user.id)
        if prefs.get("autoBrief") != "first_connect_of_day":
            return False
        if prefs.get("lastAutoBriefDate") == day:
            return False
        preferences.update(user.id, {"lastAutoBriefDate": day})
    return True


def release_auto_brief(user: Any, day: str, previous: str = "") -> None:
    """Undo a claim that never turned into a spoken brief (no client attached, or building it failed), so the
    next connect of the same day still gets one. A claim stamped for another day is left alone."""
    from .. import preferences
    with _claim_lock:
        if preferences.get(user.id).get("lastAutoBriefDate") == day:
            preferences.update(user.id, {"lastAutoBriefDate": previous})


_TURN_STATES = frozenset({"thinking", "acting", "speaking"})   # a reply is being produced or spoken


def _turn_under_way(session_id: str | None = None, user_id: str | None = None, *, strict: bool = True) -> bool:
    """A turn is running on the session (or on any of the user's sessions). strict: any non-idle state counts
    (the brief, right after connect); otherwise only states a running reply sets, because 'listening' or
    'attention' can linger after an abandoned utterance or a pending approval and must not mute check-ins."""
    from ..session.manager import sessions
    if session_id:
        s = sessions.sessions.get(session_id)
        targets = [s] if s is not None else []
    else:
        targets = sessions.for_user(user_id or "")
    return any(s.active_turn or (s.state != "idle" if strict else s.state in _TURN_STATES) for s in targets)


async def deliver_auto_brief(user: Any, session_id: str, *, opened_at: float | None = None,
                             ready_timeout: float = BRIEF_READY_TIMEOUT_S, grace: float = BRIEF_GRACE_S,
                             poll: float = 0.5, clock: Clock = time.time,
                             build: Callable[[Any], Awaitable[dict[str, Any]]] | None = None,
                             speak: Speaker | None = None,
                             ready: Callable[[], bool] | None = None) -> str:
    """Wait for a speech-ready client, give the user a short grace period to speak first, then say the brief.
    Returns what happened: spoken | user_spoke | no_client | empty | failed."""
    opened = clock() if opened_at is None else opened_at
    is_ready = ready or (lambda: client_ready(user.id, session_id))
    waited = 0.0
    while not is_ready():
        if waited >= ready_timeout:
            return "no_client"
        await asyncio.sleep(poll)
        waited += poll
    await asyncio.sleep(grace)
    last = _activity.get(user.id)
    if last is not None and last >= opened:
        return "user_spoke"
    from ..session.manager import sessions
    sess = sessions.sessions.get(session_id)
    if _turn_under_way(session_id):
        return "user_spoke"                            # a turn is already under way: don't talk over it
    try:
        if build is None:
            from .brief import build_async
            b = await build_async(user)
        else:
            b = await build(user)
        text = (b or {}).get("spoken", "").strip()
        if not text:
            return "empty"
        last = _activity.get(user.id)                  # building (headlines) can take seconds: re-check
        if (last is not None and last >= opened) or _turn_under_way(session_id):
            return "user_spoke"
        if speak is None:
            from .common import say, session_emitter
            if sess is not None:
                await session_emitter(sess, None)({"t": "brief", "spoken": text, "sections": b.get("sections", [])})
            await say(user.id, text, session_id)
        else:
            await speak(user.id, text, session_id)
        return "spoken"
    except Exception as e:                             # noqa: BLE001 — a failed brief must never break the session
        log.warning("auto brief failed: %s", e)
        return "failed"


def schedule_auto_brief(user: Any, session_id: str) -> asyncio.Task | None:
    """Called when a session opens. Returns the scheduled delivery task, or None when no brief is due."""
    try:
        from .. import preferences
        previous = str(preferences.get(user.id).get("lastAutoBriefDate") or "")
        if not claim_auto_brief(user):
            return None
        day = str(preferences.get(user.id).get("lastAutoBriefDate") or "")

        async def run() -> str:
            outcome = await deliver_auto_brief(user, session_id, opened_at=time.time())
            if outcome in {"no_client", "failed"}:     # nobody heard it: let the next connect today try again
                try:
                    release_auto_brief(user, day, previous)
                except Exception as e:                 # noqa: BLE001
                    log.info("auto brief claim not released: %s", e)
            return outcome

        t = asyncio.get_running_loop().create_task(run())
    except Exception as e:                             # noqa: BLE001 — never block opening a session
        log.warning("auto brief not scheduled: %s", e)
        return None
    _running.add(t)
    t.add_done_callback(_running.discard)
    return t


# ======================================================================= check-in

FOCI = (
    "the next thing on their calendar, if there is one",
    "a background task that is still in progress, if any",
    "a light wellbeing nudge suited to the time of day (water, a stretch, a short break)",
    "a friendly offer to pick up whatever they were last working on",
)


@dataclass
class Gate:
    ok: bool
    reason: str = ""


def _in_meeting_or_focus(user_id: str) -> bool:
    now = utcnow()
    with db() as s:
        scene = s.get(HomeState, "scene")
        if scene and (scene.value or {}).get("scene") == "focus":
            return True
        ev = s.execute(select(CalendarEvent.id).where(CalendarEvent.owner == user_id,
                                                      CalendarEvent.starts_at <= now,
                                                      CalendarEvent.ends_at > now).limit(1)).first()
    return ev is not None


def _interruptions_today(user_id: str, now_local: datetime | None = None) -> int:
    """Proactive lines since local midnight (same day boundary as routines' shared budget)."""
    if now_local is not None and now_local.tzinfo is not None:
        start = as_utc(now_local.replace(hour=0, minute=0, second=0, microsecond=0))
    else:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    with db() as s:
        return int(s.execute(select(func.count()).select_from(Note).where(
            Note.owner == user_id, Note.kind == "proactive", Note.created_at >= start)).scalar_one())


def evaluate(user_id: str, prefs: dict[str, Any], now_local: datetime, *, now_ts: float | None = None,
             connected: bool | None = None, visible: bool | None = None, busy: bool | None = None,
             fired_today: int | None = None) -> Gate:
    """Every gate the check-in must pass, in order. Overrides exist so tests can pin each input."""
    now_ts = time.time() if now_ts is None else now_ts
    if not prefs.get("checkinEnabled"):
        return Gate(False, "disabled")
    if not prefs.get("proactiveEnabled", True):
        return Gate(False, "proactive_off")
    if not (client_ready(user_id) if connected is None else connected):
        return Gate(False, "no_client")
    if not (_visible.get(user_id, True) if visible is None else visible):
        return Gate(False, "hidden")
    if _in_meeting_or_focus(user_id) if busy is None else busy:
        return Gate(False, "busy")
    if _turn_under_way(user_id=user_id, strict=False):              # never talk over a reply, a listening mic or a running turn
        return Gate(False, "busy")
    if in_quiet_hours(prefs.get("quietHoursFrom"), prefs.get("quietHoursTo"), now_local):
        return Gate(False, "quiet_hours")
    used = _interruptions_today(user_id, now_local) if fired_today is None else fired_today
    if used >= int(prefs.get("proactiveDailyCap", 3)):
        return Gate(False, "daily_cap")
    last = _activity.get(user_id)
    if last is None:                                   # first sight of this user: start the idle clock now
        _activity[user_id] = now_ts
        return Gate(False, "idle")
    if now_ts - last < int(prefs.get("checkinIdleMinutes", 15)) * 60:
        return Gate(False, "idle")
    prev = _last_checkin.get(user_id)
    if prev is not None and now_ts - prev < int(prefs.get("checkinCooldownMinutes", 60)) * 60:
        return Gate(False, "cooldown")
    return Gate(True)


def compact_context(user: Any, now_local: datetime) -> dict[str, Any]:
    """Small, cheap context: time of day, up to three open tasks, the next event in the coming 12 hours."""
    from ..tools.servers.base import spoken_time
    ctx: dict[str, Any] = {"partOfDay": part_of_day(now_local), "time": spoken_time(now_local), "tasks": [],
                           "nextEvent": None}
    try:
        now = utcnow()
        with db() as s:
            tasks = s.execute(select(Task.title).where(Task.user_id == user.id,
                                                       Task.status.in_(["running", "waiting", "queued"]))
                              .limit(3)).scalars().all()
            ev = s.execute(select(CalendarEvent).where(CalendarEvent.owner == user.id,
                                                       CalendarEvent.starts_at > now,
                                                       CalendarEvent.starts_at < now + timedelta(hours=12))
                           .order_by(CalendarEvent.starts_at).limit(1)).scalars().first()
            ctx["tasks"] = [str(t)[:80] for t in tasks]
            if ev is not None:
                ctx["nextEvent"] = {"title": ev.title[:80],
                                    "at": spoken_time(as_utc(ev.starts_at).astimezone(now_local.tzinfo))}
    except Exception as e:                             # noqa: BLE001 — context is best effort
        log.info("check-in context partial: %s", e)
    return ctx


def compose_prompt(assistant: str, user_name: str, ctx: dict[str, Any], focus: str) -> tuple[str, str]:
    system = (
        f"You are {assistant}, a voice assistant that lives on the user's computer. The user has been quiet "
        "for a while and you may say a single short thing out loud. Write exactly one natural spoken sentence, "
        "at most 25 words, warm but not chatty. No lists, no emoji, no markdown, and do not invent facts that are "
        "not in the notes. If nothing in the notes is worth interrupting for, reply with nothing at all."
    )
    lines = [f"User: {user_name}", f"It is {ctx.get('time', '')}, {ctx.get('partOfDay', '')}."]
    if ctx.get("nextEvent"):
        lines.append(f"Next on the calendar: {ctx['nextEvent']['title']} at {ctx['nextEvent']['at']}.")
    else:
        lines.append("Nothing else on the calendar in the next few hours.")
    if ctx.get("tasks"):
        lines.append("Background work in progress: " + "; ".join(ctx["tasks"]) + ".")
    lines.append(f"Lean the sentence towards: {focus}.")
    return system, "\n".join(lines)


def clean_line(text: str | None) -> str:
    """One spoken sentence or nothing."""
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I)
    t = " ".join(t.replace("*", "").split()).strip().strip('"“”\'')
    if not t or t.lower() in {"nothing", "none", "(nothing)", "n/a", "silence"}:
        return ""
    m = re.match(r"(.+?[.!?])[\"”']?(\s|$)", t)
    t = (m.group(1) if m else t).strip().strip('"“”\'')
    return t[:MAX_LINE].rstrip()


async def default_llm(system: str, prompt: str) -> str:
    """Cheapest available remote model via the turn portfolio. No remote brain → "" (silent)."""
    try:
        from ..cognition.providers.base import GenContext
        from .turn import portfolio
        if portfolio.remote is None or not await portfolio.remote_ok():
            return ""
        provider, model, degraded = await portfolio.pick("T0")
        if degraded or provider is portfolio.local:
            return ""
        gctx = GenContext(user_text=prompt, user_id="checkin", user_name="", now=datetime.now(), modality="voice",
                          tier="T0")
        out: list[str] = []

        async def run() -> None:
            async for ch in provider.stream(model=model, messages=[{"role": "system", "content": system},
                                                                   {"role": "user", "content": prompt}],
                                            tools=[], ctx=gctx):
                if ch.text:
                    out.append(ch.text)
        await asyncio.wait_for(run(), timeout=20)
        return "".join(out)
    except Exception as e:                             # noqa: BLE001 — a failed check-in is just silence
        log.info("check-in model call failed: %s", e)
        return ""


async def maybe_checkin(user: Any, *, llm: LLM | None = None, speak: Speaker | None = None,
                        now_local: datetime | None = None, now_ts: float | None = None,
                        **overrides: Any) -> str | None:
    """Run the gates for one user and, if they all pass, speak one check-in line. Returns the line or None."""
    from .. import preferences
    prefs = preferences.get(user.id)
    now_local = now_local or _local_now(user)
    now_ts = time.time() if now_ts is None else now_ts
    gate = evaluate(user.id, prefs, now_local, now_ts=now_ts, **overrides)
    if not gate.ok:
        return None
    idx = _focus_idx.get(user.id, 0)
    _focus_idx[user.id] = (idx + 1) % len(FOCI)
    ctx = compact_context(user, now_local)
    system, prompt = compose_prompt(prefs.get("assistantName") or "AYRA", prefs.get("nickname") or user.name,
                                    ctx, FOCI[idx % len(FOCI)])
    _last_checkin[user.id] = now_ts                   # cooldown starts even if the model stays silent
    try:
        line = clean_line(await (llm or default_llm)(system, prompt))
    except Exception as e:                             # noqa: BLE001
        log.info("check-in skipped: %s", e)
        return None
    if not line:
        return None
    with db() as s:                                    # counts against the daily interruption budget
        s.add(Note(id=new_id("n"), owner=user.id, text=line, kind="proactive"))
    if speak is not None:
        await speak(user.id, line, None)
    else:
        from .common import say, user_emitter
        await user_emitter(user.id)({"t": "proactive", "watcherId": "checkin", "text": line, "channel": "speak"})
        await say(user.id, line)
    return line


async def run(interval: float = TICK_S) -> None:
    """Background ticker (started once from main). Only users with a connected client are considered."""
    from ..session.manager import sessions
    from .common import load_user
    while True:
        try:
            await asyncio.sleep(interval)
            for uid in sorted({s.user_id for s in list(sessions.sessions.values()) if s.queues}):
                try:
                    await maybe_checkin(load_user(uid))
                except Exception as e:                 # noqa: BLE001 — one user's failure never stops the ticker
                    log.warning("check-in for %s failed: %s", uid, e)
        except asyncio.CancelledError:
            raise
        except Exception as e:                         # noqa: BLE001
            log.warning("check-in tick failed: %s", e)
