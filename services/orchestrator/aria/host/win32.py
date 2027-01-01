"""The only place in aria.host that touches Win32. Everything else talks to a `HostApi` object, so tests (and
non-Windows hosts) swap in a fake window/process table and nothing real ever moves.

ctypes only — no pywin32. psutil is used for memory/CPU when it happens to be importable, never required."""
from __future__ import annotations

import os
import platform
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

IS_WINDOWS = platform.system() == "Windows"


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    exe: str = ""                 # full image path when Windows lets us read it, else ""
    minimized: bool = False
    maximized: bool = False

    @property
    def exe_stem(self) -> str:
        base = self.exe.replace("\\", "/").rsplit("/", 1)[-1]
        return base[:-4].lower() if base.lower().endswith(".exe") else base.lower()


@dataclass
class ProcStats:
    rss_mb: float = 0.0
    cpu_percent: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


class HostApi(Protocol):
    """What aria.host needs from the OS. The fake in tests implements exactly this."""

    available: bool

    def enum_windows(self) -> list[WindowInfo]: ...
    def process_parents(self) -> dict[int, int]: ...
    def process_exe(self, pid: int) -> str: ...
    def self_pid(self) -> int: ...
    def is_window(self, hwnd: int) -> bool: ...
    def show(self, hwnd: int, how: str) -> bool: ...            # how: restore | minimize | maximize
    def focus(self, hwnd: int) -> bool: ...
    def get_placement(self, hwnd: int) -> dict[str, Any] | None: ...
    def set_placement(self, hwnd: int, placement: dict[str, Any]) -> bool: ...
    def work_area(self, hwnd: int) -> tuple[int, int, int, int] | None: ...
    def move(self, hwnd: int, x: int, y: int, w: int, h: int) -> bool: ...
    def post_close(self, hwnd: int) -> bool: ...
    def process_stats(self, pids: list[int]) -> dict[int, ProcStats]: ...


class NullApi:
    """Non-Windows / failed ctypes: no windows, every action is a no-op returning False."""

    available = False

    def enum_windows(self) -> list[WindowInfo]:
        return []

    def process_parents(self) -> dict[int, int]:
        return {}

    def process_exe(self, pid: int) -> str:
        return ""

    def self_pid(self) -> int:
        return os.getpid()

    def is_window(self, hwnd: int) -> bool:
        return False

    def show(self, hwnd: int, how: str) -> bool:
        return False

    def focus(self, hwnd: int) -> bool:
        return False

    def get_placement(self, hwnd: int) -> dict[str, Any] | None:
        return None

    def set_placement(self, hwnd: int, placement: dict[str, Any]) -> bool:
        return False

    def work_area(self, hwnd: int) -> tuple[int, int, int, int] | None:
        return None

    def move(self, hwnd: int, x: int, y: int, w: int, h: int) -> bool:
        return False

    def post_close(self, hwnd: int) -> bool:
        return False

    def process_stats(self, pids: list[int]) -> dict[int, ProcStats]:
        return _psutil_stats(pids)


def _psutil_stats(pids: list[int]) -> dict[int, ProcStats]:
    try:
        import psutil  # optional
    except ImportError:
        return {}
    out: dict[int, ProcStats] = {}
    for pid in set(pids):
        try:
            p = psutil.Process(pid)
            out[pid] = ProcStats(rss_mb=p.memory_info().rss / (1024 * 1024), cpu_percent=p.cpu_percent(interval=None))
        except Exception:  # gone, access denied, …
            continue
    return out


_EXE_TTL_S = 2.0
_SW = {"hide": 0, "normal": 1, "minimize": 6, "maximize": 3, "restore": 9, "show": 5}


