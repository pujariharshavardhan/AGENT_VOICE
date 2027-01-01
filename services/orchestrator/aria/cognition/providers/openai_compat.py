"""OpenAI-compatible provider: vLLM (the default serving stack, §4.3), SGLang, Ollama, LM Studio, TGI — any server
inside the perimeter that speaks /v1/chat/completions with streaming and tool calls. Prefix caching is the
server's job; we keep the system contract byte-stable across turns so it can hit (§4.4)."""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

import httpx

from ...db import new_id
from .base import GenChunk, GenContext, ProposedCall, est_tokens
from .think_filter import ThinkFilter

log = logging.getLogger("aria.llm")


class InferenceHTTPError(RuntimeError):
    """The inference server answered with an HTTP error. Carries the status code so the failover ladder can
    classify it (429 → quota, 503/529 → unavailable, 404 → gone, 401/403 → auth)."""

    def __init__(self, status_code: int, detail: str = "") -> None:
        super().__init__(f"inference server returned {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def _strip_enabled() -> bool:
    try:
        from ...config import get_settings
        return bool(getattr(get_settings(), "llm_strip_reasoning", True))
    except Exception:
        return True


IMAGE_OMITTED = "[image omitted: the selected model can't see images]"


def drop_images_if_blind(base_url: str, model: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """When a Test-connection probe found that this model rejects images, replace image parts with a short note so
    the turn still works instead of failing with a 400. Unknown (never probed) means send them as usual."""
    if not any(isinstance(m.get("content"), list) and any(isinstance(p, dict) and p.get("type") == "image_url"
                                                          for p in m["content"]) for m in messages):
        return messages
    try:
        from ..presets import normalise_base_url
        from ..probe import vision_supported
        if vision_supported(normalise_base_url(base_url), model) is not False:
            return messages
    except Exception:
        return messages
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            m = {**m, "content": [{"type": "text", "text": IMAGE_OMITTED}
                                  if isinstance(p, dict) and p.get("type") == "image_url" else p for p in c]}
        out.append(m)
    return out


class OpenAICompatProvider:
    name = "openai"

    def __init__(self, base_url: str, api_key: str, timeout: float = 60.0, *, fast_model: str = "",
                 reasoning_effort: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.fast_model = fast_model
        self.reasoning_effort = reasoning_effort
        self._no_effort: set[str] = set()
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=3.0),
                                        headers={"Authorization": f"Bearer {api_key}"})

    async def health(self) -> bool:
        try:
            r = await self.client.get(f"{self.base_url}/models", timeout=2.0)
            return r.status_code == 200
        except Exception:
            return False

    async def stream(self, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                     ctx: GenContext) -> AsyncIterator[GenChunk]:
        if ctx.modality == "voice" and self.fast_model:
            model = self.fast_model                     # spoken turns: the quicker model (first word sooner)
        messages = drop_images_if_blind(self.base_url, model, messages)
        body: dict[str, Any] = {"model": model, "messages": messages, "stream": True, "temperature": 0.3,
                                "max_tokens": 6000 if ctx.modality == "voice" else 16000,   # room for a full website
                                "stream_options": {"include_usage": True}}
        if self.reasoning_effort and model not in self._no_effort:
            body["reasoning_effort"] = self.reasoning_effort
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        calls: dict[Any, dict[str, Any]] = {}
        id_key: dict[str, Any] = {}
        last_key: Any = None
        usage_in, usage_out, text_out = 0, 0, ""
        think = ThinkFilter() if _strip_enabled() else None
        for attempt in (0, 1):
            async with self.client.stream("POST", f"{self.base_url}/chat/completions", json=body) as r:
                if r.status_code >= 400:
                    detail = (await r.aread()).decode(errors="ignore")[:300]
                    if attempt == 0 and r.status_code == 400 and "reasoning_effort" in body:
                        # some models reject a reasoning level (e.g. Gemini Flash-Lite and "none"):
                        # retry once without it and remember not to send it to this model again
                        self._no_effort.add(model)
                        body.pop("reasoning_effort")
                        continue
                    raise InferenceHTTPError(r.status_code, detail)
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        ev = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("usage"):
                        usage_in = ev["usage"].get("prompt_tokens", usage_in)
                        usage_out = ev["usage"].get("completion_tokens", usage_out)
                    for ch in ev.get("choices", []):
                        delta = ch.get("delta", {})
                        if delta.get("content"):
                            text_out += delta["content"]
                            visible = think.feed(delta["content"]) if think else delta["content"]
                            if visible:
                                yield GenChunk(text=visible)
                        for tc in delta.get("tool_calls") or []:
                            # Parallel calls: OpenAI numbers them by "index"; Gemini sends each complete call with its
                            # own id and may repeat index 0 — a new id is a new call, never a continuation.
                            key = tc.get("index")
                            tid = tc.get("id")
                            if tid:
                                if tid in id_key:
                                    key = id_key[tid]
                                elif key is None or (key in calls and calls[key]["id"] != tid):
                                    key = f"id:{tid}"
                                id_key[tid] = key
                            if key is None:
                                key = last_key if last_key is not None else 0
                            last_key = key
                            slot = calls.setdefault(key, {"id": tid or new_id("pc"), "name": "", "args": "", "extra": None})
                            if tc.get("extra_content"):            # Gemini: thought_signature to echo back
                                slot["extra"] = {**(slot["extra"] or {}), **tc["extra_content"]}
                            fn = tc.get("function", {})
                            slot["name"] += fn.get("name") or ""
                            slot["args"] += fn.get("arguments") or ""
            break
        if think:
            tail = think.flush()
            if tail:
                yield GenChunk(text=tail)
            if think.hidden_chars:
                log.debug("hid %d reasoning characters from %s", think.hidden_chars, model)
        proposed = []
        for slot in calls.values():
            try:
                args = json.loads(slot["args"] or "{}")
            except json.JSONDecodeError:
                args = {"__unparseable__": slot["args"][:200]}   # schema validation will reject it at the gate
            proposed.append(ProposedCall(slot["id"], slot["name"].replace("__", "."), args, slot["extra"]))
        final = GenChunk(calls=proposed, done=True,
                         tokens_in=usage_in or sum(est_tokens(str(m.get("content", ""))) for m in messages),
                         tokens_out=usage_out or est_tokens(text_out))
        # read by the turn when it records the cognition.generate span
        final.reasoning_chars_hidden = think.hidden_chars if think else 0  # type: ignore[attr-defined]
        yield final
