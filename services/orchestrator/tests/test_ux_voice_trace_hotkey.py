"""voice-trace-hotkey: latency percentile maths + the latency API, the chord parser, and hotkey edge detection with a
fake key-state function (no real keyboard hooks are ever installed)."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aria.api import voice_hotkey, voice_latency
from aria.api.voice_latency import STAGES, normalize_marks, percentile, segments, summarize
from aria.perception import hotkey
from aria.perception.hotkey import ChordWatcher, HotkeyService, chord_held, parse_chord


# ------------------------------------------------------------------------------------------------ percentile maths
def test_percentile_interpolates():
    assert percentile([], 0.5) is None
    assert percentile([42], 0.95) == 42
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    xs = list(range(1, 101))                    # 1..100
    assert percentile(xs, 0.5) == 50.5
    assert percentile(xs, 0.95) == pytest.approx(95.05, abs=0.05)
    assert percentile([5, 1, 3], 0.0) == 1 and percentile([5, 1, 3], 1.0) == 5
    assert percentile([1, float("nan"), 3], 0.5) == 2


def test_normalize_and_segments():
    raw = {"speechEnd": 1000.0, "sent": 1350.0, "finalTranscript": 1300.0, "playbackStart": 2200.0,
           "bogus": 5, "firstToken": float("inf"), "ttsBytes": 999_999_999.0}
    m = normalize_marks(raw)
    assert list(m) == ["speechEnd", "finalTranscript", "sent", "playbackStart"]     # canonical order, junk dropped
    assert m["speechEnd"] == 0 and m["sent"] == 350 and m["playbackStart"] == 1200
    assert segments(m) == {"finalTranscript": 300, "sent": 50, "playbackStart": 850}
    assert normalize_marks({}) == {} and normalize_marks({"x": 1}) == {}


def test_summarize_per_stage():
    turns = [normalize_marks({"speechEnd": 0, "sent": 100 * i, "playbackStart": 1000 * i}) for i in range(1, 11)]
    out = summarize(turns)
    assert out["turns"] == 10
    by = {s["stage"]: s for s in out["stages"]}
    assert set(by) == set(STAGES)
    assert by["sent"]["n"] == 10 and by["sent"]["p50"] == 550 and by["sent"]["p95"] == pytest.approx(955)
    assert by["playbackStart"]["segP50"] == pytest.approx(4950)
    assert by["firstToken"]["n"] == 0 and by["firstToken"]["p50"] is None
    assert out["total"]["p50"] == 5500


def test_latency_api_roundtrip(client):  # `client` boots the real app once, so the core tables exist
    app = FastAPI()
    app.include_router(voice_latency.router)
    c = TestClient(app)
    h = {"X-ARIA-User": "lat-user"}
    assert c.get("/v1/voice/latency", headers=h).json()["turns"] == 0
    r = c.post("/v1/voice/latency", json={"turnId": "t1", "marks": {"speechEnd": 5}}, headers=h).json()
    assert r["stored"] is False
    base = 10_000.0
    for i in range(20):
        marks = {"speechEnd": base, "finalTranscript": base + 200, "sent": base + 210, "firstToken": base + 600 + i,
                 "firstClauseQueued": base + 700 + i, "ttsRequest": base + 705 + i, "ttsBytes": base + 900 + i,
                 "playbackStart": base + 950 + i}
        r = c.post("/v1/voice/latency", json={"turnId": f"t{i}", "engine": "classic", "marks": marks}, headers=h)
        assert r.status_code == 200 and r.json()["stored"] is True
    got = c.get("/v1/voice/latency", params={"n": 10}, headers=h).json()
    assert got["turns"] == 10 and got["order"] == list(STAGES)
    by = {s["stage"]: s for s in got["stages"]}
    assert by["finalTranscript"]["p50"] == 200 and by["sent"]["segP50"] == 10
    assert 960 <= by["playbackStart"]["p50"] <= 969          # last 10 turns: i = 10..19
    assert by["ttsBytes"]["segP95"] == 195
    # another user sees nothing of this
    assert c.get("/v1/voice/latency", headers={"X-ARIA-User": "someone-else"}).json()["turns"] == 0


# ------------------------------------------------------------------------------------------------ chord parser
def test_parse_chord_default_and_variants():
    c = parse_chord("Ctrl+Alt+Space")
    assert c.label == "Ctrl+Alt+Space" and c.keys == ((0x11,), (0x12,), (0x20,))
    assert parse_chord(" alt + ctrl + space ").label == "Ctrl+Alt+Space"         # canonical modifier order
    assert parse_chord("win+shift+k").label == "Shift+Win+K"
    assert parse_chord("win+k").keys[0] == (0x5B, 0x5C)                            # either Windows key
    assert parse_chord("F8").label == "F8" and parse_chord("F8").keys == ((0x77,),)
    assert parse_chord("ctrl+9").keys[-1] == (ord("9"),)


@pytest.mark.parametrize("bad", ["", "Ctrl+Alt", "Ctrl+A+B", "Ctrl+Ctrl+A", "Space", "k", "Ctrl+Hyper", "Ctrl++", "F25"])
def test_parse_chord_rejects(bad):
    with pytest.raises(ValueError):
        parse_chord(bad)


# ------------------------------------------------------------------------------------------------ edge detection
class FakeKeys:
    def __init__(self) -> None:
        self.down: set[int] = set()

    def __call__(self, vk: int) -> bool:
        return vk in self.down


def test_chord_held_and_edges():
    keys = FakeKeys()
    chord = parse_chord("Ctrl+Alt+Space")
    edges: list[bool] = []
    w = ChordWatcher(chord, edges.append, keys, release_frames=2)
    assert w.step() is None
    keys.down = {0x11, 0x12}                         # modifiers only: not the chord
    assert not chord_held(chord, keys) and w.step() is None
    keys.down = {0x11, 0x12, 0x20}
    assert w.step() is True and w.step() is None and w.step() is None      # one edge per press
    keys.down = {0x11, 0x12}                         # space released…
    assert w.step() is None                          # …one glitchy sample is not a release
    keys.down = {0x11, 0x12, 0x20}
    assert w.step() is None                          # held again: still the same press
    keys.down = set()
    assert w.step() is None and w.step() is False    # released for two samples → release edge
    assert w.step() is None
    assert edges == [True, False]


def test_handler_errors_never_break_the_watcher():
    keys = FakeKeys()

    def boom(_held: bool) -> None:
        raise RuntimeError("x")

    w = ChordWatcher(parse_chord("F8"), boom, keys, release_frames=1)
    keys.down = {0x77}
    assert w.step() is True
    keys.down = set()
    assert w.step() is False


def test_thread_releases_on_stop():
    keys = FakeKeys()
    edges: list[bool] = []
    lock = threading.Lock()

    def rec(h: bool) -> None:
        with lock:
            edges.append(h)

    w = ChordWatcher(parse_chord("Ctrl+Alt+Space"), rec, keys, poll_s=0.002)
    keys.down = {0x11, 0x12, 0x20}
    w.start()
    deadline = time.time() + 2
    while not edges and time.time() < deadline:
        time.sleep(0.005)
    w.stop()
    assert edges[:1] == [True] and edges[-1] is False and not w.running


def test_service_publishes_edges_to_the_owner():
    keys = FakeKeys()
    sent: list[tuple[str, bool]] = []

    async def pub(uid: str, held: bool) -> None:
        sent.append((uid, held))

    async def scenario():
        svc = HotkeyService(key_state_factory=lambda: keys, publisher=pub)
        assert svc.status()["enabled"] is False and svc.status()["scope"] == "global"
        st = svc.configure(True, "ctrl+alt+space", "u1", asyncio.get_running_loop())
        assert st["running"] and st["chord"] == "Ctrl+Alt+Space" and st["tier"] == 0
        svc.watcher.poll_s = 0.002
        keys.down = {0x11, 0x12, 0x20}
        for _ in range(200):
            await asyncio.sleep(0.005)
            if sent:
                break
        keys.down = set()
        for _ in range(200):
            await asyncio.sleep(0.005)
            if len(sent) >= 2:
                break
        svc.stop()
        await asyncio.sleep(0.01)
        return svc

    svc = asyncio.run(scenario())
    assert sent[:2] == [("u1", True), ("u1", False)]
    assert not svc.status()["running"]


def test_service_unavailable_scope_never_runs():
    svc = HotkeyService(key_state_factory=lambda: None)
    st = svc.configure(True, None, "u1", None)
    assert st["scope"] == "unavailable" and st["enabled"] is True and st["running"] is False
    with pytest.raises(ValueError):
        svc.configure(True, "nope+nope", "u1", None)


def test_hotkey_api(monkeypatch, client):
    keys = FakeKeys()

    async def pub(uid: str, held: bool) -> None:
        return None

    fake = HotkeyService(key_state_factory=lambda: keys, publisher=pub)
    monkeypatch.setattr(hotkey, "service", fake)
    app = FastAPI()
    app.include_router(voice_hotkey.router)
    with TestClient(app) as c:
        h = {"X-ARIA-User": "hk-user"}
        g = c.get("/v1/voice/hotkey", headers=h).json()
        assert g["enabled"] is False and g["scope"] == "global" and g["default"] == "Ctrl+Alt+Space"
        r = c.put("/v1/voice/hotkey", json={"enabled": True, "chord": "alt+ctrl+space"}, headers=h).json()
        assert r["enabled"] is True and r["chord"] == "Ctrl+Alt+Space" and r["running"] is True
        assert hotkey.load_config() == {"enabled": True, "chord": "Ctrl+Alt+Space", "userId": "hk-user"}
        assert c.put("/v1/voice/hotkey", json={"enabled": True, "chord": "Ctrl+Q+W"}, headers=h).status_code == 422
        r = c.put("/v1/voice/hotkey", json={"enabled": False}, headers=h).json()
        assert r["enabled"] is False and r["running"] is False
    fake.stop()
