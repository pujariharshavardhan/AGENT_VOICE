"""Device audio: the computer's master volume and media transport ("pause the music", "next song", "volume to 40").

This is the *system* output volume of the machine AYRA runs on, not AYRA's own speech volume (which the client
changes locally on "speak louder").

Every host effect goes through a small backend object so tests (and non-Windows hosts) can swap it out:

- ``VolumeBackend`` reads/writes the master level and mute flag. Resolution order on Windows:
    1. pycaw (if installed): IAudioEndpointVolume through comtypes;
    2. a built-in ctypes binding to the same Core Audio interface (no extra dependency);
    3. volume keys (VK_VOLUME_UP/DOWN/MUTE, ~2% per press). The level can't be read back, so results say exact=False.
- ``MediaKeys`` sends the VK_MEDIA_* transport keys.
- ``NowPlayingProvider`` reads the current media session through the optional winsdk / winrt packages
  (GlobalSystemMediaTransportControlsSessionManager); without them it reports {available: False}.

All blocking/COM work runs in ``asyncio.to_thread`` with COM initialised per call. The ARIA_HOST_ACTIONS switch
(``host.headless()``) turns the actions off exactly like the other host tools."""
from __future__ import annotations

import asyncio
import ctypes
import logging
import platform
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .base import ToolContext, ToolError, ToolResult, tool
from .host import headless

log = logging.getLogger("aria.tools.device_audio")

IS_WINDOWS = platform.system() == "Windows"

VK_VOLUME_MUTE, VK_VOLUME_DOWN, VK_VOLUME_UP = 0xAD, 0xAE, 0xAF
VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK, VK_MEDIA_STOP, VK_MEDIA_PLAY_PAUSE = 0xB0, 0xB1, 0xB2, 0xB3
_KEYEVENTF_EXTENDEDKEY, _KEYEVENTF_KEYUP = 0x1, 0x2
KEY_STEP = 2                       # Windows moves the master volume by 2 points per volume key press
DEFAULT_STEP = 10

MEDIA_KEYS = {"play_pause": VK_MEDIA_PLAY_PAUSE, "next": VK_MEDIA_NEXT_TRACK,
              "previous": VK_MEDIA_PREV_TRACK, "stop": VK_MEDIA_STOP}
MODES = ("get", "set", "change", "mute", "unmute", "toggle_mute", "restore")


def clamp(v: float, lo: int = 0, hi: int = 100) -> int:
    return int(max(lo, min(hi, round(v))))


# ------------------------------------------------------------------------------------------------------ key sending
def press_key(vk: int, times: int = 1) -> None:
    """Synthesise a key press (down + up) through user32.keybd_event. Windows only."""
    if not IS_WINDOWS:
        raise ToolError("media and volume keys are only wired for Windows in this build")
    user32 = ctypes.windll.user32
    for _ in range(max(0, times)):
        user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)


# ---------------------------------------------------------------------------------------------------- volume backends
class VolumeBackend(Protocol):
    name: str
    exact: bool

    def read(self) -> tuple[int | None, bool | None]: ...          # (level 0-100, muted); None when unknowable
    def write_level(self, level: int) -> None: ...
    def nudge(self, delta: int) -> None: ...                         # relative change, for backends that can't read
    def write_mute(self, muted: bool) -> None: ...
    def toggle_mute(self) -> None: ...


class _ExactBackend:
    """Shared logic for backends that can read the level back."""
    name = "exact"
    exact = True

    def read(self) -> tuple[int | None, bool | None]:  # pragma: no cover - overridden
        raise NotImplementedError

    def write_level(self, level: int) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def write_mute(self, muted: bool) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def nudge(self, delta: int) -> None:
        level, _ = self.read()
        self.write_level(clamp((level or 0) + delta))

    def toggle_mute(self) -> None:
        _, muted = self.read()
        self.write_mute(not muted)


def _com_init() -> Callable[[], None]:
    """CoInitializeEx on this worker thread; returns the matching uninitialise (a no-op if init failed)."""
    ole32 = ctypes.windll.ole32
    hr = ole32.CoInitializeEx(None, 0x0)          # COINIT_MULTITHREADED; S_FALSE (1) = already initialised
    if hr in (0, 1):
        return ole32.CoUninitialize
    return lambda: None                           # RPC_E_CHANGED_MODE etc.: COM is usable, just not ours to close


