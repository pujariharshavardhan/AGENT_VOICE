"""Routines — standing instructions that run on their own (scheduled spoken lines, assistant requests, background
tasks).

A routine is an *action* bound to a *trigger*:

  action   {kind: say|ask|task, text, agent?, deliver: speak|notify|brief}
             say   AYRA speaks (or posts) the line exactly as written
             ask   AYRA runs the text as if the user had just asked it — the normal turn path, so routing, the
                   policy gate and approvals all apply; tier 2-3 tools still raise an approval card
             task  a durable background task is started through the TaskRunner
  trigger  {type: schedule, rule} | {type: startup} | {type: idle, minutes, cooldown}

Schedule rules use the shared recurrence format of `aria.orchestration.recurrence` ({type: daily|weekly|every|
monthly, time: "HH:MM", days: [0=Mon..6=Sun], minutes}). That module is imported lazily; without it a small built-in
calculator handles daily, weekly and plain-interval rules. Friendly aliases, RRULE strings and plain phrases ("every
weekday at 8") are normalised into that format on the way in.

Delivery passes the same interruption gates as watchers: a meeting or focus mode turns speech into a quiet
notification, quiet hours hold the routine to the brief (only for routines marked quiet), and the daily proactive
budget (preferences.proactiveDailyCap) caps how many routines may interrupt per day. Every run is audited with
rule_id="routine". Firing is at-most-once: the next run time is committed before the action executes."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, func, select
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, Note, Turn, as_utc, db, engine as db_engine, iso, new_id, utcnow

log = logging.getLogger("aria.routines")

TICK_S = 20.0
MISSED_GRACE = timedelta(minutes=15)       # a run more than this late (process was down) is skipped, not replayed
STARTUP_MIN_GAP = timedelta(hours=3)       # page reloads don't re-run "on startup" routines
STARTUP_DELAY_S = 3.0                      # let the client's event stream attach before speaking
ASK_TIMEOUT_S = 180.0
ROUTINE_PROMPT_PREFIX = "[Routine "             # marks turns a routine submitted on the user's behalf
MAX_PER_USER = 50
KINDS = ("say", "ask", "task")
DELIVERIES = ("speak", "notify", "brief")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class Routine(Base):
    __tablename__ = "routines"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(120))
    action: Mapped[dict] = mapped_column(JSON, default=dict)
    trigger: Mapped[dict] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    quiet: Mapped[bool] = mapped_column(Boolean, default=False)
    system: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)      # soft delete so routines.update can restore
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_result: Mapped[str] = mapped_column(Text, default="")
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


_table_ready = False


def ensure_table() -> None:
    """The table is created on first use, so the engine works whether or not it was imported before init_db()."""
    global _table_ready
    if not _table_ready:
        Routine.__table__.create(db_engine, checkfirst=True)
        _table_ready = True


# ============================================================================== time zone helpers
def _user_tz_name(user_id: str) -> str:
    try:
        from .common import load_user
        return load_user(user_id).timezone or "Asia/Kolkata"
    except Exception:
        return "Asia/Kolkata"


def _user_zone(user_id: str):
    try:
        return ZoneInfo(_user_tz_name(user_id))
    except Exception:
        return timezone(timedelta(hours=5, minutes=30))


def spoken_clock(hh: int, mm: int) -> str:
    h12 = hh % 12 or 12
    ampm = "a.m." if hh < 12 else "p.m."
    return f"{h12} {ampm}" if mm == 0 else f"{h12}:{mm:02d} {ampm}"


# ============================================================================== rules
# Canonical rule = the shared recurrence format (days: Monday = 0 … Sunday = 6):
#   {"type": "daily", "time": "HH:MM"}            {"type": "weekly", "time": "HH:MM", "days": [0, 1, 2, 3, 4]}
#   {"type": "every", "minutes": N, ...}          {"type": "monthly", "time": "HH:MM", "day": 1}
RULE_TYPES = ("daily", "weekly", "every", "monthly")
WORKWEEK, WEEKEND = [0, 1, 2, 3, 4], [5, 6]


def _hhmm(value: Any) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value or ""))
    if not m or not (0 <= int(m.group(1)) < 24 and 0 <= int(m.group(2)) < 60):
        raise ValueError(f"time must be HH:MM, got {value!r}")
    return int(m.group(1)), int(m.group(2))


def _day_index(d: Any) -> int:
    if isinstance(d, int) and 0 <= d <= 6:
        return d
    s = str(d).strip().lower()
    if s.isdigit() and 0 <= int(s) <= 6:
        return int(s)
    keys = [k[:3].lower() for k in DAY_NAMES]
    if s[:3] in keys:
        return keys.index(s[:3])
    raise ValueError(f"unknown day {d!r}")


_RRULE_DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _from_rrule(text: str) -> dict[str, Any] | None:
    """Tiny RRULE subset (FREQ, BYDAY, BYHOUR, BYMINUTE, INTERVAL) — enough to read rules written elsewhere."""
    if "FREQ=" not in text.upper():
        return None
    parts = dict(p.split("=", 1) for p in text.upper().replace("RRULE:", "").split(";") if "=" in p)
    freq = parts.get("FREQ", "")
    at = f"{int(parts.get('BYHOUR', '8').split(',')[0]):02d}:{int(parts.get('BYMINUTE', '0').split(',')[0]):02d}"
    if freq == "DAILY":
        return {"type": "daily", "time": at}
    if freq == "WEEKLY":
        days = [_RRULE_DAYS[d[-2:]] for d in parts.get("BYDAY", "MO").split(",") if d[-2:] in _RRULE_DAYS]
        return {"type": "weekly", "time": at, "days": days or [0]}
    if freq in {"HOURLY", "MINUTELY"}:
        n = int(parts.get("INTERVAL", "1"))
        return {"type": "every", "minutes": n * (60 if freq == "HOURLY" else 1)}
    return None


def _legacy_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """Friendly aliases: {freq: daily|weekdays|weekends|weekly|interval|hourly, at|time, days: [names or ints]}."""
    freq = str(rule.get("freq") or rule.get("frequency") or "daily").lower()
    if freq in {"interval", "hourly", "minutely", "every"}:
        return {"type": "every", "minutes": int(rule.get("minutes") or 60 * int(rule.get("hours") or 1))}
    hh, mm = _hhmm(rule.get("at") or rule.get("time") or "08:00")
    at = f"{hh:02d}:{mm:02d}"
    if freq in {"weekdays", "weekday"}:
        return {"type": "weekly", "time": at, "days": list(WORKWEEK)}
    if freq in {"weekends", "weekend"}:
        return {"type": "weekly", "time": at, "days": list(WEEKEND)}
    if freq == "weekly":
        return {"type": "weekly", "time": at, "days": [_day_index(d) for d in (rule.get("days") or [0])]}
    if freq == "daily":
        return {"type": "daily", "time": at}
    raise ValueError(f"unknown schedule frequency {freq!r}")


def normalise_rule(rule: Any) -> dict[str, Any]:
    """Canonical (shared recurrence) rule from a rule dict, a friendly alias dict, an RRULE string or a natural
    phrase ("every weekday at 8"). Routines always repeat: one-off rules are refused."""
    if isinstance(rule, str):
        rr = _from_rrule(rule)
        if rr is None:
            trig = parse_schedule_text(rule)
            if trig.get("type") != "schedule":
                raise ValueError("that phrase is not a clock schedule")
            return trig["rule"]
        rule = rr
    if not isinstance(rule, dict):
        raise ValueError("schedule rule must be an object or a phrase")
    if rule.get("type") == "once":
        raise ValueError("a routine has to repeat — use a reminder for a one-off")
    if rule.get("type") not in RULE_TYPES:
        rule = _legacy_rule(rule)
    out = dict(rule)
    if out.get("days") is not None:
        out["days"] = sorted({_day_index(d) for d in out["days"]})
    if out["type"] in ("daily", "weekly", "monthly"):
        hh, mm = _hhmm(out.get("time"))
        out["time"] = f"{hh:02d}:{mm:02d}"
    if out["type"] == "weekly":
        if not out.get("days"):
            raise ValueError("pick at least one day")
        if len(out["days"]) == 7:
            out = {"type": "daily", "time": out["time"]}
    if out["type"] == "every":
        minutes = int(out.get("minutes") or 0)
        if not 5 <= minutes <= 7 * 24 * 60:
            raise ValueError("a repeat interval must be between 5 minutes and 7 days")
        out["minutes"] = minutes
    try:                                    # the shared module has the final say on validity when present
        from . import recurrence  # type: ignore[attr-defined]
        out = recurrence.validate_rule(out)
    except ImportError:
        pass
    return out


def _internal_next(rule: dict[str, Any], after: datetime, tz) -> datetime | None:
    """Fallback calculator for daily / weekly / plain-interval rules (used only without the recurrence module)."""
    rule = normalise_rule(rule)
    after = as_utc(after)
    if rule["type"] == "every":
        return after + timedelta(minutes=int(rule["minutes"]))
    if rule["type"] not in ("daily", "weekly"):
        return None
    hh, mm = _hhmm(rule["time"])
    allowed = set(rule.get("days") or range(7)) if rule["type"] == "weekly" else set(range(7))
    local = after.astimezone(tz)
    for i in range(0, 9):
        day: date = local.date() + timedelta(days=i)
        if day.weekday() not in allowed:
            continue
        cand = datetime.combine(day, time(hh, mm), tzinfo=tz)
        if cand > local:
            return as_utc(cand)
    return None


def next_occurrence(rule: Any, after: datetime, tz: str) -> datetime | None:
    """Shared recurrence module first (lazy import), the built-in calculator when it is unavailable."""
    try:
        from . import recurrence  # type: ignore[attr-defined]
    except ImportError:
        recurrence = None
    if recurrence is not None:
        try:
            nxt = recurrence.next_occurrence(rule, after, tz)
            return as_utc(nxt) if isinstance(nxt, datetime) else None
        except Exception:
            log.warning("recurrence could not compute %r; using the built-in calculator", rule)
    try:
        zone = ZoneInfo(tz)
    except Exception:
        zone = timezone(timedelta(hours=5, minutes=30))
    try:
        return _internal_next(rule, after, zone)
    except Exception:
        log.warning("routine rule not understood: %r", rule)
        return None


# ============================================================================== natural-language schedules
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
              "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45,
              "a": 1, "an": 1}
_DAY_PAT = [r"mon(day)?s?", r"tue(s|sday)?s?", r"wed(nesday)?s?", r"thu(rs|rsday)?s?", r"fri(day)?s?",
            r"sat(urday)?s?", r"sun(day)?s?"]
_PART_OF_DAY = {"morning": (8, 0), "afternoon": (14, 0), "evening": (19, 0), "night": (21, 0), "noon": (12, 0),
                "midday": (12, 0), "midnight": (0, 0)}
_CLOCK = re.compile(r"(?<![\d:])(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?\s?m\.?|p\.?\s?m\.?|am|pm|o'?clock)?"
                    r"(?![\d:])(?!\s*(?:min|minute|hour|hr|day|week)s?\b)")


def _clock_from(text: str) -> tuple[int, int] | None:
    t = text.lower()
    for m in _CLOCK.finditer(t):
        cue = bool(m.group(2)) or bool(m.group(3)) or bool(re.search(r"\b(at|by)\s*$", t[: m.start(1)]))
        if not cue:
            continue
        hh, mm = int(m.group(1)), int(m.group(2) or 0)
        suffix = (m.group(3) or "").replace(".", "").replace(" ", "")
        if suffix.startswith("p") and hh < 12:
            hh += 12
        elif suffix.startswith("a") and hh == 12:
            hh = 0
        elif not suffix and hh < 12 and re.search(r"\b(evening|night|tonight|afternoon)\b", t):
            hh += 12
        if 0 <= hh < 24 and 0 <= mm < 60:
            return hh, mm
    for word, hm in _PART_OF_DAY.items():
        if re.search(rf"\b{word}\b", t):
            return hm
    return None


def parse_schedule_text(text: str) -> dict[str, Any]:
    """'every weekday at 8', 'daily 21:30', 'mondays and thursdays at 6:30 pm', 'every 2 hours', 'on startup',
    'when I'm idle for 30 minutes' → a trigger dict. Raises ValueError when it cannot tell."""
    t = " " + re.sub(r"\s+", " ", (text or "").lower().replace(",", " ")) + " "
    if not t.strip():
        raise ValueError("empty schedule")
    if re.search(r"\b(start ?up|on launch|when i (log ?in|sign in|connect|open|start)|each time i open|every time i "
                 r"open|when (ayra|aria|the app) (starts|opens))\b", t):
        return {"type": "startup"}
    m = re.search(r"\bidle (?:for )?(\d+|\w+) ?(min|mins|minutes|hours?|hrs?)\b|\b(\d+|\w+) ?(min|mins|minutes|hours?)"
                  r" (?:of )?(?:inactivity|idle|silence)", t)
    if m or re.search(r"\b(idle|inactive|inactivity)\b", t):
        n, unit = 30, "min"
        if m:
            raw, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            n = int(raw) if raw.isdigit() else _NUM_WORDS.get(raw, 30)
        minutes = n * 60 if unit.startswith("h") else n
        return {"type": "idle", "minutes": max(5, min(minutes, 24 * 60)), "cooldown": max(60, minutes * 2)}
    m = re.search(r"\bevery (\d+|\w+(?: \w+)?) ?(minutes?|mins?|hours?|hrs?)\b", t)
    if m:
        raw = m.group(1)
        n = int(raw) if raw.isdigit() else _NUM_WORDS.get(raw, _NUM_WORDS.get(raw.split()[-1], 1))
        minutes = n * 60 if m.group(2).startswith("h") else n
        return {"type": "schedule", "rule": normalise_rule({"type": "every", "minutes": minutes})}
    if re.search(r"\b(hourly|every hour|each hour)\b", t):
        return {"type": "schedule", "rule": {"type": "every", "minutes": 60}}
    if re.search(r"\bevery half (an )?hour\b", t):
        return {"type": "schedule", "rule": {"type": "every", "minutes": 30}}
    clock = _clock_from(t)
    at = f"{clock[0]:02d}:{clock[1]:02d}" if clock else "08:00"
    if re.search(r"\b(weekdays?|work ?days?|monday to friday|mon-fri|mon to fri)\b", t):
        return {"type": "schedule", "rule": {"type": "weekly", "time": at, "days": list(WORKWEEK)}}
    if re.search(r"\b(weekends?|saturday and sunday)\b", t):
        return {"type": "schedule", "rule": {"type": "weekly", "time": at, "days": list(WEEKEND)}}
    days = [i for i, pat in enumerate(_DAY_PAT) if re.search(rf"\b{pat}\b", t)]
    if days:
        return {"type": "schedule", "rule": normalise_rule({"type": "weekly", "time": at, "days": days})}
    if clock or re.search(r"\b(every ?day|daily|each day|every (morning|evening|night|afternoon)|nightly|tonight)\b",
                          t):
        return {"type": "schedule", "rule": {"type": "daily", "time": at}}
    raise ValueError(f"could not understand the schedule {text!r}")


