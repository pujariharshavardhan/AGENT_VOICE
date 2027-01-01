"""Provider failover ladder.

The remote brain can fail in ways that have nothing to do with the user's request: a rate limit, an overloaded
model, a retired model id, a revoked key. Instead of answering "Something went wrong", the turn walks down an
ordered ladder of rungs until one of them produces a reply:

    Claude (primary model) → Claude (fast model) → OpenAI-compatible server (if configured) → local engine

Each failure is classified and the failing rung is *rested* for a class-specific cooldown, so the next turn does
not waste a round trip on a rung that is known to be down:

    quota        429 / rate limit                         5 minutes
    unavailable  529 / overloaded / 503 / timeout / connect  60 s, doubling per repeat, capped at 10 minutes
    gone         404 / model not found                    6 hours
    auth         401 / 403                                until the credentials for that rung change

Failover only happens *before the first chunk* of a reply. Once anything has been streamed (and possibly spoken)
the error is re-raised — replaying the answer from another model would repeat or contradict what was said.

The cooldown table is module-level so the turn ladder and the one-shot helper (cognition/oneshot.py) share it."""
from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

from .providers.base import GenChunk, GenContext

# backup brain when the primary LLM fails (override with ARIA_GEMINI_LLM_MODEL)
GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"

log = logging.getLogger("aria.ladder")

# ------------------------------------------------------------------------------------------ classification
QUOTA, UNAVAILABLE, GONE, AUTH, OTHER = "quota", "unavailable", "gone", "auth", "other"

QUOTA_REST_S = 5 * 60
UNAVAILABLE_BASE_S = 60
UNAVAILABLE_MAX_S = 10 * 60
GONE_REST_S = 6 * 60 * 60

_UNAVAILABLE_CODES = {500, 502, 503, 504, 529}


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "status"):
        v = getattr(exc, attr, None)
        if isinstance(v, int):
            return v
    resp = getattr(exc, "response", None)
    v = getattr(resp, "status_code", None)
    return v if isinstance(v, int) else None


def classify(exc: BaseException) -> str:
    """Map a provider error to quota | unavailable | gone | auth | other."""
    names = {c.__name__ for c in type(exc).__mro__}
    if "RateLimitError" in names:
        return QUOTA
    code = _status_of(exc)
    if code == 429:
        return QUOTA
    if code in (401, 403) or names & {"AuthenticationError", "PermissionDeniedError"}:
        return AUTH
    if code == 404 or "NotFoundError" in names:
        return GONE
    if code in _UNAVAILABLE_CODES or names & {"OverloadedError", "InternalServerError", "ServiceUnavailableError"}:
        return UNAVAILABLE
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)) or names & {
            "APITimeoutError", "APIConnectionError", "TimeoutException", "ConnectError", "ConnectTimeout",
            "ReadTimeout", "PoolTimeout", "RemoteProtocolError", "NetworkError"}:
        return UNAVAILABLE
    msg = str(exc).lower()
    if "model_not_found" in msg or "not_found_error" in msg or "model not found" in msg:
        return GONE
    if "overloaded" in msg:
        return UNAVAILABLE
    if "rate limit" in msg or "rate_limit" in msg or "quota" in msg:
        return QUOTA
    if "timed out" in msg or "timeout" in msg:
        return UNAVAILABLE
    return OTHER


# ------------------------------------------------------------------------------------------ cooldowns
def _clock() -> float:            # tests freeze this
    return time.monotonic()


@dataclass
class _Rest:
    until: float
    cls: str
    strikes: int = 1
    sig: str = ""                 # auth: the credential signature the failure was seen with


_cooldowns: dict[str, _Rest] = {}


