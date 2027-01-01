"""Provider resolution for the four model slots — LLM, STT, TTS, image — from the keys in `.env`.

`auto` picks the best configured provider; an explicit choice wins. Nothing here ever returns a secret: the
`/v1/providers` summary only says which provider and model fill each slot and whether it is configured."""
from __future__ import annotations

from typing import Any

from .config import Settings, get_settings

DEFAULTS = {
    "llm.anthropic": "claude-sonnet-5-5",
    "stt.deepgram": "nova-3",
    "stt.openai": "whisper-1",
    "tts.elevenlabs": "eleven_flash_v2_5",
    "tts.openai": "tts-1",
    "image.openai": "gpt-image-1",
}
# female by default everywhere (ElevenLabs "Rachel", OpenAI "nova", Piper "Jenny"); other voices are picked in Settings
VOICE_DEFAULTS = {"elevenlabs": "21m00Tcm4TlvDq8ikWAM", "openai": "nova", "piper": "en_GB-jenny_dioco-medium"}


def llm(s: Settings | None = None) -> dict[str, Any]:
    s = s or get_settings()
    p = s.llm_provider
    if p == "auto":
        p = "anthropic" if s.anthropic_api_key else "openai" if (s.openai_api_key or _custom_llm_key(s)) else "local"
    if p == "anthropic":
        return {"provider": "anthropic", "model": s.llm_model or DEFAULTS["llm.anthropic"],
                "configured": bool(s.anthropic_api_key)}
    if p == "openai":
        return _openai_compatible(s)
    return {"provider": "local", "model": "aria-local", "configured": True}


def _openai_compatible(s: Settings) -> dict[str, Any]:
    """The OpenAI-dialect slot. A preset (ARIA_LLM_PRESET) names the server; an explicit ARIA_LLM_BASE_URL that is
    not the config default still wins, so a custom port on a known server keeps working."""
    from .cognition import presets
    pid = presets.active_preset_id(s)
    preset = presets.get(pid)
    explicit = (s.llm_base_url or "").rstrip("/")
    has_explicit = bool(explicit) and explicit not in presets.SENTINEL_BASE_URLS
    model = s.llm_model or (s.model_t1 if not s.model_t1.startswith("aria-local") else "")
    if preset and pid != "openai":
        base = explicit if has_explicit or not preset["base_url"] else preset["base_url"]
        key = s.llm_api_key
        model = model or preset["default_model_hint"]
    elif pid == "openai":
        base = s.openai_base_url if not has_explicit else explicit
        key = s.openai_api_key or s.llm_api_key
        model = model or (preset or {}).get("default_model_hint", "")
    else:   # legacy behaviour: the default base URL is a sentinel meaning "use OpenAI's" when an OpenAI key exists
        base = s.openai_base_url if s.openai_api_key and not has_explicit else s.llm_base_url
        key = s.openai_api_key or s.llm_api_key
    base = presets.normalise_base_url(base)
    real_key = bool(key and key != "not-needed")
    return {"provider": "openai-compatible", "base_url": base, "baseUrl": base, "preset": pid or None, "model": model,
            "configured": bool(real_key and model) or presets.is_loopback(base), "key": key}


def _custom_llm_key(s: Settings) -> bool:
    return bool(s.llm_api_key and s.llm_api_key != "not-needed")


def stt(s: Settings | None = None) -> dict[str, Any]:
    s = s or get_settings()
    p = s.stt_provider
    if p in {"auto", "gateway"} and s.asr_api_key and s.asr_base_url or p == "gateway":
        from .perception.gateway import stt_engines
        eng = stt_engines()
        return {"provider": "gateway", "model": " → ".join(f"{e.name}" for e in eng) or "not set",
                "configured": bool(eng), "engines": [e.name for e in eng]}
    if p == "auto":
        p = "deepgram" if s.deepgram_api_key else "openai" if s.openai_api_key else "browser"
    if p == "deepgram":
        return {"provider": "deepgram", "model": s.stt_model or DEFAULTS["stt.deepgram"], "configured": bool(s.deepgram_api_key)}
    if p == "openai":
        return {"provider": "openai", "model": s.stt_model or DEFAULTS["stt.openai"], "configured": bool(s.openai_api_key)}
    return {"provider": "browser", "model": "Web Speech API", "configured": False}


def tts(s: Settings | None = None) -> dict[str, Any]:
    s = s or get_settings()
    p = s.tts_provider
    if p in {"auto", "gateway"} and (s.gw_tts_api_key or s.maya_tts_api_key) or p == "gateway":
        from .perception.gateway import tts_engines
        eng = tts_engines()
        return {"provider": "gateway", "model": " → ".join(e.name for e in eng) or "not set",
                "voice": s.gw_tts_voice or "default", "configured": bool(eng), "engines": [e.name for e in eng]}
    if p == "auto":
        p = "elevenlabs" if s.elevenlabs_api_key else "openai" if s.openai_api_key else "piper"
    if p == "elevenlabs":
        return {"provider": "elevenlabs", "model": s.tts_model or DEFAULTS["tts.elevenlabs"],
                "voice": s.tts_voice or VOICE_DEFAULTS["elevenlabs"], "configured": bool(s.elevenlabs_api_key)}
    if p == "openai":
        return {"provider": "openai", "model": s.tts_model or DEFAULTS["tts.openai"],
                "voice": s.tts_voice or VOICE_DEFAULTS["openai"], "configured": bool(s.openai_api_key)}
    from .perception.tts import available_voices
    return {"provider": "piper", "model": "piper (local neural)", "voice": s.tts_voice or VOICE_DEFAULTS["piper"],
            "configured": bool(available_voices())}


def image(s: Settings | None = None) -> dict[str, Any]:
    s = s or get_settings()
    p = s.image_provider
    if p == "auto":
        p = "openai" if s.openai_api_key else "pollinations"
    if p == "openai":
        return {"provider": "openai", "model": s.image_model or DEFAULTS["image.openai"], "configured": bool(s.openai_api_key)}
    return {"provider": "pollinations", "model": "flux (free)", "configured": True}


def _hint(key: str) -> str | None:
    return f"••••{key[-4:]}" if key and key != "not-needed" and len(key) >= 8 else None


def summary() -> dict[str, Any]:
    s = get_settings()
    out = {"llm": llm(s), "stt": stt(s), "tts": tts(s), "image": image(s)}
    keys = {"anthropic": s.anthropic_api_key, "openai": s.openai_api_key, "deepgram": s.deepgram_api_key,
            "elevenlabs": s.elevenlabs_api_key, "openai-compatible": s.openai_api_key or s.llm_api_key,
            "gateway": ""}
    for v in out.values():
        v.pop("key", None)        # never expose secrets — only a 4-character hint
        v["keyHint"] = _hint(keys.get(v["provider"], ""))
    if out["llm"]["provider"] == "openai-compatible":
        out["llm"]["keyHint"] = _hint(s.openai_api_key or s.llm_api_key if out["llm"].get("preset") in (None, "openai")
                                      else s.llm_api_key)
    try:                          # last Test-connection result for the active model (vision / tool support)
        from .cognition import probe
        llm_ = out["llm"]
        base = probe.ANTHROPIC_KEY if llm_["provider"] == "anthropic" else llm_.get("base_url", "")
        llm_["caps"] = probe.cached_caps(base, llm_.get("model", "")) if llm_["provider"] != "local" else None
    except Exception:
        out["llm"]["caps"] = None
    return out