def normalise_trigger(trigger: Any) -> dict[str, Any]:
    if isinstance(trigger, str):
        return parse_schedule_text(trigger)
    if not isinstance(trigger, dict):
        raise ValueError("trigger must be an object or a phrase")
    kind = str(trigger.get("type") or "schedule").lower()
    if kind == "startup":
        return {"type": "startup"}
    if kind == "idle":
        minutes = max(5, min(int(trigger.get("minutes") or 30), 24 * 60))
        cooldown = max(minutes, min(int(trigger.get("cooldown") or minutes * 2), 7 * 24 * 60))
        return {"type": "idle", "minutes": minutes, "cooldown": cooldown}
    if kind == "schedule":
        return {"type": "schedule", "rule": normalise_rule(trigger.get("rule") or {})}
    if kind in RULE_TYPES or kind == "once" or "freq" in trigger:       # a bare rule handed over as the trigger
        return {"type": "schedule", "rule": normalise_rule(trigger)}
    raise ValueError(f"unknown trigger type {kind!r}")


def normalise_action(action: dict[str, Any]) -> dict[str, Any]:
    kind = str(action.get("kind") or "ask").lower()
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    text = re.sub(r"\s+", " ", str(action.get("text") or "")).strip()
    if not text:
        raise ValueError("a routine needs something to say or do")
    deliver = str(action.get("deliver") or "speak").lower()
    if deliver not in DELIVERIES:
        deliver = "speak"
    out: dict[str, Any] = {"kind": kind, "text": text[:1000], "deliver": deliver}
    agent = str(action.get("agent") or "").strip()
    if agent:
        out["agent"] = agent[:64]
    return out


