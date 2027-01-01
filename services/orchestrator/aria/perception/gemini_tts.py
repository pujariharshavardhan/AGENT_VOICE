"""Natural neural voices from Gemini TTS, using the Gemini key the assistant already has.

Sits between the self-hosted speech gateway (first, when reachable) and local Piper (last resort):
  gateway → ElevenLabs/OpenAI (if configured) → Gemini → Piper → browser speech.

Latency: the audio is STREAMED from Gemini (first audio ≈1.5 s, generation ≈3× faster than real time) and handed back
as one WAV per clause; the client already synthesises the next clause while the current one plays, so only the first
clause of an answer waits. Short phrases repeat a lot ("Sure.", "Okay, one moment.") and are cached.

Speed: Gemini ignores pace instructions reliably only some of the time (and may read them aloud), so "slower / faster"
is applied to the finished audio with a pitch-preserving time stretch (WSOLA) instead.
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
import wave
from collections import OrderedDict

import httpx
import numpy as np

from ..web import grounded

MODEL = os.environ.get("ARIA_TTS_GEMINI_MODEL", "gemini-3.8-flash-lite-tts")
RATE_HZ = 24000

# (voice, description) — Gemini prebuilt voices; ids are exposed as "gemini:<Name>"
VOICES: list[tuple[str, str, str]] = [
    ("Aoede", "Aoede — breezy, natural (female)", "female"),
    ("Kore", "Kore — calm, confident (female)", "female"),
    ("Leda", "Leda — young, light (female)", "female"),
    ("Sulafat", "Sulafat — warm (female)", "female"),
    ("Zephyr", "Zephyr — bright (female)", "female"),
    ("Puck", "Puck — upbeat (male)", "male"),
    ("Charon", "Charon — informative, deep (male)", "male"),
    ("Achird", "Achird — friendly (male)", "male"),
    ("Orus", "Orus — firm (male)", "male"),
    ("Fenrir", "Fenrir — lively (male)", "male"),
]
DEFAULT = "gemini:Aoede"
_NAMES = {v[0].lower(): v[0] for v in VOICES}

_cache: "OrderedDict[tuple[str, float, str, str], bytes]" = OrderedDict()
_down_until = 0.0
_client: httpx.AsyncClient | None = None


class GeminiTTSError(RuntimeError):
    pass


def available() -> bool:
    if os.environ.get("ARIA_TTS_GEMINI", "on").lower() in {"off", "0", "false", "no"}:
        return False
    return bool(grounded.key()) and time.time() >= _down_until


def voices() -> list[dict]:
    return [{"id": f"gemini:{n}", "name": f"{d} · Gemini", "lang": "en", "engine": "gemini", "gender": g} for n, d, g in VOICES]


def gender(voice: str | None) -> str:
    """'male' or 'female' for a gemini:<Name> id (female when unknown — the house voice is female)."""
    name = voice_name(voice)
    return next((g for n, _d, g in VOICES if n == name), "female")


def voice_name(voice: str | None) -> str:
    if voice and voice.lower().startswith("gemini:"):
        return _NAMES.get(voice.split(":", 1)[1].lower(), "Aoede")
    return "Aoede"


def _wav(pcm: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE_HZ)
        w.writeframes(np.clip(pcm, -32768, 32767).astype("<i2").tobytes())
    return buf.getvalue()


def time_stretch(x: np.ndarray, rate: float, sr: int = RATE_HZ) -> np.ndarray:
    """WSOLA: change speed by `rate` (>1 faster) without changing pitch."""
    if abs(rate - 1.0) < 0.03 or len(x) < sr // 10:
        return x
    x = x.astype(np.float32)
    win = int(sr * 0.030)                       # 30 ms frames, 50% overlap
    hop_out = win // 2
    hop_in = hop_out * rate
    tol = int(sr * 0.010)                       # search ±10 ms for the best-aligned frame
    w = np.hanning(win).astype(np.float32)
    n_frames = int((len(x) - win - tol) / hop_in)
    if n_frames < 2:
        return x
    out = np.zeros(n_frames * hop_out + win, dtype=np.float32)
    norm = np.zeros_like(out)
    prev = x[:win]
    out[:win] += prev * w
    norm[:win] += w
    for i in range(1, n_frames):
        target = prev[hop_out:]                 # what naturally follows the last frame we used
        centre = int(i * hop_in)
        lo, hi = max(0, centre - tol), min(len(x) - win, centre + tol)
        if hi <= lo:
            break
        seg = x[lo:hi + len(target)]
        corr = np.correlate(seg, target, mode="valid")
        k = lo + int(np.argmax(corr))
        frame = x[k:k + win]
        o = i * hop_out
        out[o:o + win] += frame * w
        norm[o:o + win] += w
        prev = frame
    norm[norm < 1e-3] = 1.0
    return out / norm


def language_code(lang: str | None) -> str | None:
    """The BCP-47 languageCode to send for `lang`, or None for English / unknown (the voice's own default).
    The prebuilt voices are multilingual, so Hindi is spoken in the same (female) Aoede voice, just in Hindi."""
    from ..perception import lang as _lang
    if not lang or _lang.is_english(lang):
        return None
    return _lang.locale(lang)


async def synthesize(text: str, voice: str | None = None, rate: float = 1.0, lang: str | None = None) -> bytes:
    """WAV bytes for `text`. Raises GeminiTTSError (and backs off for a minute) on failure. A non-English `lang`
    ('hi-IN') keeps the same voice and adds speechConfig.languageCode."""
    global _client, _down_until
    key = grounded.key()
    if not key:
        raise GeminiTTSError("no Gemini key")
    name = voice_name(voice)
    rate = round(max(0.7, min(1.5, rate)), 2)
    code = language_code(lang)
    ck = (name, rate, text, code or "")
    if ck in _cache:
        _cache.move_to_end(ck)
        return _cache[ck]
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=3.0))
    chunks: list[bytes] = []
    speech: dict = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": name}}}
    if code:
        speech["languageCode"] = code
    try:
        async with _client.stream(
            "POST",
            f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:streamGenerateContent?alt=sse",
            headers={"x-goog-api-key": key},
            json={"contents": [{"parts": [{"text": text}]}],
                  "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": speech}},
        ) as r:
            if r.status_code != 200:
                await r.aread()
                raise GeminiTTSError(f"Gemini TTS HTTP {r.status_code}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                ev = json.loads(line[5:])
                for part in (ev.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
                    data = part.get("inlineData", {}).get("data")
                    if data:
                        chunks.append(base64.b64decode(data))
    except (httpx.HTTPError, ValueError) as e:
        _down_until = time.time() + 60
        raise GeminiTTSError(f"Gemini TTS unreachable: {type(e).__name__}") from e
    except GeminiTTSError:
        _down_until = time.time() + 60
        raise
    raw = b"".join(chunks)
    if len(raw) < 200:
        raise GeminiTTSError("Gemini TTS returned no audio")
    pcm = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32)
    pcm = time_stretch(pcm, rate)
    out = _wav(pcm)
    _cache[ck] = out
    if len(_cache) > 300:
        _cache.popitem(last=False)
    return out
