"""One female voice by default: every reply is spoken in the same (female) voice unless the user picks another in
Settings, and an engine failure falls back to a local voice of the same gender, never to a random other voice."""
from __future__ import annotations

import pytest

from aria.perception import cloud, gemini_tts, tts


@pytest.fixture
def no_gemini(monkeypatch):
    monkeypatch.setattr(gemini_tts, "available", lambda: False)


def test_default_voice_is_female(no_gemini):
    assert tts.DEFAULT_VOICE == "en_GB-jenny_dioco-medium"
    assert tts.NAMES[tts.DEFAULT_VOICE][1] == "female"
    assert cloud.default_voice() == tts.DEFAULT_VOICE
    assert cloud.voice_gender(None) == "female"


def test_default_prefers_female_gemini_voice(monkeypatch):
    monkeypatch.setattr(gemini_tts, "available", lambda: True)
    assert cloud.default_voice() == "gemini:Aoede"
    assert gemini_tts.gender("gemini:Aoede") == "female"


def test_fallback_keeps_gender():
    assert tts.local_voice_for(None) == tts.DEFAULT_VOICE
    assert tts.local_voice_for("gemini:Aoede", cloud.voice_gender("gemini:Aoede")) == tts.DEFAULT_VOICE
    assert tts.local_voice_for("gemini:Charon", cloud.voice_gender("gemini:Charon")) == tts.MALE_VOICE
    assert tts.local_voice_for("gateway", cloud.voice_gender("gateway")) == tts.DEFAULT_VOICE


def test_tts_endpoint_speaks_female_by_default(client, monkeypatch, no_gemini):
    used = []
    monkeypatch.setattr(tts, "synthesize", lambda text, voice=None, rate=1.0: used.append(voice) or b"RIFF....WAVE")
    for text in ("First sentence.", "Second sentence.", "Third sentence."):
        assert client.post("/v1/tts", json={"text": text}).status_code == 200
    assert used == [tts.DEFAULT_VOICE] * 3          # same female voice for every clause
    assert client.get("/v1/tts/voices").json()["default"] == tts.DEFAULT_VOICE


def test_gateway_only_when_picked(monkeypatch, no_gemini):
    import asyncio

    from aria.perception import gateway
    called = []

    async def fake(*a, **k):
        called.append(1)
        return b"x" * 300, "audio/mpeg", "Qwen3-TTS"
    monkeypatch.setattr(gateway, "tts_engines", lambda: [gateway.Engine("Qwen3-TTS", "m", "https://10.0.0.1/x", "k")])
    monkeypatch.setattr(gateway, "synthesize", fake)
    with pytest.raises(cloud.SpeechError):              # default voice → local female voice, not the gateway
        asyncio.run(cloud.synthesize("Hello."))
    assert not called
    asyncio.run(cloud.synthesize("Hello.", "gateway"))
    assert called