def describe_trigger(trigger: dict[str, Any]) -> str:
    """Human wording for lists and voice: 'Weekdays at 8 a.m.', 'Every 2 hours', 'When you start AYRA'."""
    kind = trigger.get("type")
    if kind == "startup":
        return "When you start AYRA"
    if kind == "idle":
        return f"After {trigger.get('minutes', 30)} idle minutes"
    try:
        rule = normalise_rule(trigger.get("rule") or {})
    except ValueError:
        return "Custom schedule"
    simple_every = rule["type"] == "every" and not rule.get("window") and not rule.get("days")
    if rule["type"] not in ("daily", "weekly") and not simple_every:
        try:                                # monthly, windowed intervals: the shared module words them
            from . import recurrence  # type: ignore[attr-defined]
            text = recurrence.describe_rule(rule)
            return text[0].upper() + text[1:]
        except Exception:
            return "Custom schedule"
    if rule["type"] == "every":
        mins = int(rule["minutes"])
        if mins % 60 == 0:
            h = mins // 60
            return "Every hour" if h == 1 else f"Every {h} hours"
        return f"Every {mins} minutes"
    hh, mm = _hhmm(rule["time"])
    clock = spoken_clock(hh, mm)
    if rule["type"] == "daily":
        return f"Every day at {clock}"
    days = rule["days"]
    if days == WORKWEEK:
        return f"Weekdays at {clock}"
    if days == WEEKEND:
        return f"Weekends at {clock}"
    names = [DAY_NAMES[d] + "s" for d in days]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"{joined} at {clock}"


