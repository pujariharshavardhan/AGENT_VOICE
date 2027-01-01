"""audio-media-control — system volume + media transport by voice. Every host effect is mocked: fake volume backend,
recorded media keys, fake now-playing provider. Nothing here touches the real speakers or player."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from aria.api.voice_intent import device_fast_intent
from aria.tools.servers import device_audio as da
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

SKILLS = Path(__file__).resolve().parent.parent / "skills"


class FakeVolume:
    name, exact = "fake", True

    def __init__(self, level: int = 30, muted: bool = False) -> None:
        self.level, self.muted, self.writes = level, muted, []

    def read(self):
        return self.level, self.muted

    def write_level(self, level):
        self.writes.append(("level", level))
        self.level = level

    def write_mute(self, muted):
        self.writes.append(("mute", muted))
        self.muted = muted

    def nudge(self, delta):
        self.write_level(da.clamp(self.level + delta))

    def toggle_mute(self):
        self.write_mute(not self.muted)


class FakeNowPlaying(da.NowPlayingProvider):
    def __init__(self, info: da.NowPlaying | None) -> None:
        super().__init__()
        self.info = info

    def available(self):
        return self.info is not None

    def read(self):
        return self.info or da.NowPlaying(False, reason="none")


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setenv("ARIA_HOST_ACTIONS", "on")
    keys: list[int] = []
    vol = FakeVolume()
    da.set_backends(volume=vol, media_keys=keys.append, now_playing=FakeNowPlaying(None))

    async def no_wait(_s):
        return None
    monkeypatch.setattr(da.asyncio, "sleep", no_wait)
    yield vol, keys
    da.set_backends()


def ctx() -> ToolContext:
    return ToolContext(user_id="u_test", user_name="T", user_email="", groups=[], tz="Asia/Kolkata")


def run(name: str, **args):
    return asyncio.run(HANDLERS[name](args, ctx()))


def schema(name: str) -> dict:
    return yaml.safe_load((SKILLS / f"{name}.yaml").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------------------------------- semantics
def test_set_goes_to_exact_level_and_change_adds_default_step(host):
    vol, _ = host
    r = run("system.volume", mode="set", level=40)
    assert (r.data["before"], r.data["after"], r.data["exact"]) == (30, 40, True)
    r = run("system.volume", mode="change")                 # "a bit louder" → default step 10
    assert (r.data["before"], r.data["after"]) == (40, 50)
    r = run("system.volume", mode="change", delta=-25)
    assert r.data["after"] == 25 and vol.level == 25


def test_levels_and_deltas_are_clamped(host):
    vol, _ = host
    assert run("system.volume", mode="set", level=150).data["after"] == 100
    r = run("system.volume", mode="change", delta=30)
    assert r.data["after"] == 100 and "already at maximum" in r.summary
    assert run("system.volume", mode="change", delta=-500).data["after"] == 0
    assert run("system.volume", mode="set", level=-5).data["after"] == 0


def test_get_reports_and_has_no_compensation(host):
    r = run("system.volume", mode="get")
    assert r.data["after"] == 30 and r.compensation is None and "30%" in r.summary


def test_compensation_restores_previous_level_and_mute(host):
    vol, _ = host
    vol.muted = True
    r = run("system.volume", mode="set", level=40)
    assert vol.muted is False                               # an explicit level unmutes
    comp = r.compensation
    assert comp == {"mode": "restore", "level": 30, "muted": True}
    Draft202012Validator(schema("system.volume")["input_schema"]).validate(comp)   # gateway can replay it
    undo = run("system.volume", **comp)
    assert (vol.level, vol.muted) == (30, True) and undo.data["after"] == 30


def test_restore_without_args_uses_last_change_and_fails_cleanly_with_none(host):
    vol, _ = host
    with pytest.raises(ToolError):
        run("system.volume", mode="restore")
    run("system.volume", mode="change", delta=20)
    assert vol.level == 50
    run("system.volume", mode="restore")
    assert vol.level == 30


def test_mute_unmute_and_toggle(host):
    vol, _ = host
    assert run("system.volume", mode="mute").data["muted"] is True
    n = len(vol.writes)
    run("system.volume", mode="mute")                       # already muted: no write (so no accidental toggle)
    assert len(vol.writes) == n
    assert run("system.volume", mode="toggle_mute").data["muted"] is False
    assert run("system.volume", mode="unmute").data["muted"] is False


def test_set_requires_level(host):
    with pytest.raises(ToolError):
        run("system.volume", mode="set")


def test_key_fallback_is_marked_inexact_and_undo_reverses_the_delta(monkeypatch):
    monkeypatch.setenv("ARIA_HOST_ACTIONS", "on")
    pressed: list[tuple[int, int]] = []
    kb = da.KeyStepBackend(press=lambda vk, n: pressed.append((vk, n)))
    da.set_backends(volume=kb, media_keys=lambda vk: None, now_playing=FakeNowPlaying(None))
    try:
        r = run("system.volume", mode="change", delta=10)
        assert r.data["exact"] is False and r.data["after"] is None
        assert pressed == [(da.VK_VOLUME_UP, 5)]            # 2 points per key press
        assert "approximate" in r.summary
        assert r.compensation == {"mode": "restore", "delta": -10}
        pressed.clear()
        run("system.volume", **r.compensation)
        assert pressed == [(da.VK_VOLUME_DOWN, 5)]
        pressed.clear()
        r = run("system.volume", mode="set", level=40)
        assert pressed == [(da.VK_VOLUME_DOWN, 50), (da.VK_VOLUME_UP, 20)] and r.data["exact"] is False
        assert "about 40%" in r.summary
    finally:
        da.set_backends()


def test_auto_detection_falls_back_to_keys_when_core_audio_is_unavailable(monkeypatch):
    class Broken:
        def __init__(self):
            raise OSError("no audio endpoint")
    monkeypatch.setattr(da, "IS_WINDOWS", True)
    monkeypatch.setattr(da, "PycawBackend", Broken)
    monkeypatch.setattr(da, "CoreAudioBackend", Broken)
    da.set_backends()
    try:
        b = da.resolve_volume_backend()
        assert isinstance(b, da.KeyStepBackend) and b.exact is False
    finally:
        da.set_backends()


# ------------------------------------------------------------------------------------------------------- media
def test_media_keys_without_now_playing_are_honestly_unverified(host):
    _, keys = host
    r = run("media.control", action="play_pause")
    assert keys == [da.VK_MEDIA_PLAY_PAUSE]
    assert r.data["status"] == "sent, unverified" and "unverified" in r.data["spoken"]
    run("media.control", action="next")
    run("media.control", action="previous")
    run("media.control", action="stop")
    assert keys[1:] == [da.VK_MEDIA_NEXT_TRACK, da.VK_MEDIA_PREV_TRACK, da.VK_MEDIA_STOP]
    with pytest.raises(ToolError):
        run("media.control", action="rewind")


def test_media_control_reports_the_resulting_title_when_visible(host):
    _, keys = host
    da.set_backends(volume=host[0], media_keys=keys.append,
                    now_playing=FakeNowPlaying(da.NowPlaying(True, title="Believer", artist="Imagine Dragons",
                                                             status="playing")))
    r = run("media.control", action="next")
    assert r.data["status"] == "verified" and "Believer" in r.data["spoken"]


def test_now_playing_unavailable_and_available(host):
    assert run("media.now_playing").data["available"] is False
    da.set_backends(now_playing=FakeNowPlaying(da.NowPlaying(True, title="Song", status="paused")))
    r = run("media.now_playing")
    assert r.data["available"] is True and r.data["title"] == "Song" and "paused" in r.summary


def test_real_now_playing_provider_degrades_without_winsdk(monkeypatch):
    monkeypatch.setattr(da, "_media_control_module", lambda: None)
    np = da.NowPlayingProvider().read()
    assert np.available is False and np.reason


# ---------------------------------------------------------------------------------------------------- headless
def test_headless_refuses_host_actions(monkeypatch):
    monkeypatch.setenv("ARIA_HOST_ACTIONS", "off")
    keys: list[int] = []
    vol = FakeVolume()
    da.set_backends(volume=vol, media_keys=keys.append)
    try:
        with pytest.raises(ToolError, match="switched off"):
            run("system.volume", mode="set", level=40)
        with pytest.raises(ToolError, match="switched off"):
            run("media.control", action="next")
        assert run("media.now_playing").data["available"] is False
        assert vol.writes == [] and keys == []
    finally:
        da.set_backends()


# ---------------------------------------------------------------------------------------------------- manifests
def test_manifests_match_the_spec():
    v, c, n = schema("system.volume"), schema("media.control"), schema("media.now_playing")
    assert (v["risk_tier"], v["scopes"], v["compensate"]) == (1, ["host:audio"], "system.volume")
    assert (c["risk_tier"], c["scopes"]) == (1, ["host:media"]) and "compensate" not in c
    assert n["risk_tier"] == 0
    for m in (v, c, n):
        Draft202012Validator.check_schema(m["input_schema"])
        assert m["name"] in HANDLERS
    assert "speech" in v["describe_for_model"].lower() or "speaking" in v["describe_for_model"].lower()


# ------------------------------------------------------------------------------------------------- voice intent
def _route(text, state="idle"):
    out = device_fast_intent(text, state)
    return out and out.get("route")


@pytest.mark.parametrize("text,state,tool,args", [
    ("set volume to 40", "idle", "system.volume", {"mode": "set", "level": 40}),
    ("Ayra, volume to 40 please", "speaking", "system.volume", {"mode": "set", "level": 40}),
    ("system volume up", "speaking", "system.volume", {"mode": "change", "delta": 10}),
    ("turn the music down", "speaking", "system.volume", {"mode": "change", "delta": -10}),
    ("a bit louder", "idle", "system.volume", {"mode": "change", "delta": 10}),
    ("turn the volume down by 20", "idle", "system.volume", {"mode": "change", "delta": -20}),
    ("max volume", "idle", "system.volume", {"mode": "set", "level": 100}),
    ("mute the computer", "speaking", "system.volume", {"mode": "mute"}),
    ("pause the music", "speaking", "media.control", {"action": "play_pause"}),
    ("next song", "speaking", "media.control", {"action": "next"}),
    ("play the previous song", "idle", "media.control", {"action": "previous"}),
    ("stop the music", "idle", "media.control", {"action": "stop"}),
])
def test_fast_path_routes_device_commands(text, state, tool, args):
    assert _route(text, state) == {"tool": tool, "args": args}


def test_plain_louder_while_speaking_stays_ayras_voice():
    assert device_fast_intent("louder", "speaking") == {"intent": "louder", "confidence": 0.9}
    assert device_fast_intent("speak louder", "speaking")["intent"] == "louder"
    assert device_fast_intent("speak louder", "idle")["intent"] == "louder"
    assert device_fast_intent("a bit quieter", "paused")["intent"] == "quieter"


def test_fast_path_leaves_questions_and_conversation_control_alone():
    for t, st in [("how do I pause the music in spotify", "idle"), ("what is the volume of a sphere", "idle"),
                  ("stop", "speaking"), ("pause", "speaking"), ("mute", "speaking"), ("next", "speaking"),
                  ("play music", "idle"), ("play songs", "idle"), ("start the music", "idle")]:
        assert device_fast_intent(t, st) is None, t


def test_intent_endpoint_answers_device_commands_without_a_model(client):
    r = client.post("/v1/voice/intent", json={"text": "pause the music", "state": "speaking"})
    assert r.status_code == 200
    assert r.json()["route"] == {"tool": "media.control", "args": {"action": "play_pause"}}
    r = client.post("/v1/voice/intent", json={"text": "louder", "state": "speaking"})
    assert r.status_code == 200 and r.json()["intent"] == "louder"
