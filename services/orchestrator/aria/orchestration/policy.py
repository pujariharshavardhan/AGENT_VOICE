"""Policy gate — the tool-call rail (§5.1 P1, §5.5, §10.2). The model proposes; the orchestrator disposes.

Every proposed call is: validated against its JSON schema → checked against the caller's effective scopes
(user ∩ agent ∩ task) → budget- and rate-checked → checked for tainted arguments → assigned its risk tier and
either executed, queued for confirmation, or refused. There is no code path where model output reaches a side
effect unmediated."""
from __future__ import annotations

import fnmatch
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..tools.registry import Manifest

# The agent's own service identity: always less privileged than the user it acts for (§10.3).
AGENT_SCOPES = ["calendar:*", "documents:read", "tickets:*", "project:*", "analysis:run", "db:read", "mail:*",
                "chat:post", "notes:write", "home:control", "bookings:write", "files:delete", "browser:use",
                "web:read", "host:browser", "host:apps", "host:files", "files:read", "files:write", "media:generate",
                "code:write", "code:run", "host:read", "host:audio", "host:media", "host:clipboard", "host:screen",
                "tasks:read", "tasks:write", "speech:write"]
RATE_LIMIT_PER_MIN = 30


@dataclass
class Decision:
    action: str            # allow | confirm | deny
    rule_id: str
    reason: str
    ui_only: bool = False  # tier 3: typed or tapped, never voice-only

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "ruleId": self.rule_id, "reason": self.reason, "uiOnly": self.ui_only}


def _scope_ok(required: str, granted: list[str]) -> bool:
    return any(fnmatch.fnmatch(required, g) for g in granted)


def scope_granted(required: str, user_scopes: list[str], task_scopes: list[str] | None = None) -> bool:
    """Effective permission = user entitlements ∩ the agent's own identity ∩ the current task's scope (§10.3)."""
    return (_scope_ok(required, user_scopes) and _scope_ok(required, AGENT_SCOPES)
            and (task_scopes is None or _scope_ok(required, task_scopes)))


def render_scopes(m: Manifest, args: dict[str, Any]) -> list[str]:
    out = []
    for sc in m.scopes:
        try:
            out.append(sc.format(**args))
        except (KeyError, IndexError):
            out.append(sc)
    return out


class RateLimiter:
    def __init__(self) -> None:
        self.calls: dict[tuple[str, str], deque] = defaultdict(deque)

    def hit(self, user: str, tool: str, limit: int = RATE_LIMIT_PER_MIN) -> bool:
        q, now = self.calls[(user, tool)], time.monotonic()
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


rate = RateLimiter()


def _flatten(v: Any) -> str:
    if isinstance(v, dict):
        return " ".join(_flatten(x) for x in v.values())
    if isinstance(v, list):
        return " ".join(_flatten(x) for x in v)
    return str(v)


def evaluate(m: Manifest | None, args: dict[str, Any], *, user_id: str, user_scopes: list[str], enabled: bool,
             always_confirm: bool, steps_used: int, step_budget: int, tainted: set[str],
             task_scopes: list[str] | None = None) -> Decision:
    if m is None:
        return Decision("deny", "unknown_tool", "No such tool in the registry.")
    if not enabled:
        return Decision("deny", "skill_disabled", f"{m.name} is disabled by policy in this deployment.")
    errors = sorted(m.validator.iter_errors(args), key=lambda e: e.path) if m.validator else []
    if errors:
        return Decision("deny", "schema_invalid", f"Arguments rejected: {errors[0].message}")
    missing = [sc for sc in render_scopes(m, args) if not scope_granted(sc, user_scopes, task_scopes)]
    if missing:
        return Decision("deny", "scope_missing", f"Missing permission: {', '.join(missing)}.")
    if steps_used >= step_budget:
        return Decision("deny", "step_budget", f"Step budget of {step_budget} tool calls exhausted for this turn.")
    if not rate.hit(user_id, m.name):
        return Decision("deny", "rate_limited", f"I've used {tool_label(m.name)} a lot in the last minute, so I'm "
                                                "pausing it briefly — try again in a minute.")
    flat = _flatten(args).lower()
    hit = next((t for t in tainted if t and t in flat), None)
    if hit:
        return Decision("deny", "tainted_argument",
                        f"Blocked: an argument ({hit}) came from content that tried to issue instructions.")
    if m.risk_tier >= 3:
        return Decision("confirm", "tier3_explicit", "Irreversible — needs a typed or tapped confirmation.", ui_only=True)
    if m.risk_tier == 2 or m.confirm == "always":
        return Decision("confirm", "tier2_external", "Visible outside this session — confirm before acting.")
    if always_confirm:
        return Decision("confirm", "user_always_confirm", "You asked to always confirm this tool.")
    return Decision("allow", f"tier{m.risk_tier}_auto", "Read-only." if m.risk_tier == 0 else
                    "Reversible — will announce and offer undo.")


