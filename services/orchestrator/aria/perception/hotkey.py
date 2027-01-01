"""Global push-to-talk hotkey (optional, off by default).

A daemon thread samples the keyboard state of one configurable chord (default Ctrl+Alt+Space) through
`GetAsyncKeyState` and, on every press/release edge, publishes a `ptt {held}` event to the owner's live sessions.
The web app turns that into push-to-talk start/stop. Nothing else happens here: the watcher reads only the keys of
the chord, never records keystrokes, and takes no action on the host (tier 0, local input only).

Windows only; elsewhere (or when user32 is unreachable) the scope is reported as "unavailable" and nothing runs.
The key-state reader is injectable so tests never touch real hooks."""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

log = logging.getLogger("aria.hotkey")

DEFAULT_CHORD = "Ctrl+Alt+Space"
POLL_S = 0.02                     # 50 Hz: well under a perceptible delay, negligible CPU
STATE_KEY = "voice_hotkey"        # HomeState row: the hotkey belongs to the machine, not to a browser tab

KeyState = Callable[[int], bool]

# Each chord key is a tuple of virtual-key alternatives (either Ctrl, either Win…). Modifiers use the generic codes,
# which GetAsyncKeyState reports for both the left and right keys.
_MODIFIERS: dict[str, tuple[int, ...]] = {
    "ctrl": (0x11,), "control": (0x11,), "alt": (0x12,), "option": (0x12,), "shift": (0x10,),
    "win": (0x5B, 0x5C), "meta": (0x5B, 0x5C), "super": (0x5B, 0x5C), "cmd": (0x5B, 0x5C),
}
_NAMED: dict[str, int] = {
    "space": 0x20, "spacebar": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "up": 0x26, "down": 0x28, "left": 0x25,
    "right": 0x27, "capslock": 0x14, "scrolllock": 0x91, "pause": 0x13, "`": 0xC0, "backquote": 0xC0,
    "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC,
}
_CANON_MOD = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "option": "Alt", "shift": "Shift",
              "win": "Win", "meta": "Win", "super": "Win", "cmd": "Win"}
_MOD_ORDER = ("Ctrl", "Alt", "Shift", "Win")


@dataclass(frozen=True)
class Chord:
    label: str                         # canonical text, e.g. "Ctrl+Alt+Space"
    keys: tuple[tuple[int, ...], ...]  # every entry must be down; any VK of an entry counts


def _key_vk(name: str) -> tuple[str, int]:
    low = name.lower()
    if low in _NAMED:
        return (name.capitalize() if low.isalpha() else name), _NAMED[low]
    if len(low) == 1 and ("a" <= low <= "z" or "0" <= low <= "9"):
        return low.upper(), ord(low.upper())
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
        return f"F{int(low[1:])}", 0x70 + int(low[1:]) - 1
    raise ValueError(f"unknown key {name!r}")


def parse_chord(text: str) -> Chord:
    """'ctrl + alt + space' → Chord('Ctrl+Alt+Space', ((0x11,), (0x12,), (0x20,))).

    Rules: '+'-separated, case-insensitive, at most one non-modifier key, no duplicates. A lone function key
    (F1-F24) is allowed; any other single key needs at least one modifier so ordinary typing never triggers it."""
    parts = [p.strip() for p in str(text or "").replace(" ", "").split("+")]
    if not parts or any(not p for p in parts):
        # "Ctrl++" style: the plus key itself is not supported
        raise ValueError("empty chord or empty key name")
    mods: list[str] = []
    main: tuple[str, int] | None = None
    for p in parts:
        low = p.lower()
        if low in _MODIFIERS:
            canon = _CANON_MOD[low]
            if canon in mods:
                raise ValueError(f"duplicate modifier {canon}")
            mods.append(canon)
            continue
        if main is not None:
            raise ValueError("a chord can have only one non-modifier key")
        main = _key_vk(p)
    if main is None:
        raise ValueError("a chord needs a key besides modifiers")
    if not mods and not main[0].startswith("F"):
        raise ValueError("add Ctrl, Alt, Shift or Win so ordinary typing doesn't trigger it")
    ordered = [m for m in _MOD_ORDER if m in mods]
    rev = {"Ctrl": "ctrl", "Alt": "alt", "Shift": "shift", "Win": "win"}
    keys = tuple(_MODIFIERS[rev[m]] for m in ordered) + ((main[1],),)
    return Chord(label="+".join([*ordered, main[0]]), keys=keys)


def chord_held(chord: Chord, key_state: KeyState) -> bool:
    return all(any(key_state(vk) for vk in alts) for alts in chord.keys)


# ------------------------------------------------------------------------------------------------ platform
def _windows_key_state() -> KeyState | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        fn = user32.GetAsyncKeyState
        fn.argtypes = [ctypes.c_int]
        fn.restype = ctypes.c_short
    except Exception:  # pragma: no cover - depends on the host
        return None

    def state(vk: int) -> bool:
        return bool(fn(vk) & 0x8000)

    return state


def scope() -> str:
    """'global' when a system-wide key state is readable on this host, else 'unavailable'."""
    return "global" if _windows_key_state() is not None else "unavailable"


