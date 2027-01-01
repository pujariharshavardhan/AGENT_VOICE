"""Server-side neural TTS (§3.5) — Piper, fully local, CPU, no network. Faster than real time on one core, which is
what lets the client synthesise clause by clause and start speaking before the answer has finished generating.

Pronunciation is fixed before synthesis, not after: the deterministic normaliser (dates, currency, units, IDs,
acronyms) runs first, then a house lexicon respells names the voices get wrong. Voices are pinned files under
`data/voices/` (download: `python -m piper.download_voices --data-dir data/voices en_GB-jenny_dioco-medium`)."""
from __future__ import annotations

import io
import json
import logging
import re
import threading
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..config import SERVICE_ROOT
from . import lang as _lang
from . import lexicon as _lexicon
from .normalize import normalize_for_speech, normalize_light

log = logging.getLogger("aria.tts")
VOICE_DIR = SERVICE_ROOT / "data" / "voices"
DEFAULT_VOICE = "en_GB-jenny_dioco-medium"   # the house voice: female, British (one voice for every reply)
MALE_VOICE = "en_GB-alan-medium"
NAMES = {
    "en_GB-alan-medium": ("Alan · British", "male"),
    "en_GB-jenny_dioco-medium": ("Jenny · British (house voice)", "female"),
    "en_US-ryan-high": ("Ryan · American (high quality)", "male"),
    "en_US-lessac-medium": ("Lessac · American", "female"),
    # Indian-language Piper voices (install with piper.download_voices) — known genders so the fallback keeps them
    "hi_IN-priyamvada-medium": ("Priyamvada · Hindi", "female"),
    "hi_IN-pratham-medium": ("Pratham · Hindi", "male"),
    "hi_IN-rohan-medium": ("Rohan · Hindi", "male"),
    "ml_IN-meera-medium": ("Meera · Malayalam", "female"),
    "ml_IN-arjun-medium": ("Arjun · Malayalam", "male"),
    "te_IN-maya-medium": ("Maya · Telugu", "female"),
    "te_IN-padmavathi-medium": ("Padmavathi · Telugu", "female"),
    "te_IN-venkatesh-medium": ("Venkatesh · Telugu", "male"),
}

# Pronunciation fixes live in perception/lexicon.py (built-in + user + per-voice layers); kept here for old callers.
LEXICON = _lexicon.BUILTIN
# Script-family fallbacks for Piper voices: Marathi / Nepali text is Devanagari, which a Hindi voice can read.
_LANG_FAMILY = {"mr": ["hi"], "ne": ["hi"]}


def prepare(text: str, voice: str | None = None, lang: str | None = None) -> str:
    """Text exactly as a voice should read it. Every engine (Piper, Gemini, ElevenLabs, OpenAI, gateway) goes through
    here, so the user's pronunciation dictionary is applied once and everywhere. English-only rules (rupees, percent,
    units, ticket keys) are skipped when the text is written in an Indian script."""
    t = text.replace("°C", " degrees Celsius").replace("°", " degrees")
    if _lang.is_non_latin(t):
        t = normalize_light(t)
    else:
        t = normalize_for_speech(t, acronyms=False)
    t = _lexicon.apply(t, voice)
    t = re.sub(r"[“”\"]", "", t)
    return t.strip()


def is_local_voice(voice: str | None) -> bool:
    """True for an installed Piper voice id (e.g. en_GB-jenny_dioco-medium)."""
    return bool(voice) and (VOICE_DIR / f"{voice}.onnx").exists()


def voice_lang(voice_id: str) -> str:
    """Base language of a Piper voice id: 'hi_IN-priyamvada-medium' → 'hi'."""
    return voice_id.split("-")[0].split("_")[0].lower()


def _family(b: str) -> list[str]:
    return [b, *_LANG_FAMILY.get(b, [])]


def voice_for_lang(lang: str | None, gender: str = "female") -> str | None:
    """An installed Piper voice for `lang` (base or BCP-47) of the same gender, or None. The exact locale
    ('hi_IN') is preferred over another region of the same language; gender must match (unknown never counts)."""
    want = _lang.base(lang)
    if not want:
        return None
    voices = available_voices()
    tag = (_lang.locale(lang) or "").replace("-", "_").lower()
    for b in _family(want):
        same = [v for v in voices if voice_lang(v["id"]) == b and v["gender"] == gender]
        if same:
            same.sort(key=lambda v: (not v["id"].lower().startswith(tag + "-"), v["id"]))
            return same[0]["id"]
    return None


