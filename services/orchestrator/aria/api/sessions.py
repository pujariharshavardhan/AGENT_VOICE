"""Session API (Appendix B.1): REST for lifecycle, one WebSocket per session for the event stream (§8.2)."""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from ..contracts.events import CLIENT_MESSAGE_TYPES
from ..db import Turn, User, db
from ..orchestration import checkin
from ..orchestration.turn import engine
from ..session.manager import sessions
from .deps import current_user

log = logging.getLogger("aria.api.sessions")
router = APIRouter(prefix="/v1", tags=["sessions"])


class OpenSession(BaseModel):
    userId: str | None = None
    surface: str = "web"


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    modality: str = Field(default="text", pattern="^(voice|text)$")
    attachments: list[str] = Field(default_factory=list, max_length=8)
    agentId: str | None = Field(default=None, max_length=64)
    # duplex front model: the short line it already spoke the moment the user finished ("Sure, writing that now.")
    bridge: str | None = Field(default=None, max_length=120)


class InterruptIn(BaseModel):
    heardText: str = ""


@router.post("/sessions")
async def open_session(body: OpenSession | None = None, user: User = Depends(current_user)):
    sess = sessions.open(user.id, (body.surface if body else "web")[:32])
    await sessions.state(sess, "idle")
    checkin.schedule_auto_brief(user, sess.id)      # first connect of the day (opt-in): spoken brief once
    try:                                            # "on startup" routines, at most once per 3 h
        from ..orchestration import routines
        await routines.fire_startup(user)
    except Exception:  # pragma: no cover - a routine must never block opening a session
        logging.getLogger("aria.sessions").warning("startup routines failed", exc_info=True)
    return {"sessionId": sess.id, "wsUrl": f"/v1/sessions/{sess.id}/events", "rtcToken": None,
            "user": {"id": user.id, "name": user.name}}


def _session_for(sid: str, user: User):
    sess = sessions.get(sid)
    if not sess or sess.user_id != user.id:
        raise HTTPException(404, "session not found")
    return sess


@router.get("/sessions/{sid}/events")
async def resync(sid: str, after: int = Query(0, ge=0), user: User = Depends(current_user)):
    return sessions.replay(_session_for(sid, user), after)


VOICE_TONES = {"frustrated", "excited", "urgent", "confused", "sad"}


@router.post("/sessions/{sid}/text")
async def send_text(sid: str, body: TextIn, user: User = Depends(current_user)):
    sess = _session_for(sid, user)
    checkin.note_activity(user.id)
    if body.modality == "voice":
        sess.voice_bridge = (body.bridge or "").strip()
    turn_id = await engine.submit(sess, body.text, body.modality, attachments=body.attachments, agent_id=body.agentId)
    return {"turnId": turn_id}


@router.post("/sessions/{sid}/interrupt")
async def interrupt(sid: str, body: InterruptIn | None = None, user: User = Depends(current_user)):
    await engine.interrupt(_session_for(sid, user), body.heardText if body else "")
    return {"ok": True}


@router.websocket("/sessions/{sid}/events")
async def events(ws: WebSocket, sid: str, after: int = 0):
    sess = sessions.get(sid)
    if sess is None:
        await ws.close(code=4404)
        return
    await ws.accept()
    q = sessions.subscribe(sess)
    from ..orchestration.common import load_user
    user = load_user(sess.user_id)

    async def pump() -> None:
        for ev in sessions.replay(sess, after):
            await ws.send_text(json.dumps(ev, default=str))
        while True:
            ev = await q.get()
            await ws.send_text(json.dumps(ev, default=str))

    sender = asyncio.create_task(pump())
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            t = msg.get("t")
            if t not in CLIENT_MESSAGE_TYPES:
                continue
            if t == "ping":
                await ws.send_text(json.dumps({"t": "pong"}))
            elif t == "asr.partial":
                text = str(msg.get("text", ""))[:2000]
                checkin.note_activity(sess.user_id)
                if sess.state not in {"listening"}:
                    await sessions.state(sess, "listening")
                await sessions.emit(sess, {"t": "asr.partial", "text": text, "stable": False, "confidence": 0.0})
                engine.prefetch(sess, text, list(user.groups or []))
            elif t == "asr.final":
                text = str(msg.get("text", "")).strip()[:4000]
                if text:
                    checkin.note_activity(sess.user_id)
                    tone = str(msg.get("tone") or "")
                    sess.voice_tone = tone if tone in VOICE_TONES else ""
                    sess.voice_bridge = str(msg.get("bridge") or "").strip()[:120]
                    await engine.submit(sess, text, "voice", msg.get("endOfSpeechAt"))
            elif t == "interrupt":
                await engine.interrupt(sess, str(msg.get("heardText", ""))[:4000])
            elif t == "metric":
                try:
                    ms = float(msg.get("firstAudioMs"))
                except (TypeError, ValueError):
                    continue
                if 0 < ms < 60000:
                    with db() as s:
                        row = s.get(Turn, msg.get("turnId"))
                        if row is None:
                            sess.pending_metrics[str(msg.get("turnId"))] = ms
                        elif row.session_id == sess.id:
                            row.first_audio_ms = ms
                            spans = list(row.spans or [])
                            spans.append({"name": "client.playback", "startMs": 0, "durationMs": ms,
                                          "attrs": {"first_audio_ms": ms, "measured": "client"}})
                            row.spans = spans
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        sessions.unsubscribe(sess, q)
