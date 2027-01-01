"""Full-duplex voice: a speech-native front model + the AYRA backend brain (the "duplex front end + backend LLM"
design: streaming speech encoder → decoder that decides silence / turn / tool call → backend LLM → streaming speech).

    browser mic (16 kHz PCM, echo-cancelled) ──► /v1/live/{sid} ──► Gemini Live (speech in, speech out, its own VAD,
    barge-in, end-of-turn) ──tool call──► ask_ayra ──► the normal AYRA turn (Claude + 100 agents + tools, shown in the
    chat with code, cards and sources) ──answer──► Gemini Live speaks it ──► browser speaker (24 kHz PCM)

The browser never sees the Gemini key: this endpoint holds the upstream socket. Greetings and small talk are answered
by the front model at once; anything substantive goes to the backend, with a short spoken bridge while it works.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
import re
import time
from collections import deque

import websockets
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from ..config import get_settings
from ..db import Turn, db
from ..orchestration.turn import engine
from ..session.manager import sessions
from ..web import grounded

log = logging.getLogger("aria.live")
router = APIRouter(prefix="/v1/live", tags=["voice"])

LIVE_MODEL = os.environ.get("ARIA_LIVE_MODEL", "gemini-3.8-live")
LIVE_URL = ("wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
VOICES = {"aoede", "kore", "leda", "sulafat", "zephyr", "puck", "charon", "achird", "orus", "fenrir"}
# spoken the instant the backend is called (pre-synthesised in the same voice, so they play with no wait)
BRIDGES = ["One moment.", "Let me check that.", "Sure, on it.", "Give me a second.", "Okay, working on it."]

ASK = {
    "name": "ask_ayra",
    "description": ("AYRA's brain: Claude with 100 specialist agents and the user's computer, files, apps, calendar, "
                    "email, web search, news, weather, code writing and website building. Use it for every request "
                    "except greetings, thanks and small talk."),
    "parameters": {"type": "OBJECT", "required": ["request"], "properties": {
        "request": {"type": "STRING", "description": "The user's request, complete and in their words, with any "
                                                     "context from the conversation resolved (what 'it'/'that' means)."}}},
}


def available() -> bool:
    return bool(grounded.key()) and os.environ.get("ARIA_LIVE", "on").lower() not in {"off", "0", "false"}


@router.get("/status")
async def status():
    return {"available": available(), "model": LIVE_MODEL}


def _system(name: str) -> str:
    return f"""You are AYRA, {name}'s voice assistant, in a live spoken conversation. You are the voice: you listen,
take turns and speak. The real brain is the tool ask_ayra.

- Call ask_ayra for EVERYTHING except greetings, thanks, small talk and conversation control. That includes questions,
  facts, explanations, opinions, writing, code, opening apps or websites, playing music, weather, news, reminders, and
  anything about the user or their computer.
- Pass the request faithfully and completely, in the user's words, with context from the conversation resolved.
- Never answer those from your own knowledge, never invent results, and never say something was done unless
  ask_ayra's result says it was.
- When ask_ayra's result arrives, say it naturally and briefly in the user's language. Never read code, URLs, file
  paths, tables or markdown aloud: say it's on the screen. Don't add facts of your own.
