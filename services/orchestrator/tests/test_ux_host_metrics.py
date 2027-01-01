"""host-metrics — sampler (fake probes), sustained-load alerts with hysteresis and cooldown, battery/disk alerts,
the system.health spoken summary and the /v1/system/metrics payload. No real host effects: probes are fakes."""
from __future__ import annotations

import asyncio
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aria.orchestration import hostwatch
from aria.orchestration.hostwatch import HostWatch, host_prefs, tick_once
from aria.telemetry import hostmetrics
from aria.telemetry.hostmetrics import BaseProbe, HostSampler, parse_nvidia_smi, read_gpu
from aria.tools.servers import sysinfo
from aria.tools.servers.base import HANDLERS, ToolContext

GB = 1024 ** 3


class FakeProbe(BaseProbe):
    name = "fake"

    def __init__(self, cpu=23.0, mem=(10 * GB, 16 * GB), disk=(72 * GB, 100 * GB), net=(0, 0), bat=(80.0, True),
                 procs=True):
        self.cpu, self.mem, self.dsk, self.net, self.bat, self.procs = cpu, mem, disk, net, bat, procs
        self.proc_calls = 0

    def cpu_pct(self):
        return self.cpu

    def memory(self):
        return self.mem

    def disk(self, path):
        return self.dsk

    def net_bytes(self):
        return self.net

    def battery(self):
        return self.bat

    def uptime_s(self):
        return 3600.0

    def processes(self):
        self.proc_calls += 1
        if not self.procs:
            return None
        cpu = [{"name": "Code.exe", "cpuPct": 12.0, "memBytes": 900_000_000, "count": 8}]
        mem = [{"name": "chrome.exe", "cpuPct": 4.0, "memBytes": 3 * GB, "count": 30}]
        return cpu, mem


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_sampler(probe=None, gpu=None, clock=None):
    probe = probe or FakeProbe()
    return HostSampler(lambda: probe, gpu or (lambda: None), clock=clock or Clock(), disk_path="C:\\",
                       capacity=120), probe


# ------------------------------------------------------------------------------------------ sampler
def test_sample_shape_and_derived_fields():
    s, _ = make_sampler()
    snap = s.tick()
    assert snap["cpuPct"] == 23.0
    assert snap["ramPct"] == 62.5 and snap["ramTotalBytes"] == 16 * GB
    assert snap["diskPct"] == 72.0 and snap["batteryPct"] == 80.0 and snap["batteryPlugged"] is True
    assert snap["uptimeS"] == 3600 and snap["gpuUtilPct"] is None
    assert snap["topMem"][0]["name"] == "chrome.exe" and len(snap["topCpu"]) <= 5


def test_ring_buffer_is_capped_at_120_and_history_is_compact():
    s, _ = make_sampler()
    for _ in range(130):
        s.tick()
    h = list(s._buf)
    assert len(h) == 120
    with s._lock:
        compact = [{k: x.get(k) for k in hostmetrics.HISTORY_KEYS} for x in s._buf]
    assert "topCpu" not in compact[0] and "cpuPct" in compact[0]


def test_network_rate_is_a_delta_over_time():
    clock = Clock()
    probe = FakeProbe(net=(1000, 5000))
    s, _ = make_sampler(probe, clock=clock)
    assert s.tick()["netUpBps"] is None                   # first sample has no baseline
    clock.t += 2.0
    probe.net = (3000, 15000)
    snap = s.tick()
    assert snap["netUpBps"] == 1000.0 and snap["netDownBps"] == 5000.0


def test_gpu_and_processes_are_read_every_third_tick():
    calls = []

    def gpu():
        calls.append(1)
        return {"gpuUtilPct": 40.0, "gpuTempC": 61.0, "gpuMemUsedMb": 2048.0, "gpuMemTotalMb": 8192.0}
    s, probe = make_sampler(gpu=gpu)
    for _ in range(6):
        snap = s.tick()
    assert len(calls) == 3                                # ticks 1, 3, 6
    assert probe.proc_calls == 3
    assert snap["gpuUtilPct"] == 40.0 and snap["gpuTempC"] == 61.0


