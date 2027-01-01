"""MCP tool gateway (§5.4 'One door'). All tool traffic passes here: authenticate the caller, validate arguments
against the declared schema, apply scopes and rate limits (policy gate), inject per-user credentials, meter usage,
emit the audit record. Servers hold no user credentials.

Transports: `local://` servers run in-process (dev/pilot); `mcp+http://` servers are reached over MCP's
streamable-HTTP JSON-RPC (`tools/call`). Each server sits behind its own circuit breaker."""
from __future__ import annotations

import asyncio
import itertools
import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Awaitable, Callable

import httpx

from ..config import get_settings
from ..db import Approval, SkillState, ToolCall, as_utc, db, iso, new_id, utcnow
from ..orchestration import policy
from ..security import audit
from .registry import Manifest, registry
from .servers import code, compute, host, localfs, systems, workplace  # noqa: F401  (registers handlers)

try:  # browser automation needs Playwright + an installed Chrome; the core runs without it
    from .servers import browser  # noqa: F401
except Exception as _e:  # pragma: no cover
    logging.getLogger("aria.gateway").warning("browser automation unavailable: %s", _e)

try:  # web research servers depend on the aria.web library; the core runs without them
    from .servers import webtools  # noqa: F401
except Exception as _e:  # pragma: no cover
    logging.getLogger("aria.gateway").warning("web tools unavailable: %s", _e)

import importlib as _importlib

# Feature servers (desktop, files, memory, tasks, speech, media). Each registers its @tool handlers on import;
# one failing optional server must never take the gateway down with it.
for _mod in ("codeedit", "device_audio", "device_system", "docmaker", "fileinfo", "filetx", "memory_tools", "prefs_tools",
             "reminder_tools", "routines_tools", "speech", "sysinfo", "tasks_tools", "videotools", "vision",
             "watchers_tools"):
    try:
        _importlib.import_module(f"{__package__}.servers.{_mod}")
    except Exception as _e:  # pragma: no cover
        logging.getLogger("aria.gateway").warning("tool server %s unavailable: %s", _mod, _e)
from .servers.base import HANDLERS, ToolContext, ToolError, ToolResult

log = logging.getLogger("aria.gateway")
_s = get_settings()
Emit = Callable[[dict[str, Any]], Awaitable[None]]


class CircuitBreaker:
    def __init__(self, threshold: int = 3, cooldown_s: float = 30.0) -> None:
        self.threshold, self.cooldown = threshold, cooldown_s
        self.failures: dict[str, int] = {}
        self.opened_at: dict[str, float] = {}

    def is_open(self, server: str) -> bool:
        t = self.opened_at.get(server)
        if t is None:
            return False
        if time.monotonic() - t > self.cooldown:   # half-open: let one call through
            self.opened_at.pop(server, None)
            return False
        return True

    def record(self, server: str, ok: bool) -> None:
        if ok:
            self.failures[server] = 0
            return
        self.failures[server] = self.failures.get(server, 0) + 1
        if self.failures[server] >= self.threshold:
            self.opened_at[server] = time.monotonic()