# ============================================================================== CRUD
def routine_dict(r: Routine) -> dict[str, Any]:
    action = r.action or {}
    return {"id": r.id, "name": r.name, "kind": action.get("kind"), "text": action.get("text"),
            "agent": action.get("agent"), "deliver": action.get("deliver", "speak"), "action": action,
            "trigger": r.trigger, "schedule": describe_trigger(r.trigger or {}), "enabled": bool(r.enabled),
            "quiet": bool(r.quiet), "system": bool(r.system), "nextAt": iso(r.next_at),
            "lastRunAt": iso(r.last_run_at), "lastResult": r.last_result or "", "runCount": r.run_count or 0,
            "createdAt": iso(r.created_at)}


def _initial_next(trigger: dict[str, Any], owner: str, now: datetime | None = None) -> datetime | None:
    if trigger.get("type") != "schedule":
        return None
    return next_occurrence(trigger["rule"], now or utcnow(), _user_tz_name(owner))


def _default_name(text: str) -> str:
    words = re.sub(r"[^\w\s'-]", "", text).split()
    name = " ".join(words[:6]) or "Routine"
    return (name[0].upper() + name[1:])[:120]


def create(owner: str, *, text: str, trigger: Any, kind: str = "ask", name: str | None = None,
           deliver: str = "speak", agent: str | None = None, quiet: bool = False, enabled: bool = True,
           system: bool = False, now: datetime | None = None) -> dict[str, Any]:
    ensure_table()
    action = normalise_action({"kind": kind, "text": text, "deliver": deliver, "agent": agent})
    trig = normalise_trigger(trigger)
    with db() as s:
        n = s.execute(select(func.count()).select_from(Routine).where(
            Routine.owner == owner, Routine.deleted.is_(False))).scalar_one()
        if n >= MAX_PER_USER:
            raise ValueError(f"you already have {MAX_PER_USER} routines; delete one first")
        r = Routine(id=new_id("rt"), owner=owner, name=(name or "").strip()[:120] or _default_name(action["text"]),
                    action=action, trigger=trig, enabled=bool(enabled), quiet=bool(quiet), system=bool(system),
                    deleted=False, next_at=_initial_next(trig, owner, now) if enabled else None, last_result="",
                    run_count=0, created_at=utcnow(), updated_at=utcnow())
        s.add(r)
    return routine_dict(r)


