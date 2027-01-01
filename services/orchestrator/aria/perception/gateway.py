"""Self-hosted speech gateway (OpenAI-compatible): Qwen3-ASR → Nemotron STT, Qwen3-TTS → Maya2 TTS.

Configured from the issued env names (ASR_*, NEMOTRON_STT_*, TTS_*, MAYA_TTS_*; see config.py). Each engine is tried
in order; any failure (unreachable, timeout, 4xx/5xx, empty result) moves to the next, and if all fail the caller
falls back to the other slots / browser speech / local Piper — the assistant is never silent.

TLS: the gateway is addressed by a private IP, which normally means a self-signed certificate. With
ARIA_SPEECH_TLS_VERIFY=auto (default) verification is skipped only for private/loopback IP hosts; public hosts are
always verified. Keys are sent only to the URL they were issued with."""
from __future__ import annotations

import ipaddress
import asyncio
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from ..config import get_settings


class GatewayError(Exception):
    pass


@dataclass(frozen=True)
class Engine:
    name: str          # display name
    model: str
    url: str           # full endpoint URL
    key: str


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + path if base else ""


def stt_engines() -> list[Engine]:
    s = get_settings()
    out = []
    if s.asr_api_key and s.asr_base_url:
        out.append(Engine("Qwen3-ASR", s.asr_model or "qwen3-asr", _join(s.asr_base_url, "/audio/transcriptions"), s.asr_api_key))
    if s.nemotron_stt_api_key and s.nemotron_stt_url:
        out.append(Engine("Nemotron STT", s.nemotron_stt_model or "nemotron-stt", s.nemotron_stt_url, s.nemotron_stt_api_key))
    return out


def tts_engines() -> list[Engine]:
    s = get_settings()
    out = []
    if s.gw_tts_api_key and s.gw_tts_base_url:
        out.append(Engine("Qwen3-TTS", s.gw_tts_model or "qwen3-tts", _join(s.gw_tts_base_url, "/audio/speech"), s.gw_tts_api_key))
    if s.maya_tts_api_key and s.maya_tts_url:
        out.append(Engine("Maya2", s.maya_tts_model or "maya2-native", s.maya_tts_url, s.maya_tts_api_key))
    return out


def verify_for(url: str) -> bool:
    mode = (get_settings().speech_tls_verify or "auto").strip().lower()
    if mode in {"1", "true", "yes", "on"}:
        return True
    if mode in {"0", "false", "no", "off"}:
        return False
    host = urlparse(url).hostname or ""
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback)
    except ValueError:
        return True                      # a hostname: verify normally


_clients: dict[bool, httpx.AsyncClient] = {}


def _client(url: str) -> httpx.AsyncClient:
    v = verify_for(url)
    if v not in _clients:
        _clients[v] = httpx.AsyncClient(verify=v, timeout=httpx.Timeout(20.0, connect=1.5))
    return _clients[v]


# ------------------------------------------------------------------ reachability (cached, so a dead gateway costs ~0)
_down_until: dict[str, float] = {}
DOWN_FOR_S = 60.0