def test_missing_gpu_and_no_psutil_degrade_to_null():
    s, _ = make_sampler(FakeProbe(procs=False, net=None, bat=None))
    snap = s.tick()
    assert snap["gpuUtilPct"] is None and snap["netUpBps"] is None and snap["batteryPct"] is None
    assert snap["topCpu"] == [] and snap["topMem"] == []
    assert s.available


def test_bare_probe_reports_unavailable():
    s = HostSampler(lambda: type("P", (BaseProbe,), {"disk": lambda self, p: None})(), lambda: None,
                    clock=Clock())
    s.tick()
    assert not s.available


def test_nvidia_smi_parsing_and_fixed_argv(monkeypatch):
    assert parse_nvidia_smi("37, 58, 1200, 6144\n") == {"gpuUtilPct": 37.0, "gpuTempC": 58.0,
                                                        "gpuMemUsedMb": 1200.0, "gpuMemTotalMb": 6144.0}
    assert parse_nvidia_smi("[N/A], [N/A], [N/A], [N/A]") is None
    assert parse_nvidia_smi("") is None
    seen = {}
    monkeypatch.setattr(hostmetrics.shutil, "which", lambda name: "C:/nv/nvidia-smi.exe")

    def runner(argv, **kw):
        seen["argv"] = argv
        assert kw.get("shell") in (None, False)
        return types.SimpleNamespace(returncode=0, stdout="10, 50, 100, 4096\n")
    assert read_gpu(runner)["gpuUtilPct"] == 10.0
    assert seen["argv"][1:] == hostmetrics.NVIDIA_SMI_ARGS
    monkeypatch.setattr(hostmetrics.shutil, "which", lambda name: None)
    assert read_gpu(runner) is None


def test_sampler_parks_after_idle_and_restarts_lazily():
    clock = Clock()
    s, _ = make_sampler(clock=clock)
    s.tick_s, s.idle_stop_s = 0.01, 60.0
    snap = s.snapshot()                                   # lazy start
    assert snap is not None and s.running
    first_thread = s._thread
    clock.t += 61                                         # nobody has read for 61 s
    first_thread.join(timeout=2)
    assert not s.running
    stale_ts = len(s._buf)
    again = s.snapshot()                                  # lazy restart returns a fresh sample, not the stale one
    assert s.running and again is not None and len(s._buf) > stale_ts
    s.stop()


@pytest.mark.skipif(not hostmetrics.IS_WINDOWS, reason="Win32 ctypes fallback")
def test_ctypes_fallback_reads_this_machine():
    p = hostmetrics.WinCtypesProbe()
    used, total = p.memory()
    assert 0 < used < total
    dused, dtotal = p.disk(hostmetrics.system_drive())
    assert 0 < dused <= dtotal
    assert p.uptime_s() > 0


# ------------------------------------------------------------------------------------------- alerts
PREFS = {"hostAlertsEnabled": True, "hostCpuAlertPct": 90, "hostRamAlertPct": 90, "batteryLowPct": 20}


def S(cpu=10.0, ram=40.0, bat=80.0, plugged=True, disk=50.0):
    return {"cpuPct": cpu, "ramPct": ram, "batteryPct": bat, "batteryPlugged": plugged, "diskPct": disk,
            "diskPath": "C:\\", "diskUsedBytes": 50, "diskTotalBytes": 100,
            "topCpu": [{"name": "chrome.exe", "cpuPct": 60.0}], "topMem": [{"name": "Code.exe"}]}


def feed(hw, cpus, start=0.0, step=5.0, **kw):
    out = []
    for i, c in enumerate(cpus):
        out += hw.evaluate(S(cpu=c, **kw), PREFS, start + i * step)
    return out


def test_spikes_do_not_alert_only_sustained_load_does():
    hw = HostWatch()
    assert feed(hw, [95, 20, 95, 20, 95, 20, 95]) == []           # never 4 of 5
    hw = HostWatch()
    ev = feed(hw, [95, 96, 40, 97, 98])                           # 4 of the last 5 at/above 90
    assert len(ev) == 1
    topic, payload = ev[0]
    assert topic == "domain.system.pressure"
    assert payload["metric"] == "cpu" and payload["value"] == 98 and payload["top_process"] == "chrome.exe"