def local_voice_for(voice: str | None, gender: str = "female", lang: str | None = None) -> str:
    """The Piper voice to speak with when the chosen voice's engine is unavailable: the chosen voice itself if it is a
    Piper voice, otherwise a Piper voice of the same gender (female by default), so the voice never flips mid-answer.
    For a non-English `lang` an installed voice of that language and the same gender wins; with none installed it
    falls back to the house voice exactly as for English."""
    if lang and not _lang.is_english(lang):
        want = _lang.base(lang) or ""
        if is_local_voice(voice) and voice_lang(voice) in _family(want):  # type: ignore[arg-type]
            return voice  # type: ignore[return-value]
        g = NAMES[voice][1] if is_local_voice(voice) and voice in NAMES else gender
        match = voice_for_lang(lang, g)
        if match:
            return match
    if is_local_voice(voice):
        return voice  # type: ignore[return-value]
    want_v = MALE_VOICE if gender == "male" else DEFAULT_VOICE
    if is_local_voice(want_v):
        return want_v
    same = sorted((v for v in available_voices() if v["gender"] == gender), key=lambda v: voice_lang(v["id"]) != "en")
    same = [v["id"] for v in same]
    return same[0] if same else DEFAULT_VOICE


def can_read(voice_id: str, text: str) -> bool:
    """False when a Piper voice would be handed text in a script it has no phonemes for (Hindi text, English voice)."""
    d = _lang.detect_script(text)
    if d is None or d == "en":
        return True
    vb = voice_lang(voice_id)
    return d in _family(vb) or vb in _family(d)


def available_voices() -> list[dict[str, Any]]:
    out = []
    for f in sorted(VOICE_DIR.glob("*.onnx")):
        vid = f.name[:-5]
        cfg = Path(str(f) + ".json")
        lang = vid.split("-")[0].replace("_", "-")
        name, gender = NAMES.get(vid, (vid, "unknown"))
        if cfg.exists():
            out.append({"id": vid, "name": name, "lang": lang, "engine": "piper", "gender": gender})
    return out


_lock = threading.Lock()


@lru_cache(maxsize=4)
def _voice(vid: str):
    from piper import PiperVoice  # lazy: keeps startup fast and the dependency optional

    path = VOICE_DIR / f"{vid}.onnx"
    if not path.exists():
        raise FileNotFoundError(vid)
    return PiperVoice.load(str(path))


def synthesize(text: str, voice: str | None = None, rate: float = 1.0, lang: str | None = None) -> bytes:
    """Returns a complete WAV file. `rate` > 1 speaks faster (Piper length_scale is its inverse). Pick a voice for a
    language with `local_voice_for(..., lang=...)`; `lang` is accepted here for symmetry with the cloud engines."""
    from piper import SynthesisConfig

    vid = voice if voice and (VOICE_DIR / f"{voice}.onnx").exists() else DEFAULT_VOICE
    v = _voice(vid)
    cfg = SynthesisConfig(length_scale=max(0.5, min(2.0, 1.0 / max(rate, 0.1))), noise_scale=0.6, noise_w_scale=0.8)
    buf = io.BytesIO()
    with _lock, wave.open(buf, "wb") as wf:   # onnxruntime session is not re-entrant per voice
        v.synthesize_wav(prepare(text, vid, lang) or ".", wf, syn_config=cfg)
    return buf.getvalue()


def warm() -> None:
    try:
        synthesize("Ready.")
        log.info("piper voice %s warm", DEFAULT_VOICE)
    except Exception as e:  # TTS is optional; the client falls back to browser speech
        log.warning("server TTS unavailable: %s", e)


def status() -> dict[str, Any]:
    voices = available_voices()
    return {"engine": "piper (local neural)" if voices else "browser speechSynthesis", "voices": len(voices),
            "default": DEFAULT_VOICE if voices else None}


__all__ = ["synthesize", "available_voices", "prepare", "warm", "status", "DEFAULT_VOICE", "MALE_VOICE", "is_local_voice",
           "local_voice_for", "voice_for_lang", "voice_lang", "can_read", "json"]
