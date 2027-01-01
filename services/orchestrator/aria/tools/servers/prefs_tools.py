"""Preference tools — personal settings the user can change by voice. Every write goes through
`preferences.update`, the same validated path as Settings, so the screen and the voice can never disagree.

  prefs.quiet_hours   "don't bother me after 11pm" → quiet hours 23:00–07:00; "turn quiet hours off" → cleared."""
from __future__ import annotations

import re

from ... import preferences
from .base import ToolContext, ToolError, ToolResult, spoken_time, tool

DEFAULT_END = "07:00"          # "after 11pm" with no end: quiet until the morning
_OFF = {"off", "none", "disable", "disabled", "clear", "no"}
_TIME = re.compile(r"^\s*(\d{1,2})(?:[:.](\d{2}))?\s*([ap])?\.?\s*m?\.?\s*$", re.I)


def normalize_hhmm(value: str) -> str:
    """'23:00', '7:30', '11pm', '7 a.m.' → 'HH:MM'. Raises ToolError on anything else."""
    v = (value or "").strip().lower()
    if v in {"midnight"}:
        return "00:00"
    if v in {"noon", "midday"}:
        return "12:00"
    m = _TIME.match(v)
    if not m:
        raise ToolError(f"{value!r} isn't a time — use HH:MM, like 23:00")
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap:
        if not 1 <= h <= 12:
            raise ToolError(f"{value!r} isn't a valid time")
        h = (h % 12) + (12 if ap == "p" else 0)
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ToolError(f"{value!r} isn't a valid time")
    return f"{h:02d}:{mi:02d}"


def _say(hhmm: str) -> str:
    from datetime import datetime
    return spoken_time(datetime(2000, 1, 1, int(hhmm[:2]), int(hhmm[3:])))


@tool("prefs.quiet_hours")
async def quiet_hours(args, ctx: ToolContext) -> ToolResult:
    start = str(args.get("from") or "").strip()
    if start.lower() in _OFF:
        before = preferences.get(ctx.user_id)
        preferences.update(ctx.user_id, {"quietHoursFrom": "", "quietHoursTo": ""})
        return ToolResult(summary="quiet hours off",
                          data={"from": "", "to": "", "spoken": "Okay — quiet hours are off."},
                          compensation={"from": before.get("quietHoursFrom") or "off",
                                        "to": before.get("quietHoursTo") or ""})
    if not start:
        raise ToolError("tell me when quiet hours should start, or say off")
    frm = normalize_hhmm(start)
    to_raw = str(args.get("to") or "").strip()
    before = preferences.get(ctx.user_id)
    to = normalize_hhmm(to_raw) if to_raw else (before.get("quietHoursTo") or DEFAULT_END)
    if to == frm:
        raise ToolError("quiet hours need different start and end times")
    after = preferences.update(ctx.user_id, {"quietHoursFrom": frm, "quietHoursTo": to})
    if after.get("quietHoursFrom") != frm or after.get("quietHoursTo") != to:
        raise ToolError("couldn't save quiet hours")
    spoken = f"Done — I'll stay quiet from {_say(frm)} to {_say(to)}, and keep anything that comes up for later."
    return ToolResult(summary=f"quiet hours {frm}–{to}", data={"from": frm, "to": to, "spoken": spoken},
                      compensation={"from": before.get("quietHoursFrom") or "off",
                                    "to": before.get("quietHoursTo") or ""})
