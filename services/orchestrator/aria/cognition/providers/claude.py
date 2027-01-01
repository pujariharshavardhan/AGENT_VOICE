"""Claude provider — the "complete knowledge" brain, via the official Anthropic Python SDK.

Enabled with ARIA_LLM_PROVIDER=anthropic (or `auto` when ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN is set). The
orchestrator keeps its own loop, policy gate and tools; Claude only proposes (cognition cannot act, §2.2 rule 1).

- Streaming, so the first clause reaches TTS while the model is still writing.
- Tools are the per-turn scoped manifests; inputs stream eagerly and are validated by the policy gate's JSON
  schema before anything executes (the gate rejects truncated or malformed arguments).
- Assistant turns that used tools are replayed with their original content blocks (incl. thinking), unchanged.
- `refusal` is checked before content is used. Only Sonnet and Haiku are used (cost limit); no server-side
  fallbacks, which could route to another model.
Note: unlike the vLLM path, this sends conversation content to Anthropic's API — a deployment choice that trades
the blueprint's 100%-on-prem posture for capability. The UI shows the provider on every turn."""
from __future__ import annotations

import json
import logging
import os
from typing import Any, AsyncIterator

from ...db import new_id
from .base import GenChunk, GenContext, ProposedCall

log = logging.getLogger("aria.claude")
DEFAULT_MODEL = "claude-sonnet-5-5"
ALLOWED = ("claude-sonnet-", "claude-haiku-")   # cost limit: only Sonnet and Haiku, never Opus/Fable


def has_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


class ClaudeProvider:
    name = "anthropic"

    def __init__(self, timeout: float = 60.0, api_key: str | None = None, *, fast_model: str = "") -> None:
        import anthropic  # imported lazily so the core runs without the SDK installed

        self._anthropic = anthropic
        self._has_key = bool(api_key) or has_credentials()
        kwargs = {"api_key": api_key} if api_key else {}
        self.client = anthropic.AsyncAnthropic(timeout=timeout, max_retries=2, **kwargs)
        self._raw: dict[str, list[Any]] = {}      # first tool_use id → original assistant content blocks
        self.fast_model = fast_model if fast_model.startswith(ALLOWED) else ""   # spoken turns: quicker model

    async def health(self) -> bool:
        return self._has_key

    # ------------------------------------------------------------------ format conversion
    @staticmethod
    def _tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for t in tools:
            fn = t.get("function", {})
            schema = dict(fn.get("parameters") or {"type": "object", "properties": {}})
            schema.setdefault("type", "object")
            out.append({"name": fn["name"], "description": fn.get("description", "")[:1000],
                        "input_schema": schema, "eager_input_streaming": True})
        return out

    def _messages(self, messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        system = ""
        out: list[dict[str, Any]] = []

        def push(role: str, blocks: list[dict[str, Any]]) -> None:
            if out and out[-1]["role"] == role:          # the API needs alternating roles
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": blocks})

        for m in messages:
            role, content = m["role"], m.get("content")
            if role == "system":
                system += (content or "") + "\n"
            elif role == "user":
                if isinstance(content, list):                    # multimodal: text + data-URI images
                    blocks: list[dict[str, Any]] = []
                    for part in content:
                        if part.get("type") == "text":
                            blocks.append({"type": "text", "text": part["text"]})
                        elif part.get("type") == "image_url":
                            url = part["image_url"]["url"]
                            if url.startswith("data:") and ";base64," in url:
                                mt, data = url[5:].split(";base64,", 1)
                                blocks.append({"type": "image", "source": {"type": "base64", "media_type": mt,
                                                                           "data": data}})
                    push("user", blocks or [{"type": "text", "text": " "}])
                else:
                    push("user", [{"type": "text", "text": content or " "}])
            elif role == "assistant" and m.get("tool_calls"):
                first = m["tool_calls"][0]["id"]
                if first in self._raw:                   # replay exactly what the model produced
                    push("assistant", list(self._raw[first]))
                else:
                    blocks: list[dict[str, Any]] = [{"type": "text", "text": content}] if content else []
                    for tc in m["tool_calls"]:
                        blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"],
                                       "input": json.loads(tc["function"].get("arguments") or "{}")})
                    push("assistant", blocks)
            elif role == "assistant":
                if content:
                    push("assistant", [{"type": "text", "text": content}])
            elif role == "tool":
                push("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": content or ""}])
        if out and out[0]["role"] != "user":
            out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(conversation resumed)"}]})
        return system.strip(), out

    # ------------------------------------------------------------------ generation
    async def stream(self, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                     ctx: GenContext) -> AsyncIterator[GenChunk]:
        system, msgs = self._messages(messages)
        voice = ctx.modality == "voice"
        if voice and self.fast_model:
            model = self.fast_model                      # first word sooner on the voice path
        mdl = model if model.startswith(ALLOWED) else DEFAULT_MODEL     # anything else (Opus, Fable…) → Sonnet
        # speech and quick turns stay fast; hard problems and deep-work specialists get Claude's full reasoning
        effort = "low" if voice or ctx.tier == "T0" else "high" if ctx.tier in {"T2", "T3"} else "medium"
        params: dict[str, Any] = dict(
            model=mdl, max_tokens=16000, system=system, messages=msgs, output_config={"effort": effort},
            cache_control={"type": "ephemeral"},        # automatic prompt caching: the big system + tools prefix
        )
        # No server-side fallbacks: they can route a refused request to another (pricier) model; a refusal is
        # answered politely below instead.
        # Thinking stays ON (adaptive, low effort on the voice path): with it disabled the model sometimes reasons
        # out loud in the reply itself ("The user wants a palindrome check. They sound frustrated…").
        if tools:
            params["tools"] = self._tools(tools)
        final = None
        for attempt in range(2):
            try:
                async with self.client.messages.stream(**params) as stream:
                    async for event in stream:
                        if event.type == "text":
                            yield GenChunk(text=event.text)
                    final = await stream.get_final_message()
                break
            except ValueError:   # tool-input JSON the SDK could not parse at all: re-issue once
                if attempt == 1:
                    raise
        if final is None:
            yield GenChunk(done=True)
            return
        usage_in = getattr(final.usage, "input_tokens", 0) or 0
        usage_out = getattr(final.usage, "output_tokens", 0) or 0
        if final.stop_reason == "refusal":
            yield GenChunk(text=" I can't help with that one.", done=True, tokens_in=usage_in, tokens_out=usage_out)
            return
        calls: list[ProposedCall] = []
        if final.stop_reason != "max_tokens":           # a truncated tool input must never run
            for b in final.content:
                if b.type == "tool_use":
                    args = b.input if isinstance(b.input, dict) else {}
                    calls.append(ProposedCall(b.id or new_id("pc"), b.name.replace("__", "."), args))
        if calls:
            self._raw[calls[0].id] = list(final.content)
            if len(self._raw) > 500:
                self._raw.pop(next(iter(self._raw)))
        yield GenChunk(calls=calls, done=True, tokens_in=usage_in, tokens_out=usage_out)