def test_hysteresis_rearm_requires_falling_ten_points_below():
    hw = HostWatch(cooldown_s=0)
    assert len(feed(hw, [95] * 4)) == 1
    assert feed(hw, [85, 95, 95, 95, 95], start=100) == []        # 85 is not 10 below 90 → still disarmed
    assert len(feed(hw, [80, 95, 95, 95, 95], start=200)) == 1    # 80 re-arms, sustained load fires again


def test_cooldown_blocks_a_second_alert_within_ten_minutes():
    hw = HostWatch()
    assert len(feed(hw, [95] * 4, start=0)) == 1
    assert feed(hw, [50, 95, 95, 95, 95], start=60) == []          # re-armed but inside the 10-minute cooldown
    assert len(feed(hw, [95, 95, 95, 95], start=700)) == 1         # cooldown over, still armed → fires


def test_ram_pressure_names_the_top_memory_app():
    hw = HostWatch()
    ev = []
    for i in range(4):
        ev += hw.evaluate(S(ram=93.0), PREFS, i * 5.0)
    assert [(t, p["metric"], p["top_process"]) for t, p in ev] == [("domain.system.pressure", "ram", "Code.exe")]


def test_battery_low_only_when_unplugged_and_rearms_on_charge():
    hw = HostWatch()
    assert hw.evaluate(S(bat=15, plugged=True), PREFS, 0) == []
    ev = hw.evaluate(S(bat=20, plugged=False), PREFS, 5)
    assert [t for t, _ in ev] == ["domain.system.battery_low"] and ev[0][1]["value"] == 20
    assert hw.evaluate(S(bat=18, plugged=False), PREFS, 10) == []  # disarmed
    hw.evaluate(S(bat=19, plugged=True), PREFS, 700)               # plugging in re-arms
    assert [t for t, _ in hw.evaluate(S(bat=19, plugged=False), PREFS, 705)] == ["domain.system.battery_low"]


def test_disk_low_fires_once():
    hw = HostWatch()
    assert [t for t, _ in hw.evaluate(S(disk=96.0), PREFS, 0)] == ["domain.system.disk_low"]
    assert hw.evaluate(S(disk=97.0), PREFS, 10_000) == []


def test_prefs_default_when_missing_or_junk_and_can_disable():
    assert host_prefs({}) == hostwatch.HOST_DEFAULTS | {"hostCpuAlertPct": 90.0, "hostRamAlertPct": 90.0,
                                                        "batteryLowPct": 20.0, "hostDiskAlertPct": 95.0}
    assert host_prefs({"hostCpuAlertPct": "abc", "batteryLowPct": 500})["hostCpuAlertPct"] == 90.0
    assert host_prefs({"batteryLowPct": 500})["batteryLowPct"] == 20.0
    hw = HostWatch()
    off = {**PREFS, "hostAlertsEnabled": False}
    assert all(hw.evaluate(S(cpu=99), off, i) == [] for i in range(6))
    hw = HostWatch()
    assert len(feed(hw, [72, 72, 72, 72], **{})) == 0
    ev = []
    for i in range(4):
        ev += hw.evaluate(S(cpu=72), {"hostCpuAlertPct": 70}, i * 5)
    assert ev and ev[0][1]["threshold"] == 70


def test_tick_once_publishes_with_user_and_skips_sampler_when_disabled():
    published, sampled = [], []

    async def pub(topic, payload):
        published.append((topic, payload))

    def sample():
        sampled.append(1)
        return S(cpu=99)

    async def go():
        hw = HostWatch()
        for i in range(4):
            await tick_once(hw, sample, lambda: PREFS, pub, "u_test", i * 5.0)
        await tick_once(HostWatch(), sample, lambda: {"hostAlertsEnabled": False}, pub, "u_test", 0)
    asyncio.run(go())
    assert len(sampled) == 4                                       # disabled → the sampler was never touched
    assert [(t, p["userId"]) for t, p in published] == [("domain.system.pressure", "u_test")]


