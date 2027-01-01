"""Cloud speech slots (configured by API key in .env — see aria/providers.py).

Self-hosted gateway (perception/gateway.py) is tried first when configured.
STT  deepgram (nova-3, pre-recorded endpoint) · openai (whisper-1 / any /audio/transcriptions model)
TTS  elevenlabs (flash v2.5, low latency) · openai (/audio/speech)
Every call has a timeout; on failure callers fall back to the local path (browser ASR / Piper) so the assistant is
never silent (§2.4 degradation policy). Text is normalised for pronunciation before any TTS provider sees it."""
from __future__ import annotations

import time
from typing import Any

import httpx

from .. import providers
from ..config import get_settings
from .tts import prepare

_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))
    return _client


class SpeechError(Exception):
    pass


async def transcribe(audio: bytes, mime: str, language: str | None = None) -> dict[str, Any]:
    from . import gateway
    if gateway.stt_engines():                      # self-hosted gateway first (Qwen3-ASR → Nemotron)
        try:
            return await gateway.transcribe(audio, mime, language)
        except gateway.GatewayError as e:
            gw_error = str(e)
    else:
        gw_error = ""
    s = get_settings()
    choice = providers.stt(s)
    if choice["provider"] == "gateway" or not choice["configured"]:
        if gw_error:
            raise SpeechError(f"speech gateway unavailable — {gw_error}")
        raise SpeechError("no speech-to-text provider is configured")
    t0 = time.perf_counter()
    try:
        if choice["provider"] == "deepgram":
            params = {"model": choice["model"], "smart_format": "true", "punctuate": "true"}
            params["language"] = language or "en"
            r = await _http().post("https://api.deepgram.com/v1/listen", params=params, content=audio,
                                   headers={"Authorization": f"Token {s.deepgram_api_key}", "Content-Type": mime})
            r.raise_for_status()
            alt = r.json()["results"]["channels"][0]["alternatives"][0]
            text = alt.get("transcript", "")
        else:  # openai-compatible /audio/transcriptions
            ext = "webm" if "webm" in mime else "wav" if "wav" in mime else "mp3" if "mpeg" in mime else "ogg"
            data = {"model": choice["model"]}
            if language:
                data["language"] = language
            r = await _http().post(f"{s.openai_base_url.rstrip('/')}/audio/transcriptions", data=data,
                                   files={"file": (f"speech.{ext}", audio, mime)},
                                   headers={"Authorization": f"Bearer {s.openai_api_key}"})
            r.raise_for_status()
            text = r.json().get("text", "")
    except httpx.HTTPStatusError as e:
        raise SpeechError(f"{choice['provider']} returned {e.response.status_code}") from e
    except httpx.HTTPError as e:
        raise SpeechError(f"couldn't reach {choice['provider']}") from e
    return {"text": text.strip(), "provider": choice["provider"], "model": choice["model"],
            "ms": round((time.perf_counter() - t0) * 1000)}


def default_voice() -> str:
    """The voice used when the user hasn't picked one in Settings: always a female voice, the same for every reply.
    ElevenLabs / OpenAI (female defaults) if configured, else Gemini Aoede, else local Piper Jenny.
    The self-hosted gateway is never the default (its voice gender isn't known and it is only reachable on the
    office network, which made the voice change from sentence to sentence); pick it in Settings to use it."""
    from . import gemini_tts
    from .tts import DEFAULT_VOICE
    choice = providers.tts()
    if choice["provider"] in {"elevenlabs", "openai"} and choice["configured"]:
        return choice["voice"]
    return gemini_tts.DEFAULT if gemini_tts.available() else DEFAULT_VOICE


def resolve_voice(voice: str | None) -> str:
    return default_voice() if not voice or voice == "default" else voice