def list_routines(owner: str, include_disabled: bool = True) -> list[dict[str, Any]]:
    ensure_table()
    with db() as s:
        stmt = select(Routine).where(Routine.owner == owner, Routine.deleted.is_(False))
        if not include_disabled:
            stmt = stmt.where(Routine.enabled.is_(True))
        rows = s.execute(stmt.order_by(Routine.created_at)).scalars().all()
    return [routine_dict(r) for r in rows]


def get(owner: str, routine_id: str, include_deleted: bool = False) -> dict[str, Any] | None:
    ensure_table()
    with db() as s:
        r = s.get(Routine, routine_id)
        if r is None or r.owner != owner or (r.deleted and not include_deleted):
            return None
        return routine_dict(r)


def find(owner: str, ref: str) -> dict[str, Any] | None:
    """By id, exact name, or the best word overlap with the name/text ('the weather one')."""
    ref = (ref or "").strip()
    if not ref:
        return None
    hit = get(owner, ref)
    if hit:
        return hit
    items = list_routines(owner)
    low = ref.lower()
    for r in items:
        if r["name"].lower() == low:
            return r
    words = set(re.findall(r"[a-z0-9]+", low)) - {"the", "a", "my", "routine", "one", "that", "this"}
    best, score = None, 0
    for r in items:
        hay = set(re.findall(r"[a-z0-9]+", f"{r['name']} {r['text']} {r['schedule']}".lower()))
        sc = len(words & hay)
        if sc > score:
            best, score = r, sc
    return best if score else None


EDITABLE = {"name", "text", "kind", "deliver", "agent", "trigger", "enabled", "quiet"}


