"""Device & system control: lock the PC, turn the display off, sleep, scheduled restart/shutdown, brightness,
light/dark theme, Windows Settings deep links and a network status read-out.

Isolation rules (§5.4, §10.1):
- Every host call goes through one backend object (`WindowsSystemBackend`) so tests swap it for a fake and the
  handlers never touch the OS directly.
- Commands are fixed argv vectors. The only variable parts are integers the handler has already validated
  (delay seconds, brightness percent) and allow-listed constants (Settings URIs) — model text never reaches a
  command line or a shell.
- Risk tiers live in the manifests: lock / display-off / brightness / theme / Settings are tier 1 (reversible),
  sleep and restart/shutdown are tier 3 and therefore always stop at the policy gate for a typed or tapped
  confirmation. `system.session` refuses `sleep` itself so the tier-3 rail cannot be side-stepped.
- In a headless deployment (ARIA_HOST_ACTIONS=off) every tool reports that clearly instead of acting."""
from __future__ import annotations

import asyncio
import logging
import os
import platform
import re
import socket
import subprocess
import time
from typing import Any

from .base import ToolContext, ToolError, ToolResult, tool
from .host import headless

log = logging.getLogger("aria.device_system")
IS_WINDOWS = platform.system() == "Windows"

# Lock and display-off wait this long so the spoken confirmation finishes before the screen goes away.
ACTION_DELAY_S = 1.5
POWER_DELAY_DEFAULT, POWER_DELAY_MIN, POWER_DELAY_MAX = 60, 30, 600
POWER_COMMENT = "Requested via AYRA"
PROBE_HOST_ENV = "ARIA_NETWORK_PROBE_HOST"
PROBE_HOST_DEFAULT = "1.1.1.1"
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")

# Allow-listed Settings pages: spoken key → (ms-settings URI, label). The URI is a constant, never model text.
SETTINGS_PAGES: dict[str, tuple[str, str]] = {
    "home": ("ms-settings:", "Settings"),
    "bluetooth": ("ms-settings:bluetooth", "Bluetooth & devices"),
    "display": ("ms-settings:display", "Display"),
    "sound": ("ms-settings:sound", "Sound"),
    "network": ("ms-settings:network-status", "Network status"),
    "network-wifi": ("ms-settings:network-wifi", "Wi-Fi"),
    "airplane-mode": ("ms-settings:network-airplanemode", "Airplane mode"),
    "vpn": ("ms-settings:network-vpn", "VPN"),
    "windowsupdate": ("ms-settings:windowsupdate", "Windows Update"),
    "privacy-microphone": ("ms-settings:privacy-microphone", "Microphone privacy"),
    "privacy-webcam": ("ms-settings:privacy-webcam", "Camera privacy"),
    "notifications": ("ms-settings:notifications", "Notifications"),
    "power-sleep": ("ms-settings:powersleep", "Power & sleep"),
    "battery": ("ms-settings:batterysaver", "Battery"),
    "personalization": ("ms-settings:personalization", "Personalization"),
    "colors": ("ms-settings:colors", "Colours"),
    "apps": ("ms-settings:appsfeatures", "Installed apps"),
    "default-apps": ("ms-settings:defaultapps", "Default apps"),
    "storage": ("ms-settings:storagesense", "Storage"),
    "about": ("ms-settings:about", "About this PC"),
    "date-time": ("ms-settings:dateandtime", "Date & time"),
    "focus": ("ms-settings:quiethours", "Focus / do not disturb"),
    "mouse": ("ms-settings:mousetouchpad", "Mouse"),
    "printers": ("ms-settings:printers", "Printers & scanners"),
}

# Confirmation-card wording (stated as the effect, §5.5). Registered with the policy module at import below.
POWER_VERB = {"restart": "Restart", "shutdown": "Shut down"}


def power_effect(args: dict[str, Any]) -> str:
    action = args.get("action", "restart")
    if action == "cancel":
        return "Cancel the scheduled restart or shutdown"
    delay = args.get("delay_s", POWER_DELAY_DEFAULT)
    return (f"{POWER_VERB.get(action, 'Restart')} this computer in {delay} seconds. "
            "Unsaved work will be lost.")


