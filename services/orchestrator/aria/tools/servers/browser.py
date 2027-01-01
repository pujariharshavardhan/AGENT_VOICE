"""Browser agent tool: `browser.task` {goal, start_url?, max_steps?} — drives the controlled Chrome on this PC.

Risk tier 2 (acts on external sites): the gateway confirms the GOAL with the user before this runs. Inside the run,
purchases / posts / messages / deletions / settings changes pause with status `needs_input` unless the goal asked
for exactly that (see aria.browser.agent). Passwords only via the secret broker (secret.request events).

Live progress: handlers only receive (args, ctx), so intermediate `browser` cards go through a module-level hook:

    from aria.tools.servers import browser as browser_tool
    browser_tool.set_emitter(fn)      # fn(ctx: ToolContext, event: dict) -> Awaitable[None]

`event` is a ready-to-send `{"t": "card", "turnId": ctx.turn_id, "card": {...kind: "browser"...}}`. The final card
is also returned in `data["card"]`, which the turn graph emits as usual (so the UI should treat successive
`browser` cards within one turn as updates of the same run).
"""
from __future__ import annotations

import threading
from typing import Any, Awaitable, Callable

from ...browser.agent import DEFAULT_MAX_STEPS, run_browser_task
from ...browser.driver import BrowserUnavailable, host_actions_off
from .base import ToolContext, ToolError, ToolResult, tool

CardEmitter = Callable[[ToolContext, dict[str, Any]], Awaitable[None]]
_emitter: CardEmitter | None = None
_busy = threading.Lock()


def set_emitter(fn: CardEmitter | None) -> None:
    """Install the hook that streams intermediate browser cards: fn(ctx, {"t": "card", "turnId", "card"})."""
    global _emitter
    _emitter = fn


@tool("browser.task")
async def browser_task(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    if host_actions_off():
        raise ToolError("browser control is switched off on this deployment")
    goal = str(args["goal"]).strip()
    max_steps = max(1, min(int(args.get("max_steps") or DEFAULT_MAX_STEPS), 25))
    if not _busy.acquire(blocking=False):
        raise ToolError("the browser is already busy with another task")

    async def emit(card: dict[str, Any]) -> None:
        if _emitter is not None:
            try:
                await _emitter(ctx, {"t": "card", "turnId": ctx.turn_id, "card": card})
            except Exception:  # a broken surface must not break the run
                pass

    try:
        run = await run_browser_task(goal, user_id=ctx.user_id, start_url=args.get("start_url"), emit=emit,
                                     max_steps=max_steps)
    except BrowserUnavailable as e:
        raise ToolError(str(e)) from None
    finally:
        _busy.release()
    if run.status == "failed" and not run.steps:
        raise ToolError(run.summary or "the browser task failed")
    return ToolResult(
        summary=f"browser · {run.status} · {len(run.steps)} steps",
        data={"card": run.card(), "spoken": run.spoken(), "status": run.status, "url": run.url,
              "items": run.items},
        episode=f"Browser task “{goal[:120]}” → {run.status} on {run.title or run.url}",
        security=run.security,
    )
