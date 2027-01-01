"""One-shot LLM helper: a single short prompt in, text (or JSON) out — for classifiers, titles, intent checks,
fact extraction and other side calls that must not stall the voice path.

    await oneshot.text("Summarise this in five words: …", tier="fast")
    await oneshot.as_json("Return {\\"intent\\": …} for: …", default={"intent": "unknown"})

Each tier has an ordered list of rungs; a rung that errors or exceeds its time slice is skipped and rested in the
same cooldown table the turn ladder uses (cognition/ladder.py), so a model that is rate limited for the main turn is
not hammered by side calls either. Every call records a trace span (into the caller's TurnTrace when one is passed,
and always into a small in-memory ring for diagnostics)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal

from . import ladder
from .providers.think_filter import strip_reasoning

log = logging.getLogger("aria.oneshot")

Tier = Literal["fast", "smart"]
CallFn = Callable[[str, str, int, float], Awaitable[str]]     # (prompt, system, max_tokens, timeout_s) → text

FAST_CLAUDE = "claude-haiku-5-5"
SMART_CLAUDE = "claude-sonnet-5-5"


class OneShotUnavailable(RuntimeError):
    """No rung produced an answer."""


@dataclass
class OneShotRung:
    id: str                      # shares cooldowns with the turn ladder when the ids match
    model: str
    call: CallFn
    sig: str = ""


# recent spans for diagnostics (and for tests)
recent_spans: deque[dict[str, Any]] = deque(maxlen=50)


# ------------------------------------------------------------------------------------------ concrete rungs
_anthropic_clients: dict[str, Any] = {}       # keyed by credential signature, so a new key gets a new client


def _claude_call(model: str, api_key: str) -> CallFn:
    async def call(prompt: str, system: str, max_tokens: int, timeout_s: float) -> str:
        import anthropic
        ck = ladder.signature(api_key)
        if ck not in _anthropic_clients:
            _anthropic_clients[ck] = anthropic.AsyncAnthropic(api_key=api_key or None, max_retries=0)
        client = _anthropic_clients[ck]
        params: dict[str, Any] = dict(model=model, max_tokens=max_tokens,
                                      messages=[{"role": "user", "content": prompt}],
                                      output_config={"effort": "low"})
        if system:
            params["system"] = system
        if model.startswith("claude-haiku-"):
            params["thinking"] = {"type": "disabled"}     # quick classifier-style calls; Sonnet keeps adaptive
        m = await client.with_options(timeout=timeout_s).messages.create(**params)
        if m.stop_reason == "refusal":
            return ""
        return "".join(getattr(b, "text", "") for b in m.content if getattr(b, "type", "") == "text")
    return call


_http: Any = None


def _openai_call(base_url: str, key: str, model: str) -> CallFn:
    async def call(prompt: str, system: str, max_tokens: int, timeout_s: float) -> str:
        global _http
        import httpx
        from .providers.openai_compat import InferenceHTTPError
        if _http is None:
            _http = httpx.AsyncClient()
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        r = await _http.post(f"{base_url.rstrip('/')}/chat/completions", timeout=timeout_s,
                             headers={"Authorization": f"Bearer {key}"},
                             json={"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": 0.2})
        if r.status_code >= 400:
            raise InferenceHTTPError(r.status_code, r.text[:200])
        return r.json()["choices"][0]["message"].get("content") or ""
    return call


def default_rungs(tier: Tier = "fast", s: Any = None) -> list[OneShotRung]:
    """Rungs from settings. Ids match the turn ladder (anthropic:primary / anthropic:fast / openai-compatible)."""
    if s is None:
        from ..config import get_settings
        s = get_settings()
    rungs: list[OneShotRung] = []
    key = getattr(s, "anthropic_api_key", "") or ""
    if key:
        sig = ladder.signature(key)
        fast_model = getattr(s, "llm_fast_model", "") or ""
        fast_model = fast_model if fast_model.startswith("claude-haiku-") else FAST_CLAUDE
        primary = getattr(s, "llm_model", "") or ""
        primary = primary if primary.startswith(("claude-sonnet-", "claude-haiku-")) else SMART_CLAUDE
        fast = OneShotRung("anthropic:fast", fast_model, _claude_call(fast_model, key), sig)
        smart = OneShotRung("anthropic:primary", primary, _claude_call(primary, key), sig)
        rungs += [smart, fast] if tier == "smart" else [fast, smart]
    cfg = ladder._openai_fallback_settings(s)
    if cfg is None and getattr(s, "llm_provider", "") in {"openai", "auto"} and not key:
        # an OpenAI-compatible *primary* brain (e.g. Gemini's endpoint) also serves one-shot calls
        custom = getattr(s, "llm_api_key", "")
        model = (getattr(s, "llm_fast_model", "") if tier == "fast" else "") or getattr(s, "llm_model", "")
        if custom and custom != "not-needed" and model:
            cfg = {"base_url": getattr(s, "llm_base_url", ""), "key": custom, "model": model}
    if cfg:
        rungs.append(OneShotRung("openai-compatible", cfg["model"],
                                 _openai_call(cfg["base_url"], cfg["key"], cfg["model"]),
                                 ladder.signature(cfg["base_url"], cfg["key"])))
    return rungs


# ------------------------------------------------------------------------------------------ public API
def _private(rung_id: str) -> str:
    """Cooldown key for rests only one-shot calls should honour (client-side time-slice overruns)."""
    return f"oneshot:{rung_id}"


async def text(prompt: str, *, system: str = "", tier: Tier = "fast", timeout_s: float = 8.0,
               max_tokens: int = 400, total_s: float | None = None, trace: Any = None,
               rungs: list[OneShotRung] | None = None) -> str:
    """Ask once; returns the visible text (reasoning tags stripped). Each rung gets up to `timeout_s`, and the
    whole call is bounded by `total_s` (default 1.5 × timeout_s). Raises OneShotUnavailable when no rung answers."""
    rungs = default_rungs(tier) if rungs is None else rungs
    budget = total_s if total_s is not None else timeout_s * 1.5
    deadline = time.monotonic() + budget
    t0 = time.perf_counter()
    attempts: list[dict[str, Any]] = []
    answer: str | None = None
    used: OneShotRung | None = None
    for r in rungs:
        if ladder.resting_for(r.id, sig=r.sig) is not None or ladder.resting_for(_private(r.id)) is not None:
            attempts.append({"rung": r.id, "skipped": "resting"})
            continue
        left = deadline - time.monotonic()
        if left <= 0.05:
            break
        slice_s = min(timeout_s, left)
        try:
            raw = await asyncio.wait_for(r.call(prompt, system, max_tokens, slice_s), timeout=slice_s)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
                # our own (tight) time slice ran out: that says nothing about the model's health for a full turn,
                # so only one-shot calls skip it for a while; the turn ladder's shared rung is left alone
                cls = ladder.UNAVAILABLE
                ladder.rest(_private(r.id), cls)
            else:
                cls = ladder.classify(e)
                ladder.rest(r.id, cls, sig=r.sig)
            attempts.append({"rung": r.id, "error": cls})
            log.info("oneshot: %s failed (%s: %s)", r.id, cls, type(e).__name__)
            continue
        ladder.mark_ok(r.id)
        ladder.mark_ok(_private(r.id))
        answer, used = strip_reasoning(raw or "").strip(), r
        attempts.append({"rung": r.id, "ok": True})
        break
    span = {"name": "cognition.oneshot", "durationMs": round((time.perf_counter() - t0) * 1000, 2),
            "attrs": {"tier": tier, "rung": used.id if used else None, "model": used.model if used else None,
                      "attempts": attempts, "ok": answer is not None}}
    recent_spans.append(span)
    if trace is not None:
        try:
            start = trace.now_ms() - span["durationMs"]
            trace.add("cognition.oneshot", round(start, 2), span["durationMs"], **span["attrs"])
        except Exception:
            pass
    if answer is None:
        raise OneShotUnavailable("no one-shot model answered" + (f" ({attempts[-1]})" if attempts else ""))
    return answer


_FENCE = re.compile(r"```[a-zA-Z0-9_-]*\s*\n?(.*?)```", re.DOTALL)


def _balanced(s: str, start: int) -> str | None:
    """The balanced {...} or [...] starting at s[start], respecting JSON strings; None if it never closes."""
    pairs = {"{": "}", "[": "]"}
    stack: list[str] = []
    in_str = esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c in pairs:
            stack.append(pairs[c])
        elif c in "}]":
            if not stack or stack[-1] != c:
                return None
            stack.pop()
            if not stack:
                return s[start:i + 1]
    return None


def extract_json(raw: str) -> Any:
    """Parse JSON out of a model reply: strips reasoning blocks and code fences, then takes the first balanced
    object or array that parses. Raises ValueError when there is none."""
    s = strip_reasoning(raw or "").strip()
    candidates = [m.group(1) for m in _FENCE.finditer(s)] + [s]
    for c in candidates:
        c = c.strip()
        try:
            return json.loads(c)
        except (ValueError, TypeError):
            pass
        for i, ch in enumerate(c):
            if ch in "{[":
                blob = _balanced(c, i)
                if blob is None:
                    continue
                try:
                    return json.loads(blob)
                except ValueError:
                    continue
    raise ValueError("no JSON found in model reply")


async def as_json(prompt: str, *, default: Any = None, system: str = "", tier: Tier = "fast",
                  timeout_s: float = 8.0, max_tokens: int = 400, total_s: float | None = None, trace: Any = None,
                  rungs: list[OneShotRung] | None = None) -> Any:
    """Ask once and parse JSON from the reply. Any failure (no model, timeout, unparseable reply) → `default`."""
    try:
        raw = await text(prompt, system=system, tier=tier, timeout_s=timeout_s, max_tokens=max_tokens,
                         total_s=total_s, trace=trace, rungs=rungs)
    except OneShotUnavailable:
        return default
    try:
        return extract_json(raw)
    except ValueError:
        log.info("oneshot: reply was not JSON (%d chars)", len(raw))
        return default
