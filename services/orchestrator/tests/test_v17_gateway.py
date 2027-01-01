"""v1.7 — self-hosted speech gateway: request shapes, engine order (Qwen3 → backup), fallback, TLS policy."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from aria.config import get_settings
from aria.perception import gateway

ENV = {"ASR_MODEL": "qwen3-asr", "ASR_BASE_URL": "https://10.0.0.9/openai/v1", "ASR_API_KEY": "k-asr",
       "NEMOTRON_STT_MODEL": "nemotron-stt", "NEMOTRON_STT_URL": "https://10.0.0.9/openai/v1/audio/transcriptions",
       "NEMOTRON_STT_API_KEY": "k-nem", "TTS_MODEL": "qwen3-tts", "TTS_BASE_URL": "https://10.0.0.9/openai/v1",
       "TTS_API_KEY": "k-tts", "TTS_LANGUAGE": "English", "TTS_TASK_TYPE": "Base", "MAYA_TTS_MODEL": "maya2-native",
       "MAYA_TTS_URL": "https://10.0.0.9/openai/v1/audio/speech", "MAYA_TTS_API_KEY": "k-maya"}


@pytest.fixture
def gw(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    gateway._down_until.clear()
    gateway._fails.clear()
    seen: list[httpx.Request] = []
    behaviour: dict[str, int] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        key = req.headers.get("authorization", "Bearer none").split()[-1]
        code = behaviour.get(key, 200)
        if code == 0:
            raise httpx.ConnectError("down", request=req)
        if code != 200:
            return httpx.Response(code, json={"error": "x"})
        if req.url.path.endswith("/transcriptions"):
            return httpx.Response(200, json={"text": f" hello from {key} "})
        return httpx.Response(200, content=b"ID3" + b"\0" * 500, headers={"content-type": "audio/mpeg"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(gateway, "_client", lambda url: client)
    yield seen, behaviour
    get_settings.cache_clear()
    gateway._down_until.clear()
    gateway._fails.clear()


def test_qwen3_asr_first_with_model_language_and_bearer_key(gw):
    seen, _ = gw
    out = asyncio.run(gateway.transcribe(b"audio" * 100, "audio/wav", "en-IN"))
    assert out["text"] == "hello from k-asr" and out["engine"] == "Qwen3-ASR"
    req = seen[0]
    assert str(req.url) == "https://10.0.0.9/openai/v1/audio/transcriptions"
    body = req.content.decode("latin-1")
    assert 'name="model"' in body and "qwen3-asr" in body and 'name="language"' in body and "\r\nen\r\n" in body


def test_asr_falls_back_to_nemotron(gw):
    seen, behaviour = gw
    behaviour["k-asr"] = 503
    out = asyncio.run(gateway.transcribe(b"audio" * 100, "audio/webm"))
    assert out["engine"] == "Nemotron STT" and out["text"] == "hello from k-nem"


def test_qwen3_tts_body_then_maya_fallback(gw):
    seen, behaviour = gw
    audio, mime, engine = asyncio.run(gateway.synthesize("Hi there", None, 1.0))
    body = json.loads(seen[0].content)
    assert engine == "Qwen3-TTS" and mime == "audio/mpeg"
    assert body["model"] == "qwen3-tts" and body["input"] == "Hi there"
    assert body["language"] == "English" and body["task_type"] == "Base" and "voice" not in body
    behaviour["k-tts"] = 503                                 # the Qwen3 service fails → Maya2 answers
    _, _, engine = asyncio.run(gateway.synthesize("Hi", "en_GB-alan-medium", 1.0))
    assert engine == "Maya2" and "voice" not in json.loads(seen[-1].content)   # a Piper voice id is never forwarded


def test_unreachable_host_is_skipped_for_a_minute(gw):
    seen, behaviour = gw
    behaviour["k-tts"] = 0                                   # connection refused: the whole host is marked down
    with pytest.raises(gateway.GatewayError):
        asyncio.run(gateway.synthesize("Hi", None, 1.0))
    n = len(seen)
    with pytest.raises(gateway.GatewayError):                # no new network attempts while it's down
        asyncio.run(gateway.synthesize("Hi", None, 1.0))
    assert len(seen) == n


def test_all_down_raises_so_callers_fall_back(gw):
    _, behaviour = gw
    behaviour.update({"k-tts": 0, "k-maya": 0})
    with pytest.raises(gateway.GatewayError):
        asyncio.run(gateway.synthesize("Hi", None, 1.0))


def test_tls_verification_is_skipped_only_for_private_ip_gateways(monkeypatch):
    get_settings.cache_clear()
    assert gateway.verify_for("https://10.48.242.4/openai/v1") is False
    assert gateway.verify_for("https://api.example.com/v1") is True
    monkeypatch.setenv("ARIA_SPEECH_TLS_VERIFY", "1")
    get_settings.cache_clear()
    assert gateway.verify_for("https://10.48.242.4/openai/v1") is True
    get_settings.cache_clear()


def test_providers_report_gateway_without_leaking_keys(gw, client):
    r = client.get("/v1/providers").json()
    assert r["stt"]["provider"] == "gateway" and r["tts"]["engines"] == ["Qwen3-TTS", "Maya2"]
    assert "k-asr" not in json.dumps(r) and "k-tts" not in json.dumps(r)
