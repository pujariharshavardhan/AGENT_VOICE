"""Shared contract for tool servers. In production every server is a separate MCP server in its own container
with an egress allow-list (§5.4 Isolation); in dev they run in-process behind the same gateway interface."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo


@dataclass
class ToolContext:
    user_id: str
    user_name: str
    user_email: str
    groups: list[str]
    tz: str
    session_id: str | None = None
    turn_id: str | None = None
    task_id: str | None = None

    @property
    def zone(self) -> ZoneInfo | timezone:
        try:
            return ZoneInfo(self.tz)
        except Exception:
            return timezone(timedelta(hours=5, minutes=30))

    def now(self) -> datetime:
        return datetime.now(self.zone)


@dataclass
class ToolResult:
    summary: str
    data: Any = None
    episode: str | None = None                 # episodic memory candidate (what happened)
    citations: list[dict[str, Any]] = field(default_factory=list)
    compensation: dict[str, Any] | None = None  # args for the manifest's compensating action
    security: list[dict[str, Any]] = field(default_factory=list)
    # Did the effect demonstrably happen? 'yes' (checked or inherent), 'no' (checked: it did not), 'unknown'
    # (requested but could not be confirmed — the assistant must say so rather than claim success).
    verified: str = "yes"
    # Several candidates matched; the user should pick one (each e.g. {"label": "...", "value": "..."}).
    choices: list[dict[str, Any]] | None = None


Handler = Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]]
HANDLERS: dict[str, Handler] = {}


def tool(name: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[name] = fn
        return fn
    return deco


class ToolError(Exception):
    pass


def parse_local(ts: str, ctx: ToolContext) -> datetime:
    dt = datetime.fromisoformat(ts)
    return dt if dt.tzinfo else dt.replace(tzinfo=ctx.zone)


def resolve_day(value: str | None, ctx: ToolContext) -> datetime:
    now = ctx.now()
    v = (value or "today").strip().lower()
    if v == "today":
        return now
    if v == "tomorrow":
        return now + timedelta(days=1)
    if v == "yesterday":
        return now - timedelta(days=1)
    try:
        return parse_local(v, ctx)
    except ValueError as e:
        raise ToolError(f"cannot resolve date {value!r}") from e


def spoken_time(dt: datetime) -> str:
    h = dt.strftime("%I").lstrip("0")
    m = dt.strftime("%M")
    ampm = dt.strftime("%p").lower().replace("am", "a.m.").replace("pm", "p.m.")
    return f"{h} {ampm}" if m == "00" else f"{h}:{m} {ampm}"


def quarter_bounds(which: str, now: datetime) -> tuple[datetime, datetime, str]:
    q = (now.month - 1) // 3
    year = now.year
    if which == "last":
        q -= 1
        if q < 0:
            q, year = 3, year - 1
    start = datetime(year, q * 3 + 1, 1, tzinfo=now.tzinfo)
    end = datetime(year + (q == 3), (q * 3 + 3) % 12 + 1, 1, tzinfo=now.tzinfo)
    return start, end, f"Q{q + 1} {year}"
