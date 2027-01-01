"""Live host health — the numbers behind "how is my PC doing?", the Deck's 'This PC' panel and resource alerts.

A single sampler thread keeps a 120-point ring buffer (one point every 2 s ≈ 4 minutes). It starts lazily on the
first read and parks itself after 60 s with no readers, so an idle AYRA costs nothing.

Probes, best first:
  psutil  when importable (optional dependency): everything, including network rates and top processes.
  ctypes  Windows without psutil: CPU (GetSystemTimes), memory (GlobalMemoryStatusEx), disk (GetDiskFreeSpaceExW),
          battery (GetSystemPowerStatus) and uptime (GetTickCount64). Network and processes are null.
  bare    any other OS without psutil: disk via the standard library; the rest is null.
GPU comes from `nvidia-smi` (fixed argv, never model input) every 3rd tick; when it is missing the values are null.
"""
from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

log = logging.getLogger("aria.hostmetrics")

IS_WINDOWS = platform.system() == "Windows"
CAPACITY = 120
TICK_S = 2.0
IDLE_STOP_S = 60.0
GPU_EVERY = 3
TOP_N = 5
NVIDIA_SMI_ARGS = ["--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
                   "--format=csv,noheader,nounits"]


def system_drive() -> str:
    if IS_WINDOWS:
        return (os.environ.get("SystemDrive") or "C:").rstrip("\\/") + "\\"
    return "/"


def _pct(part: float | None, whole: float | None) -> float | None:
    if part is None or not whole:
        return None
    return round(max(0.0, min(100.0, 100.0 * part / whole)), 1)


# ----------------------------------------------------------------------------------------------- probes
class BaseProbe:
    """What a platform can tell us. Every method returns None when it cannot; none of them raise."""
    name = "bare"

    def cpu_pct(self) -> float | None:
        return None

    def memory(self) -> tuple[int, int] | None:          # (used, total) bytes
        return None

    def disk(self, path: str) -> tuple[int, int] | None:  # (used, total) bytes
        try:
            du = shutil.disk_usage(path)
            return du.total - du.free, du.total
        except OSError:
            return None

    def net_bytes(self) -> tuple[int, int] | None:      # cumulative (sent, received)
        return None

    def battery(self) -> tuple[float, bool] | None:     # (percent, plugged in)
        return None

    def uptime_s(self) -> float | None:
        return None

    def processes(self) -> tuple[list[dict], list[dict]] | None:   # (top by cpu, top by memory)
        return None


class PsutilProbe(BaseProbe):
    name = "psutil"

    def __init__(self, psutil_mod: Any) -> None:
        self.ps = psutil_mod
        self.ps.cpu_percent(interval=None)                # prime: the first reading is always 0
        self._ncpu = max(1, self.ps.cpu_count() or 1)

    def cpu_pct(self) -> float | None:
        try:
            return round(float(self.ps.cpu_percent(interval=None)), 1)
        except Exception:
            return None

    def memory(self) -> tuple[int, int] | None:
        try:
            vm = self.ps.virtual_memory()
            return int(vm.total - vm.available), int(vm.total)
        except Exception:
            return None

    def disk(self, path: str) -> tuple[int, int] | None:
        try:
            du = self.ps.disk_usage(path)
            return int(du.used), int(du.total)
        except Exception:
            return super().disk(path)

    def net_bytes(self) -> tuple[int, int] | None:
        try:
            io = self.ps.net_io_counters()
            return int(io.bytes_sent), int(io.bytes_recv)
        except Exception:
            return None

    def battery(self) -> tuple[float, bool] | None:
        try:
            b = self.ps.sensors_battery()
        except Exception:
            return None
        if b is None:
            return None
        return round(float(b.percent), 0), bool(b.power_plugged)

    def uptime_s(self) -> float | None:
        try:
            return max(0.0, time.time() - float(self.ps.boot_time()))
        except Exception:
            return None

    def processes(self) -> tuple[list[dict], list[dict]] | None:
        """Grouped by process name — 30 'chrome.exe' helpers are one browser to the person asking."""
        groups: dict[str, dict[str, Any]] = {}
        try:
            for p in self.ps.process_iter(["name", "memory_info"]):
                try:
                    info = p.info
                    name = (info.get("name") or "").strip()
                    if not name or name.lower() in {"system idle process", "idle", "system"}:
                        continue
                    cpu = float(p.cpu_percent(interval=None)) / self._ncpu
                    mem = int(getattr(info.get("memory_info"), "rss", 0) or 0)
                except Exception:
                    continue
                g = groups.setdefault(name, {"name": name, "cpuPct": 0.0, "memBytes": 0, "count": 0})
                g["cpuPct"] += cpu
                g["memBytes"] += mem
                g["count"] += 1
        except Exception:
            return None
        rows = list(groups.values())
        for r in rows:
            r["cpuPct"] = round(r["cpuPct"], 1)
        by_cpu = sorted(rows, key=lambda r: r["cpuPct"], reverse=True)[:TOP_N]
        by_mem = sorted(rows, key=lambda r: r["memBytes"], reverse=True)[:TOP_N]
        return [dict(r) for r in by_cpu], [dict(r) for r in by_mem]


