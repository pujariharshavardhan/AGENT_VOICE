"""API-key slots: provider resolution, no secret leakage, and LLM-first routing once a model is connected."""
from __future__ import annotations

import pytest

from aria import providers
from aria.cognition.providers.base import GenChunk, ProposedCall
from aria.config import Settings


def S(**kw) -> Settings:
    base = dict(anthropic_api_key="", openai_api_key="", deepgram_api_key="", elevenlabs_api_key="",
                llm_provider="auto", stt_provider="auto", tts_provider="auto", image_provider="auto", llm_model="")
    base.update(kw)
    alias = {"anthropic_api_key": "ANTHROPIC_API_KEY", "openai_api_key": "OPENAI_API_KEY",
             "deepgram_api_key": "DEEPGRAM_API_KEY", "elevenlabs_api_key": "ELEVENLABS_API_KEY"}
    return Settings(**{alias.get(k, k): v for k, v in base.items()})


def test_slots_resolve_from_keys():
    assert providers.llm(S())["provider"] == "local"
    assert providers.llm(S(anthropic_api_key="sk-ant-x"))["model"] == "claude-sonnet-5-5"   # cost limit: Sonnet/Haiku only
    o = providers.llm(S(openai_api_key="sk-x", llm_model="some-model"))
    assert o["provider"] == "openai-compatible" and o["configured"] and o["base_url"].startswith("https://api.openai.com")
    assert providers.stt(S())["provider"] == "browser"
    assert providers.stt(S(deepgram_api_key="dg"))["provider"] == "deepgram"
    assert providers.stt(S(openai_api_key="sk"))["model"] == "whisper-1"
    assert providers.tts(S(elevenlabs_api_key="el"))["provider"] == "elevenlabs"
    assert providers.tts(S())["provider"] == "piper"
    assert providers.image(S())["provider"] == "pollinations"
    assert providers.image(S(openai_api_key="sk"))["provider"] == "openai"


def test_provider_summary_never_leaks_keys(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-SECRET-should-not-leak")
    from aria.config import get_settings
    get_settings.cache_clear()
    try:
        body = client.get("/v1/providers").text
        assert "sk-SECRET" not in body and '"llm"' in body
    finally:
        monkeypatch.delenv("OPENAI_API_KEY")
        get_settings.cache_clear()


def test_stt_unconfigured_is_503(client):
    r = client.post("/v1/stt", files={"file": ("a.webm", b"\x1a\x45\xdf\xa3fake", "audio/webm")})
    assert r.status_code == 503


class FakeLLM:
    name = "fake-llm"

    def __init__(self):
        self.calls = 0

    async def health(self):
        return True

    async def stream(self, *, model, messages, tools, ctx):
        self.calls += 1
        if ctx.observations:
            yield GenChunk(text="Here you go.", done=True)
            return
        if "weather" in ctx.user_text.lower():
            yield GenChunk(calls=[ProposedCall("c1", "weather.current", {"place": "Paris"})], done=True)
            return
        yield GenChunk(text="Hello Harsha! Great to see you. ", done=True)


@pytest.fixture
def llm_connected(monkeypatch):
    from aria.orchestration import turn
    fake = FakeLLM()
    monkeypatch.setattr(turn.portfolio, "remote", fake)
    monkeypatch.setattr(turn.portfolio, "kind", "openai")
    monkeypatch.setattr(turn.portfolio, "remote_model", "fake-model")
    monkeypatch.setattr(turn.portfolio, "_health", (0.0, False))
    return fake


def test_llm_is_the_brain_for_conversation(convo, llm_connected):
    r = convo.say("Hello AYRA, how is it going?")
    assert llm_connected.calls == 1 and r["reply"].startswith("Hello Harsha")
    tel = r["of"]("telemetry")[0]
    assert tel["provider"] == "fake-llm" and tel["model"] == "fake-model"


def test_llm_tool_calls_go_through_the_gate(convo, llm_connected):
    r = convo.say("What's the weather like in Paris?")
    assert "weather.current" in r["tools"]                 # the model chose the tool; the gate ran it
    assert llm_connected.calls == 2                        # second pass composes from the tool result


def test_instant_commands_keep_the_local_fast_path(convo, llm_connected):
    r = convo.say("Set a timer for 10 seconds")
    assert "timers.set" in r["tools"] and llm_connected.calls == 0
