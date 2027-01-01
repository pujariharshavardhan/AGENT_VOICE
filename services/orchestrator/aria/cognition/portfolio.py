"""The model portfolio (§4.1): T0 reflex · T1 conversational · T2 reasoning · T3 deep (never on the voice path).

Providers, chosen by ARIA_LLM_PROVIDER:
  local      built-in deterministic engine + open-web research pipeline (no GPU, no keys)
  openai     any OpenAI-compatible server inside the perimeter (vLLM, Ollama, LM Studio)
  anthropic  Claude via the official SDK (needs ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN)
  auto       anthropic if credentials are present, else local   ← default

Hybrid routing: the local engine keeps the fast, deterministic paths (calendar, approvals, timers, device control)
even when a remote brain is configured — the remote model is used for open-ended turns, where its knowledge
actually matters. If the remote pool is unreachable the portfolio degrades to local and says so (§2.4).

The remote provider is wrapped in a FailoverProvider (cognition/ladder.py): a rate-limited or overloaded model falls
over to the next rung (fast model → OpenAI-compatible → local) before the first token, and the failed rung rests."""
from __future__ import annotations

import time

from ..config import Settings
from .providers.local import LocalEngine
from .providers.openai_compat import OpenAICompatProvider


class Portfolio:
    def __init__(self, s: Settings) -> None:
        self.s = s
        self.local = LocalEngine()
        self.remote = None
        self.kind = "local"
        self.remote_model = ""
        from ..providers import llm as resolve_llm
        choice = resolve_llm(s)
        if choice["provider"] == "anthropic" and choice["configured"]:
            from .providers.claude import ClaudeProvider
            try:
                self.remote, self.kind = ClaudeProvider(s.llm_timeout_s, api_key=s.anthropic_api_key,
                                                             fast_model=s.llm_fast_model), "anthropic"
                self.remote_model = choice["model"]
            except Exception:              # SDK missing → stay local
                self.remote = None
        elif choice["provider"] == "openai-compatible" and choice["configured"]:
            self.remote, self.kind = OpenAICompatProvider(choice["base_url"], choice.get("key") or "not-needed",
                                                          s.llm_timeout_s, fast_model=s.llm_fast_model,
                                                          reasoning_effort=s.llm_reasoning_effort), "openai"
            self.remote_model = choice["model"]
        if self.remote is not None:
            try:
                from .ladder import FailoverProvider, build_rungs
                rungs = build_rungs(s, self.remote, self.kind, self.remote_model, self.local)
                if rungs:
                    self.remote = FailoverProvider(rungs)
            except Exception:              # never let the ladder stop the brain from loading
                pass
        self._health: tuple[float, bool] = (0.0, False)

    def models(self) -> dict[str, str]:
        if self.kind in {"anthropic", "openai"} and self.remote_model:
            return {"T0": self.remote_model, "T1": self.remote_model, "T2": self.remote_model, "T3": self.remote_model}
        return {"T0": self.s.model_t0, "T1": self.s.model_t1, "T2": self.s.model_t2, "T3": self.s.model_t3}

    async def remote_ok(self) -> bool:
        if self.remote is None:
            return False
        ts, ok = self._health
        if time.monotonic() - ts > 10:
            ok = await self.remote.health()
            self._health = (time.monotonic(), ok)
        return ok

    async def pick(self, tier: str, prefer_local: bool = False):
        """Returns (provider, model_name, degraded)."""
        tier = "T2" if tier == "T3" else tier          # T3 is asynchronous only, never on the voice path
        if self.remote is not None and not prefer_local:
            if await self.remote_ok():
                return self.remote, self.models()["T1" if tier == "T0" else tier], False
            return self.local, "aria-local-fallback", True
        return self.local, ("aria-local-" + {"T0": "reflex", "T1": "conversational", "T2": "reasoning"}[tier]
                            if self.kind != "local" else self.models()[tier]), False

    async def status(self) -> dict:
        reachable = True if self.remote is None else await self.remote_ok()
        label = {"local": "local engine + web research (no LLM key configured)",
                 "openai": f"{self.remote_model} (OpenAI-compatible API)",
                 "anthropic": f"{self.remote_model} (Anthropic API)"}[self.kind]
        ladder = self.remote.ladder_status() if hasattr(self.remote, "ladder_status") else \
            [{"id": "local", "model": "aria-local", "kind": "local", "state": "ok", "restingFor": None, "reason": None}]
        return {"provider": label, "kind": self.kind, "reachable": reachable, "models": self.models(),
                "ladder": ladder}