def rest(rung_id: str, cls: str, *, sig: str = "") -> float:
    """Rest a rung after a failure of class `cls`. Returns the seconds it will rest (inf for auth)."""
    now = _clock()
    prev = _cooldowns.get(rung_id)
    if cls == QUOTA:
        secs = float(QUOTA_REST_S)
    elif cls == UNAVAILABLE:
        strikes = prev.strikes + 1 if prev and prev.cls == UNAVAILABLE else 1
        secs = float(min(UNAVAILABLE_BASE_S * 2 ** (strikes - 1), UNAVAILABLE_MAX_S))
        _cooldowns[rung_id] = _Rest(now + secs, cls, strikes, sig)
        return secs
    elif cls == GONE:
        secs = float(GONE_REST_S)
    elif cls == AUTH:
        secs = math.inf
    else:
        return 0.0                # unknown errors fail over but do not rest the rung
    _cooldowns[rung_id] = _Rest(now + secs, cls, 1, sig)
    return secs


def resting_for(rung_id: str, *, sig: str = "") -> float | None:
    """Seconds left on the rung's rest; None when it is available. inf = until settings change."""
    r = _cooldowns.get(rung_id)
    if r is None:
        return None
    if r.cls == AUTH:
        if r.sig != sig:          # credentials changed since the failure → try again
            _cooldowns.pop(rung_id, None)
            return None
        return math.inf
    left = r.until - _clock()
    if left <= 0:
        return None               # keep the record: a repeat "unavailable" keeps doubling
    return left


def rest_reason(rung_id: str) -> str | None:
    r = _cooldowns.get(rung_id)
    return r.cls if r else None


def mark_ok(rung_id: str) -> None:
    _cooldowns.pop(rung_id, None)


def reset_cooldowns() -> None:
    _cooldowns.clear()


def signature(*parts: str) -> str:
    """A non-reversible fingerprint of a rung's credentials/endpoint (never store the key itself)."""
    return hashlib.sha256("\x1f".join(p or "" for p in parts).encode()).hexdigest()[:16]


# ------------------------------------------------------------------------------------------ the ladder
@dataclass
class Rung:
    id: str                                   # e.g. "anthropic:primary"
    provider: Any                             # an LLMProvider
    model: str | None = None                  # None → use the model the caller asked for
    kind: str = "remote"                      # remote | local
    sig: str = ""
    effective: Callable[[str, GenContext], str] | None = field(default=None, repr=False)

    def model_for(self, requested: str) -> str:
        return self.model or requested

    def effective_model(self, requested: str, ctx: GenContext) -> str:
        m = self.model_for(requested)
        return self.effective(m, ctx) if self.effective else m


# background callers that must never receive rule-engine output dressed up as an LLM answer
# (memory: the note-taker would store rule-engine chit-chat as facts; workspace-brief: it would cache a fake brief)
NO_LOCAL_CALLERS = {"checkin", "research", "memory", "workspace-brief"}

_last_failover: contextvars.ContextVar[dict | None] = contextvars.ContextVar("aria_last_failover", default=None)
_last_rung: contextvars.ContextVar[str | None] = contextvars.ContextVar("aria_last_rung", default=None)
_current: "FailoverProvider | None" = None


class NoRungAvailable(RuntimeError):
    pass