# ------------------------------------------------------------------------------------------------ edge watcher
class ChordWatcher:
    """Samples the chord and reports press/release edges. `step()` is pure given the key-state function."""

    def __init__(self, chord: Chord, on_edge: Callable[[bool], None], key_state: KeyState,
                 poll_s: float = POLL_S, release_frames: int = 2) -> None:
        self.chord = chord
        self.on_edge = on_edge
        self.key_state = key_state
        self.poll_s = poll_s
        # a release must be seen on this many consecutive samples: a key-state glitch must not cut the user off
        self.release_frames = max(1, int(release_frames))
        self.held = False
        self._up_count = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def step(self) -> bool | None:
        """Sample once; return True/False on a press/release edge, None when nothing changed."""
        try:
            down = chord_held(self.chord, self.key_state)
        except Exception:
            down = False
        if down:
            self._up_count = 0
            if not self.held:
                self.held = True
                self._emit(True)
                return True
            return None
        if self.held:
            self._up_count += 1
            if self._up_count >= self.release_frames:
                self.held = False
                self._up_count = 0
                self._emit(False)
                return False
        return None

    def _emit(self, held: bool) -> None:
        try:
            self.on_edge(held)
        except Exception:
            log.exception("hotkey edge handler failed")

    def _run(self) -> None:
        while not self._stop.wait(self.poll_s):
            self.step()
        if self.held:                     # stopping mid-press must not leave the app stuck in push-to-talk
            self.held = False
            self._emit(False)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="aria-ptt-hotkey", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout)
        self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())


# ------------------------------------------------------------------------------------------------ service
Publisher = Callable[[str, bool], Awaitable[None]]


async def publish_ptt(user_id: str, held: bool) -> None:
    """Send `ptt {held}` to every live session of the user.

    Until the 'ptt' type is registered in contracts/events.py the event goes out as `ui {action:'ptt', held}`
    (an existing type); the web client accepts both."""
    from ..session.manager import sessions

    try:
        await sessions.broadcast_user(user_id, {"t": "ptt", "held": held})
    except ValueError:
        await sessions.broadcast_user(user_id, {"t": "ui", "action": "ptt", "held": held})


class HotkeyService:
    def __init__(self, key_state_factory: Callable[[], KeyState | None] = _windows_key_state,
                 publisher: Publisher = publish_ptt) -> None:
        self._factory = key_state_factory
        self._publisher = publisher
        self.enabled = False
        self.chord = parse_chord(DEFAULT_CHORD)
        self.user_id: str | None = None
        self.watcher: ChordWatcher | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.last_edge: dict[str, Any] | None = None

    def scope(self) -> str:
        return "global" if self._factory() is not None else "unavailable"

    def status(self) -> dict[str, Any]:
        sc = self.scope()
        return {"enabled": self.enabled, "chord": self.chord.label, "default": DEFAULT_CHORD, "scope": sc,
                "running": bool(self.watcher and self.watcher.running), "tier": 0,
                "note": None if sc == "global" else "Global hotkeys need AYRA's core running on Windows."}

    def _on_edge(self, held: bool) -> None:
        import time

        self.last_edge = {"held": held, "at": time.time()}
        loop, uid = self._loop, self.user_id
        if loop is None or uid is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._publisher(uid, held), loop)
        except RuntimeError:  # loop shutting down
            pass

    def configure(self, enabled: bool, chord: str | None, user_id: str,
                  loop: asyncio.AbstractEventLoop | None = None) -> dict[str, Any]:
        """Apply a configuration; raises ValueError for a bad chord (nothing changes then)."""
        new_chord = parse_chord(chord) if chord else self.chord
        self.stop()
        self.chord, self.enabled, self.user_id = new_chord, bool(enabled), user_id
        if loop is not None:
            self._loop = loop
        if self.enabled:
            ks = self._factory()
            if ks is not None and self._loop is not None:
                self.watcher = ChordWatcher(self.chord, self._on_edge, ks)
                self.watcher.start()
        return self.status()

    def stop(self) -> None:
        if self.watcher:
            self.watcher.stop()
        self.watcher = None


service = HotkeyService()


def load_config() -> dict[str, Any]:
    from ..db import HomeState, db

    try:
        with db() as s:
            row = s.get(HomeState, STATE_KEY)
            return dict(row.value) if row and isinstance(row.value, dict) else {}
    except Exception:
        return {}


def save_config(cfg: dict[str, Any]) -> None:
    from ..db import HomeState, db

    with db() as s:
        row = s.get(HomeState, STATE_KEY)
        if row is None:
            s.add(HomeState(key=STATE_KEY, value=dict(cfg)))
        else:
            row.value = dict(cfg)


async def start_if_enabled() -> dict[str, Any]:
    """App startup hook: re-arm the watcher when it was left enabled. Never raises."""
    cfg = load_config()
    if not cfg.get("enabled") or not cfg.get("userId"):
        return service.status()
    try:
        return service.configure(True, str(cfg.get("chord") or DEFAULT_CHORD), str(cfg["userId"]),
                                 asyncio.get_running_loop())
    except Exception as e:
        log.warning("push-to-talk hotkey not started: %s", e)
        return service.status()


def shutdown() -> None:
    service.stop()