def update(owner: str, routine_id: str, patch: dict[str, Any], now: datetime | None = None
           ) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns (before, after). `restore: true` un-deletes (the compensation for routines.delete)."""
    ensure_table()
    with db() as s:
        r = s.get(Routine, routine_id)
        if r is None or r.owner != owner or (r.deleted and not patch.get("restore")):
            raise LookupError("routine not found")
        before = routine_dict(r)
        if patch.get("restore"):
            r.deleted = False
        action = dict(r.action or {})
        for key in ("text", "kind", "deliver", "agent"):
            if key in patch and patch[key] is not None:
                action[key] = patch[key]
        r.action = normalise_action(action)
        if patch.get("name"):
            r.name = str(patch["name"]).strip()[:120]
        if patch.get("trigger") is not None:
            r.trigger = normalise_trigger(patch["trigger"])
        if patch.get("enabled") is not None:
            r.enabled = bool(patch["enabled"])
        if patch.get("quiet") is not None:
            r.quiet = bool(patch["quiet"])
        if "trigger" in patch or "enabled" in patch or patch.get("restore"):
            r.next_at = _initial_next(r.trigger, owner, now) if r.enabled else None
        r.updated_at = utcnow()
        after = routine_dict(r)
    return before, after


def delete(owner: str, routine_id: str) -> dict[str, Any]:
    ensure_table()
    with db() as s:
        r = s.get(Routine, routine_id)
        if r is None or r.owner != owner or r.deleted:
            raise LookupError("routine not found")
        if r.system:
            raise PermissionError("built-in routines can be paused but not deleted")
        r.deleted, r.next_at, r.updated_at = True, None, utcnow()
        return routine_dict(r)


# ============================================================================== delivery gates
def _busy(user_id: str) -> str | None:
    try:
        from .watchers import _in_meeting_or_focus
        return _in_meeting_or_focus(user_id)
    except Exception:
        return None


def _prefs(user_id: str) -> dict[str, Any]:
    from .. import preferences
    try:
        return preferences.get(user_id)
    except Exception:
        return dict(preferences.DEFAULTS)


def _in_quiet_hours(prefs: dict[str, Any], user_id: str, now: datetime | None = None) -> bool:
    f, t = prefs.get("quietHoursFrom") or "", prefs.get("quietHoursTo") or ""
    if not (re.fullmatch(r"\d{2}:\d{2}", f) and re.fullmatch(r"\d{2}:\d{2}", t)):
        return False
    hm = as_utc(now or utcnow()).astimezone(_user_zone(user_id)).strftime("%H:%M")
    return (f <= hm < t) if f < t else (hm >= f or hm < t)


def _interruptions_today(user_id: str, now: datetime | None = None) -> int:
    """Shared with watchers: every unprompted spoken/notified line is a 'proactive' note."""
    local = as_utc(now or utcnow()).astimezone(_user_zone(user_id))
    start = as_utc(datetime.combine(local.date(), time(0, 0), tzinfo=local.tzinfo))
    with db() as s:
        return s.execute(select(func.count()).select_from(Note).where(
            Note.owner == user_id, Note.kind == "proactive", Note.created_at >= start)).scalar_one()


def gate(r: dict[str, Any], user_id: str, now: datetime | None = None) -> tuple[str, str]:
    """(channel, why) after the timing, quiet-hours and budget gates."""
    channel = r.get("deliver") or "speak"
    why = ""
    busy = _busy(user_id)
    if channel == "speak" and busy:
        channel, why = "notify", f"downgraded: {busy}"
    prefs = _prefs(user_id)
    if r.get("quiet") and channel in {"speak", "notify"} and _in_quiet_hours(prefs, user_id, now):
        return "brief", "held: quiet hours"
    if channel in {"speak", "notify"} and _interruptions_today(user_id, now) >= int(prefs.get("proactiveDailyCap", 3)):
        return "brief", "held: daily interruption budget reached"
    return channel, why


# ============================================================================== firing
def _live_session(user_id: str):
    """The user's most recently used session that has a client attached (None when nobody is connected)."""
    from ..session.manager import sessions
    live = [s for s in sessions.for_user(user_id) if s.queues]
    return live[-1] if live else None


_quiet_sessions: dict[str, str] = {}


def _routine_session(user_id: str):
    """A background session for runs that must not speak in the user's live conversation."""
    from ..session.manager import sessions
    sid = _quiet_sessions.get(user_id)
    sess = sessions.get(sid) if sid else None
    if sess is None:
        sess = sessions.open(user_id, "routine")
        _quiet_sessions[user_id] = sess.id
    return sess


def ask_prompt(name: str, text: str, local_now: datetime) -> str:
    from ..tools.servers.base import spoken_time
    when = f"{local_now.strftime('%A')} {spoken_time(local_now)}"
    return (f"{ROUTINE_PROMPT_PREFIX}“{name}” · {when}] {text}\n"
            "(This was scheduled earlier by the user and is running now. Be brief and speak naturally.)")


def _fill(text: str, local_now: datetime) -> str:
    from ..tools.servers.base import spoken_time
    return (text.replace("{time}", spoken_time(local_now)).replace("{day}", local_now.strftime("%A"))
            .replace("{date}", f"{local_now.day} {local_now.strftime('%B')}"))


async def _emit_proactive(user_id: str, routine_id: str, text: str, channel: str) -> None:
    from .common import user_emitter
    await user_emitter(user_id)({"t": "proactive", "watcherId": routine_id, "text": text, "channel": channel,
                                 "source": "routine"})


def _note(user_id: str, text: str, kind: str) -> None:
    with db() as s:
        s.add(Note(id=new_id("n"), owner=user_id, text=text[:2000], kind=kind))


async def _deliver_line(user_id: str, routine_id: str, text: str, channel: str, session_id: str | None = None) -> None:
    if channel == "speak":
        from .common import say
        await say(user_id, text, session_id)
        _note(user_id, text, "proactive")
    elif channel == "notify":
        await _emit_proactive(user_id, routine_id, text, "notify")
        _note(user_id, text, "proactive")
    else:
        _note(user_id, text, "brief")


