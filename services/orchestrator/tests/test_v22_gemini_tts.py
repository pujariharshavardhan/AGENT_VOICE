"""v2.2 — natural Gemini voices: SSE audio parsing, caching, pitch-preserving speed, ordering, gateway back-off."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import wave

import httpx
import numpy as np
import pytest

from aria.perception import gateway, gemini_tts


def _sse(pcm: bytes, pieces: int = 3) -> bytes:
    step = len(pcm) // pieces
    lines = []
    for i in range(pieces):
        chunk = pcm[i * step:(i + 1) * step if i < pieces - 1 else len(pcm)]
        ev = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/l16; rate=24000",
                                                                    "data": base64.b64encode(chunk).decode()}}]}}]}
        lines.append(f"data: {json.dumps(ev)}\n\n")
    return "".join(lines).encode()


@pytest.fixture
def gem(monkeypatch):
    monkeypatch.setattr(gemini_tts.grounded, "key", lambda: "k-test")
    gemini_tts._cache.clear()
    gemini_tts._down_until = 0.0
    calls: list[httpx.Request] = []
    tone = (np.sin(2 * np.pi * 220 * np.arange(24000) / 24000) * 8000).astype("<i2").tobytes()
    state = {"code": 200}

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if state["code"] != 200:
            return httpx.Response(state["code"], json={"error": "x"})
        return httpx.Response(200, content=_sse(tone), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(gemini_tts, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    yield calls, state
    gemini_tts._client = None
    gemini_tts._down_until = 0.0


def _wav_seconds(b: bytes) -> float:
    with wave.open(io.BytesIO(b)) as w:
        assert w.getframerate() == 24000 and w.getnchannels() == 1
        return w.getnframes() / 24000


def test_streams_audio_into_one_wav_and_caches(gem):
    calls, _ = gem
    wav = asyncio.run(gemini_tts.synthesize("Hello there.", "gemini:Kore"))
    assert wav[:4] == b"RIFF" and abs(_wav_seconds(wav) - 1.0) < 0.01
    body = json.loads(calls[0].content)
    assert body["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"
    assert "streamGenerateContent" in str(calls[0].url)
    asyncio.run(gemini_tts.synthesize("Hello there.", "gemini:Kore"))
    assert len(calls) == 1                                   # cached


def test_speed_changes_length_not_pitch(gem):
    slow = asyncio.run(gemini_tts.synthesize("Slow.", None, 0.8))
    fast = asyncio.run(gemini_tts.synthesize("Fast.", None, 1.25))
    assert _wav_seconds(slow) > 1.15 and _wav_seconds(fast) < 0.85
    with wave.open(io.BytesIO(fast)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
    spec = np.abs(np.fft.rfft(x[1000:1000 + 12000]))
    assert abs(np.argmax(spec) * 2 - 220) <= 4                # still 220 Hz


def test_failure_backs_off_so_speech_falls_through_fast(gem):
    calls, state = gem
    state["code"] = 500
    with pytest.raises(gemini_tts.GeminiTTSError):
        asyncio.run(gemini_tts.synthesize("x y z", None))
    assert not gemini_tts.available()                       # Piper / browser take over for a minute


def test_unknown_voice_names_fall_back_to_default():
    assert gemini_tts.voice_name("gemini:kore") == "Kore"
    assert gemini_tts.voice_name("gemini:nobody") == "Aoede"
    assert gemini_tts.voice_name("en_US-amy-medium") == "Aoede"


def test_dead_gateway_is_rechecked_in_background_not_inline(monkeypatch):
    gateway._down_until.clear()
    gateway._fails.clear()
    url = "https://10.9.9.9/openai/v1"
    gateway._mark_down(url)
    gateway._down_until[gateway._host(url)] = 0.0            # back-off expired
    probes: list[str] = []

    async def fake_probe(u: str) -> bool:
        probes.append(u)
        gateway._probing.discard(gateway._host(u))
        return False

    monkeypatch.setattr(gateway, "_probe", fake_probe)

    async def go():
        ok = await gateway.reachable(url)                  # returns at once …
        await asyncio.sleep(0)                             # … and the re-check runs in the background
        return ok

    assert asyncio.run(go()) is False and probes == [url]
    gateway._mark_down(url)
    assert gateway._down_until[gateway._host(url)] - __import__("time").monotonic() > 100   # back-off grows
    gateway._fails.clear()
    gateway._down_until.clear()
