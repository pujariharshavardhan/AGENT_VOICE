"""Host resource alerts — AYRA notices when the computer is struggling, without nagging.

Every 5 s the watch reads one host sample and decides, per metric, whether to raise a domain event:
  sustained   CPU and memory alert only when at/above the threshold in 4 of the last 5 samples (a spike is not news)
  hysteresis  after firing, a metric re-arms only once it falls 10 points below its threshold (no flapping)
  cooldown    at most one alert per metric every 10 minutes, even if it re-arms sooner
Events go on the bus as domain.system.pressure, domain.system.battery_low and domain.system.disk_low; the watcher
service decides whether, and on which channel, the user hears about them.

Thresholds are user preferences (hostAlertsEnabled, hostCpuAlertPct, hostRamAlertPct, batteryLowPct), read with
defaults so a missing key never breaks the loop."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("aria.hostwatch")

TICK_S = 5.0
WINDOW = 5
NEEDED = 4
HYSTERESIS = 10.0
COOLDOWN_S = 600.0
HOST_DEFAULTS: dict[str, Any] = {"hostAlertsEnabled": True, "hostCpuAlertPct": 90, "hostRamAlertPct": 90,
                                 "batteryLowPct": 20, "hostDiskAlertPct": 95}


def _as_pct(v: Any, default: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return float(default)
    return f if 1 <= f <= 100 else float(default)


def host_prefs(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Merge whatever the user has stored with the defaults; tolerate missing keys and junk values."""
    raw = raw or {}
    enabled = raw.get("hostAlertsEnabled", HOST_DEFAULTS["hostAlertsEnabled"])
    return {
        "hostAlertsEnabled": enabled if isinstance(enabled, bool) else str(enabled).lower() not in {"0", "false", "off", "no"},
        "hostCpuAlertPct": _as_pct(raw.get("hostCpuAlertPct"), HOST_DEFAULTS["hostCpuAlertPct"]),
        "hostRamAlertPct": _as_pct(raw.get("hostRamAlertPct"), HOST_DEFAULTS["hostRamAlertPct"]),
        "batteryLowPct": _as_pct(raw.get("batteryLowPct"), HOST_DEFAULTS["batteryLowPct"]),
        "hostDiskAlertPct": _as_pct(raw.get("hostDiskAlertPct"), HOST_DEFAULTS["hostDiskAlertPct"]),
    }


@dataclass
class _Gate:
    window: deque = field(default_factory=lambda: deque(maxlen=WINDOW))
    armed: bool = True
    last_fired: float | None = None


class HostWatch:
    """Pure decision logic: feed samples, get (topic, payload) events back. No I/O, so it is trivially testable."""

    def __init__(self, *, cooldown_s: float = COOLDOWN_S, hysteresis: float = HYSTERESIS) -> None:
        self.cooldown_s = cooldown_s
        self.hysteresis = hysteresis
        self.gates: dict[str, _Gate] = {m: _Gate() for m in ("cpu", "ram", "battery", "disk")}

    def _cool(self, g: _Gate, now: float) -> bool:
        return g.last_fired is None or now - g.last_fired >= self.cooldown_s

    def _sustained(self, metric: str, value: float | None, threshold: float, now: float) -> bool:
        g = self.gates[metric]
        if value is None:
            g.window.clear()                              # a gap in data breaks the streak
            return False
        g.window.append(value)
        if not g.armed and value <= threshold - self.hysteresis:
            g.armed = True
        hits = sum(1 for v in g.window if v >= threshold)
        if g.armed and hits >= NEEDED and value >= threshold and self._cool(g, now):
            g.armed, g.last_fired = False, now
            return True
        return False

    def evaluate(self, s: dict[str, Any], prefs: dict[str, Any], now: float) -> list[tuple[str, dict[str, Any]]]:
        p = host_prefs(prefs)
        if not p["hostAlertsEnabled"] or not s:
            return []
        out: list[tuple[str, dict[str, Any]]] = []
        top_cpu = ((s.get("topCpu") or [{}])[0] or {}).get("name")
        top_mem = ((s.get("topMem") or [{}])[0] or {}).get("name")

        if self._sustained("cpu", s.get("cpuPct"), p["hostCpuAlertPct"], now):
            out.append(("domain.system.pressure", {"metric": "cpu", "value": s["cpuPct"],
                                                   "threshold": p["hostCpuAlertPct"], "top_process": top_cpu}))
        if self._sustained("ram", s.get("ramPct"), p["hostRamAlertPct"], now):
            out.append(("domain.system.pressure", {"metric": "ram", "value": s["ramPct"],
                                                   "threshold": p["hostRamAlertPct"], "top_process": top_mem}))

        # battery: low and on battery power. Re-arms when plugged in or charged 10 points above the threshold.
        g = self.gates["battery"]
        pct, plugged = s.get("batteryPct"), s.get("batteryPlugged")
        if pct is not None:
            low = p["batteryLowPct"]
            if not g.armed and (plugged or pct >= low + self.hysteresis):
                g.armed = True
            if g.armed and pct <= low and plugged is False and self._cool(g, now):
                g.armed, g.last_fired = False, now
                out.append(("domain.system.battery_low", {"metric": "battery", "value": pct, "threshold": low,
                                                          "plugged": False}))

        # disk: one alert when the system drive fills up; re-arms after ~3 points are freed.
        g = self.gates["disk"]
        dpct = s.get("diskPct")
        if dpct is not None:
            lim = p["hostDiskAlertPct"]
            if not g.armed and dpct <= lim - 3:
                g.armed = True
            if g.armed and dpct >= lim and self._cool(g, now):
                g.armed, g.last_fired = False, now
                free = None
                if s.get("diskTotalBytes") is not None and s.get("diskUsedBytes") is not None:
                    free = s["diskTotalBytes"] - s["diskUsedBytes"]
                out.append(("domain.system.disk_low", {"metric": "disk", "value": dpct, "threshold": lim,
                                                       "path": s.get("diskPath"), "free_bytes": free}))
        return out


def _read_user_prefs(user_id: str) -> dict[str, Any]:
    """The user's preferences through preferences.get, so the defaults here are the ones Settings shows (alerts are
    opt-in there: hostAlertsEnabled defaults to False).
    On a DB failure alerts stay off rather than firing against the user's choice."""
    try:
        from .. import preferences
        return preferences.get(user_id)
    except Exception:
        return {"hostAlertsEnabled": False}


watch = HostWatch()


async def tick_once(hw: HostWatch, sample_fn: Callable[[], dict[str, Any] | None],
                    prefs_fn: Callable[[], dict[str, Any]], publish: Callable[[str, dict], Any],
                    user_id: str | None, now: float) -> list[tuple[str, dict[str, Any]]]:
    prefs = host_prefs(await asyncio.to_thread(prefs_fn))   # a DB read: keep it off the event loop
    if not prefs["hostAlertsEnabled"]:
        return []                                         # don't even wake the sampler
    sample = await asyncio.to_thread(sample_fn)
    events = hw.evaluate(sample or {}, prefs, now)
    for topic, payload in events:
        if user_id:
            payload["userId"] = user_id
        await publish(topic, payload)
    return events


async def run(interval_s: float = TICK_S, user_id: str | None = None) -> None:
    from ..config import get_settings
    from ..events.bus import bus
    from ..telemetry import hostmetrics

    uid = user_id or get_settings().default_user
    while True:
        try:
            await tick_once(watch, hostmetrics.snapshot, lambda: _read_user_prefs(uid), bus.publish, uid,
                            time.monotonic())
        except Exception:
            log.exception("host watch tick failed")
        await asyncio.sleep(interval_s)