class Win32Api:
    """Real Windows backend over ctypes. Constructed lazily; any failure falls back to NullApi."""

    available = True

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes as wt

        self.ct, self.wt = ctypes, wt
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self.dwmapi = ctypes.WinDLL("dwmapi")
        except OSError:
            self.dwmapi = None
        u, k = self.user32, self.kernel32
        u.GetWindowTextLengthW.argtypes = [wt.HWND]
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.IsWindow.argtypes = [wt.HWND]
        u.IsIconic.argtypes = [wt.HWND]
        u.IsZoomed.argtypes = [wt.HWND]
        u.GetWindow.argtypes = [wt.HWND, wt.UINT]
        u.GetWindow.restype = wt.HWND
        u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = ctypes.c_long
        u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        u.SetForegroundWindow.argtypes = [wt.HWND]
        u.GetForegroundWindow.restype = wt.HWND
        u.BringWindowToTop.argtypes = [wt.HWND]
        u.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
        u.MonitorFromWindow.restype = wt.HMONITOR
        u.MoveWindow.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.BOOL]
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.OpenProcess.restype = wt.HANDLE
        k.CloseHandle.argtypes = [wt.HANDLE]
        k.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        k.GetCurrentThreadId.restype = wt.DWORD

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT),
                        ("ptMinPosition", wt.POINT), ("ptMaxPosition", wt.POINT), ("rcNormalPosition", wt.RECT)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                        ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)]

        self.WINDOWPLACEMENT, self.MONITORINFO, self.PROCESSENTRY32W = WINDOWPLACEMENT, MONITORINFO, PROCESSENTRY32W
        u.GetWindowPlacement.argtypes = [wt.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
        u.SetWindowPlacement.argtypes = [wt.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
        u.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(MONITORINFO)]
        k.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
        k.CreateToolhelp32Snapshot.restype = wt.HANDLE
        k.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        # pid -> (image path, when read). Short-lived: Windows recycles PIDs, and a stale entry would put a new
        # process under the wrong app (e.g. "close notepad" hitting whatever reused Notepad's PID).
        self._exe_cache: dict[int, tuple[str, float]] = {}

    # ── enumeration ──────────────────────────────────────────────────────────────────────────────────────────
    def _exe_for(self, pid: int) -> str:
        now = time.monotonic()
        hit = self._exe_cache.get(pid)
        if hit and now - hit[1] < _EXE_TTL_S:
            return hit[0]
        if len(self._exe_cache) > 2048:
            self._exe_cache = {k: v for k, v in self._exe_cache.items() if now - v[1] < _EXE_TTL_S}
        path = ""
        h = self.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            try:
                buf = self.ct.create_unicode_buffer(1024)
                size = self.wt.DWORD(1024)
                if self.kernel32.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(size)):
                    path = buf.value
            finally:
                self.kernel32.CloseHandle(h)
        self._exe_cache[pid] = (path, now)
        return path

    def _cloaked(self, hwnd: int) -> bool:
        if not self.dwmapi:
            return False
        val = self.wt.DWORD(0)
        try:
            hr = self.dwmapi.DwmGetWindowAttribute(self.wt.HWND(hwnd), 14, self.ct.byref(val), 4)  # DWMWA_CLOAKED
        except Exception:
            return False
        return hr == 0 and val.value != 0

    def enum_windows(self) -> list[WindowInfo]:
        u = self.user32
        found: list[WindowInfo] = []
        proto = self.ct.WINFUNCTYPE(self.wt.BOOL, self.wt.HWND, self.wt.LPARAM)

        def cb(hwnd, _lp):
            try:
                if not u.IsWindowVisible(hwnd) or u.GetWindow(hwnd, 4):  # GW_OWNER: skip owned popups
                    return True
                if u.GetWindowLongW(hwnd, -20) & 0x80:  # GWL_EXSTYLE & WS_EX_TOOLWINDOW
                    return True
                n = u.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = self.ct.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value.strip()
                if not title or title == "Program Manager":
                    return True
                h = int(hwnd or 0)
                if self._cloaked(h):
                    return True
                pid = self.wt.DWORD(0)
                u.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
                found.append(WindowInfo(hwnd=h, pid=int(pid.value), title=title, exe=self._exe_for(int(pid.value)),
                                        minimized=bool(u.IsIconic(hwnd)), maximized=bool(u.IsZoomed(hwnd))))
            except Exception:
                pass
            return True

        u.EnumWindows(proto(cb), 0)
        return found

    def process_parents(self) -> dict[int, int]:
        k = self.kernel32
        snap = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == self.wt.HANDLE(-1).value:
            return {}
        out: dict[int, int] = {}
        try:
            e = self.PROCESSENTRY32W()
            e.dwSize = self.ct.sizeof(self.PROCESSENTRY32W)
            ok = k.Process32FirstW(snap, self.ct.byref(e))
            while ok:
                out[int(e.th32ProcessID)] = int(e.th32ParentProcessID)
                ok = k.Process32NextW(snap, self.ct.byref(e))
        finally:
            k.CloseHandle(snap)
        return out

    def process_exe(self, pid: int) -> str:
        return self._exe_for(pid)

    def self_pid(self) -> int:
        return os.getpid()

    # ── actions ──────────────────────────────────────────────────────────────────────────────────────────────
    def is_window(self, hwnd: int) -> bool:
        return bool(self.user32.IsWindow(hwnd)) and bool(self.user32.IsWindowVisible(hwnd))

    def show(self, hwnd: int, how: str) -> bool:
        if how not in _SW:
            return False
        self.user32.ShowWindow(hwnd, _SW[how])
        return True

    def focus(self, hwnd: int) -> bool:
        u, k = self.user32, self.kernel32
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, _SW["restore"])
        if u.SetForegroundWindow(hwnd):
            return True
        # Windows refuses foreground changes from background processes; borrowing the foreground thread's input
        # queue for a moment is the documented-in-practice way around it.
        fg = u.GetForegroundWindow()
        fg_thread = u.GetWindowThreadProcessId(fg, None) if fg else 0
        me = k.GetCurrentThreadId()
        attached = bool(fg_thread and fg_thread != me and u.AttachThreadInput(me, fg_thread, True))
        try:
            u.BringWindowToTop(hwnd)
            u.ShowWindow(hwnd, _SW["show"])
            ok = bool(u.SetForegroundWindow(hwnd))
        finally:
            if attached:
                u.AttachThreadInput(me, fg_thread, False)
        return ok or int(u.GetForegroundWindow() or 0) == hwnd

    def get_placement(self, hwnd: int) -> dict[str, Any] | None:
        wp = self.WINDOWPLACEMENT()
        wp.length = self.ct.sizeof(self.WINDOWPLACEMENT)
        if not self.user32.GetWindowPlacement(hwnd, self.ct.byref(wp)):
            return None
        r = wp.rcNormalPosition
        return {"show": int(wp.showCmd), "flags": int(wp.flags), "min": [wp.ptMinPosition.x, wp.ptMinPosition.y],
                "max": [wp.ptMaxPosition.x, wp.ptMaxPosition.y], "normal": [r.left, r.top, r.right, r.bottom]}

    def set_placement(self, hwnd: int, placement: dict[str, Any]) -> bool:
        wp = self.WINDOWPLACEMENT()
        wp.length = self.ct.sizeof(self.WINDOWPLACEMENT)
        try:
            wp.flags = int(placement.get("flags", 0))
            wp.showCmd = int(placement.get("show", 1))
            wp.ptMinPosition = self.wt.POINT(*[int(v) for v in placement.get("min", [-1, -1])])
            wp.ptMaxPosition = self.wt.POINT(*[int(v) for v in placement.get("max", [-1, -1])])
            wp.rcNormalPosition = self.wt.RECT(*[int(v) for v in placement["normal"]])
        except (KeyError, TypeError, ValueError):
            return False
        return bool(self.user32.SetWindowPlacement(hwnd, self.ct.byref(wp)))

    def work_area(self, hwnd: int) -> tuple[int, int, int, int] | None:
        mon = self.user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        if not mon:
            return None
        mi = self.MONITORINFO()
        mi.cbSize = self.ct.sizeof(self.MONITORINFO)
        if not self.user32.GetMonitorInfoW(mon, self.ct.byref(mi)):
            return None
        r = mi.rcWork
        return (r.left, r.top, r.right, r.bottom)

    def move(self, hwnd: int, x: int, y: int, w: int, h: int) -> bool:
        return bool(self.user32.MoveWindow(hwnd, x, y, w, h, True))

    def post_close(self, hwnd: int) -> bool:
        return bool(self.user32.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE — the app may still ask to save

    def process_stats(self, pids: list[int]) -> dict[int, ProcStats]:
        return _psutil_stats(pids)


_API: HostApi | None = None


def get_api() -> HostApi:
    """The process-wide host API (real on Windows, NullApi elsewhere). Tests call set_api(fake)."""
    global _API
    if _API is None:
        if IS_WINDOWS and sys.platform == "win32":
            try:
                _API = Win32Api()
            except Exception:
                _API = NullApi()
        else:
            _API = NullApi()
    return _API


def set_api(api: HostApi | None) -> None:
    global _API
    _API = api