def sleep_effect(args: dict[str, Any]) -> str:
    return "Put this computer to sleep. Running downloads and calls will pause."


EFFECTS: dict[str, Any] = {
    "system.power": power_effect,
    "system.sleep": sleep_effect,
    "system.session": lambda a: {"lock": "Lock this computer", "display_off": "Turn the display off"}.get(
        a.get("action", ""), "Change the session state"),
    "display.brightness": lambda a: "Change the screen brightness",
    "system.theme": lambda a: f"Switch Windows to {a.get('mode', 'the other')} mode",
    "settings.open": lambda a: f"Open {SETTINGS_PAGES.get(a.get('page', ''), ('', 'Settings'))[1]} settings",
}
LABELS = {"system.power": "power control", "system.sleep": "sleep control", "system.session": "session control",
          "display.brightness": "brightness control", "system.theme": "the theme switcher",
          "settings.open": "Windows Settings", "network.status": "the network check"}


def _register_with_policy() -> None:
    """Teach the policy module how to phrase these effects on the approval card (no edit to shared files)."""
    try:
        from ...orchestration import policy
    except Exception:  # pragma: no cover - policy is always importable inside the app
        return
    for name, fn in EFFECTS.items():
        policy.EFFECTS.setdefault(name, fn)
    for name, label in LABELS.items():
        policy.TOOL_LABELS.setdefault(name, label)


_register_with_policy()


# ---------------------------------------------------------------- pure helpers (unit-tested directly)

def shutdown_argv(action: str, delay_s: int = POWER_DELAY_DEFAULT) -> list[str]:
    """The fixed argv for shutdown.exe. Only the validated integer delay varies."""
    if action == "cancel":
        return ["shutdown.exe", "/a"]
    flag = {"restart": "/r", "shutdown": "/s"}.get(action)
    if flag is None:
        raise ToolError("power action must be restart, shutdown or cancel")
    delay = _clamp_int(delay_s, POWER_DELAY_MIN, POWER_DELAY_MAX, "delay_s")
    return ["shutdown.exe", flag, "/t", str(delay), "/c", POWER_COMMENT]


def _clamp_int(value: Any, lo: int, hi: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise ToolError(f"{name} must be a whole number")
    v = int(value)
    if not lo <= v <= hi:
        raise ToolError(f"{name} must be between {lo} and {hi}")
    return v


def brightness_get_script() -> str:
    return ("$ErrorActionPreference='Stop'; "
            "$b = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1; "
            "if ($null -eq $b) { exit 3 }; [int]$b.CurrentBrightness")


def brightness_set_script(level: int) -> str:
    level = _clamp_int(level, 0, 100, "level")   # a validated integer is the only variable part
    return ("$ErrorActionPreference='Stop'; "
            "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1; "
            "if ($null -eq $m) { exit 3 }; "
            f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=0; Brightness={level}}}"
            " | Out-Null")


def _powershell(script: str) -> list[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script]


_KV = re.compile(r"^\s*([^:]+?)\s*:\s*(.*?)\s*$")


def parse_netsh_wlan(text: str) -> dict[str, Any]:
    """Parse `netsh wlan show interfaces` output (English locale) into the fields we speak. Unknown → None."""
    out: dict[str, Any] = {"connected": False, "ssid": None, "signal_pct": None, "receive_mbps": None,
                           "transmit_mbps": None, "state": None, "interface": None, "radio": None, "band": None}
    if not text or "There is no wireless interface" in text:
        return out
    for line in text.splitlines():
        m = _KV.match(line)
        if not m:
            continue
        key, val = m.group(1).strip().lower(), m.group(2).strip()
        if key == "name" and out["interface"] is None:
            out["interface"] = val
        elif key == "state" and out["state"] is None:
            out["state"] = val
        elif key == "ssid" and out["ssid"] is None:     # exact key: "BSSID" and "AP BSSID" must not match
            out["ssid"] = val or None
        elif key == "signal" and out["signal_pct"] is None:
            n = re.match(r"(\d+)", val)
            out["signal_pct"] = int(n.group(1)) if n else None
        elif key.startswith("receive rate") and out["receive_mbps"] is None:
            out["receive_mbps"] = _num(val)
        elif key.startswith("transmit rate") and out["transmit_mbps"] is None:
            out["transmit_mbps"] = _num(val)
        elif key == "radio type" and out["radio"] is None:
            out["radio"] = val
        elif key == "band" and out["band"] is None:
            out["band"] = val
    out["connected"] = (out["state"] or "").lower() == "connected"
    if not out["connected"]:
        out["ssid"] = None
    return out