class WinCtypesProbe(BaseProbe):
    """Windows without psutil: Win32 calls through ctypes."""
    name = "ctypes"

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ct = ctypes
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                        ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                        ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]

        self._MEM = MEMORYSTATUSEX
        self._PWR = SYSTEM_POWER_STATUS
        self._FT = wintypes.FILETIME
        self.k32.GetTickCount64.restype = ctypes.c_ulonglong
        self._last_times: tuple[int, int] | None = None
        self._last_times = self._read_times()             # prime so the first tick already has a delta

    def _read_times(self) -> tuple[int, int] | None:
        idle, kern, user = self._FT(), self._FT(), self._FT()
        ok = self.k32.GetSystemTimes(self.ct.byref(idle), self.ct.byref(kern), self.ct.byref(user))
        if not ok:
            return None
        as_int = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime   # noqa: E731
        return as_int(idle), as_int(kern) + as_int(user)  # kernel time already includes idle time

    def cpu_pct(self) -> float | None:
        now = self._read_times()
        prev, self._last_times = self._last_times, now
        if now is None or prev is None:
            return None
        d_idle, d_total = now[0] - prev[0], now[1] - prev[1]
        if d_total <= 0:
            return None
        return round(max(0.0, min(100.0, 100.0 * (1.0 - d_idle / d_total))), 1)

    def memory(self) -> tuple[int, int] | None:
        m = self._MEM()
        m.dwLength = self.ct.sizeof(self._MEM)
        if not self.k32.GlobalMemoryStatusEx(self.ct.byref(m)):
            return None
        return int(m.ullTotalPhys - m.ullAvailPhys), int(m.ullTotalPhys)

    def disk(self, path: str) -> tuple[int, int] | None:
        free_avail, total, total_free = self.ct.c_ulonglong(), self.ct.c_ulonglong(), self.ct.c_ulonglong()
        ok = self.k32.GetDiskFreeSpaceExW(self.ct.c_wchar_p(path), self.ct.byref(free_avail),
                                          self.ct.byref(total), self.ct.byref(total_free))
        if not ok or not total.value:
            return super().disk(path)
        return int(total.value - total_free.value), int(total.value)

    def battery(self) -> tuple[float, bool] | None:
        s = self._PWR()
        if not self.k32.GetSystemPowerStatus(self.ct.byref(s)):
            return None
        if s.BatteryFlag == 128 or s.BatteryFlag == 255 or s.BatteryLifePercent == 255:   # no battery / unknown
            return None
        return float(s.BatteryLifePercent), s.ACLineStatus == 1

    def uptime_s(self) -> float | None:
        try:
            return float(self.k32.GetTickCount64()) / 1000.0
        except Exception:
            return None