- Keep it short and conversational; the user can interrupt you at any time — stop and listen when they do.
- If what you heard is unclear or cut off, ask a short question instead of guessing.
- Never mention tools, models or how you work."""


_CODE = re.compile(r"```.*?(?:```|$)", re.S)


def _speakable(reply: str) -> str:
    t = _CODE.sub(" [code is shown on the screen] ", reply or "")
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"^\s*[#>|-]+\s*", "", t, flags=re.M)
    t = re.sub(r"[*_]{1,3}", "", t)
    return re.sub(r"\s+", " ", t).strip()[:3500]


async def _ask_backend(sid: str, request: str) -> dict:
    """Run one normal AYRA turn (it streams to the chat as usual) and hand its reply to the voice."""
    sess = sessions.get(sid)
    if sess is None:
        return {"error": "session closed"}
    sess.from_live = True                       # spoken conversation: normal effort, not the deep-work tier
    turn_id = await engine.submit(sess, request, "text")
    task = sess.current_task
    try:
        if task:
            await asyncio.wait_for(asyncio.shield(task), timeout=120)
    except asyncio.TimeoutError:
        return {"answer": "That's taking longer than expected — it'll appear on the screen when it's ready."}
    finally:
        sess.from_live = False
    with db() as s:
        t = s.execute(select(Turn).where(Turn.id == turn_id)).scalar_one_or_none()
        reply = t.reply_text if t else ""
    return {"answer": _speakable(reply) or "Done — it's on the screen."}


# ── session resumption ───────────────────────────────────────────────────────────────────────────────────────────
# Gemini Live sessions are short-lived: the server sends `goAway` some time before it drops the socket, and it issues
# resumption handles while the conversation is in a resumable state. AYRA keeps the newest handle per ARIA session —
# in this process's memory only, never in the database and never on the browser socket — so that a goAway (or a
# dropped upstream socket) is answered by quietly opening a new upstream connection that carries the same context,
# while the browser socket stays open and the user's mic audio is held for the few seconds the swap takes.
HANDLE_TTL_S = 2 * 3600 - 300                  # Gemini handles stay valid for about two hours; expire ours a bit sooner
RESUME_TIMEOUT_S = 10.0                        # connect + setupComplete on the new socket
RESUME_BUFFER_BYTES = 16000 * 2 * 5            # ≈5 s of 16 kHz PCM16 mic audio held during a swap
MAX_UNPLANNED_RESUMES = 3                      # consecutive silent drops we try to heal before giving up
_HANDLES: dict[str, tuple[str, float]] = {}


def _save_handle(sid: str, handle: str) -> None:
    now = time.monotonic()
    for k in [k for k, (_, at) in _HANDLES.items() if now - at > HANDLE_TTL_S]:
        _HANDLES.pop(k, None)                  # expired handles of sessions that never came back
    _HANDLES[sid] = (handle, now)


def saved_handle(sid: str) -> str | None:
    rec = _HANDLES.get(sid)
    if rec is None:
        return None
    if time.monotonic() - rec[1] > HANDLE_TTL_S:
        _HANDLES.pop(sid, None)
        return None
    return rec[0]


def forget_handle(sid: str) -> None:
    _HANDLES.pop(sid, None)


async def connect_upstream():
    """Open one upstream Gemini Live socket. A module-level factory so tests can substitute a fake connection."""
    return await websockets.connect(LIVE_URL, additional_headers={"x-goog-api-key": grounded.key()},
                                    max_size=None, open_timeout=10)


def _setup_message(user_name: str, vname: str, handle: str | None) -> dict:
    return {"setup": {
        "model": f"models/{LIVE_MODEL}",
        "generationConfig": {"responseModalities": ["AUDIO"],
                             "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": vname}}}},
        "systemInstruction": {"parts": [{"text": _system(user_name)}]},
        "tools": [{"functionDeclarations": [ASK]}],
        "inputAudioTranscription": {}, "outputAudioTranscription": {},
        # The browser decides turns (neural VAD + semantic end-of-turn) and says so explicitly: a thinking pause never
        # ends the user's turn, and audio outside a turn (AYRA's own echo, the room) is never treated as the user.
        "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}},
        # resumable sessions + a sliding context window, so long conversations neither hit the context limit nor end
        # when the service rotates the connection
        "sessionResumption": {"handle": handle},
        "contextWindowCompression": {"slidingWindow": {}},
    }}


def _note_resumption(sid: str, m: dict) -> None:
    upd = m.get("sessionResumptionUpdate") or {}
    if upd.get("resumable") and upd.get("newHandle"):
        _save_handle(sid, str(upd["newHandle"]))


class _UpstreamLink:
    """The current upstream socket, swappable mid-conversation. While a swap is in progress, everything the browser
    sends is held in order; audio beyond ≈5 s is dropped oldest-first (turn markers and typed text are always kept)."""

    def __init__(self, sock) -> None:
        self.sock = sock
        self.swapping = False
        self._held: deque[tuple[str, int]] = deque()
        self._held_audio = 0
        self.dropped_audio = 0

    async def send(self, payload: str, audio_bytes: int = 0) -> None:
        if not self.swapping:
            try:
                await self.sock.send(payload)
                return
            except websockets.ConnectionClosed:
                # The upstream dropped under us. Don't let the browser→Gemini pump die (that would end the whole
                # session before the downstream pump can heal it): start holding; the downstream pump either swaps
                # in a resumed socket and flushes this, or ends the session.
                self.swapping = True
        self._held.append((payload, audio_bytes))
        self._held_audio += audio_bytes
        while self._held_audio > RESUME_BUFFER_BYTES:
            idx = next((i for i, (_, n) in enumerate(self._held) if n), None)
            if idx is None:
                break
            _, n = self._held[idx]
            del self._held[idx]
            self._held_audio -= n
            self.dropped_audio += n

    def hold(self) -> None:
        self.swapping = True

    async def release(self) -> None:
        """Flush what was held to the (new) socket, in order, then go back to sending straight through."""
        while self._held:
            payload, n = self._held.popleft()
            self._held_audio -= n
            await self.sock.send(payload)
        self._held_audio = 0
        self.swapping = False

    def discard(self) -> None:
        self._held.clear()
        self._held_audio = 0
        self.swapping = False


async def _close_quietly(sock) -> None:
    try:
        await sock.close()
    except Exception:  # noqa: BLE001
        pass


@router.websocket("/{sid}")
async def live(ws: WebSocket, sid: str, voice: str = "Aoede", resume: int = 0):
    sess = sessions.get(sid)
    if sess is None or not available():
        await ws.close(code=4404 if sess is None else 4503)
        return
    await ws.accept()
    from ..orchestration.common import load_user
    user = load_user(sess.user_id)
    uname = getattr(user, "name", "") or "the user"
    vname = voice.capitalize() if voice.lower() in VOICES else "Aoede"
    # A fresh voice session starts a fresh spoken context; ?resume=1 (the browser reconnecting) picks the old one up.
    if not resume:
        forget_handle(sid)
    first_handle = saved_handle(sid) if resume else None
    try:
        link = _UpstreamLink(await connect_upstream())
    except Exception as e:  # noqa: BLE001
        await ws.send_text(json.dumps({"t": "error", "message": f"voice service unreachable ({type(e).__name__})"}))
        await ws.close(code=1011)
        return
    tools: dict[str, asyncio.Task] = {}

    async def send(ev: dict) -> None:
        try:
            await ws.send_text(json.dumps(ev))
        except Exception:  # noqa: BLE001
            pass

    async def run_tool(call: dict) -> None:
        cid, args = call.get("id"), call.get("args") or {}
        request = str(args.get("request") or "").strip()
        await send({"t": "bridge", "text": random.choice(BRIDGES)})
        await send({"t": "tool", "request": request})
        result = await _ask_backend(sid, request) if request else {"error": "empty request"}
        await send({"t": "tool_done"})
        try:
            await link.send(json.dumps({"toolResponse": {"functionResponses": [
                {"id": cid, "name": call.get("name", "ask_ayra"), "response": result}]}}))
        except Exception:  # noqa: BLE001
            pass
        tools.pop(cid or "", None)

    async def supersede() -> None:
        """The user said something new while the brain was still working on their last request ("stop", "actually,
        something else"): drop that request — its answer must not be read out later — and tell the voice model."""
        for cid, task in list(tools.items()):
            if task.done():
                continue
            task.cancel()
            tools.pop(cid, None)
            live_sess = sessions.get(sid)
            if live_sess is not None:
                await engine.interrupt(live_sess, "")
            await send({"t": "tool_done"})
            try:
                await link.send(json.dumps({"toolResponse": {"functionResponses": [{"id": cid, "name": "ask_ayra",
                    "response": {"cancelled": "The user spoke again before this finished, so it was dropped. "
                                              "Respond to what they just said; don't bring the old request back "
                                              "unless they ask."}}]}}))
            except Exception:  # noqa: BLE001
                pass

    async def await_setup(sock) -> None:
        while True:
            m = json.loads(await sock.recv())
            _note_resumption(sid, m)
            if "setupComplete" in m:
                return

    async def resume_upstream(reason: str) -> bool:
        """Open a new upstream socket with the saved handle and swap it in; the browser socket is untouched."""
        handle = saved_handle(sid)
        if not handle:
            return False
        link.hold()
        old, new = link.sock, None
        try:
            new = await asyncio.wait_for(connect_upstream(), RESUME_TIMEOUT_S)
            await new.send(json.dumps(_setup_message(uname, vname, handle)))
            await asyncio.wait_for(await_setup(new), RESUME_TIMEOUT_S)
        except asyncio.CancelledError:
            if new is not None:
                await _close_quietly(new)
            raise
        except Exception as e:  # noqa: BLE001
            log.info("live resumption failed after %s: %r", reason, e)
            if new is not None:
                await _close_quietly(new)
            link.discard()
            if new is not None:
                forget_handle(sid)          # the service took the socket but refused the handle: start clean next time
            return False
        link.sock = new
        await _close_quietly(old)
        try:
            await link.release()
        except Exception as e:  # noqa: BLE001
            log.info("live resumption: flushing held input failed: %r", e)
            link.discard()
            return False
        if link.dropped_audio:
            log.info("live resumption dropped %d bytes of held mic audio", link.dropped_audio)
            link.dropped_audio = 0
        await send({"t": "resumed"})
        return True

    async def downstream() -> None:
        """Gemini → browser: audio as binary frames, everything else as small JSON events."""
        ready = False
        unplanned = 0
        while True:
            sock = link.sock
            swapped = False
            try:
                async for raw in sock:
                    m = json.loads(raw)
                    _note_resumption(sid, m)            # held server-side only; never forwarded to the browser
                    if "setupComplete" in m:
                        ready = True
                        await send({"t": "ready", "model": LIVE_MODEL, "voice": vname})
                    sc = m.get("serverContent") or {}
                    if sc:
                        unplanned = 0
                    for p in (sc.get("modelTurn") or {}).get("parts", []):
                        data = (p.get("inlineData") or {}).get("data")
                        if data:
                            await ws.send_bytes(base64.b64decode(data))
                    if sc.get("inputTranscription", {}).get("text"):
                        await send({"t": "in", "text": sc["inputTranscription"]["text"]})
                    if sc.get("outputTranscription", {}).get("text"):
                        await send({"t": "out", "text": sc["outputTranscription"]["text"]})
                    if sc.get("interrupted"):
                        await send({"t": "interrupted"})
                    if sc.get("generationComplete"):
                        await send({"t": "generation_complete"})
                    if sc.get("turnComplete"):
                        await send({"t": "turn_complete"})
                    for call in (m.get("toolCall") or {}).get("functionCalls", []):
                        tools[call.get("id") or str(len(tools))] = asyncio.create_task(run_tool(call))
                    for cid in (m.get("toolCallCancellation") or {}).get("ids", []):
                        t = tools.pop(cid, None)
                        if t:
                            t.cancel()
                    if "goAway" in m:
                        if await resume_upstream("goAway"):
                            swapped = True
                            break
                        await send({"t": "reconnect"})
                        return
            except websockets.ConnectionClosed:
                pass
            if swapped:
                continue
            # The upstream socket ended without a goAway. If the conversation was running, try to heal it silently.
            if ready:
                if unplanned < MAX_UNPLANNED_RESUMES:
                    unplanned += 1
                    if await resume_upstream("upstream closed"):
                        continue
                # could not heal it here: let the browser reopen with ?resume=1 (it caps its own retries)
                await send({"t": "reconnect"})
            elif first_handle:
                # the browser asked to resume but the service refused the handle: start clean on the next attempt
                forget_handle(sid)
                await send({"t": "reconnect"})
            return

    async def upstream() -> None:
        """Browser → Gemini: binary = 16 kHz PCM mic audio; text = control ({"t":"text"} typed, {"t":"end"})."""
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            if msg.get("bytes"):
                await link.send(json.dumps({"realtimeInput": {"audio": {
                    "data": base64.b64encode(msg["bytes"]).decode(), "mimeType": "audio/pcm;rate=16000"}}}),
                    audio_bytes=len(msg["bytes"]))
            elif msg.get("text"):
                c = json.loads(msg["text"])
                if c.get("t") == "text" and c.get("text"):
                    await link.send(json.dumps({"clientContent": {"turns": [
                        {"role": "user", "parts": [{"text": str(c["text"])[:4000]}]}], "turnComplete": True}}))
                elif c.get("t") == "activity_start":           # the user started talking (also interrupts AYRA)
                    await link.send(json.dumps({"realtimeInput": {"activityStart": {}}}))
                elif c.get("t") == "activity_end":             # the user finished their turn: reply now
                    await supersede()
                    await link.send(json.dumps({"realtimeInput": {"activityEnd": {}}}))
                elif c.get("t") == "end":
                    return

    try:
        await link.send(json.dumps(_setup_message(uname, vname, first_handle)))
        done, pending = await asyncio.wait({asyncio.create_task(downstream()), asyncio.create_task(upstream())},
                                           return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for t in done:
            if t.exception() and not isinstance(t.exception(), (WebSocketDisconnect, websockets.ConnectionClosed)):
                log.warning("live session ended: %r", t.exception())
                await send({"t": "error", "message": "The voice connection dropped — reconnecting."})
    finally:
        for t in tools.values():
            t.cancel()
        await _close_quietly(link.sock)
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


async def prewarm_bridges() -> None:
    """Synthesize the bridge phrases once (server TTS cache) so they play instantly."""
    if not available():
        return
    from ..perception import gemini_tts
    for b in BRIDGES:
        try:
            await gemini_tts.synthesize(b, "gemini:Aoede")
        except Exception:  # noqa: BLE001
            return
