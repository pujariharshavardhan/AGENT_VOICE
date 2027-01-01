"""live-resumption — Gemini Live session resumption behind a browser socket that never closes.

A scripted fake replaces the upstream Gemini socket (via the `connect_upstream` factory): it issues a resumption
handle, then a goAway. The server must open a second upstream with that handle, hold the mic audio sent during the
swap and flush it to the new socket, tell the browser {t:'resumed'}, never leak the handle, and fall back to
{t:'reconnect'} only when resumption fails.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from aria.api import live

HANDLE = "resume-handle-SECRET-123"


class FakeUpstream:
    """A minimal stand-in for a websockets client connection, driven by a script reacting to what it receives."""

    def __init__(self, name: str, *, issue_handle: bool = False, go_away_on: str | None = None,
                 hold_setup: threading.Event | None = None, refuse_setup: bool = False, drop_on: str | None = None):
        self.name = name
        self.sent: list[dict] = []
        self.closed = False
        self.issue_handle = issue_handle
        self.go_away_on = go_away_on
        self.hold_setup = hold_setup
        self.refuse_setup = refuse_setup
        self.drop_on = drop_on
        self._q: asyncio.Queue = asyncio.Queue()       # created inside the app's event loop

    async def send(self, raw: str) -> None:
        m = json.loads(raw)
        self.sent.append(m)
        if "setup" in m:
            if self.refuse_setup:
                await self._q.put(None)
                return
            if self.hold_setup is not None:
                await asyncio.to_thread(self.hold_setup.wait, 10)
            await self._q.put({"setupComplete": {}})
            if self.issue_handle:
                await self._q.put({"sessionResumptionUpdate": {"newHandle": HANDLE, "resumable": True}})
            return
        text = (((m.get("clientContent") or {}).get("turns") or [{}])[0].get("parts") or [{}])[0].get("text")
        if text and text == self.drop_on:                # the upstream vanishes without a goAway
            await self._q.put(None)
        elif text and text == self.go_away_on:
            await self._q.put({"goAway": {"timeLeft": "5s"}})
        elif text:
            await self._q.put({"serverContent": {"outputTranscription": {"text": f"{self.name}:{text}"}}})

    async def recv(self) -> str:
        m = await self._q.get()
        if m is None:
            raise live.websockets.ConnectionClosedOK(None, None)
        return json.dumps(m)

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        m = await self._q.get()
        if m is None:
            raise StopAsyncIteration
        return json.dumps(m)

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            await self._q.put(None)

    # helpers for assertions
    def setups(self) -> list[dict]:
        return [m["setup"] for m in self.sent if "setup" in m]

    def audio(self) -> list[str]:
        return [m["realtimeInput"]["audio"]["data"] for m in self.sent
                if "audio" in (m.get("realtimeInput") or {})]


@pytest.fixture
def sid(client, monkeypatch):
    monkeypatch.setattr(live, "available", lambda: True)
    live._HANDLES.clear()
    return client.post("/v1/sessions", json={"surface": "test"}).json()["sessionId"]


def _factory(monkeypatch, specs: list):
    """Each upstream connect consumes the next spec: a dict of FakeUpstream kwargs, or an Exception to raise."""
    made: list[FakeUpstream] = []
    calls = threading.Event()

    async def connect():
        spec = specs[len(made)] if len(made) < len(specs) else RuntimeError("no more fakes")
        calls.set()
        if isinstance(spec, Exception):
            made.append(None)  # type: ignore[arg-type]
            raise spec
        f = FakeUpstream(f"up{len(made) + 1}", **spec)
        made.append(f)
        return f

    monkeypatch.setattr(live, "connect_upstream", connect)
    return made


def _recv_until(ws, t: str, seen: list) -> dict:
    for _ in range(50):
        msg = ws.receive()
        if msg.get("text") is not None:
            seen.append(msg["text"])
            e = json.loads(msg["text"])
            if e.get("t") == t:
                return e
    raise AssertionError(f"never got {t!r}; saw {seen}")


def test_setup_asks_for_resumption_and_sliding_window_and_keeps_aoede(client, sid, monkeypatch):
    made = _factory(monkeypatch, [{}])
    seen: list = []
    with client.websocket_connect(f"/v1/live/{sid}") as ws:
        ready = _recv_until(ws, "ready", seen)
        assert ready["voice"] == "Aoede"
        ws.send_text(json.dumps({"t": "end"}))
    setup = made[0].setups()[0]
    assert setup["sessionResumption"] == {"handle": None}
    assert setup["contextWindowCompression"] == {"slidingWindow": {}}
    assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Aoede"


def test_go_away_resumes_on_the_server_without_closing_the_browser_socket(client, sid, monkeypatch):
    gate = threading.Event()
    made = _factory(monkeypatch, [{"issue_handle": True, "go_away_on": "bye"}, {"hold_setup": gate}])
    seen: list = []
    frames = [bytes([i]) * 640 for i in range(1, 4)]
    with client.websocket_connect(f"/v1/live/{sid}") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "text", "text": "hello"}))
        _recv_until(ws, "out", seen)                       # the handle update has been processed by now
        assert live.saved_handle(sid) == HANDLE
        ws.send_text(json.dumps({"t": "text", "text": "bye"}))   # → goAway
        for _ in range(200):                                # wait until the second upstream is being set up
            if len(made) == 2 and made[1].setups():
                break
            time.sleep(0.02)
        assert len(made) == 2
        for f in frames:                                    # mic audio during the swap: held, not lost
            ws.send_bytes(f)
        ws.send_text(json.dumps({"t": "activity_end"}))
        time.sleep(0.3)
        assert made[1].audio() == []                        # nothing reaches the new socket before setupComplete
        gate.set()
        _recv_until(ws, "resumed", seen)
        # the same browser socket keeps working, now through the new upstream
        ws.send_text(json.dumps({"t": "text", "text": "still there?"}))
        out = _recv_until(ws, "out", seen)
        assert out["text"] == "up2:still there?"
        ws.send_text(json.dumps({"t": "end"}))
    first, second = made
    assert second.setups()[0]["sessionResumption"] == {"handle": HANDLE}
    assert second.setups()[0]["contextWindowCompression"] == {"slidingWindow": {}}
    import base64
    assert second.audio() == [base64.b64encode(f).decode() for f in frames]   # flushed, in order
    assert first.audio() == [] and first.closed
    kinds = [m for m in second.sent if "setup" not in m]
    assert "audio" in kinds[0]["realtimeInput"] and "activityEnd" in kinds[-2]["realtimeInput"]
    assert all(HANDLE not in t for t in seen)              # the handle never reaches the browser
    assert not any(json.loads(t).get("t") == "reconnect" for t in seen)


def test_failed_resume_falls_back_to_a_browser_reconnect_that_reuses_the_handle(client, sid, monkeypatch):
    made = _factory(monkeypatch, [{"issue_handle": True, "go_away_on": "bye"}, OSError("refused"), {}, {}])
    seen: list = []
    with client.websocket_connect(f"/v1/live/{sid}") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "text", "text": "hi"}))
        _recv_until(ws, "out", seen)
        ws.send_text(json.dumps({"t": "text", "text": "bye"}))
        _recv_until(ws, "reconnect", seen)
    assert all(HANDLE not in t for t in seen)
    # the service was unreachable, not the handle refused: the browser's ?resume=1 reconnect carries the context on
    with client.websocket_connect(f"/v1/live/{sid}?resume=1") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "end"}))
    assert made[2].setups()[0]["sessionResumption"] == {"handle": HANDLE}


def test_a_refused_handle_falls_back_and_the_next_reconnect_starts_clean(client, sid, monkeypatch):
    made = _factory(monkeypatch, [{"issue_handle": True, "go_away_on": "bye"}, {"refuse_setup": True}, {}])
    seen: list = []
    with client.websocket_connect(f"/v1/live/{sid}") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "text", "text": "hi"}))
        _recv_until(ws, "out", seen)
        ws.send_text(json.dumps({"t": "text", "text": "bye"}))
        _recv_until(ws, "reconnect", seen)
    assert made[1].closed and live.saved_handle(sid) is None
    with client.websocket_connect(f"/v1/live/{sid}?resume=1") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "end"}))
    assert made[2].setups()[0]["sessionResumption"] == {"handle": None}


def test_browser_reconnect_with_resume_reuses_the_stored_handle(client, sid, monkeypatch):
    made = _factory(monkeypatch, [{"issue_handle": True}, {}, {}])
    seen: list = []
    with client.websocket_connect(f"/v1/live/{sid}") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "text", "text": "hi"}))
        _recv_until(ws, "out", seen)
        ws.send_text(json.dumps({"t": "end"}))
    with client.websocket_connect(f"/v1/live/{sid}?resume=1") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "end"}))
    assert made[1].setups()[0]["sessionResumption"] == {"handle": HANDLE}
    # a fresh start (no ?resume) never reuses an old spoken context
    with client.websocket_connect(f"/v1/live/{sid}") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "end"}))
    assert made[2].setups()[0]["sessionResumption"] == {"handle": None}


def test_held_audio_is_bounded_to_about_five_seconds():
    class Sink:
        def __init__(self):
            self.sent: list[str] = []

        async def send(self, p):
            self.sent.append(p)

    async def go():
        link = live._UpstreamLink(Sink())
        link.hold()
        await link.send("start-marker")
        chunk = 32000                                    # one second of 16 kHz PCM16
        for i in range(8):
            await link.send(f"audio{i}", audio_bytes=chunk)
        await link.send("end-marker")
        await link.release()
        return link

    link = asyncio.run(go())
    sent = link.sock.sent
    assert sent[0] == "start-marker" and sent[-1] == "end-marker"     # control messages are never dropped
    assert [s for s in sent if s.startswith("audio")] == [f"audio{i}" for i in range(3, 8)]
    assert link.dropped_audio == 3 * 32000 and not link.swapping


def test_link_holds_input_when_the_upstream_closed_under_it():
    """A send on a dropped upstream must not kill the browser→Gemini pump (that would end the session before the
    downstream pump could heal it); the payload is held for the resumed socket instead."""
    class Dead:
        async def send(self, raw):
            raise live.websockets.ConnectionClosedOK(None, None)

    link = live._UpstreamLink(Dead())
    asyncio.run(link.send("{\"x\":1}"))
    assert link.swapping and list(link._held) == [("{\"x\":1}", 0)]


def test_unplanned_drop_that_cannot_heal_asks_the_browser_to_reconnect(client, sid, monkeypatch):
    _factory(monkeypatch, [{"issue_handle": True, "drop_on": "x"}, RuntimeError("down"), RuntimeError("down"),
                           RuntimeError("down")])
    seen: list = []
    with client.websocket_connect(f"/v1/live/{sid}") as ws:
        _recv_until(ws, "ready", seen)
        ws.send_text(json.dumps({"t": "text", "text": "x"}))
        _recv_until(ws, "reconnect", seen)
    assert live.saved_handle(sid) == HANDLE            # kept for the browser's ?resume=1 reconnect
    assert not any(HANDLE in m for m in seen)