class PycawBackend(_ExactBackend):
    """IAudioEndpointVolume through pycaw/comtypes (optional extra 'winaudio')."""
    name = "pycaw"

    def __init__(self) -> None:
        import pycaw.pycaw  # noqa: F401  (raises ImportError when the extra isn't installed)

    def _call(self, fn: Callable[[Any], Any]) -> Any:
        from comtypes import CLSCTX_ALL, CoInitialize, CoUninitialize
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        CoInitialize()
        try:
            dev = AudioUtilities.GetSpeakers()
            ep = getattr(dev, "EndpointVolume", None)          # newer pycaw wraps the device
            if ep is None:
                from ctypes import POINTER, cast
                iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                ep = cast(iface, POINTER(IAudioEndpointVolume))
            return fn(ep)
        finally:
            CoUninitialize()

    def read(self) -> tuple[int | None, bool | None]:
        return self._call(lambda ep: (clamp(ep.GetMasterVolumeLevelScalar() * 100), bool(ep.GetMute())))

    def write_level(self, level: int) -> None:
        self._call(lambda ep: ep.SetMasterVolumeLevelScalar(clamp(level) / 100.0, None))

    def write_mute(self, muted: bool) -> None:
        self._call(lambda ep: ep.SetMute(1 if muted else 0, None))


class CoreAudioBackend(_ExactBackend):
    """The same Core Audio endpoint-volume interface bound with plain ctypes (vtable calls), so exact volume works
    on a stock Windows install with no extra package. Interface IDs are the public Windows SDK ones."""
    name = "core-audio"

    _CLSID_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
    _IID_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    _IID_ENDPOINT_VOLUME = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
    # vtable slots (IUnknown takes 0-2)
    _ENUM_GET_DEFAULT = 4
    _DEV_ACTIVATE = 3
    _VOL_SET_SCALAR, _VOL_GET_SCALAR, _VOL_SET_MUTE, _VOL_GET_MUTE = 7, 9, 14, 15
    _RELEASE = 2

    def __init__(self) -> None:
        if not IS_WINDOWS:
            raise OSError("Core Audio is Windows-only")

    class _GUID(ctypes.Structure):
        _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort),
                    ("d4", ctypes.c_ubyte * 8)]

    @classmethod
    def _guid(cls, text: str) -> "CoreAudioBackend._GUID":
        g = cls._GUID()
        hr = ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
        if hr != 0:
            raise OSError(f"bad GUID {text}")
        return g

    @staticmethod
    def _method(obj: ctypes.c_void_p, slot: int, *argtypes: Any) -> Callable[..., int]:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)
        fn = proto(vtbl[slot])
        return lambda *a: fn(obj, *a)

    def _check(self, hr: int, what: str) -> None:
        if hr < 0:
            raise OSError(f"Core Audio {what} failed (0x{hr & 0xFFFFFFFF:08X})")

    def _call(self, fn: Callable[[ctypes.c_void_p], Any]) -> Any:
        done = _com_init()
        held: list[ctypes.c_void_p] = []
        try:
            enum = ctypes.c_void_p()
            self._check(ctypes.windll.ole32.CoCreateInstance(
                ctypes.byref(self._guid(self._CLSID_ENUMERATOR)), None, 23,       # CLSCTX_ALL
                ctypes.byref(self._guid(self._IID_ENUMERATOR)), ctypes.byref(enum)), "CoCreateInstance")
            held.append(enum)
            dev = ctypes.c_void_p()
            self._check(self._method(enum, self._ENUM_GET_DEFAULT, ctypes.c_int, ctypes.c_int,
                                     ctypes.POINTER(ctypes.c_void_p))(0, 1, ctypes.byref(dev)),  # eRender, eMultimedia
                        "GetDefaultAudioEndpoint")
            held.append(dev)
            vol = ctypes.c_void_p()
            self._check(self._method(dev, self._DEV_ACTIVATE, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_void_p))(
                ctypes.cast(ctypes.byref(self._guid(self._IID_ENDPOINT_VOLUME)), ctypes.c_void_p), 23, None,
                ctypes.byref(vol)), "Activate")
            held.append(vol)
            return fn(vol)
        finally:
            for p in reversed(held):
                if p.value:
                    self._method(p, self._RELEASE)()
            done()

    def read(self) -> tuple[int | None, bool | None]:
        def go(vol: ctypes.c_void_p) -> tuple[int, bool]:
            lvl, mute = ctypes.c_float(), ctypes.c_int()
            self._check(self._method(vol, self._VOL_GET_SCALAR, ctypes.POINTER(ctypes.c_float))(ctypes.byref(lvl)),
                        "GetMasterVolumeLevelScalar")
            self._check(self._method(vol, self._VOL_GET_MUTE, ctypes.POINTER(ctypes.c_int))(ctypes.byref(mute)),
                        "GetMute")
            return clamp(lvl.value * 100), bool(mute.value)
        return self._call(go)

    def write_level(self, level: int) -> None:
        self._call(lambda vol: self._check(self._method(vol, self._VOL_SET_SCALAR, ctypes.c_float, ctypes.c_void_p)(
            ctypes.c_float(clamp(level) / 100.0), None), "SetMasterVolumeLevelScalar"))

    def write_mute(self, muted: bool) -> None:
        self._call(lambda vol: self._check(self._method(vol, self._VOL_SET_MUTE, ctypes.c_int, ctypes.c_void_p)(
            1 if muted else 0, None), "SetMute"))