def _num(val: str) -> float | None:
    m = re.match(r"([\d.]+)", val)
    try:
        return float(m.group(1)) if m else None
    except ValueError:
        return None


def signal_words(pct: int | None) -> str:
    if pct is None:
        return "unknown"
    return "excellent" if pct >= 80 else "good" if pct >= 60 else "fair" if pct >= 40 else "weak"


def probe_host() -> str:
    host = (os.environ.get(PROBE_HOST_ENV) or PROBE_HOST_DEFAULT).strip()
    return host if _HOST_RE.match(host) else PROBE_HOST_DEFAULT


# ---------------------------------------------------------------- the host backend (the only thing that acts)

class WindowsSystemBackend:
    """Every OS call in this module. Tests replace the module-level `backend` with a fake."""

    def _run(self, argv: list[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                              errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    # session
    def lock(self) -> None:
        import ctypes
        if not ctypes.windll.user32.LockWorkStation():
            raise OSError("LockWorkStation failed")

    def display_off(self) -> None:
        import ctypes
        HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, SMTO_ABORTIFHUNG = 0xFFFF, 0x0112, 0xF170, 0x0002
        # SendMessageTimeoutW (not SendMessageW): a hung top-level window must not pin a worker thread forever.
        result = ctypes.c_size_t(0)
        ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2,
                                                 SMTO_ABORTIFHUNG, 2000, ctypes.byref(result))

    def sleep(self) -> None:
        import ctypes
        # (hibernate=False, force=False, disable_wake_events=False)
        if not ctypes.windll.powrprof.SetSuspendState(False, False, False):
            raise OSError("SetSuspendState failed")

    # power
    def run_shutdown(self, argv: list[str]) -> tuple[int, str]:
        try:
            p = self._run(argv)
        except (OSError, subprocess.SubprocessError) as e:
            raise ToolError(f"couldn't run Windows' shutdown command ({type(e).__name__})") from e
        return p.returncode, (p.stderr or p.stdout or "").strip()

    # brightness
    def brightness_get(self) -> int | None:
        try:
            p = self._run(_powershell(brightness_get_script()), timeout=7)
        except (OSError, subprocess.SubprocessError):
            return None
        out = (p.stdout or "").strip()
        if p.returncode != 0 or not out.isdigit():
            return None
        return int(out)

    def brightness_set(self, level: int) -> bool:
        try:
            p = self._run(_powershell(brightness_set_script(level)), timeout=7)
        except (OSError, subprocess.SubprocessError):
            return False
        return p.returncode == 0

    # theme
    _PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

    def theme_get(self) -> dict[str, int]:
        import winreg
        vals = {}
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self._PERSONALIZE) as k:
            for name in ("AppsUseLightTheme", "SystemUsesLightTheme"):
                try:
                    vals[name] = int(winreg.QueryValueEx(k, name)[0])
                except FileNotFoundError:
                    vals[name] = 1
        return vals

    def theme_set(self, apps_light: int, system_light: int) -> None:
        import ctypes
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self._PERSONALIZE, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, 1 if apps_light else 0)
            winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, 1 if system_light else 0)
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
        result = ctypes.c_size_t(0)        # PDWORD_PTR: pointer-sized (8 bytes on x64), not a 4-byte c_ulong
        ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "ImmersiveColorSet",
                                                 SMTO_ABORTIFHUNG, 2000, ctypes.byref(result))

    # settings
    def open_uri(self, uri: str) -> None:
        if not uri.startswith("ms-settings:"):
            raise ToolError("only Windows Settings pages can be opened here")
        os.startfile(uri)  # type: ignore[attr-defined]  # Windows only; the URI is an allow-listed constant

    # network
    def wlan_interfaces(self) -> str:
        try:
            p = self._run(["netsh.exe", "wlan", "show", "interfaces"], timeout=8)
        except (OSError, subprocess.SubprocessError):
            return ""
        return p.stdout or ""

    def local_ipv4(self) -> str | None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))   # UDP connect sends nothing; it only picks the outbound interface
            ip = s.getsockname()[0]
            return None if ip.startswith("0.") else ip
        except OSError:
            return None
        finally:
            s.close()

    async def probe(self, host: str, port: int = 443, timeout: float = 2.0) -> float | None:
        t0 = time.perf_counter()
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        except (OSError, asyncio.TimeoutError):
            return None
        ms = (time.perf_counter() - t0) * 1000
        w.close()
        try:
            await w.wait_closed()
        except OSError:
            pass
        return round(ms, 1)