class FailoverProvider:
    """An LLMProvider that walks an ordered list of rungs. Concurrency-safe: per-turn results (last_failover,
    last_rung) live in context variables, so two turns streaming at once never see each other's failover."""

    def __init__(self, rungs: list[Rung]) -> None:
        if not rungs:
            raise ValueError("FailoverProvider needs at least one rung")
        self.rungs = rungs
        self.name = getattr(rungs[0].provider, "name", "remote")
        global _current
        _current = self

    # -- per-turn introspection
    @property
    def last_failover(self) -> dict | None:
        return _last_failover.get()

    @property
    def last_rung(self) -> str | None:
        return _last_rung.get()

    def failover_event(self) -> dict | None:
        """The session event the turn should emit when this turn was answered by a lower rung."""
        fo = self.last_failover
        if not fo:
            return None
        return {"t": "error", "code": "inference_failover", "recoverable": True,
                "message": fo["message"], "from": fo["from"], "to": fo.get("to"), "reason": fo["reason"]}

    # -- LLMProvider
    async def health(self) -> bool:
        """True when at least one remote rung is not resting and reports healthy (the local rung does not count —
        the portfolio already falls back to it, and says so)."""
        for r in self.rungs:
            if r.kind == "local" or resting_for(r.id, sig=r.sig) is not None:
                continue
            try:
                if await r.provider.health():
                    return True
            except Exception:
                continue
        return False

    async def stream(self, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                     ctx: GenContext) -> AsyncIterator[GenChunk]:
        _last_failover.set(None)
        _last_rung.set(None)
        tried: set[str] = set()
        first_failure: dict | None = None
        last_exc: BaseException | None = None
        for rung in self.rungs:
            if rung.kind == "local" and ctx.user_id in NO_LOCAL_CALLERS:
                continue
            if resting_for(rung.id, sig=rung.sig) is not None:
                continue
            eff = rung.effective_model(model, ctx)
            if rung.kind != "local" and eff in tried:     # same model already failed this call (voice → fast)
                continue
            tried.add(eff)
            yielded = False
            try:
                async for chunk in rung.provider.stream(model=rung.model_for(model), messages=messages,
                                                        tools=tools, ctx=ctx):
                    yielded = True
                    yield chunk
            except Exception as e:
                cls = classify(e)
                secs = rest(rung.id, cls, sig=rung.sig) if rung.kind != "local" else 0.0
                log.warning("ladder: rung %s failed (%s: %s); rested %ss", rung.id, cls, type(e).__name__,
                            "until settings change" if math.isinf(secs) else round(secs))
                if yielded:
                    raise                     # part of the answer is already out — never replay it elsewhere
                last_exc = e
                if first_failure is None:
                    first_failure = {"from": rung.id, "reason": cls, "error": type(e).__name__}
                continue
            mark_ok(rung.id)
            _last_rung.set(rung.id)
            if first_failure is not None:
                fo = {**first_failure, "to": rung.id, "model": rung.model_for(model),
                      "message": _failover_message(first_failure["reason"], rung)}
                _last_failover.set(fo)
            return
        if first_failure is not None:
            _last_failover.set({**first_failure, "to": None, "message": "Every model on the ladder failed."})
        if last_exc is not None:
            raise last_exc
        raise NoRungAvailable("every inference rung is resting")

    # -- status
    def ladder_status(self) -> list[dict[str, Any]]:
        out = []
        for r in self.rungs:
            left = resting_for(r.id, sig=r.sig) if r.kind != "local" else None
            out.append({"id": r.id, "model": r.model or "(default)", "kind": r.kind,
                        "state": "ok" if left is None else "resting",
                        "restingFor": None if left is None or math.isinf(left) else int(math.ceil(left)),
                        "reason": None if left is None else rest_reason(r.id)})
        return out


_WHY = {QUOTA: "hit its rate limit", UNAVAILABLE: "is overloaded or unreachable", GONE: "model is unavailable",
        AUTH: "rejected the API key", OTHER: "failed"}


def _failover_message(reason: str, to: Rung) -> str:
    target = "the local engine" if to.kind == "local" else (to.model or to.id)
    return f"Main model {_WHY.get(reason, 'failed')} — answered with {target} instead."


def ladder_status(provider: FailoverProvider | None = None) -> list[dict[str, Any]]:
    p = provider or _current
    return p.ladder_status() if p is not None else []