# --------------------------------------------------------------------------------------- system.health
def test_spoken_summary_text():
    snap = {"cpuPct": 23.4, "ramPct": 61.0, "ramTotalBytes": 16 * GB, "diskPct": 72.0, "diskPath": "C:\\",
            "batteryPct": None, "gpuUtilPct": None,
            "topCpu": [{"name": "chrome.exe", "cpuPct": 5.0}], "topMem": [{"name": "chrome.exe", "memBytes": GB}]}
    assert sysinfo.spoken_summary(snap) == "CPU 23%, memory 61% of 16 GB, C: drive 72% full; Chrome uses the most memory."
    snap.update(batteryPct=44.0, batteryPlugged=True, gpuUtilPct=12.0, gpuTempC=54.0,
                topCpu=[{"name": "Code.exe", "cpuPct": 40.0}])
    text = sysinfo.spoken_summary(snap)
    assert "GPU 12% at 54°C" in text and "battery 44%, charging" in text
    assert text.endswith("VS Code is using the most CPU, and Chrome the most memory.")
    assert sysinfo.spoken_summary(None).startswith("I can't read")
    assert sysinfo.fmt_gb(15.7 * GB) == "16 GB" and sysinfo.fmt_gb(7.5 * GB) == "7.5 GB"


def _ctx():
    return ToolContext(user_id="u_test", user_name="Test", user_email="", groups=["all"], tz="Asia/Kolkata")


def test_system_health_tool_returns_live_metrics_and_summary(monkeypatch):
    s, _ = make_sampler()
    s.tick()
    monkeypatch.setattr(hostmetrics, "get_sampler", lambda: s)
    monkeypatch.setattr(s, "_touch", lambda: None)
    assert "system.health" in HANDLERS
    res = asyncio.run(HANDLERS["system.health"]({}, _ctx()))
    assert res.data["available"] and res.data["cpuPct"] == 23.0 and res.data["batteryPct"] == 80.0
    assert res.data["topMem"][0]["name"] == "chrome.exe" and res.data["verdict"] == "healthy"
    assert res.summary.startswith("CPU 23%, memory 62% of 16 GB") and "Chrome uses the most memory" in res.summary
    res = asyncio.run(HANDLERS["system.health"]({"include_processes": False}, _ctx()))
    assert "topMem" not in res.data


def test_system_health_degrades_when_unavailable(monkeypatch):
    s = HostSampler(lambda: BaseProbe(), lambda: None, clock=Clock())
    monkeypatch.setattr(s, "_touch", lambda: None)
    monkeypatch.setattr(s, "snapshot", lambda: None)
    monkeypatch.setattr(hostmetrics, "get_sampler", lambda: s)
    res = asyncio.run(HANDLERS["system.health"]({}, _ctx()))
    assert res.data == {"available": False} and "can't read" in res.summary


def test_manifest_is_tier0_read_only():
    import yaml
    from pathlib import Path
    m = yaml.safe_load((Path(__file__).resolve().parent.parent / "skills" / "system.health.yaml").read_text("utf-8"))
    assert m["name"] == "system.health" and m["risk_tier"] == 0 and m["scopes"] == ["host:read"]


# --------------------------------------------------------------------------------------------- REST
def test_metrics_endpoint_payload(monkeypatch):
    from aria.api import system_metrics
    from aria.api.deps import current_user

    s, _ = make_sampler()
    s.tick()
    monkeypatch.setattr(s, "_touch", lambda: None)
    monkeypatch.setattr(hostmetrics, "get_sampler", lambda: s)
    app = FastAPI()
    app.include_router(system_metrics.router)
    app.dependency_overrides[current_user] = lambda: None
    body = TestClient(app).get("/v1/system/metrics").json()
    assert body["available"] is True and body["current"]["cpuPct"] == 23.0 and len(body["history"]) == 1
    assert "topCpu" not in body["history"][0]

    empty = HostSampler(lambda: BaseProbe(), lambda: None, clock=Clock())
    monkeypatch.setattr(empty, "snapshot", lambda: None)
    monkeypatch.setattr(hostmetrics, "get_sampler", lambda: empty)
    assert TestClient(app).get("/v1/system/metrics").json() == {"available": False, "current": None, "history": []}


def test_alert_prefs_follow_settings_defaults_alerts_are_opt_in(client):
    from aria import preferences
    from aria.orchestration.hostwatch import _read_user_prefs
    p = host_prefs(_read_user_prefs("u_nobody_here"))
    assert p["hostAlertsEnabled"] is preferences.DEFAULTS["hostAlertsEnabled"] is False
    assert p["batteryLowPct"] == preferences.DEFAULTS["batteryLowPct"]