def make_probe() -> BaseProbe:
    try:
        import psutil  # type: ignore  # optional dependency
        return PsutilProbe(psutil)
    except Exception:
        pass
    if IS_WINDOWS:
        try:
            return WinCtypesProbe()
        except Exception as e:  # pragma: no cover - only on a broken Windows install
            log.warning("ctypes host probe unavailable: %s", e)
    return BaseProbe()


# ------------------------------------------------------------------------------------------------- GPU
def read_gpu(runner: Callable[..., Any] = subprocess.run) -> dict[str, float | None] | None:
    """First NVIDIA GPU's utilisation/temperature/memory, or None when nvidia-smi is absent or fails."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 4, "check": False}
    if IS_WINDOWS:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = runner([exe, *NVIDIA_SMI_ARGS], **kwargs)
    except Exception:
        return None
    if getattr(out, "returncode", 1) != 0:
        return None
    return parse_nvidia_smi(getattr(out, "stdout", "") or "")


def parse_nvidia_smi(text: str) -> dict[str, float | None] | None:
    line = next((ln for ln in text.splitlines() if ln.strip()), "")
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 4:
        return None

    def num(s: str) -> float | None:
        try:
            return float(s)
        except ValueError:
            return None                                   # "[N/A]" on some laptops
    util, temp, used, total = (num(p) for p in parts[:4])
    if util is None and temp is None and used is None:
        return None
    return {"gpuUtilPct": util, "gpuTempC": temp, "gpuMemUsedMb": used, "gpuMemTotalMb": total}


# ------------------------------------------------------------------------------------------------ sampler
GPU_KEYS = ("gpuUtilPct", "gpuTempC", "gpuMemUsedMb", "gpuMemTotalMb")
HISTORY_KEYS = ("ts", "cpuPct", "ramPct", "diskPct", "netUpBps", "netDownBps", "gpuUtilPct", "batteryPct")


class HostSampler:
    def __init__(self, probe_factory: Callable[[], BaseProbe] = make_probe,
                 gpu_reader: Callable[[], dict | None] = read_gpu, *, tick_s: float = TICK_S,
                 idle_stop_s: float = IDLE_STOP_S, capacity: int = CAPACITY,
                 clock: Callable[[], float] = time.monotonic, disk_path: str | None = None) -> None:
        self._probe_factory = probe_factory
        self._gpu_reader = gpu_reader
        self.tick_s = tick_s
        self.idle_stop_s = idle_stop_s
        self.clock = clock
        self.disk_path = disk_path or system_drive()
        self._buf: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._life = threading.Lock()                     # serialises thread start vs. idle park
        self._probe: BaseProbe | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._first = threading.Event()
        self._last_read = clock()
        self._ticks = 0
        self._last_net: tuple[float, int, int] | None = None
        self._gpu: dict[str, Any] = {k: None for k in GPU_KEYS}
        self._top: tuple[list[dict], list[dict]] | None = None

    # -- lifecycle
    @property
    def probe(self) -> BaseProbe:
        if self._probe is None:
            self._probe = self._probe_factory()
        return self._probe

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _touch(self) -> bool:
        """Mark a read and make sure the thread runs. True when this call (re)started it, i.e. the buffer is stale."""
        with self._life:
            self._last_read = self.clock()
            if self.running:
                return False
            self._stop.clear()
            self._first.clear()                           # the next snapshot must wait for a fresh sample
            self._thread = threading.Thread(target=self._loop, name="aria-hostmetrics", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=self.tick_s + 5)

    def _loop(self) -> None:
        fresh = self._probe is None
        probe = self.probe
        if not fresh:                                     # restarting after a park: re-prime the CPU delta so the
            try:                                          # first sample isn't an average over the whole idle gap
                probe.cpu_pct()
            except Exception:
                pass
        self._stop.wait(0.3)                              # CPU% is a delta: give the primed probe a moment
        while not self._stop.is_set():
            with self._life:                              # a reader arriving now either sees us running or restarts us
                if self.clock() - self._last_read > self.idle_stop_s:
                    log.debug("host sampler idle for %.0fs; parking", self.idle_stop_s)
                    self._thread = None
                    break
            try:
                self.tick()
            except Exception:  # a broken probe must never kill the thread silently in a loop
                log.exception("host metrics tick failed")
            self._stop.wait(self.tick_s)

    # -- sampling
    def tick(self) -> dict[str, Any]:
        """Take one sample and append it to the ring buffer (called by the thread; tests call it directly)."""
        p = self.probe
        self._ticks += 1
        now_m = self.clock()
        cpu = p.cpu_pct()
        mem = p.memory()
        disk = p.disk(self.disk_path)
        bat = p.battery()
        up = p.uptime_s()
        net = p.net_bytes()
        up_bps = down_bps = None
        if net is not None:
            if self._last_net is not None:
                dt = now_m - self._last_net[0]
                if dt > 0:
                    up_bps = max(0.0, (net[0] - self._last_net[1]) / dt)
                    down_bps = max(0.0, (net[1] - self._last_net[2]) / dt)
            self._last_net = (now_m, net[0], net[1])
        heavy = self._ticks == 1 or self._ticks % GPU_EVERY == 0
        if heavy:
            try:
                g = self._gpu_reader()
            except Exception:
                g = None
            self._gpu = {k: (g.get(k) if g else None) for k in GPU_KEYS}
        if heavy:
            top = p.processes()
            if top is not None:
                self._top = top
        sample: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "cpuPct": cpu,
            "ramUsedBytes": mem[0] if mem else None,
            "ramTotalBytes": mem[1] if mem else None,
            "ramPct": _pct(mem[0], mem[1]) if mem else None,
            "diskPath": self.disk_path,
            "diskUsedBytes": disk[0] if disk else None,
            "diskTotalBytes": disk[1] if disk else None,
            "diskPct": _pct(disk[0], disk[1]) if disk else None,
            "netUpBps": round(up_bps, 1) if up_bps is not None else None,
            "netDownBps": round(down_bps, 1) if down_bps is not None else None,
            "batteryPct": bat[0] if bat else None,
            "batteryPlugged": bat[1] if bat else None,
            "uptimeS": round(up) if up is not None else None,
            **self._gpu,
            "topCpu": [dict(r) for r in self._top[0]] if self._top else [],
            "topMem": [dict(r) for r in self._top[1]] if self._top else [],
            "source": p.name,
        }
        with self._lock:
            self._buf.append(sample)
        self._first.set()
        return sample

    @property
    def available(self) -> bool:
        with self._lock:
            last = self._buf[-1] if self._buf else None
        if last is None:
            return self.probe.memory() is not None or self.probe.cpu_pct() is not None
        return last.get("cpuPct") is not None or last.get("ramPct") is not None

    # -- readers (each read keeps the sampler awake)
    def snapshot(self) -> dict[str, Any] | None:
        restarted = self._touch()
        with self._lock:
            last = dict(self._buf[-1]) if self._buf and not restarted else None
        if last is None:                                  # first read after a (re)start: wait for a fresh sample
            self._first.wait(timeout=self.tick_s + 1.0)
            with self._lock:
                last = dict(self._buf[-1]) if self._buf else None
        return last

    def history(self) -> list[dict[str, Any]]:
        self._touch()
        with self._lock:
            return [{k: s.get(k) for k in HISTORY_KEYS} for s in self._buf]

    def reset(self) -> None:
        with self._lock:
            self._buf.clear()
        self._first.clear()


_sampler: HostSampler | None = None
_sampler_lock = threading.Lock()


def get_sampler() -> HostSampler:
    global _sampler
    with _sampler_lock:
        if _sampler is None:
            _sampler = HostSampler()
        return _sampler


def snapshot() -> dict[str, Any] | None:
    return get_sampler().snapshot()


def history() -> list[dict[str, Any]]:
    return get_sampler().history()