# ------------------------------------------------------------------------------------------ building rungs
def _openai_fallback_settings(s: Any) -> dict | None:
    """An OpenAI-compatible endpoint usable as a fallback rung, or None when not configured."""
    custom = getattr(s, "llm_api_key", "") or ""
    custom = "" if custom == "not-needed" else custom
    key = custom or getattr(s, "openai_api_key", "") or ""
    base = (getattr(s, "llm_base_url", "") if custom else getattr(s, "openai_base_url", "")) or ""
    model = getattr(s, "llm_fallback_model", "") or ""
    if not model:
        t1 = getattr(s, "model_t1", "") or ""
        fast = getattr(s, "llm_fast_model", "") or ""
        model = t1 if t1 and not t1.startswith("aria-local") else fast if fast and not fast.startswith("claude-") else ""
    if not (key and base and model):
        return None
    return {"base_url": base, "key": key, "model": model}


def build_rungs(s: Any, primary: Any, primary_kind: str, primary_model: str, local: Any) -> list[Rung]:
    """Rungs for the portfolio: the configured remote first, then `settings.llm_fallbacks` in order."""
    rungs: list[Rung] = []
    if primary_kind == "anthropic":
        sig = signature(getattr(s, "anthropic_api_key", "") or "")

        def eff(m: str, ctx: GenContext, p=primary) -> str:
            return p.fast_model if ctx.modality == "voice" and getattr(p, "fast_model", "") else m

        rungs.append(Rung("anthropic:primary", primary, None, sig=sig, effective=eff))
        fast_model = getattr(s, "llm_fast_model", "") or ""
        fast_model = fast_model if fast_model.startswith("claude-") else "claude-haiku-5-5"
        fast = copy.copy(primary)            # shares the SDK client and the tool-replay cache
        fast.fast_model = ""                 # this rung always uses its own model
        rungs.append(Rung("anthropic:fast", fast, fast_model, sig=sig))
    elif primary_kind == "openai":
        rungs.append(Rung("openai-compatible", primary, None,
                          sig=signature(getattr(primary, "base_url", ""), primary_model),
                          effective=lambda m, ctx, p=primary: p.fast_model if ctx.modality == "voice"
                          and getattr(p, "fast_model", "") else m))
    for name in [x.strip().lower() for x in str(getattr(s, "llm_fallbacks", "local") or "").split(",") if x.strip()]:
        if name in {"openai-compatible", "openai"} and primary_kind != "openai":
            cfg = _openai_fallback_settings(s)
            if cfg:
                from .providers.openai_compat import OpenAICompatProvider
                prov = OpenAICompatProvider(cfg["base_url"], cfg["key"], getattr(s, "llm_timeout_s", 60.0))
                rungs.append(Rung("openai-compatible", prov, cfg["model"], sig=signature(cfg["base_url"], cfg["key"])))
        elif name in {"anthropic", "claude"} and primary_kind != "anthropic" and getattr(s, "anthropic_api_key", ""):
            try:
                from .providers.claude import ClaudeProvider
                prov = ClaudeProvider(getattr(s, "llm_timeout_s", 60.0), api_key=s.anthropic_api_key)
                rungs.append(Rung("anthropic:fallback", prov, "claude-sonnet-5-5",
                                  sig=signature(s.anthropic_api_key)))
            except Exception:
                pass
        elif name == "gemini" and primary_kind != "gemini":
            # Gemini through its OpenAI-compatible endpoint, with the Gemini key ARIA already has for voice.
            # Keeps a real brain (every tool, any request) answering when Claude is down or its key is rejected.
            from ..web import grounded
            gkey = grounded.key()
            if gkey and not any(r.id == "gemini" for r in rungs):
                import os

                from .providers.openai_compat import OpenAICompatProvider
                base = "https://generativelanguage.googleapis.com/v1beta/openai"
                model = os.environ.get("ARIA_GEMINI_LLM_MODEL", GEMINI_FALLBACK_MODEL)
                prov = OpenAICompatProvider(base, gkey, getattr(s, "llm_timeout_s", 60.0))
                rungs.append(Rung("gemini", prov, model, sig=signature(base, gkey)))
        elif name == "local" and local is not None and not any(r.kind == "local" for r in rungs):
            rungs.append(Rung("local", local, "aria-local-fallback", kind="local"))
    return rungs