async def _submit_turn(sess, text: str, agent_id: str | None) -> str:
    """The session's normal turn entry: routing, policy gate, approvals — exactly what a typed request gets."""
    from .turn import engine
    return await engine.submit(sess, text, "voice", agent_id=agent_id)


def _turn_reply(turn_id: str) -> str:
    with db() as s:
        row = s.get(Turn, turn_id)
        return (row.reply_text or "") if row else ""


async def _wait_idle(sess, timeout: float) -> None:
    job = getattr(sess, "current_task", None)
    if job is not None and not job.done():
        try:
            await asyncio.wait_for(asyncio.shield(job), timeout=timeout)
        except Exception:
            pass


async def _run_ask(r: dict[str, Any], user_id: str, channel: str, local_now: datetime) -> tuple[str, bool]:
    from . import approvals
    live = _live_session(user_id) if channel == "speak" else None
    if channel == "speak" and live is None:
        channel = "brief"                                   # nobody is connected to hear it
    sess = live or _routine_session(user_id)
    await _wait_idle(sess, 60.0)                            # never cut off the user's own turn
    turn_id = await _submit_turn(sess, ask_prompt(r["name"], r["text"], local_now), r.get("agent"))
    job = getattr(sess, "current_task", None)
    if job is not None and not job.done():
        try:
            await asyncio.wait_for(asyncio.shield(job), timeout=ASK_TIMEOUT_S)
        except Exception:
            pass
    reply = _turn_reply(turn_id) if turn_id else ""
    pending = [a for a in approvals.pending_for(user_id, sess.id) if a.turn_id == turn_id] if turn_id else []
    if pending:
        msg = f"Routine “{r['name']}” is waiting for your approval: {pending[0].effect}"
        await _emit_proactive(user_id, r["id"], msg, "notify")
        return f"waiting for approval: {pending[0].effect}"[:300], True
    if live is None and reply:                              # ran in the background: hand over the answer
        await _deliver_line(user_id, r["id"], f"{r['name']}: {reply}", channel)
    elif live is not None:
        _note(user_id, reply or r["text"], "proactive")
    return (f"asked ({channel})" + (f": {reply}" if reply else ""))[:300], True


async def _run_task(r: dict[str, Any], user_id: str) -> tuple[str, bool]:
    from .tasks import runner
    sess = _live_session(user_id)
    params: dict[str, Any] = {"routine": r["id"]}
    if r.get("agent"):
        params["agent"] = r["agent"]
    t = await runner.start(kind="research", goal=r["text"], user_id=user_id,
                           session_id=sess.id if sess else None, params=params)
    return f"started task {t.id}", True


async def execute(r: dict[str, Any], user_id: str, *, channel: str, why: str = "", now: datetime | None = None
                  ) -> tuple[str, bool]:
    local_now = as_utc(now or utcnow()).astimezone(_user_zone(user_id))
    kind = r.get("kind")
    try:
        if kind == "say":
            text = _fill(r["text"], local_now)
            live = _live_session(user_id)
            if channel == "speak" and live is None:
                channel = "brief"                           # nobody is connected to hear it: keep it for the brief
            await _deliver_line(user_id, r["id"], text, channel, live.id if (live and channel == "speak") else None)
            result, ok = f"{channel}: {text}", True
        elif kind == "ask":
            result, ok = await _run_ask(r, user_id, channel, local_now)
        elif kind == "task":
            if why.startswith("held"):
                result, ok = "skipped: " + why.removeprefix("held: "), True
            else:
                result, ok = await _run_task(r, user_id)
        else:
            result, ok = f"unknown routine kind {kind!r}", False
    except Exception as e:                                  # a broken routine must never take the ticker down
        log.exception("routine %s failed", r.get("id"))
        result, ok = f"failed: {e}", False
    if why and ok:
        result = f"{result} ({why})"
    try:
        from ..security import audit
        audit.write(actor="system", agent="routine", tool="routines.fire",
                    args={"routine": r["id"], "kind": kind, "owner": user_id}, decision=channel, rule_id="routine",
                    ok=ok, result_summary=result[:300])
    except Exception:
        log.exception("routine audit failed")
    with db() as s:
        row = s.get(Routine, r["id"])
        if row is not None:
            row.last_result = result[:500]
    return result, ok


_running: set[asyncio.Task] = set()


def _spawn(coro) -> asyncio.Task:
    job = asyncio.create_task(coro)
    _running.add(job)
    job.add_done_callback(_running.discard)
    return job


def _last_activity(user_id: str) -> datetime | None:
    """The user's last own turn. Turns a routine submitted on their behalf don't count, or an idle 'ask' routine
    would keep re-arming itself (its own turn looks like fresh activity) while the user is away."""
    with db() as s:
        last = s.execute(select(func.max(Turn.created_at)).where(
            Turn.user_id == user_id, ~Turn.user_text.startswith(ROUTINE_PROMPT_PREFIX))).scalar_one_or_none()
    return as_utc(last)


