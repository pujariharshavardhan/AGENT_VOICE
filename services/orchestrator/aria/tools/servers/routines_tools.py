"""Routine tools (local://routines): create, list, edit/pause, delete and run routines by voice.

The engine lives in aria.orchestration.routines; these handlers only translate arguments and phrase results.
Running an 'ask' routine goes back through the normal turn path, so anything risky it does still needs approval."""
from __future__ import annotations

from typing import Any

from .base import ToolContext, ToolError, ToolResult, tool


def _engine():
    from ...orchestration import routines
    return routines


def _resolve(ctx: ToolContext, ref: Any) -> dict[str, Any]:
    r = _engine().find(ctx.user_id, str(ref or ""))
    if r is None:
        raise ToolError(f"no routine matches {ref!r}")
    return r


def _as_trigger(value: Any) -> Any:
    """A phrase, a full trigger, or a bare schedule rule (wrapped as a schedule trigger)."""
    if isinstance(value, dict) and value.get("type") not in {"schedule", "startup", "idle"}:
        return {"type": "schedule", "rule": value}
    return value


def _when_spoken(r: dict[str, Any]) -> str:
    return r["schedule"][0].lower() + r["schedule"][1:] if r.get("schedule") else "on its schedule"


@tool("routines.create")
async def routines_create(args, ctx: ToolContext) -> ToolResult:
    eng = _engine()
    trigger: Any = _as_trigger(args.get("rule") or args.get("when"))
    if not trigger:
        raise ToolError("say when the routine should run, e.g. 'every weekday at 8'")
    try:
        r = eng.create(ctx.user_id, text=args["text"], trigger=trigger, kind=args.get("kind") or "ask",
                       name=args.get("name"), deliver=args.get("deliver") or "speak", agent=args.get("agent"),
                       quiet=bool(args.get("quiet", False)))
    except ValueError as e:
        raise ToolError(str(e)) from e
    what = {"say": "say", "ask": "do", "task": "start a background task for"}[r["kind"]]
    spoken = f"Done — {_when_spoken(r)} I'll {what}: {r['text']}"
    return ToolResult(summary=f"routine “{r['name']}” · {r['schedule']}", data={**r, "spoken": spoken},
                      episode=f"Set up a routine: {r['schedule']} — {r['text'][:100]}",
                      compensation={"routine": r["id"]})


@tool("routines.list")
async def routines_list(args, ctx: ToolContext) -> ToolResult:
    items = _engine().list_routines(ctx.user_id, include_disabled=not args.get("enabled_only", False))
    if not items:
        return ToolResult(summary="no routines yet", data={"routines": [], "spoken": "You don't have any routines yet."})
    lines = [f"{r['name']} — {r['schedule']}{'' if r['enabled'] else ' (paused)'}" for r in items]
    spoken = (f"You have {len(items)} routine{'s' if len(items) != 1 else ''}: " + "; ".join(lines[:6])
              + ("…" if len(lines) > 6 else "."))
    return ToolResult(summary=f"{len(items)} routines", data={"routines": items, "spoken": spoken})


@tool("routines.update")
async def routines_update(args, ctx: ToolContext) -> ToolResult:
    eng = _engine()
    ref = str(args.get("routine") or "")
    if args.get("restore"):
        r = eng.get(ctx.user_id, ref, include_deleted=True)
        if r is None:
            raise ToolError("routine not found")
    else:
        r = _resolve(ctx, ref)
    patch: dict[str, Any] = {k: args[k] for k in ("name", "text", "kind", "deliver", "agent", "enabled", "quiet",
                                                  "restore") if k in args}
    if args.get("when") or args.get("rule"):
        patch["trigger"] = _as_trigger(args.get("rule") or args.get("when"))
    if not patch:
        raise ToolError("nothing to change")
    try:
        before, after = eng.update(ctx.user_id, r["id"], patch)
    except (LookupError, ValueError) as e:
        raise ToolError(str(e)) from e
    undo = {"routine": before["id"], "name": before["name"], "text": before["text"], "kind": before["kind"],
            "deliver": before["deliver"], "enabled": before["enabled"], "quiet": before["quiet"],
            "rule": before["trigger"]}
    if patch.get("enabled") is False:
        spoken = f"Paused “{after['name']}”."
    elif patch.get("enabled") is True and not before["enabled"]:
        spoken = f"Resumed “{after['name']}” — {_when_spoken(after)}."
    elif patch.get("restore"):
        spoken = f"Restored “{after['name']}”."
    else:
        spoken = f"Updated “{after['name']}” — {_when_spoken(after)}."
    return ToolResult(summary=spoken, data={**after, "spoken": spoken}, compensation=undo)


@tool("routines.delete")
async def routines_delete(args, ctx: ToolContext) -> ToolResult:
    r = _resolve(ctx, args.get("routine"))
    try:
        _engine().delete(ctx.user_id, r["id"])
    except PermissionError as e:
        raise ToolError(str(e)) from e
    except LookupError as e:
        raise ToolError(str(e)) from e
    spoken = f"Deleted the routine “{r['name']}”."
    return ToolResult(summary=spoken, data={"ok": True, "id": r["id"], "spoken": spoken},
                      compensation={"routine": r["id"], "restore": True})


@tool("routines.run_now")
async def routines_run_now(args, ctx: ToolContext) -> ToolResult:
    r = _resolve(ctx, args.get("routine"))
    # don't wait: an 'ask' routine runs as its own turn once the current one has finished
    await _engine().run_now(r["id"], ctx.user_id, wait=False)
    spoken = f"Running “{r['name']}” now."
    return ToolResult(summary=spoken, data={"id": r["id"], "spoken": spoken})