backend: Any = WindowsSystemBackend()


def set_backend(b: Any) -> Any:
    """Swap the host backend (tests). Returns the previous one."""
    global backend
    prev, backend = backend, b
    return prev


def _require_host() -> None:
    if headless():
        raise ToolError("host actions are switched off on this deployment")
    if not IS_WINDOWS and isinstance(backend, WindowsSystemBackend):
        raise ToolError("system controls are only wired for Windows in this build")


_pending: set[asyncio.Task] = set()


def _later(fn, delay: float | None = None) -> None:
    """Run a blocking host call after a short delay, off the event loop, without holding the turn."""
    wait = ACTION_DELAY_S if delay is None else delay

    async def run() -> None:
        await asyncio.sleep(wait)
        try:
            await asyncio.to_thread(fn)
        except Exception as e:  # the confirmation was already spoken; log rather than crash the loop
            log.warning("delayed system action failed: %s", e)

    t = asyncio.get_running_loop().create_task(run())
    _pending.add(t)
    t.add_done_callback(_pending.discard)


def _card(title: str, detail: str, icon: str = "system") -> dict[str, Any]:
    return {"kind": "action", "title": title, "detail": detail, "icon": icon}


# ---------------------------------------------------------------- tools

@tool("system.session")
async def system_session(args, ctx: ToolContext) -> ToolResult:
    action = args.get("action")
    if action == "sleep":
        # Sleep is tier 3 and has its own manifest so it always passes the confirmation rail.
        raise ToolError("sleep needs your confirmation — use system.sleep, which asks before acting")
    if action not in {"lock", "display_off"}:
        raise ToolError("session action must be lock or display_off")
    _require_host()
    if action == "lock":
        _later(backend.lock)
        return ToolResult(summary="locking this computer",
                          data={"action": "lock", "card": _card("Locked", "this computer", "lock"),
                                "spoken": "Locking the computer now."})
    _later(backend.display_off)
    return ToolResult(summary="turning the display off",
                      data={"action": "display_off", "card": _card("Display off", "move the mouse to wake it", "display"),
                            "spoken": "Turning the screen off. Move the mouse or press a key to wake it."})


@tool("system.sleep")
async def system_sleep(args, ctx: ToolContext) -> ToolResult:
    # Tier 3 in the manifest: the gateway only reaches this handler after a typed or tapped approval.
    _require_host()
    _later(backend.sleep)
    return ToolResult(summary="putting this computer to sleep",
                      data={"action": "sleep", "card": _card("Sleeping", "this computer", "power"),
                            "spoken": "Going to sleep now."},
                      episode="Put the computer to sleep on request")


