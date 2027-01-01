"""v1.8 — Gemini via the OpenAI-compatible endpoint: parallel tool calls stay separate, thought signatures are kept,
the fast model serves spoken turns, reasoning effort is forwarded."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime

import httpx

from aria.cognition.providers.base import GenContext
from aria.cognition.providers.openai_compat import OpenAICompatProvider


def _sse(*events) -> bytes:
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) + b"data: [DONE]\n\n"


def _run(stream_bytes: bytes, modality="text", **kw):
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, content=stream_bytes, headers={"content-type": "text/event-stream"})

    p = OpenAICompatProvider("https://g.example/v1beta/openai", "k", **kw)
    p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ctx = GenContext(user_text="x", user_id="u", user_name="H", now=datetime(2026, 1, 1), modality=modality)

    async def go():
        return [c async for c in p.stream(model="gemini-3.5-flash", messages=[], tools=[{"type": "function"}], ctx=ctx)]
    return asyncio.run(go()), seen


SIG = {"google": {"thought_signature": "abc"}}


def test_gemini_parallel_calls_with_repeated_index_stay_separate_and_keep_signatures():
    chunks, _ = _run(_sse(
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "extra_content": SIG,
                                                "function": {"name": "knowledge__entity", "arguments": '{"query":"Narendra Modi"}'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c2", "type": "function",
                                                "function": {"name": "images__search", "arguments": '{"query":"Narendra Modi"}'}}]}}]},
    ))
    calls = chunks[-1].calls
    assert [c.name for c in calls] == ["knowledge.entity", "images.search"]
    assert calls[0].args == {"query": "Narendra Modi"} and calls[0].extra == SIG and calls[1].extra is None


def test_openai_style_streamed_arguments_still_join():
    chunks, _ = _run(_sse(
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "weather__current", "arguments": '{"pla'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'ce":"Paris"}'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 1, "id": "b", "function": {"name": "time__now", "arguments": "{}"}}]}}]},
    ))
    calls = chunks[-1].calls
    assert [(c.name, c.args) for c in calls] == [("weather.current", {"place": "Paris"}), ("time.now", {})]


def test_fast_model_for_voice_and_reasoning_effort_forwarded():
    _, seen = _run(_sse({"choices": [{"delta": {"content": "hi"}}]}), modality="voice",
                   fast_model="gemini-3.5-flash-lite", reasoning_effort="none")
    assert seen["body"]["model"] == "gemini-3.5-flash-lite" and seen["body"]["reasoning_effort"] == "none"
    _, seen = _run(_sse({"choices": [{"delta": {"content": "hi"}}]}), modality="text", fast_model="gemini-3.5-flash-lite")
    assert seen["body"]["model"] == "gemini-3.5-flash" and "reasoning_effort" not in seen["body"]


def test_model_that_rejects_reasoning_effort_is_retried_without_it_and_remembered():
    bodies = []

    def handler(req: httpx.Request) -> httpx.Response:
        b = json.loads(req.content)
        bodies.append(b)
        if "reasoning_effort" in b:
            return httpx.Response(400, json=[{"error": {"code": 400, "message": "Request contains an invalid argument."}}])
        return httpx.Response(200, content=_sse({"choices": [{"delta": {"content": "Hello!"}}]}),
                              headers={"content-type": "text/event-stream"})

    p = OpenAICompatProvider("https://g.example/v1beta/openai", "k", fast_model="lite", reasoning_effort="none")
    p.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ctx = GenContext(user_text="hi", user_id="u", user_name="H", now=datetime(2026, 1, 1), modality="voice")

    async def go():
        return [c async for c in p.stream(model="flash", messages=[], tools=[], ctx=ctx)]
    out = asyncio.run(go())
    assert "".join(c.text for c in out) == "Hello!" and len(bodies) == 2
    asyncio.run(go())
    assert len(bodies) == 3 and "reasoning_effort" not in bodies[-1]      # remembered: no wasted request