def _host(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


_fails: dict[str, int] = {}
_probing: set[str] = set()


def _mark_down(url: str) -> None:
    """Back off from a failing host: 60 s, then 2, 4, 8 … up to 10 minutes while it keeps failing."""
    h = _host(url)
    n = _fails.get(h, 0) + 1
    _fails[h] = n
    _down_until[h] = time.monotonic() + min(600.0, DOWN_FOR_S * 2 ** (n - 1))


def _is_down(url: str) -> bool:
    return time.monotonic() < _down_until.get(_host(url), 0.0)


async def _probe(url: str) -> bool:
    h = _host(url)
    try:
        await _client(url).get(h + "/", timeout=httpx.Timeout(2.0, connect=1.5))
        _fails.pop(h, None)
        _down_until.pop(h, None)
        return True
    except httpx.HTTPError:
        _mark_down(url)
        return False
    finally:
        _probing.discard(h)


async def prewarm() -> None:
    """At startup: find out whether the gateway hosts answer, off the request path (so the first spoken reply
    doesn't pay for the check)."""
    hosts = {_host(e.url): e.url for e in [*stt_engines(), *tts_engines()] if e.url}
    await asyncio.gather(*(_probe(u) for u in hosts.values()), return_exceptions=True)


async def reachable(url: str) -> bool:
    """Can we open a connection to the gateway host?

    A host that has failed before is never re-probed inline (that would stall the user's speech every minute while
    the gateway is out of reach, e.g. away from the office network): once its back-off expires it is re-checked in
    the background, and the next request uses it again if it's back."""
    if not url or _is_down(url):
        return False
    h = _host(url)
    if _fails.get(h):
        if h not in _probing:
            _probing.add(h)
            asyncio.get_running_loop().create_task(_probe(url))
        return False
    return await _probe(url)


# ------------------------------------------------------------------ speech to text
def _lang(language: str | None) -> str | None:
    if not language:
        return None
    return language.split("-")[0].lower() or None


async def transcribe(audio: bytes, mime: str, language: str | None = None) -> dict[str, Any]:
    engines = stt_engines()
    if not engines:
        raise GatewayError("no gateway STT configured")
    ext = "webm" if "webm" in mime else "wav" if "wav" in mime else "mp3" if "mpeg" in mime else "ogg"
    errors = []
    for e in engines:
        if _is_down(e.url):
            errors.append(f"{e.name}: unreachable")
            continue
        t0 = time.perf_counter()
        data = {"model": e.model, "response_format": "json"}
        if _lang(language):
            data["language"] = _lang(language)
        try:
            r = await _client(e.url).post(e.url, data=data, files={"file": (f"speech.{ext}", audio, mime)},
                                          headers={"Authorization": f"Bearer {e.key}"})
            r.raise_for_status()
            j = r.json() if "json" in r.headers.get("content-type", "") else {"text": r.text}
            text = str(j.get("text") or "").strip()
            return {"text": text, "provider": "gateway", "engine": e.name, "model": e.model,
                    "ms": round((time.perf_counter() - t0) * 1000)}
        except (httpx.ConnectError, httpx.ConnectTimeout) as x:
            _mark_down(e.url)
            errors.append(f"{e.name}: unreachable ({type(x).__name__})")
        except httpx.HTTPStatusError as x:
            errors.append(f"{e.name}: HTTP {x.response.status_code}")
        except (httpx.HTTPError, ValueError) as x:
            errors.append(f"{e.name}: {type(x).__name__}")
    raise GatewayError("; ".join(errors))


# ------------------------------------------------------------------ text to speech
def _media_type(r: httpx.Response) -> str:
    ct = r.headers.get("content-type", "").split(";")[0].strip()
    if ct.startswith("audio/"):
        return ct
    head = r.content[:4]
    return "audio/wav" if head == b"RIFF" else "audio/ogg" if head == b"OggS" else "audio/mpeg"


async def synthesize(text: str, voice: str | None = None, rate: float = 1.0) -> tuple[bytes, str, str]:
    """(audio, media type, engine name). Raises GatewayError if every engine fails."""
    s = get_settings()
    engines = tts_engines()
    if not engines:
        raise GatewayError("no gateway TTS configured")
    errors = []
    for e in engines:
        if _is_down(e.url):
            errors.append(f"{e.name}: unreachable")
            continue
        body: dict[str, Any] = {"model": e.model, "input": text, "response_format": "mp3",
                                "speed": max(0.5, min(2.0, rate))}
        own = voice and not voice.startswith("en_") and voice != "gateway"      # "en_…" are Piper voices
        v = voice if own else (s.gw_tts_voice if e.name == "Qwen3-TTS" else "")
        if v:
            body["voice"] = v
        if e.name == "Qwen3-TTS":
            if s.gw_tts_language:
                body["language"] = s.gw_tts_language
            if s.gw_tts_task_type:
                body["task_type"] = s.gw_tts_task_type
        try:
            r = await _client(e.url).post(e.url, json=body, headers={"Authorization": f"Bearer {e.key}"})
            r.raise_for_status()
            if len(r.content) < 200 or "json" in r.headers.get("content-type", ""):
                errors.append(f"{e.name}: no audio returned")
                continue
            return r.content, _media_type(r), e.name
        except (httpx.ConnectError, httpx.ConnectTimeout) as x:
            _mark_down(e.url)
            errors.append(f"{e.name}: unreachable ({type(x).__name__})")
        except httpx.HTTPStatusError as x:
            errors.append(f"{e.name}: HTTP {x.response.status_code}")
        except httpx.HTTPError as x:
            errors.append(f"{e.name}: {type(x).__name__}")
    raise GatewayError("; ".join(errors))


async def status() -> dict[str, Any]:
    """For /v1/providers: what's configured and whether the gateway answers right now."""
    stt, tts = stt_engines(), tts_engines()
    url = (stt or tts or [None])[0]
    up = await reachable(url.url) if url else False
    s = get_settings()
    return {"configured": bool(stt or tts), "reachable": up,
            "stt": [e.name for e in stt], "tts": [e.name for e in tts],
            "streamingStt": bool(s.kyutai_stt_url and s.kyutai_stt_gateway_key)}
