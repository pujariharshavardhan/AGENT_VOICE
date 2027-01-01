"""v1.3: generated media, server neural TTS and host "open in Chrome" for UI buttons."""
from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from ..db import User
from ..perception import tts
from ..security import audit
from ..tools.servers.base import ToolError
from ..tools.servers.host import open_in_chrome
from ..config import SERVICE_ROOT
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["v1.3"])
MEDIA_DIR = SERVICE_ROOT / "data" / "media"
_NAME = re.compile(r"^[a-f0-9]{8,64}\.(png|jpe?g|webp|gif)$")


@router.get("/media/{name}")
async def media(name: str):
    if not _NAME.fullmatch(name):                       # no path traversal: a fixed filename shape only
        raise HTTPException(404, "not found")
    path = MEDIA_DIR / name
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(path, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/tts/voices")
async def voices():
    """Every voice the user can pick. `default` is the female house voice used until they pick another."""
    from .. import providers
    from ..perception import cloud, gateway, gemini_tts
    v = tts.available_voices()
    choice = providers.tts()
    extra = []
    if gateway.tts_engines():
        extra.append({"id": "gateway", "name": f"{' → '.join(e.name for e in gateway.tts_engines())} (speech gateway)",
                      "lang": "en", "engine": "gateway", "gender": "unknown"})
    if choice["provider"] in {"elevenlabs", "openai"} and choice["configured"]:
        extra.append({"id": choice["voice"], "name": f"{choice['provider'].title()} · {choice['voice']} (configured)",
                      "lang": "en", "engine": choice["provider"], "gender": cloud.voice_gender(choice["voice"])})
    g = gemini_tts.voices() if gemini_tts.available() else []
    default = cloud.default_voice()
    engine = ("gemini" if default.startswith("gemini:") else "piper" if tts.is_local_voice(default)
              else choice["provider"])
    return {"voices": [*extra, *g, *v], "default": default, "engine": engine}


@router.get("/providers")
async def provider_status():
    from .. import providers
    from ..perception import gateway
    out = providers.summary()
    gw = await gateway.status()
    out["gateway"] = gw
    # browsers only use server speech when it can actually answer right now
    for k in ("stt", "tts"):
        if out[k]["provider"] == "gateway":
            out[k]["reachable"] = gw["reachable"]
    try:   # the failover ladder (Settings → Your AI key shows which rungs are resting)
        from ..cognition.ladder import ladder_status
        out["ladder"] = ladder_status()
    except Exception:  # pragma: no cover
        out["ladder"] = []
    return out


@router.post("/stt")
async def speech_to_text(file: UploadFile = File(...), language: str | None = Form(None)):
    from ..perception import cloud
    audio = await file.read()
    if not audio or len(audio) > 25 * 1024 * 1024:
        raise HTTPException(422, "audio missing or larger than 25 MB")
    try:
        return await cloud.transcribe(audio, file.content_type or "audio/webm", language)
    except cloud.SpeechError as e:
        raise HTTPException(503 if "configured" in str(e) else 502, str(e))


class TTSIn(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    voice: str | None = Field(default=None, max_length=80)
    rate: float = Field(default=1.0, ge=0.5, le=2.0)
    # speech language (BCP-47, e.g. "hi-IN"); omitted / "auto" = follow the text's script, English otherwise
    lang: str | None = Field(default=None, max_length=16, pattern=r"^(auto|[A-Za-z]{2,3}([-_][A-Za-z0-9]{2,8})*)$")


@router.post("/tts")
async def speak(body: TTSIn):
    from ..perception import cloud
    from ..perception import lang as speech_lang
    lang = None if not body.lang or body.lang == "auto" else body.lang
    try:                       # the chosen voice (or the female default) on its own engine …
        if lang:
            audio, mime = await cloud.synthesize(body.text, body.voice, body.rate, lang=lang)
        else:
            audio, mime = await cloud.synthesize(body.text, body.voice, body.rate)
        return Response(content=audio, media_type=mime, headers={"Cache-Control": "no-store"})
    except cloud.SpeechError:
        pass                   # … then the local neural voice; never silent
    # chosen engine unavailable: a local voice of the SAME gender (female by default), never a random other voice;
    # for Hindi / Indian-script text an installed voice of that language (same gender) when there is one
    # (Piper voices read only their own script, so romanised text stays with the house voice)
    spoken_lang = speech_lang.speech_lang(body.text, lang) if speech_lang.is_non_latin(body.text) else None
    body.voice = (tts.local_voice_for(body.voice, cloud.voice_gender(body.voice), spoken_lang) if spoken_lang
                  else tts.local_voice_for(body.voice, cloud.voice_gender(body.voice)))
    if not tts.available_voices():
        raise HTTPException(503, "no server voices installed — the client falls back to browser speech")
    if not tts.can_read(body.voice, body.text):
        # an English voice can't read Devanagari / Tamil …: let the browser speak it with a voice for that language
        raise HTTPException(503, f"no local voice installed for {spoken_lang} — the client falls back to browser speech")
    try:
        wav = await asyncio.to_thread(tts.synthesize, body.text, body.voice, body.rate)
    except Exception as e:
        raise HTTPException(500, f"synthesis failed: {type(e).__name__}")
    return Response(content=wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})


class OpenIn(BaseModel):
    url: str = Field(pattern=r"^https?://", max_length=2000)


@router.post("/actions/open")
async def open_url(body: OpenIn, user: User = Depends(current_user)):
    try:
        where = open_in_chrome(body.url)
    except ToolError as e:
        raise HTTPException(409, str(e))
    audit.write(actor=user.id, agent="human", tool="chrome.open", args={"url": body.url}, decision="allow",
                rule_id="ui_button", ok=True, result_summary=f"opened in {where}")
    return {"ok": True, "where": where}