class MCPHttpTransport:  # pragma: no cover - requires an external MCP server
    _ids = itertools.count(1)

    def __init__(self) -> None:
        self.client = httpx.AsyncClient(timeout=30)
        self.sessions: dict[str, str] = {}

    async def call(self, server: str, tool: str, args: dict[str, Any], credential: str | None) -> ToolResult:
        url = server.replace("mcp+http://", "http://")
        headers = {"Accept": "application/json, text/event-stream"}
        if credential:
            headers["Authorization"] = f"Bearer {credential}"
        if url not in self.sessions:
            r = await self.client.post(url, headers=headers, json={
                "jsonrpc": "2.0", "id": next(self._ids), "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "aria-gateway", "version": _s.version}}})
            r.raise_for_status()
            self.sessions[url] = r.headers.get("mcp-session-id", "")
        if self.sessions[url]:
            headers["mcp-session-id"] = self.sessions[url]
        r = await self.client.post(url, headers=headers, json={
            "jsonrpc": "2.0", "id": next(self._ids), "method": "tools/call",
            "params": {"name": tool, "arguments": args}})
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise ToolError(body["error"].get("message", "MCP error"))
        res = body["result"]
        text = " ".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        if res.get("isError"):
            raise ToolError(text or "tool error")
        return ToolResult(summary=text[:200], data=res.get("structuredContent") or {"text": text})


class Vault:
    """Secrets are injected by the gateway at call time and never enter a prompt, log or trace (§10.3). In
    production this reads short-lived, task-bound delegation tokens from the secrets vault."""

    def credential_for(self, user_id: str, server: str) -> str | None:
        return None


@dataclass
class Outcome:
    call_id: str
    tool: str
    status: str                      # ok | failed | blocked | awaiting_approval
    summary: str
    ms: float = 0.0
    decision: policy.Decision | None = None
    result: ToolResult | None = None
    approval_id: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    risk_tier: int = 0
    verified: str = "yes"            # yes | no | unknown — did the effect actually happen?
    choices: list[dict] | None = None   # ambiguity: options the user should pick from

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class ToolGateway:
    def __init__(self) -> None:
        self.breaker = CircuitBreaker()
        self.mcp: MCPHttpTransport | None = None  # created lazily on first remote call
        self.vault = Vault()

    # ------------------------------------------------------------------ propose → decide → execute
    async def invoke(self, tool: str, args: dict[str, Any], ctx: ToolContext, *, user_scopes: list[str],
                     emit: Emit, steps_used: int = 0, tainted: set[str] | None = None,
                     task_scopes: list[str] | None = None, agent: str = "conversation",
                     trace=None) -> Outcome:
        m = registry.get(tool)
        name = m.name if m else tool
        call_id = new_id("tc")
        st = registry.state(name) if m else None
        t0 = time.perf_counter()
        decision = policy.evaluate(m, args, user_id=ctx.user_id, user_scopes=user_scopes,
                                   enabled=bool(st.enabled) if st else False,
                                   always_confirm=bool(st.always_confirm) if st else False,
                                   steps_used=steps_used, step_budget=_s.step_budget, tainted=tainted or set(),
                                   task_scopes=task_scopes)
        if m and decision.action != "deny" and m.server in {"local://web", "local://host"}:
            from .. import preferences
            prefs = preferences.get(ctx.user_id)
            if m.server == "local://web" and not prefs["allowWeb"]:
                decision = policy.Decision("deny", "user_disabled_web", "web access is turned off in Settings → Privacy.")
            elif m.server == "local://host" and not prefs["allowHostActions"]:
                decision = policy.Decision("deny", "user_disabled_host",
                                           "opening apps and websites is turned off in Settings → Privacy.")
        if m and decision.action != "deny" and self.breaker.is_open(breaker_key(m)):
            decision = policy.Decision("deny", "circuit_open",
                                       f"{policy.tool_label(m.name)} isn't responding right now — try again in half a minute.")
        policy_ms = round((time.perf_counter() - t0) * 1000, 2)
        if trace is not None:
            trace.add("policy.evaluate", trace.now_ms() - policy_ms, policy_ms, tool=name,
                      risk_tier=m.risk_tier if m else None, decision=decision.action, rule_id=decision.rule_id)
        tier = m.risk_tier if m else 3
        redact = m.redact if m else []
        logged_args = policy.redact_args(args, redact)
        await emit({"t": "tool.start", "callId": call_id, "tool": name, "args": logged_args, "riskTier": tier,
                    "human": policy.human_args(args, redact)})

        if decision.action == "deny":
            self._record(call_id, ctx, name, logged_args, tier, "blocked", decision.reason, None, 0.0)
            audit.write(actor=ctx.user_id, agent=agent, tool=name, args=logged_args, decision="deny",
                        rule_id=decision.rule_id, ok=False, result_summary=decision.reason, trace_id=ctx.turn_id or "")
            await emit({"t": "tool.end", "callId": call_id, "ok": False, "summary": f"blocked by policy — {decision.reason}",
                        "ms": 0})
            if decision.rule_id == "tainted_argument":
                await emit({"t": "security", "kind": "policy_block", "detail": decision.reason})
            return Outcome(call_id, name, "blocked", decision.reason, decision=decision, args=args, risk_tier=tier)

        if decision.action == "confirm":
            appr = Approval(id=new_id("ap"), session_id=ctx.session_id, turn_id=ctx.turn_id, task_id=ctx.task_id,
                            user_id=ctx.user_id, call_id=call_id, tool=name, args=args, risk_tier=tier,
                            effect=policy.effect_text(name, args), reversible=m.reversible,
                            expires_at=utcnow() + timedelta(seconds=_s.approval_ttl_s))
            with db() as s:
                s.add(appr)
            self._record(call_id, ctx, name, logged_args, tier, "awaiting_approval", appr.effect, None, None)
            audit.write(actor=ctx.user_id, agent=agent, tool=name, args=logged_args, decision="confirm",
                        rule_id=decision.rule_id, result_summary=appr.effect, trace_id=ctx.turn_id or "")
            await emit({"t": "tool.end", "callId": call_id, "ok": True, "summary": "awaiting your confirmation", "ms": 0})
            payload = policy.redact_args(args, [])
            if name == "files.patch":   # show the exact change on the approval card
                try:
                    from .servers import codeedit
                    diff = codeedit.compute_diff(args.get("path", ""), args, ctx)
                    if diff:
                        payload = {**payload, "diff": diff}
                except Exception:  # pragma: no cover - a preview must never block the approval
                    log.debug("files.patch preview failed", exc_info=True)
            await emit({"t": "approval", "approvalId": appr.id, "effect": appr.effect,
                        "payload": payload, "reversible": m.reversible,
                        "expiresAt": iso(appr.expires_at), "tool": name, "riskTier": tier,
                        "uiOnly": decision.ui_only})
            return Outcome(call_id, name, "awaiting_approval", appr.effect, decision=decision,
                           approval_id=appr.id, args=args, risk_tier=tier)

        return await self._execute(call_id, m, args, ctx, emit=emit, agent=agent, approved_by=None,
                                   decision=decision, record_new=True, trace=trace)

    async def execute_approved(self, approval: Approval, ctx: ToolContext, emit: Emit, approved_by: str,
                               agent: str = "conversation") -> Outcome:
        m = registry.get(approval.tool)
        if m is None:
            return Outcome(approval.call_id, approval.tool, "failed", "tool no longer registered")
        await emit({"t": "tool.start", "callId": approval.call_id, "tool": m.name,
                    "args": policy.redact_args(approval.args, m.redact), "riskTier": m.risk_tier,
                    "human": policy.human_args(approval.args, m.redact)})
        return await self._execute(approval.call_id, m, approval.args, ctx, emit=emit, agent=agent,
                                   approved_by=approved_by, decision=policy.Decision("allow", "approved", "approved"),
                                   record_new=False)

    async def _execute(self, call_id: str, m: Manifest, args: dict[str, Any], ctx: ToolContext, *, emit: Emit,
                       agent: str, approved_by: str | None, decision: policy.Decision, record_new: bool,
                       trace=None) -> Outcome:
        logged_args = policy.redact_args(args, m.redact)
        if record_new:
            self._record(call_id, ctx, m.name, logged_args, m.risk_tier, "running", "", None, None)
        t0 = time.perf_counter()
        start_ms = trace.now_ms() if trace is not None else 0.0
        ok, result, err = True, None, ""
        infra_fault = False   # only timeouts and crashes say the *server* is unhealthy; a ToolError is an answer
        try:
            timeout = max(m.latency_hint_ms / 1000 * 10, 5.0)
            if m.server.startswith("local://"):
                handler = HANDLERS.get(m.name)
                if handler is None:
                    raise ToolError("no handler registered")
                result = await asyncio.wait_for(handler(args, ctx), timeout=timeout)
            else:  # pragma: no cover
                if self.mcp is None:
                    self.mcp = MCPHttpTransport()
                result = await asyncio.wait_for(
                    self.mcp.call(m.server, m.name, args, self.vault.credential_for(ctx.user_id, m.server)), timeout)
        except asyncio.TimeoutError:
            ok, err, infra_fault = False, f"{policy.tool_label(m.name)} took too long to respond", True
        except ToolError as e:
            ok, err = False, str(e)
        except Exception as e:  # a broken connector must not break the turn
            log.exception("tool %s crashed", m.name)
            ok, err, infra_fault = False, f"{policy.tool_label(m.name)} hit an internal error ({type(e).__name__})", True
        ms = round((time.perf_counter() - t0) * 1000, 1)
        # "I couldn't find a place called X" is the tool working correctly; counting it would let three unlucky
        # lookups switch off every web tool for 30 s. In-process servers are keyed per tool (one flaky upstream
        # such as YouTube must not take weather down with it).
        if ok or infra_fault:
            self.breaker.record(breaker_key(m), ok)
        if trace is not None:
            trace.add("tool.invoke", start_ms, ms, server=m.server, tool=m.name, ok=ok)
        summary = result.summary if ok and result else err
        undo_until = utcnow() + timedelta(seconds=_s.undo_window_s) if ok and m.risk_tier == 1 and m.compensate else None
        with db() as s:
            tc = s.get(ToolCall, call_id)
            if tc:
                tc.status, tc.summary, tc.ms = ("ok" if ok else "failed"), summary, ms
                tc.result = {"data": result.data, "compensation": result.compensation} if ok and result else {"error": err}
                tc.undo_until = undo_until
            stt = s.get(SkillState, m.name)
            if stt:
                stt.calls += 1
                stt.failures += 0 if ok else 1
        audit.write(actor=ctx.user_id, agent=agent, tool=m.name, args=logged_args, decision=decision.action,
                    rule_id=decision.rule_id, approved_by=approved_by, ok=ok, result_summary=summary,
                    trace_id=ctx.turn_id or ctx.task_id or "")
        end_summary = summary + (f" · undo for {_s.undo_window_s}s" if undo_until else "")
        verified, choices = "yes", None
        if ok and result is not None:
            from ..orchestration.turn import outcome_verification   # lazy: turn imports this module
            verified, choices = outcome_verification(result, result.data if isinstance(result.data, dict) else {})
        await emit({"t": "tool.end", "callId": call_id, "ok": ok, "summary": end_summary, "ms": ms,
                    **({"verified": verified} if ok else {}), **({"choices": choices} if choices else {})})
        if ok and result:
            for sec in result.security:
                await emit({"t": "security", **sec})
        return Outcome(call_id, m.name, "ok" if ok else "failed", summary, ms, decision, result, args=args,
                       risk_tier=m.risk_tier, verified=verified, choices=choices)

    async def undo(self, call_id: str, ctx: ToolContext, user_scopes: list[str], emit: Emit) -> Outcome | None:
        with db() as s:
            tc = s.get(ToolCall, call_id)
        if not tc or tc.user_id != ctx.user_id or tc.status != "ok" or not tc.undo_until:
            return None
        if as_utc(tc.undo_until) < utcnow():
            return None
        m = registry.get(tc.tool)
        comp = (tc.result or {}).get("compensation")
        if not m or not m.compensate or comp is None:
            return None
        out = await self.invoke(m.compensate, comp, ctx, user_scopes=user_scopes, emit=emit, agent="undo")
        if out.ok:
            with db() as s:
                row = s.get(ToolCall, call_id)
                row.status, row.undo_until = "undone", None
        return out

    @staticmethod
    def _record(call_id: str, ctx: ToolContext, tool: str, args: dict, tier: int, status: str, summary: str,
                result: Any, ms: float | None) -> None:
        with db() as s:
            s.add(ToolCall(id=call_id, session_id=ctx.session_id, turn_id=ctx.turn_id, task_id=ctx.task_id,
                           user_id=ctx.user_id, tool=tool, args=args, risk_tier=tier, status=status,
                           summary=summary, result=result, ms=ms))


def breaker_key(m: Manifest) -> str:
    """Remote MCP servers share fate, so they trip as one; in-process servers wrap many independent upstreams."""
    return f"{m.server}#{m.name}" if m.server.startswith("local://") else m.server


def activity_dict(tc: ToolCall) -> dict[str, Any]:
    return {"callId": tc.id, "tool": tc.tool, "summary": tc.summary, "riskTier": tc.risk_tier, "status": tc.status,
            "ts": iso(tc.created_at), "ms": tc.ms, "turnId": tc.turn_id, "taskId": tc.task_id,
            "undoable": bool(tc.undo_until and as_utc(tc.undo_until) > utcnow())}


gateway = ToolGateway()
