"""User preferences (Settings → General / Privacy / Personalization / Notifications). Stored on the user row; read on
every turn so changes apply immediately — no restart."""
from __future__ import annotations

import re
from typing import Any

from .db import User, db

DEFAULTS: dict[str, Any] = {
    # personalization
    "assistantName": "AYRA", "nickname": "", "occupation": "", "about": "", "instructions": "", "style": "balanced",
    # privacy
    "allowWeb": True, "allowHostActions": True, "saveMemories": True,
    # notifications
    "proactiveEnabled": True, "proactiveDailyCap": 3, "quietHoursFrom": "", "quietHoursTo": "",
    # general
    "language": "en-IN", "wakeWord": True, "handsFreeDefault": False,
    # proactive: morning brief on first connect, idle check-in, host alerts, clipboard suggestions
    "autoBrief": "off", "briefNewsTopic": "", "briefIncludeNews": False, "briefLastSession": True,
    "lastAutoBriefDate": "", "sessionRecap": True,
    "checkinEnabled": False, "checkinIdleMinutes": 15, "checkinCooldownMinutes": 60,
    "hostAlertsEnabled": False, "hostCpuAlertPct": 90, "hostRamAlertPct": 90, "batteryLowPct": 15,
    "hostDiskAlertPct": 95,
    "clipboardActions": False,
}
LIMITS = {"assistantName": 30, "nickname": 40, "occupation": 120, "about": 1500, "instructions": 1500,
          "briefNewsTopic": 100, "lastAutoBriefDate": 10}
STYLES = {"concise", "balanced", "detailed"}
AUTO_BRIEF_MODES = {"off", "first_connect_of_day"}
# integer preferences with their own sensible range (everything else is clamped to 0..50)
INT_RANGES: dict[str, tuple[int, int]] = {
    "checkinIdleMinutes": (5, 240), "checkinCooldownMinutes": (10, 1440),
    "hostCpuAlertPct": (50, 100), "hostRamAlertPct": (50, 100), "batteryLowPct": (5, 50),
    "hostDiskAlertPct": (50, 100),
}
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


def get(user_id: str) -> dict[str, Any]:
    with db() as s:
        u = s.get(User, user_id)
        stored = dict((u.prefs or {}) if u else {})
    out = {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}
    if out["assistantName"] == "ARIA":          # the product was renamed; the old default follows it
        out["assistantName"] = "AYRA"
    return out


def update(user_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k, v in patch.items():
        if k not in DEFAULTS or v is None:
            continue
        d = DEFAULTS[k]
        if isinstance(d, bool):
            clean[k] = bool(v)
        elif isinstance(d, int):
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            lo, hi = INT_RANGES.get(k, (0, 50))
            clean[k] = max(lo, min(n, hi))
        else:
            v = str(v).strip()[: LIMITS.get(k, 60)]
            if k == "style" and v not in STYLES:
                continue
            if k == "autoBrief" and v not in AUTO_BRIEF_MODES:
                continue
            if k in {"quietHoursFrom", "quietHoursTo"} and v and not _HHMM.fullmatch(v):
                continue
            if k == "assistantName" and not v:
                v = "AYRA"
            clean[k] = v
    with db() as s:
        u = s.get(User, user_id)
        if u:
            u.prefs = {**(u.prefs or {}), **clean}
    return get(user_id)


def persona_block(p: dict[str, Any]) -> str:
    """Rendered into the system contract (the user's own words are their instructions, not retrieved data)."""
    lines = []
    if p["assistantName"] and p["assistantName"] != "AYRA":
        lines.append(f"Your name is {p['assistantName']}.")
    if p["nickname"]:
        lines.append(f"Call the user {p['nickname']}.")
    if p["occupation"]:
        lines.append(f"The user's work: {p['occupation']}")
    if p["about"]:
        lines.append(f"About the user: {p['about']}")
    if p["instructions"]:
        lines.append(f"How the user wants you to respond: {p['instructions']}")
    lines.append({"concise": "Keep answers brief.", "balanced": "Balance brevity and depth.",
                  "detailed": "Give thorough, detailed answers when typing (voice stays short)."}[p["style"]])
    return "\n".join(lines)