def _idle_due(row: Routine, now: datetime) -> bool:
    trig = row.trigger or {}
    if _live_session(row.owner) is None:
        return False
    last = _last_activity(row.owner)
    if last is None or now - last < timedelta(minutes=int(trig.get("minutes") or 30)):
        return False
    ran = as_utc(row.last_run_at)
    if ran is None:
        return True
    return ran < last and now - ran >= timedelta(minutes=int(trig.get("cooldown") or 60))


async def tick(now: datetime | None = None, wait: bool = False) -> int:
    """One pass: claim every due routine (commit the next run first — at-most-once), then run them."""
    ensure_table()
    now = as_utc(now or utcnow())
    claimed: list[dict[str, Any]] = []
    with db() as s:
        rows = s.execute(select(Routine).where(Routine.enabled.is_(True), Routine.deleted.is_(False))).scalars().all()
        for row in rows:
            ttype = (row.trigger or {}).get("type")
            if ttype == "schedule":
                nxt = as_utc(row.next_at)
                if nxt is None:
                    row.next_at = next_occurrence(row.trigger.get("rule"), now, _user_tz_name(row.owner))
                    continue
                if nxt > now:
                    continue
                row.next_at = next_occurrence(row.trigger.get("rule"), now, _user_tz_name(row.owner))
                if now - nxt > MISSED_GRACE:
                    row.last_result = f"missed: AYRA was offline at {iso(nxt)}"
                    continue
            elif ttype == "idle":
                if not _idle_due(row, now):
                    continue
            else:
                continue
            row.last_run_at, row.run_count = now, (row.run_count or 0) + 1
            claimed.append(routine_dict(row))
    jobs = []
    for r in claimed:
        owner = _owner_of(r["id"])
        channel, why = gate(r, owner, now)
        jobs.append(_spawn(execute(r, owner, channel=channel, why=why, now=now)))
    if wait and jobs:
        await asyncio.gather(*jobs, return_exceptions=True)
    return len(claimed)


def _owner_of(routine_id: str) -> str:
    with db() as s:
        row = s.get(Routine, routine_id)
        return row.owner if row else ""


async def run_now(routine_id: str, owner: str | None = None, wait: bool = True) -> dict[str, Any]:
    """Run immediately at the user's request: the timing/quiet/budget gates are skipped (they asked for it), the
    policy gate and approvals are not. The schedule is left untouched."""
    ensure_table()
    now = utcnow()
    with db() as s:
        row = s.get(Routine, routine_id)
        if row is None or row.deleted or (owner is not None and row.owner != owner):
            raise LookupError("routine not found")
        row.last_run_at, row.run_count = now, (row.run_count or 0) + 1
        r, user_id = routine_dict(row), row.owner
    # the user asked for it, so a 'brief' routine is spoken when someone is listening; 'notify' stays quiet
    if r["deliver"] == "notify":
        channel = "notify"
    else:
        channel = "speak" if r["deliver"] == "speak" or _live_session(user_id) else "brief"
    job = _spawn(execute(r, user_id, channel=channel, now=now))
    if wait:
        result, ok = await job
        return {"ok": ok, "result": result, "routine": get(user_id, routine_id)}
    return {"ok": True, "result": "started", "routine": r}


async def fire_startup(user: Any, delay_s: float | None = None, wait: bool = False) -> int:
    """Called when a session opens: run this user's enabled 'startup' routines (at most once per few hours)."""
    ensure_table()
    user_id = user if isinstance(user, str) else getattr(user, "id", "")
    if not user_id:
        return 0
    now = utcnow()
    claimed: list[dict[str, Any]] = []
    with db() as s:
        rows = s.execute(select(Routine).where(Routine.owner == user_id, Routine.enabled.is_(True),
                                               Routine.deleted.is_(False))).scalars().all()
        for row in rows:
            if (row.trigger or {}).get("type") != "startup":
                continue
            ran = as_utc(row.last_run_at)
            if ran is not None and now - ran < STARTUP_MIN_GAP:
                continue
            row.last_run_at, row.run_count = now, (row.run_count or 0) + 1
            claimed.append(routine_dict(row))
    if not claimed:
        return 0
    pause = STARTUP_DELAY_S if delay_s is None else delay_s

    async def go() -> None:
        if pause:
            await asyncio.sleep(pause)
        for r in claimed:
            channel, why = gate(r, user_id)
            await execute(r, user_id, channel=channel, why=why)

    job = _spawn(go())
    if wait:
        await job
    return len(claimed)


async def run(interval_s: float = TICK_S) -> None:
    """The routine ticker (started from main)."""
    while True:
        try:
            await tick()
        except Exception:
            log.exception("routine tick failed")
        await asyncio.sleep(interval_s)
