"""Recurrence rules for repeating reminders and routines (pure: no database, no I/O).

A rule is a small JSON-able dict. Days of the week use Python's numbering: Monday = 0 … Sunday = 6.

    {"type": "once"}                                              no repeat (optionally {"at": ISO})
    {"type": "daily",   "time": "08:30"}
    {"type": "weekly",  "time": "08:30", "days": [0, 1, 2, 3, 4]}
    {"type": "monthly", "time": "09:00", "day": 1}                 day 1..31 (clamped to the month) or -1 = last day
    {"type": "every",   "minutes": 30, "window": ["09:00", "17:00"], "days": [0, 1, 2, 3, 4]}

`every` without a window is a plain interval measured from `after`. With a window, slots are anchored at the
window start on each (allowed) day; a window whose end is earlier than its start runs past midnight and belongs to
the day it starts on. Wall-clock times are resolved in the given IANA zone with zoneinfo: a time that does not
exist on a spring-forward day moves forward by the size of the gap, and an ambiguous time on a fall-back day fires
once, at its first occurrence.

Public API (imported by the routines package — keep stable):
    next_occurrence(rule, after, tz) -> datetime | None
    describe_rule(rule) -> str
    validate_rule(rule) -> dict
"""
from __future__ import annotations

import calendar
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

RULE_TYPES = ("once", "daily", "weekly", "monthly", "every")
WEEKDAYS = [0, 1, 2, 3, 4]
WEEKEND = [5, 6]
ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


# ------------------------------------------------------------------ helpers

def _zone(tz: str | None) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(tz or "UTC")
    except Exception:
        return timezone.utc


def _parse_time(value: Any) -> time:
    m = _HHMM.match(str(value or "").strip())
    if not m:
        raise ValueError(f"time must be HH:MM, got {value!r}")
    return time(int(m.group(1)), int(m.group(2)))


def _local(d: date, t: time, zone) -> datetime:
    """The instant a wall-clock time on a date denotes. Non-existent times (DST gap) are pushed forward by the
    gap; ambiguous times (DST overlap) resolve to the first occurrence (fold=0)."""
    naive = datetime(d.year, d.month, d.day, t.hour, t.minute)
    aware = naive.replace(tzinfo=zone, fold=0)
    # Round-trip through UTC normalises a time inside a gap to the real wall-clock time after the jump.
    return aware.astimezone(timezone.utc).astimezone(zone)


def _days(rule: dict) -> list[int]:
    days = rule.get("days")
    if not days:
        return list(ALL_DAYS)
    return sorted({int(d) for d in days})


def _as_aware(after: datetime) -> datetime:
    return after if after.tzinfo else after.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ validation

def validate_rule(rule: Any) -> dict:
    """Return a normalised copy of `rule`, or raise ValueError with a short, speakable reason."""
    if not isinstance(rule, dict):
        raise ValueError("repeat rule must be an object")
    kind = rule.get("type")
    if kind not in RULE_TYPES:
        raise ValueError(f"unknown repeat type {kind!r}")
    out: dict[str, Any] = {"type": kind}
    if kind == "once":
        if rule.get("at"):
            out["at"] = str(rule["at"])
        return out
    if kind in ("daily", "weekly", "monthly"):
        out["time"] = _parse_time(rule.get("time")).strftime("%H:%M")
    if kind in ("weekly", "every") and rule.get("days") is not None:
        days = rule.get("days") or []
        if not isinstance(days, list) or not days or any(not isinstance(d, int) or not 0 <= d <= 6 for d in days):
            raise ValueError("days must be a non-empty list of 0 (Monday) .. 6 (Sunday)")
        out["days"] = sorted(set(days))
    if kind == "weekly" and "days" not in out:
        raise ValueError("weekly repeat needs days")
    if kind == "monthly":
        day = rule.get("day")
        if not isinstance(day, int) or not (day == -1 or 1 <= day <= 31):
            raise ValueError("monthly day must be 1..31 or -1 for the last day")
        out["day"] = day
    if kind == "every":
        minutes = rule.get("minutes")
        if not isinstance(minutes, int) or not 1 <= minutes <= 10080:
            raise ValueError("every needs minutes between 1 and 10080")
        out["minutes"] = minutes
        win = rule.get("window")
        if win is not None:
            if not isinstance(win, (list, tuple)) or len(win) != 2:
                raise ValueError("window must be [HH:MM, HH:MM]")
            out["window"] = [_parse_time(win[0]).strftime("%H:%M"), _parse_time(win[1]).strftime("%H:%M")]
    return out


# ------------------------------------------------------------------ next occurrence