@tool("system.power")
async def system_power(args, ctx: ToolContext) -> ToolResult:
    action = args.get("action")
    _require_host()
    if action == "cancel":
        code, msg = await asyncio.to_thread(backend.run_shutdown, shutdown_argv("cancel"))
        if code != 0:
            # 1116: "Unable to abort the system shutdown because no shutdown was in progress."
            if code == 1116 or "no shutdown" in msg.lower():
                return ToolResult(summary="no restart or shutdown was scheduled",
                                  data={"action": "cancel", "cancelled": False,
                                        "spoken": "There's no restart or shutdown scheduled."})
            raise ToolError(f"couldn't cancel the scheduled shutdown ({msg or code})")
        return ToolResult(summary="cancelled the scheduled restart/shutdown",
                          data={"action": "cancel", "cancelled": True,
                                "card": _card("Shutdown cancelled", "nothing will restart", "power"),
                                "spoken": "Done — I've cancelled it."})
    delay = args.get("delay_s", POWER_DELAY_DEFAULT)
    argv = shutdown_argv(action, delay)
    code, msg = await asyncio.to_thread(backend.run_shutdown, argv)
    if code != 0:
        if code == 1190 or "already been scheduled" in msg.lower():
            raise ToolError("a shutdown is already scheduled — say 'cancel the shutdown' first")
        raise ToolError(f"Windows refused the {action} ({msg or code})")
    verb = "restart" if action == "restart" else "shut down"
    return ToolResult(summary=f"this computer will {verb} in {int(delay)} seconds",
                      data={"action": action, "delay_s": int(delay),
                            "card": _card(f"{verb.capitalize()} in {int(delay)}s", "say 'cancel the shutdown' to stop it",
                                          "power"),
                            "spoken": f"This computer will {verb} in {int(delay)} seconds. "
                                      "Say 'cancel the shutdown' to stop it."},
                      episode=f"Scheduled a {action} in {int(delay)} s",
                      compensation={"action": "cancel"})


@tool("system.power_cancel")
async def system_power_cancel(args, ctx: ToolContext) -> ToolResult:
    """Tier-1 abort for a scheduled restart/shutdown: stopping a shutdown must never need a tier-3 confirmation."""
    return await system_power({"action": "cancel"}, ctx)


def _unsupported_brightness() -> ToolError:
    return ToolError("this display doesn't support brightness control from Windows "
                     "(external monitors usually need their own buttons)")


@tool("display.brightness")
async def display_brightness(args, ctx: ToolContext) -> ToolResult:
    mode = args.get("mode", "get")
    _require_host()
    current = await asyncio.to_thread(backend.brightness_get)
    if current is None:
        raise _unsupported_brightness()
    if mode == "get":
        return ToolResult(summary=f"brightness is {current}%",
                          data={"level": current, "spoken": f"Brightness is at {current} percent."})
    if mode in {"set", "restore"}:
        if args.get("level") is None:
            raise ToolError("tell me the brightness level, from 0 to 100")
        target = _clamp_int(args["level"], 0, 100, "level")
    elif mode == "change":
        if args.get("delta") is None:
            raise ToolError("tell me how much to change the brightness by")
        delta = _clamp_int(args["delta"], -100, 100, "delta")
        target = max(0, min(100, current + delta))
    else:
        raise ToolError("brightness mode must be get, set, change or restore")
    ok = await asyncio.to_thread(backend.brightness_set, target)
    if not ok:
        raise _unsupported_brightness()
    word = "restored" if mode == "restore" else "set"
    return ToolResult(summary=f"brightness {word} to {target}% (was {current}%)",
                      data={"level": target, "previous": current,
                            "card": _card(f"Brightness {target}%", f"was {current}%", "brightness"),
                            "spoken": f"Brightness {word} to {target} percent."},
                      compensation={"mode": "restore", "level": current})


def _theme_name(apps_light: int) -> str:
    return "light" if apps_light else "dark"


