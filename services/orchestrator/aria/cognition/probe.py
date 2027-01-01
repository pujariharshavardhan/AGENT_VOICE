"""Test-connection probe for the LLM slot: is the endpoint reachable, which models does it list, and can the
chosen model see images and call tools?

Used by `POST /v1/providers/llm/test`. Every request is tiny (one output token) so a probe costs next to nothing
on a paid API. Results are cached per (base_url, model) in `data/provider_caps.json`, which `/v1/providers` shows
and the turn loop can consult before sending an image to a text-only model.

The API key is used only in request headers. It is never returned, logged or cached, and any error text is
scrubbed of it before it reaches the caller."""
from __future__ import annotations

import base64
import json
import logging
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Any

import httpx

from ..config import SERVICE_ROOT

log = logging.getLogger("aria.llm.probe")

CAPS_PATH: Path = SERVICE_ROOT / "data" / "provider_caps.json"
ANTHROPIC_KEY = "anthropic"            # the caps-cache "base URL" for the Anthropic slot
_TRANSPORT: httpx.AsyncBaseTransport | None = None     # tests swap in an httpx.MockTransport
_lock = threading.Lock()
TIMEOUT_S = 15.0


# ------------------------------------------------------------------------------------------------ helpers
def _tiny_png() -> bytes:
    """A 4x4 solid-colour RGB PNG built in memory (no image library needed)."""
    w = h = 4
    raw = b"".join(b"\x00" + b"\xe0\x40\x40" * w for _ in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


PROBE_IMAGE_DATA_URL = "data:image/png;base64," + base64.b64encode(_tiny_png()).decode()

_PROBE_TOOL = {"type": "function", "function": {
    "name": "probe_ping", "description": "Connectivity check. Never needs to be called.",
    "parameters": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": []}}}


def scrub(text: str, secret: str | None) -> str:
    """Remove the key (and its obvious encodings) from any text before it leaves this module."""
    t = str(text or "")
    if secret and len(secret) >= 4:
        for s in {secret, secret.strip()}:
            if s:
                t = t.replace(s, "••••")
    return t[:300]


def _client(api_key: str | None, *, anthropic: bool = False) -> httpx.AsyncClient:
    headers: dict[str, str] = {}
    if api_key and api_key != "not-needed":
        if anthropic:
            headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
        else:
            headers = {"Authorization": f"Bearer {api_key}"}
    kw: dict[str, Any] = {"timeout": httpx.Timeout(TIMEOUT_S, connect=4.0), "headers": headers}
    if _TRANSPORT is not None:
        kw["transport"] = _TRANSPORT
    return httpx.AsyncClient(**kw)


def _error_message(r: httpx.Response) -> str:
    try:
        data = r.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if err:
            return str(err)
        if isinstance(data, dict) and data.get("message"):
            return str(data["message"])
    except Exception:
        pass
    return (r.text or r.reason_phrase or "")[:200]


def _model_ids(payload: Any) -> list[str]:
    items = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(payload, dict) and items is None:
        items = payload.get("models")            # a few servers use {"models": [...]}
    out: list[str] = []
    for it in items or []:
        mid = (it.get("id") or it.get("name") or it.get("model")) if isinstance(it, dict) else it
        if isinstance(mid, str) and mid and mid not in out:
            out.append(mid)
    return sorted(out, key=str.lower)


def result(ok: bool, message: str, *, latency_ms: int | None = None, models: list[str] | None = None,
           vision: bool | None = None, tools: bool | None = None) -> dict[str, Any]:
    return {"ok": ok, "latencyMs": latency_ms, "message": message, "models": models or [],
            "vision": vision, "tools": tools}


# ------------------------------------------------------------------------------------------------ caps cache
def _cache_key(base_url: str, model: str) -> str:
    return f"{(base_url or '').rstrip('/')}|{model or ''}"


def load_caps() -> dict[str, Any]:
    try:
        data = json.loads(CAPS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_caps(base_url: str, model: str, *, vision: bool | None, tools: bool | None, ok: bool) -> None:
    if not model:
        return
    with _lock:
        data = load_caps()
        data[_cache_key(base_url, model)] = {"vision": vision, "tools": tools, "ok": ok,
                                             "checkedAt": int(time.time())}
        try:
            CAPS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = CAPS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(CAPS_PATH)
        except OSError as e:          # a read-only data dir must not break the probe
            log.warning("could not write provider caps: %s", e)


def cached_caps(base_url: str, model: str) -> dict[str, Any] | None:
    if not model:
        return None
    return load_caps().get(_cache_key(base_url, model))


def vision_supported(base_url: str, model: str) -> bool | None:
    """True / False when a probe has answered for this model, None when unknown (callers should assume yes)."""
    c = cached_caps(base_url, model)
    return None if c is None else c.get("vision")


# ------------------------------------------------------------------------------------------------ probes
async def probe_openai_compatible(base_url: str, api_key: str | None, model: str | None, *,
                                  capabilities: bool = True, preferred: str | None = None) -> dict[str, Any]:
    base = (base_url or "").rstrip("/")
    if not base:
        return result(False, "No base URL set.")
    models: list[str] = []
    async with _client(api_key) as c:
        t0 = time.perf_counter()
        try:
            r = await c.get(f"{base}/models")
        except httpx.HTTPError as e:
            return result(False, scrub(f"Can't reach {base}: {type(e).__name__}. Is the server running?", api_key))
        list_ms = int((time.perf_counter() - t0) * 1000)
        if r.status_code in (401, 403):
            return result(False, scrub(f"The server refused the key ({r.status_code}): {_error_message(r)}", api_key),
                          latency_ms=list_ms)
        if r.status_code < 400:
            try:
                models = _model_ids(r.json())
            except ValueError:
                models = []
        # No model typed: the preset's suggestion if the server has it, else the first listed one. (Hosted lists are
        # alphabetical and full of non-chat models, so models[0] alone can fail a perfectly good key.)
        chosen = (model or "").strip() or (preferred if preferred and preferred in models else "") \
            or (models[0] if models else "")
        if not chosen:
            msg = "Reachable, but it lists no models." if r.status_code < 400 else \
                f"Reachable, but /models answered {r.status_code}; type a model name and test again."
            return result(r.status_code < 400, scrub(msg, api_key), latency_ms=list_ms, models=models)

        t1 = time.perf_counter()
        try:
            chat = await c.post(f"{base}/chat/completions", json={
                "model": chosen, "max_tokens": 1, "temperature": 0,
                "messages": [{"role": "user", "content": "Reply with OK."}]})
        except httpx.HTTPError as e:
            return result(False, scrub(f"Listed models but the chat call failed: {type(e).__name__}", api_key),
                          latency_ms=list_ms, models=models)
        latency = int((time.perf_counter() - t1) * 1000)
        if chat.status_code >= 400:
            return result(False, scrub(f"{chosen}: chat failed ({chat.status_code}) {_error_message(chat)}", api_key),
                          latency_ms=latency, models=models)

        vision = tools = None
        if capabilities:
            vision = await _try(c, base, {
                "model": chosen, "max_tokens": 1, "temperature": 0,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": "What colour is this? One word."},
                    {"type": "image_url", "image_url": {"url": PROBE_IMAGE_DATA_URL}}]}]})
            tools = await _try(c, base, {
                "model": chosen, "max_tokens": 1, "temperature": 0, "tools": [_PROBE_TOOL], "tool_choice": "auto",
                "messages": [{"role": "user", "content": "Say OK."}]})
            save_caps(base, chosen, vision=vision, tools=tools, ok=True)

    note = f"Connected to {chosen} in {latency} ms."
    if models and model and model not in models:
        note += " (It isn't in the server's model list, but it answered.)"
    return result(True, note, latency_ms=latency, models=models, vision=vision, tools=tools)


async def _try(c: httpx.AsyncClient, base: str, body: dict[str, Any]) -> bool | None:
    """True if the server accepted the request, False if it rejected it, None if we couldn't tell."""
    try:
        r = await c.post(f"{base}/chat/completions", json=body)
    except httpx.HTTPError:
        return None
    if r.status_code < 400:
        return True
    if r.status_code in (400, 404, 415, 422, 500, 501):
        return False
    return None


async def probe_anthropic(api_key: str | None, model: str | None) -> dict[str, Any]:
    """Reachability for the Claude slot: models.list plus a one-token message. Claude models take images and tools,
    so a successful call reports both as supported."""
    if not api_key:
        return result(False, "No Anthropic key set.")
    if _TRANSPORT is not None:              # tests mock plain httpx; the SDK ships its own HTTP stack
        return await _probe_anthropic_http(api_key, model)
    try:
        import anthropic  # lazily: the core runs without the SDK
    except ImportError:
        return await _probe_anthropic_http(api_key, model)
    client = None
    try:
        client = anthropic.AsyncAnthropic(api_key=api_key, timeout=TIMEOUT_S, max_retries=0)
        page = await client.models.list(limit=100)
        models = sorted({m.id for m in getattr(page, "data", []) or []})
        chosen = (model or "").strip() or _default_claude(models)
        t1 = time.perf_counter()
        await client.messages.create(model=chosen, max_tokens=1, messages=[{"role": "user", "content": "Reply OK."}])
        latency = int((time.perf_counter() - t1) * 1000)
    except Exception as e:
        status = getattr(e, "status_code", None)
        msg = getattr(e, "message", None) or type(e).__name__
        return result(False, scrub(f"Anthropic: {status or ''} {msg}".replace("  ", " "), api_key))
    finally:                                # one client per probe: release its connection pool
        close = getattr(client, "close", None)
        if close is not None:
            try:
                await close()
            except Exception:
                pass
    save_caps(ANTHROPIC_KEY, chosen, vision=True, tools=True, ok=True)
    return result(True, f"Connected to {chosen} in {latency} ms.", latency_ms=latency, models=models,
                  vision=True, tools=True)


def _default_claude(models: list[str]) -> str:
    from ..providers import DEFAULTS
    want = DEFAULTS["llm.anthropic"]
    return want if not models or want in models else next((m for m in models if "sonnet" in m), models[0])


async def _probe_anthropic_http(api_key: str, model: str | None) -> dict[str, Any]:
    base = "https://api.anthropic.com/v1"
    async with _client(api_key, anthropic=True) as c:
        try:
            r = await c.get(f"{base}/models", params={"limit": 100})
            if r.status_code >= 400:
                return result(False, scrub(f"Anthropic: {r.status_code} {_error_message(r)}", api_key))
            models = _model_ids(r.json())
            chosen = (model or "").strip() or _default_claude(models)
            t1 = time.perf_counter()
            m = await c.post(f"{base}/messages", json={"model": chosen, "max_tokens": 1,
                                                       "messages": [{"role": "user", "content": "Reply OK."}]})
            latency = int((time.perf_counter() - t1) * 1000)
        except httpx.HTTPError as e:
            return result(False, scrub(f"Can't reach Anthropic: {type(e).__name__}", api_key))
    if m.status_code >= 400:
        return result(False, scrub(f"{chosen}: {m.status_code} {_error_message(m)}", api_key), models=models)
    save_caps(ANTHROPIC_KEY, chosen, vision=True, tools=True, ok=True)
    return result(True, f"Connected to {chosen} in {latency} ms.", latency_ms=latency, models=models,
                  vision=True, tools=True)