def next_occurrence(rule: dict, after: datetime, tz: str) -> datetime | None:
    """The first instant strictly after `after` that the rule fires, as an aware datetime in `tz`.
    Returns None for a one-off rule (nothing repeats) or an invalid rule. A naive `after` is read as UTC."""
    try:
        r = validate_rule(rule)
    except ValueError:
        return None
    zone = _zone(tz)
    after = _as_aware(after).astimezone(timezone.utc)   # UTC: timedelta arithmetic below is absolute time
    start_local = after.astimezone(zone)
    kind = r["type"]

    if kind == "once":
        if not r.get("at"):
            return None
        try:
            at = datetime.fromisoformat(r["at"])
        except ValueError:
            return None
        at = at if at.tzinfo else at.replace(tzinfo=zone)
        return at.astimezone(zone) if at > after else None

    if kind in ("daily", "weekly"):
        t = _parse_time(r["time"])
        days = ALL_DAYS if kind == "daily" else r["days"]
        for offset in range(0, 9):
            d = start_local.date() + timedelta(days=offset)
            if d.weekday() not in days:
                continue
            cand = _local(d, t, zone)
            if cand > after:
                return cand
        return None

    if kind == "monthly":
        t = _parse_time(r["time"])
        y, m = start_local.year, start_local.month
        for _ in range(0, 14):
            last = calendar.monthrange(y, m)[1]
            day = last if r["day"] == -1 else min(r["day"], last)
            cand = _local(date(y, m, day), t, zone)
            if cand > after:
                return cand
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return None

    # every
    step = timedelta(minutes=r["minutes"])
    win = r.get("window")
    days = r.get("days") or ALL_DAYS
    if not win:
        cand = after + step
        for _ in range(0, 8):                 # skip forward over disallowed days, landing on that day's midnight
            loc = cand.astimezone(zone)
            if loc.weekday() in days:
                return loc
            cand = _local(loc.date() + timedelta(days=1), time(0, 0), zone)
        return None
    ws_t, we_t = _parse_time(win[0]), _parse_time(win[1])
    crosses = we_t <= ws_t                    # e.g. 22:00 → 02:00 (equal bounds = a full day)
    for offset in range(-1, 9):               # -1: a window that began yesterday may still be open now
        d = start_local.date() + timedelta(days=offset)
        if d.weekday() not in days:
            continue
        ws = _local(d, ws_t, zone).astimezone(timezone.utc)
        we = _local(d + timedelta(days=1) if crosses else d, we_t, zone).astimezone(timezone.utc)
        if after < ws:
            cand = ws
        else:
            k = math.floor((after - ws) / step) + 1
            cand = ws + k * step              # absolute arithmetic: intervals stay exact across DST changes
        if cand <= we:
            return cand.astimezone(zone)
    return None


# ------------------------------------------------------------------ description

def _clock(value: str) -> str:
    t = _parse_time(value)
    h = t.hour % 12 or 12
    ampm = "am" if t.hour < 12 else "pm"
    if t.hour == 0 and t.minute == 0:
        return "midnight"
    if t.hour == 12 and t.minute == 0:
        return "noon"
    return f"{h} {ampm}" if t.minute == 0 else f"{h}:{t.minute:02d} {ampm}"


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _days_phrase(days: list[int]) -> str:
    days = sorted(set(days))
    if days == ALL_DAYS:
        return "every day"
    if days == WEEKDAYS:
        return "weekdays"
    if days == WEEKEND:
        return "weekends"
    names = [DAY_NAMES[d] + "s" for d in days]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _span(minutes: int) -> str:
    if minutes % 1440 == 0:
        n = minutes // 1440
        return "day" if n == 1 else f"{n} days"
    if minutes % 60 == 0:
        n = minutes // 60
        return "hour" if n == 1 else f"{n} hours"
    return "minute" if minutes == 1 else f"{minutes} minutes"


def describe_rule(rule: dict) -> str:
    """A short spoken description, e.g. 'weekdays at 8:30 am' or 'every month on the last day at 9 am'."""
    try:
        r = validate_rule(rule)
    except ValueError:
        return "on a custom schedule"
    kind = r["type"]
    if kind == "once":
        return "once"
    if kind == "daily":
        return f"every day at {_clock(r['time'])}"
    if kind == "weekly":
        return f"{_days_phrase(r['days'])} at {_clock(r['time'])}"
    if kind == "monthly":
        on = "the last day" if r["day"] == -1 else f"the {_ordinal(r['day'])}"
        return f"every month on {on} at {_clock(r['time'])}"
    text = f"every {_span(r['minutes'])}"
    if r.get("window"):
        text += f" between {_clock(r['window'][0])} and {_clock(r['window'][1])}"
    days = r.get("days")
    if days and sorted(days) != ALL_DAYS:
        phrase = _days_phrase(days)
        text += f" on {phrase}"
    return text