@tool("system.theme")
async def system_theme(args, ctx: ToolContext) -> ToolResult:
    mode = args.get("mode")
    _require_host()
    try:
        prev = await asyncio.to_thread(backend.theme_get)
    except (OSError, ImportError) as e:
        raise ToolError("I couldn't read the Windows theme setting on this computer") from e
    prev_apps, prev_sys = int(prev.get("AppsUseLightTheme", 1)), int(prev.get("SystemUsesLightTheme", 1))
    if mode == "dark":
        apps, sysl = 0, 0
    elif mode == "light":
        apps, sysl = 1, 1
    elif mode == "toggle":
        apps = sysl = 0 if prev_apps else 1
    elif mode == "restore":
        if args.get("apps_light") is None or args.get("system_light") is None:
            raise ToolError("restore needs the previous theme values")
        apps, sysl = (1 if args["apps_light"] else 0), (1 if args["system_light"] else 0)
    else:
        raise ToolError("theme mode must be dark, light, toggle or restore")
    if (apps, sysl) == (prev_apps, prev_sys) and mode != "restore":
        name = _theme_name(apps)
        return ToolResult(summary=f"already in {name} mode",
                          data={"theme": name, "changed": False, "spoken": f"Windows is already in {name} mode."})
    try:
        await asyncio.to_thread(backend.theme_set, apps, sysl)
    except (OSError, ImportError) as e:
        raise ToolError("I couldn't change the Windows theme on this computer") from e
    name = _theme_name(apps)
    return ToolResult(summary=f"switched to {name} mode",
                      data={"theme": name, "changed": True, "previous": _theme_name(prev_apps),
                            "card": _card(f"{name.capitalize()} mode", "Windows apps and taskbar", "theme"),
                            "spoken": f"Switched to {name} mode."},
                      compensation={"mode": "restore", "apps_light": bool(prev_apps), "system_light": bool(prev_sys)})


@tool("settings.open")
async def settings_open(args, ctx: ToolContext) -> ToolResult:
    page = args.get("page", "home")
    entry = SETTINGS_PAGES.get(page)
    if entry is None:   # unreachable when the schema enum is in force; defence in depth
        raise ToolError(f"I can't open that Settings page; try one of: {', '.join(sorted(SETTINGS_PAGES))}")
    _require_host()
    uri, label = entry
    try:
        await asyncio.to_thread(backend.open_uri, uri)
    except OSError as e:
        raise ToolError(f"couldn't open {label} settings: {e.strerror or e}") from e
    return ToolResult(summary=f"opened {label} settings",
                      data={"opened": True, "page": page, "card": _card(f"Opened {label}", "in Windows Settings", "settings"),
                            "spoken": f"Opening {label} settings."})


@tool("network.status")
async def network_status(args, ctx: ToolContext) -> ToolResult:
    _require_host()
    raw = await asyncio.to_thread(backend.wlan_interfaces)
    wifi = parse_netsh_wlan(raw)
    ip = await asyncio.to_thread(backend.local_ipv4)
    host = probe_host()
    latency = await backend.probe(host)
    online = latency is not None
    parts = []
    if wifi["connected"]:
        rate = f", {wifi['receive_mbps']:g} megabits" if wifi["receive_mbps"] else ""
        sig = f"signal {wifi['signal_pct']} percent, {signal_words(wifi['signal_pct'])}" if wifi["signal_pct"] is not None else ""
        parts.append(f"On Wi-Fi {wifi['ssid'] or 'a hidden network'}" + (f" — {sig}" if sig else "") + rate + ".")
    elif ip:
        parts.append("Not on Wi-Fi; connected through another adapter, probably Ethernet.")
    else:
        parts.append("No network connection.")
    parts.append(f"Internet is reachable, about {round(latency)} milliseconds." if online
                 else "The internet doesn't seem reachable right now.")
    spoken = " ".join(parts)
    summary = (f"wifi {wifi['ssid']} {wifi['signal_pct']}%" if wifi["connected"] else "not on wifi") + \
              f" · ip {ip or 'none'} · " + (f"{latency} ms to {host}" if online else f"{host} unreachable")
    return ToolResult(summary=summary,
                      data={"wifi": wifi, "ipv4": ip, "online": online, "latency_ms": latency, "probe_host": host,
                            "spoken": spoken})