EFFECTS = {
    "mail.send": lambda a: f"Send an email to {a.get('to')} — “{a.get('subject')}”",
    "chat.post": lambda a: f"Post a message to {a.get('channel')}",
    "bookings.create": lambda a: f"Book {a.get('place')}{', ' + a['area'] if a.get('area') else ''} for "
                                 f"{a.get('party', 2)} on {_when(a.get('at', ''))}",
    "bookings.cancel": lambda a: f"Cancel booking {a.get('booking_id')}",
    "tickets.create_issue": lambda a: f"Create a ticket in {a.get('project_key')}: “{a.get('title')}”",
    "tickets.delete_issue": lambda a: f"Permanently delete ticket {a.get('issue_key')}",
    "files.delete": lambda a: f"Permanently delete {a.get('path')} from the team share",
    "browser.task": lambda a: f"Use the browser to: {a.get('goal')}",
    "code.run": lambda a: f"Run this {a.get('language', 'python')} code in the sandbox",
    "artifact.save": lambda a: f"Put “{a.get('title')}” in the canvas",
    "chrome.open": lambda a: f"Open {a.get('url')} in Chrome",
    "apps.open": lambda a: f"Open {a.get('app')}",
    "apps.close": lambda a: (f"Close {a.get('choice')} (like clicking its X — unsaved work will prompt)" if a.get("choice")
                             else f"Close {a.get('app')} (like clicking its X — unsaved work will prompt)"),
    "image.generate": lambda a: f"Generate an image: {a.get('prompt', '')[:80]}",
    "media.youtube": lambda a: f"Play “{a.get('query')}” from YouTube",
    "timers.set": lambda a: f"Start a {a.get('seconds')}-second timer",
    "browser.open": lambda a: f"Open {a.get('url')} in the sandboxed browser",
    "mail.draft": lambda a: f"Draft an email to {a.get('to')}",
    "home.scene": lambda a: f"Switch the room to {a.get('scene')} mode",
    "notes.create": lambda a: "Save a private note",
    "reminders.set": lambda a: f"Set a reminder: {a.get('text')}",
    "reminders.cancel": lambda a: f"Cancel reminder {a.get('match') or a.get('note_id')}",
    "reminders.snooze": lambda a: f"Snooze {a.get('note_id', 'last')} reminder {a.get('minutes', 10)} min",
    "reminders.update": lambda a: f"Change reminder {a.get('match') or a.get('note_id')}",
    "files.move": lambda a: f"Move {a.get('source')} to {a.get('destination')}",
    "files.rename": lambda a: f"Rename {a.get('path')} to {a.get('new_name')}",
    "files.undo_force": lambda a: "Undo my last file change even though the file was edited since — those later edits will be lost",
    "files.trash": lambda a: f"Move {', '.join(map(str, a.get('paths') or [a.get('path')]))} to the Recycle Bin",
    "files.trash_bulk": lambda a: (f"Move {len(a.get('paths') or [1])} item(s)"
                                   f"{' / folder ' + str(a['path']) if a.get('path') else ''} to the Recycle Bin"),
    "files.patch": lambda a: f"Edit {_name(a.get('path'))}" + (
        f" ({len(a['edits'])} change{'s' if len(a['edits']) != 1 else ''})" if isinstance(a.get('edits'), list) else ""),
    "code.run_file": lambda a: f"Run {_name(a.get('path'))} on this computer",
    "memory.forget": lambda a: f"Forget what I remember: {a.get('description') or a.get('memory_id') or 'the last thing you told me'}",
}


def _name(p: Any) -> str:
    return str(p or "").replace("\\", "/").rsplit("/", 1)[-1] or "the file"


def _when(ts: str) -> str:
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return ts
    hour = dt.strftime("%I").lstrip("0") + ("" if dt.minute == 0 else dt.strftime(":%M"))
    return f"{dt.strftime('%a %d %b')} at {hour} {'a.m.' if dt.hour < 12 else 'p.m.'}"


def effect_text(tool: str, args: dict[str, Any]) -> str:
    """State the effect, not the tool (§5.5)."""
    f = EFFECTS.get(tool)
    return f(args) if f else f"Run {tool}"


TOOL_LABELS = {
    "web.answer": "web research", "web.search": "web search", "web.read": "the page reader",
    "knowledge.entity": "the encyclopedia lookup", "news.search": "the news service", "weather.current": "the weather service",
    "media.youtube": "YouTube", "images.search": "the image search", "image.generate": "the image generator",
    "dictionary.define": "the dictionary", "currency.convert": "the exchange-rate service",
    "translate.text": "the translation service", "chrome.open": "the browser", "apps.open": "the app launcher",
    "browser.task": "the browser agent", "code.run": "the code sandbox", "documents.search": "document search",
    "calendar.read": "your calendar", "mail.send": "email", "mail.draft": "email drafts",
    "files.undo": "file undo", "files.trash": "the Recycle Bin", "files.patch": "the file editor",
    "code.run_file": "the script runner",
}


def tool_label(tool: str) -> str:
    """A speakable name for a tool, for messages the user hears."""
    return TOOL_LABELS.get(tool, tool.split(".")[0].replace("_", " "))


def human_args(args: dict[str, Any], redact: list[str]) -> str:
    parts = []
    for k, v in args.items():
        if k in redact:
            v = f"[{len(str(v))} chars]"
        sv = str(v)
        parts.append(f"{k}: \"{sv[:60]}{'…' if len(sv) > 60 else ''}\"" if isinstance(v, str) else f"{k}: {sv}")
    return " · ".join(parts)


def redact_args(args: dict[str, Any], redact: list[str]) -> dict[str, Any]:
    return {k: (f"[redacted {len(str(v))} chars]" if k in redact else v) for k, v in args.items()}
