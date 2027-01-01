"""OpenAI-compatible LLM presets: one place that knows where each local server or hosted API lives.

Every entry speaks the `/v1/chat/completions` dialect, so ARIA drives all of them with the same
`OpenAICompatProvider`; a preset only saves the user from typing a base URL. Settings stores the chosen id as
`ARIA_LLM_PRESET` next to `ARIA_LLM_BASE_URL`, and `providers.llm()` resolves it back into a base URL here.

Fields:
  id                  stable identifier stored in `.env` (lowercase, no spaces)
  label               what the Settings picker shows
  base_url            the API root including the version segment (empty for "custom": the user types it)
  local               True when the server runs on this computer (no key, nothing leaves the machine)
  needs_key           whether the UI should ask for an API key
  default_model_hint  a sensible model id to suggest when none is set (a placeholder, not a promise)
  budget              suggested prompt-token budget for this kind of backend (small local models get less)
"""
from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

LOCAL_BUDGET = 8_000
HOSTED_BUDGET = 32_000

PRESETS: list[dict[str, Any]] = [
    # ---- runs on this computer -------------------------------------------------------------------------------
    {"id": "ollama", "label": "Ollama (local)", "base_url": "http://127.0.0.1:11434/v1", "local": True,
     "needs_key": False, "default_model_hint": "llama3.2", "budget": LOCAL_BUDGET},
    {"id": "lmstudio", "label": "LM Studio (local)", "base_url": "http://127.0.0.1:1234/v1", "local": True,
     "needs_key": False, "default_model_hint": "", "budget": LOCAL_BUDGET},
    {"id": "llamacpp", "label": "llama.cpp server (local)", "base_url": "http://127.0.0.1:8080/v1", "local": True,
     "needs_key": False, "default_model_hint": "", "budget": LOCAL_BUDGET},
    # vLLM's usual port is 8000, but that is where ARIA itself listens, so the preset points at 8001
    {"id": "vllm", "label": "vLLM (local)", "base_url": "http://127.0.0.1:8001/v1", "local": True,
     "needs_key": False, "default_model_hint": "", "budget": 16_000},
    {"id": "jan", "label": "Jan (local)", "base_url": "http://127.0.0.1:1337/v1", "local": True,
     "needs_key": False, "default_model_hint": "", "budget": LOCAL_BUDGET},
    # ---- hosted, OpenAI-compatible -----------------------------------------------------------------------------
    {"id": "groq", "label": "Groq", "base_url": "https://api.groq.com/openai/v1", "local": False,
     "needs_key": True, "default_model_hint": "llama-3.3-70b-versatile", "budget": HOSTED_BUDGET},
    {"id": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "local": False,
     "needs_key": True, "default_model_hint": "deepseek-chat", "budget": HOSTED_BUDGET},
    {"id": "mistral", "label": "Mistral", "base_url": "https://api.mistral.ai/v1", "local": False,
     "needs_key": True, "default_model_hint": "mistral-small-latest", "budget": HOSTED_BUDGET},
    {"id": "xai", "label": "xAI (Grok)", "base_url": "https://api.x.ai/v1", "local": False,
     "needs_key": True, "default_model_hint": "grok-3-mini", "budget": HOSTED_BUDGET},
    {"id": "openrouter", "label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "local": False,
     "needs_key": True, "default_model_hint": "openrouter/auto", "budget": HOSTED_BUDGET},
    {"id": "together", "label": "Together AI", "base_url": "https://api.together.xyz/v1", "local": False,
     "needs_key": True, "default_model_hint": "meta-llama/Llama-3.3-70B-Instruct-Turbo", "budget": HOSTED_BUDGET},
    {"id": "cerebras", "label": "Cerebras", "base_url": "https://api.cerebras.ai/v1", "local": False,
     "needs_key": True, "default_model_hint": "llama-3.3-70b", "budget": HOSTED_BUDGET},
    {"id": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "local": False,
     "needs_key": True, "default_model_hint": "gpt-4o-mini", "budget": HOSTED_BUDGET},
    {"id": "gemini", "label": "Google Gemini (OpenAI endpoint)",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "local": False,
     "needs_key": True, "default_model_hint": "gemini-2.5-flash", "budget": HOSTED_BUDGET},
    # ---- anything else ----------------------------------------------------------------------------------------
    {"id": "custom", "label": "Other OpenAI-compatible server", "base_url": "", "local": False,
     "needs_key": True, "default_model_hint": "", "budget": HOSTED_BUDGET},
]

_BY_ID = {p["id"]: p for p in PRESETS}
# Old Settings builds sent these names as the provider itself.
LEGACY_PROVIDER_ALIASES = {"ollama": "ollama", "vllm": "vllm", "lmstudio": "lmstudio", "lm-studio": "lmstudio",
                           "llamacpp": "llamacpp", "llama.cpp": "llamacpp", "jan": "jan"}
# The value the config used as "no explicit base URL" (old and new spellings).
SENTINEL_BASE_URLS = {"http://localhost:8001/v1", "http://127.0.0.1:8001/v1"}


def get(preset_id: str | None) -> dict[str, Any] | None:
    return _BY_ID.get((preset_id or "").strip().lower())


def ids() -> list[str]:
    return [p["id"] for p in PRESETS]


def normalise_base_url(url: str | None) -> str:
    """Trim, drop a trailing slash, and rewrite a loopback `localhost` to 127.0.0.1.

    On Windows `localhost` often resolves to ::1 first while Ollama / LM Studio listen on IPv4 only, which shows
    up as a multi-second connect stall or a refused connection; the literal address avoids that."""
    u = (url or "").strip()
    if not u:
        return ""
    u = u.rstrip("/")
    try:
        parts = urlsplit(u)
    except ValueError:
        return u
    host = (parts.hostname or "").lower()
    if host == "localhost":
        netloc = parts.netloc
        userinfo, _, hostport = netloc.rpartition("@")
        hostport = re.sub(r"(?i)^localhost", "127.0.0.1", hostport)
        netloc = f"{userinfo}@{hostport}" if userinfo else hostport
        u = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return u


def is_loopback(url: str | None) -> bool:
    try:
        host = (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in {"localhost", "127.0.0.1", "::1"} or host.startswith("127.")


def public_list() -> list[dict[str, Any]]:
    """The presets as the UI receives them (copies, so callers cannot mutate the table)."""
    return [dict(p) for p in PRESETS]


def _env_file_value(name: str) -> str:
    from ..config import SERVICE_ROOT
    path = SERVICE_ROOT / ".env"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(rf"^\s*{re.escape(name)}\s*=\s*(.*)$", line)
            if m:
                return m.group(1).strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def active_preset_id(s: Any) -> str:
    """The configured preset id. Reads `Settings.llm_preset` once config has the field; until then falls back to
    the process environment and the service `.env` file, so the feature works before config integration."""
    v = getattr(s, "llm_preset", None)
    if v is None:
        v = os.environ.get("ARIA_LLM_PRESET")
        if v is None:
            v = _env_file_value("ARIA_LLM_PRESET")
    v = (v or "").strip().lower()
    return v if v in _BY_ID else ""