class KeyStepBackend:
    """Last resort: the volume keys. Can't read the level, so every result is approximate (exact=False)."""
    name = "volume-keys"
    exact = False

    def __init__(self, press: Callable[[int, int], None] = press_key) -> None:
        self.press = press

    def read(self) -> tuple[int | None, bool | None]:
        return None, None

    def write_level(self, level: int) -> None:
        self.press(VK_VOLUME_DOWN, 100 // KEY_STEP)        # floor it, then climb to the target
        self.press(VK_VOLUME_UP, clamp(level) // KEY_STEP)

    def nudge(self, delta: int) -> None:
        if delta:
            self.press(VK_VOLUME_UP if delta > 0 else VK_VOLUME_DOWN, max(1, abs(delta) // KEY_STEP))

    def write_mute(self, muted: bool) -> None:   # the key only toggles; the caller reports it as unverified
        self.press(VK_VOLUME_MUTE, 1)

    def toggle_mute(self) -> None:
        self.press(VK_VOLUME_MUTE, 1)


# ----------------------------------------------------------------------------------------------------- now playing
@dataclass
class NowPlaying:
    available: bool
    title: str | None = None
    artist: str | None = None
    app: str | None = None
    status: str | None = None            # playing | paused | stopped | …
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


_PLAYBACK = {0: "closed", 1: "opened", 2: "changing", 3: "stopped", 4: "playing", 5: "paused"}


def _media_control_module() -> Any | None:
    for name in ("winsdk.windows.media.control", "winrt.windows.media.control"):
        try:
            import importlib
            return importlib.import_module(name)
        except Exception:
            continue
    return None


class NowPlayingProvider:
    """Reads the OS's current media session (whatever app is playing) via winsdk/winrt when installed."""

    def __init__(self, timeout_s: float = 2.5) -> None:
        self.timeout_s = timeout_s

    def available(self) -> bool:
        return IS_WINDOWS and _media_control_module() is not None

    def read(self) -> NowPlaying:
        mod = _media_control_module() if IS_WINDOWS else None
        if mod is None:
            return NowPlaying(False, reason="now-playing info needs the optional winsdk package on Windows")

        async def go() -> NowPlaying:
            mgr = await mod.GlobalSystemMediaTransportControlsSessionManager.request_async()
            sess = mgr.get_current_session()
            if sess is None:
                return NowPlaying(True, status="nothing playing")
            props = await sess.try_get_media_properties_async()
            try:
                status = _PLAYBACK.get(int(sess.get_playback_info().playback_status), None)
            except Exception:
                status = None
            return NowPlaying(True, title=(props.title or None), artist=(props.artist or None),
                              app=(sess.source_app_user_model_id or None), status=status)

        try:   # its own loop on this worker thread: WinRT async objects never touch the server's loop
            return asyncio.run(asyncio.wait_for(go(), self.timeout_s))
        except Exception as e:
            log.debug("now playing unavailable: %s", e)
            return NowPlaying(False, reason=f"couldn't read the media session ({type(e).__name__})")


# -------------------------------------------------------------------------------------------------- backend wiring
_volume_backend: VolumeBackend | None = None
_media_keys: Callable[[int], None] | None = None
_now_playing: NowPlayingProvider | None = None
_last_before: dict[str, Any] = {}     # what "restore" with no level goes back to (one host, one master volume)


def resolve_volume_backend() -> VolumeBackend:
    global _volume_backend
    if _volume_backend is not None:
        return _volume_backend
    if not IS_WINDOWS:
        raise ToolError("system volume control is only wired for Windows in this build")
    for cls in (PycawBackend, CoreAudioBackend):
        try:
            b = cls()
            b.read()                      # proves the endpoint is reachable before we trust it
            _volume_backend = b
            return b
        except Exception as e:            # ImportError, OSError, COMError, no audio device …
            log.debug("volume backend %s unavailable: %s", cls.__name__, e)
    # Not cached: a momentarily missing audio endpoint (headset unplugged, driver restart) must not leave the
    # session stuck on approximate key presses — the exact backends are retried on the next call.
    return KeyStepBackend()


def set_backends(volume: VolumeBackend | None = None, media_keys: Callable[[int], None] | None = None,
                 now_playing: NowPlayingProvider | None = None) -> None:
    """Swap the host backends (tests, or a remote device agent). Passing None restores auto-detection."""
    global _volume_backend, _media_keys, _now_playing
    _volume_backend, _media_keys, _now_playing = volume, media_keys, now_playing
    _last_before.clear()


def _send_media_key(vk: int) -> None:
    (_media_keys or (lambda k: press_key(k, 1)))(vk)


def _provider() -> NowPlayingProvider:
    return _now_playing or NowPlayingProvider()


def _guard() -> None:
    if headless():
        raise ToolError("host actions are switched off on this deployment")


# ---------------------------------------------------------------------------------------------------- system.volume
def _apply_volume(b: VolumeBackend, args: dict[str, Any]) -> dict[str, Any]:
    """Runs on a worker thread. Returns before/after/muted/exact plus what was applied (for undo)."""
    mode = args.get("mode") or "get"
    if mode not in MODES:
        raise ToolError(f"unknown volume mode {mode!r}")
    before, was_muted = b.read()
    applied_delta = 0
    if mode == "set":
        if args.get("level") is None:
            raise ToolError("say which level to set the volume to (0 to 100)")
        target = clamp(args["level"])
        b.write_level(target)
        if b.exact and was_muted and target > 0:
            b.write_mute(False)            # "volume to 40" while muted means the user wants to hear it
    elif mode == "change":
        delta = args.get("delta")
        delta = DEFAULT_STEP if delta is None else int(max(-100, min(100, delta)))
        if b.exact:
            target = clamp((before or 0) + delta)
            applied_delta = target - (before or 0)
            b.write_level(target)
            if was_muted and delta > 0:
                b.write_mute(False)
        else:
            applied_delta = delta
            b.nudge(delta)
    elif mode in ("mute", "unmute"):
        if b.exact and was_muted == (mode == "mute"):
            pass                                      # already there: don't toggle it back by accident
        else:
            b.write_mute(mode == "mute")
    elif mode == "toggle_mute":
        b.toggle_mute()
    elif mode == "restore":
        level, muted, delta = args.get("level"), args.get("muted"), args.get("delta")
        if level is None and muted is None and delta is None:
            level, muted, delta = _last_before.get("level"), _last_before.get("muted"), _last_before.get("delta")
            if level is None and muted is None and delta is None:
                raise ToolError("there's no earlier volume to go back to")
        if level is not None:
            b.write_level(clamp(level))
        elif delta:
            applied_delta = int(delta)
            b.nudge(int(delta))
        if muted is not None and b.exact and bool(muted) != bool(b.read()[1]):
            b.write_mute(bool(muted))         # key-only backends can't see mute state, so they leave it alone
    after, now_muted = b.read()
    if not b.exact:       # we only "know" the level when we drove it from the floor to a target
        target = args.get("level") if mode in ("set", "restore") else None
        after = clamp(target) if target is not None else None
    return {"mode": mode, "before": before, "after": after, "muted": now_muted, "was_muted": was_muted,
            "exact": b.exact, "applied_delta": applied_delta, "backend": b.name}


def _volume_spoken(r: dict[str, Any]) -> str:
    mode, after, exact = r["mode"], r["after"], r["exact"]
    if mode == "get":
        if after is None:
            return "I can't read the system volume on this computer."
        return f"System volume is at {after}%" + (", and it's muted." if r["muted"] else ".")
    if mode in ("mute", "unmute", "toggle_mute") and not exact:
        return "I pressed the mute key; I can't confirm whether sound is now on or off."
    if mode == "mute" or (mode == "toggle_mute" and r["muted"]):
        return "Muted."
    if mode == "unmute" or mode == "toggle_mute":
        return "Sound is back on" + (f" at {after}%." if after is not None else ".")
    if not exact:
        if after is not None:
            return f"I set the system volume to about {after}% using the volume keys; I can't read it back exactly."
        d = r["applied_delta"]
        return f"I turned the system volume {'up' if d > 0 else 'down'} by about {abs(d)} points (approximate)."
    if mode == "restore":
        return f"Volume is back to {after}%."
    if r["before"] == after:
        edge = "maximum" if after == 100 else "zero" if after == 0 else f"{after}%"
        return f"System volume is already at {edge}."
    return f"System volume {r['before']}% → {after}%."


@tool("system.volume")
async def system_volume(args, ctx: ToolContext) -> ToolResult:
    _guard()
    # Backend detection does COM init + a Core Audio read: keep it (and the apply) off the event loop.
    r = await asyncio.to_thread(lambda: _apply_volume(resolve_volume_backend(), dict(args)))
    mode = r["mode"]
    comp: dict[str, Any] | None = None
    if mode != "get":
        comp = {"mode": "restore"}
        if r["before"] is not None:
            comp["level"] = r["before"]
        elif r["applied_delta"]:
            comp["delta"] = -r["applied_delta"]
        if r["was_muted"] is not None:
            comp["muted"] = r["was_muted"]
        if len(comp) == 1:
            comp = None                               # nothing we could put back (e.g. a key-only mute toggle)
        else:
            _last_before.clear()
            _last_before.update({k: v for k, v in comp.items() if k != "mode"})
    spoken = _volume_spoken(r)
    data = {"before": r["before"], "after": r["after"], "muted": r["muted"], "exact": r["exact"],
            "backend": r["backend"], "spoken": spoken,
            "card": {"kind": "action", "title": "System volume" + (f" · {r['after']}%" if r["after"] is not None else ""),
                     "detail": spoken, "icon": "volume"}}
    return ToolResult(summary=spoken, data=data, compensation=comp)


# ---------------------------------------------------------------------------------------------------- media tools
_ACTION_WORDS = {"play_pause": "play/pause", "next": "next track", "previous": "previous track", "stop": "stop"}


@tool("media.control")
async def media_control(args, ctx: ToolContext) -> ToolResult:
    _guard()
    action = args.get("action")
    vk = MEDIA_KEYS.get(action or "")
    if vk is None:
        raise ToolError(f"unknown media action {action!r} (play_pause, next, previous or stop)")
    prov = _provider()
    await asyncio.to_thread(_send_media_key, vk)
    np = NowPlaying(False)
    if await asyncio.to_thread(prov.available):     # the lazy winsdk import probes the filesystem
        await asyncio.sleep(0.6)                      # let the player react before reading the session
        np = await asyncio.to_thread(prov.read)
    if np.available and (np.title or np.status):
        status = "verified"
        what = f"“{np.title}”" + (f" by {np.artist}" if np.artist else "") if np.title else "the player"
        state = np.status or "updated"
        spoken = (f"Now on {what}." if action in ("next", "previous") and np.title
                  else f"{what[0].upper() + what[1:]} is {state}." if np.title else f"Media is {state}.")
    else:
        status = "sent, unverified"
        spoken = (f"I sent the {_ACTION_WORDS[action]} key. I can't see what's playing, "
                  "so I can't confirm it worked (unverified).")
    data = {"action": action, "status": status, "now_playing": np.to_dict(), "spoken": spoken,
            "card": {"kind": "action", "title": f"Media · {_ACTION_WORDS[action]}", "detail": spoken,
                     "icon": "media"}}
    return ToolResult(summary=f"{_ACTION_WORDS[action]}: {status}", data=data)


@tool("media.now_playing")
async def media_now_playing(args, ctx: ToolContext) -> ToolResult:
    if headless():
        np = NowPlaying(False, reason="host actions are switched off on this deployment")
    else:
        np = await asyncio.to_thread(_provider().read)
    if np.available and np.title:
        spoken = f"“{np.title}”" + (f" by {np.artist}" if np.artist else "") + (f" is {np.status}." if np.status else ".")
    elif np.available:
        spoken = "Nothing seems to be playing right now."
    else:
        spoken = "I can't see what's playing on this computer."
    return ToolResult(summary=spoken, data={**np.to_dict(), "spoken": spoken})


__all__ = ["CoreAudioBackend", "KeyStepBackend", "NowPlaying", "NowPlayingProvider", "PycawBackend",
           "VolumeBackend", "resolve_volume_backend", "set_backends", "clamp"]