def voice_gender(voice: str | None) -> str:
    """Gender of a voice id, for a same-gender local fallback ('female' unless known male)."""
    from . import gemini_tts
    from .tts import NAMES
    v = resolve_voice(voice)
    if v.startswith("gemini:"):
        return gemini_tts.gender(v)
    if v in NAMES:
        return NAMES[v][1]
    return "male" if v in {"onyx", "echo", "fable", "ash", "JBFqnCBsd6RMkjVDRZzb"} else "female"


async def synthesize(text: str, voice: str | None = None, rate: float = 1.0,
                     lang: str | None = None) -> tuple[bytes, str]:
    """Returns (audio bytes, media type) in exactly the requested voice (or the female default).
    Raises SpeechError so the caller falls back to a local Piper voice of the same gender — never another engine's
    voice, so one answer is spoken in one voice.
    `lang` (BCP-47, optional) is the language the client expects; text clearly written in an Indian script is spoken
    in that script's language whatever was asked. A Gemini voice stays the same voice and gets a languageCode."""
    from . import gateway, gemini_tts
    from . import lang as _lang
    from .tts import is_local_voice
    voice = resolve_voice(voice)
    spoken = prepare(text, voice, lang)
    speak_lang = _lang.speech_lang(text, lang)
    if is_local_voice(voice):
        raise SpeechError("local Piper voice selected")
    if voice == "gateway":                         # self-hosted gateway (Qwen3-TTS → Maya2), only when picked
        if not gateway.tts_engines():
            raise SpeechError("speech gateway not configured")
        try:
            audio, mime, _engine = await gateway.synthesize(spoken, None, rate)
            return audio, mime
        except gateway.GatewayError as e:
            raise SpeechError(str(e)) from e
    if voice.startswith("gemini:"):
        if not gemini_tts.available():
            raise SpeechError("Gemini TTS unavailable")
        try:
            if speak_lang:
                return await gemini_tts.synthesize(spoken, voice, rate, lang=speak_lang), "audio/wav"
            return await gemini_tts.synthesize(spoken, voice, rate), "audio/wav"
        except gemini_tts.GeminiTTSError as e:
            raise SpeechError(str(e)) from e
    s = get_settings()
    choice = providers.tts(s)
    if choice["provider"] not in {"elevenlabs", "openai"} or not choice["configured"]:
        raise SpeechError("no cloud TTS configured")
    try:
        if choice["provider"] == "elevenlabs":
            vid = voice
            r = await _http().post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{vid}?output_format=mp3_44100_128",
                json={"text": spoken, "model_id": choice["model"],
                      "voice_settings": {"stability": 0.5, "similarity_boost": 0.75, "speed": max(0.7, min(1.2, rate))}},
                headers={"xi-api-key": s.elevenlabs_api_key, "Accept": "audio/mpeg"})
        else:
            v = voice
            r = await _http().post(f"{s.openai_base_url.rstrip('/')}/audio/speech",
                                   json={"model": choice["model"], "voice": v, "input": spoken, "format": "mp3",
                                         "speed": max(0.25, min(4.0, rate))},
                                   headers={"Authorization": f"Bearer {s.openai_api_key}"})
        r.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise SpeechError(f"{choice['provider']} returned {e.response.status_code}") from e
    except httpx.HTTPError as e:
        raise SpeechError(f"couldn't reach {choice['provider']}") from e
    return r.content, "audio/mpeg"


async def generate_image_openai(prompt: str, width: int, height: int) -> bytes:
    import base64

    s = get_settings()
    choice = providers.image(s)
    size = "1024x1024" if abs(width - height) < 64 else ("1536x1024" if width > height else "1024x1536")
    r = await _http().post(f"{s.openai_base_url.rstrip('/')}/images/generations",
                           json={"model": choice["model"], "prompt": prompt, "size": size, "n": 1},
                           headers={"Authorization": f"Bearer {s.openai_api_key}"}, timeout=120)
    r.raise_for_status()
    item = r.json()["data"][0]
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    img = await _http().get(item["url"], timeout=60)
    img.raise_for_status()
    return img.content
