"""Coding servers (v1.4): `artifact.save` puts code/documents into the canvas; `code.run` executes code in the
sandbox (tier 2 — the policy gate asks the user first). Results carry `data.artifact` / `data.card` and a
`data.spoken` line, like every other rich tool."""
from __future__ import annotations

import asyncio
from typing import Any

from ...code import artifacts, sandbox
from .base import ToolContext, ToolError, ToolResult, tool


def _spoken_saved(kind: str, version: int, edited: bool) -> str:
    what = "the code" if kind == "code" else "it"
    if edited:
        return f"I've updated {what} in the canvas — that's version {version}."
    return f"I've put {what} in the canvas."


@tool("artifact.save")
async def artifact_save(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    content = args.get("content", "")
    try:
        if args.get("artifact_id"):
            art = artifacts.add_version(args["artifact_id"], ctx.user_id, content, author="aria",
                                        title=args.get("title"), language=args.get("language"),
                                        runnable=args.get("runnable"))
            if art is None:
                raise ToolError("no such artifact")
            edited = True
        else:
            art = artifacts.create(user_id=ctx.user_id, title=args["title"], kind=args.get("kind", "code"),
                                   content=content, language=args.get("language"), runnable=args.get("runnable"),
                                   session_id=ctx.session_id, turn_id=ctx.turn_id, author="aria")
            edited = False
    except artifacts.ArtifactError as e:
        raise ToolError(str(e)) from e
    lines = content.count("\n") + 1 if content else 0
    return ToolResult(summary=f"canvas · {art['title']} v{art['version']} ({lines} lines)",
                      data={"artifact": art, "spoken": _spoken_saved(art["kind"], art["version"], edited)})


@tool("code.run")
async def code_run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    artifact_id = args.get("artifact_id")
    code = args.get("code")
    language = args.get("language")
    if artifact_id:
        art = artifacts.get_latest(artifact_id, ctx.user_id)
        if art is None:
            raise ToolError("no such artifact")
        if art["kind"] != "code":
            raise ToolError("only code artifacts can be run")
        code = art["content"]
        language = language or art.get("language") or "python"
    elif not code:
        raise ToolError("give either artifact_id or code")
    language = (language or "python").lower()
    try:
        res = await asyncio.to_thread(sandbox.run_code, code, language,
                                      timeout_s=float(args.get("timeout_s") or sandbox.DEFAULT_TIMEOUT_S))
    except sandbox.SandboxError as e:
        raise ToolError(str(e)) from e
    status = "timed out" if res.timed_out else f"exit {res.exit_code}"
    extra = f" · {len(res.images)} image{'s' if len(res.images) != 1 else ''}" if res.images else ""
    return ToolResult(
        summary=f"ran {res.language} · {status} · {res.ms} ms{extra}",
        data={"card": res.card(artifact_id), "spoken": res.spoken(),
              "sandbox": {**res.limits, "timedOut": res.timed_out, "truncated": res.truncated}},
        episode=None)
