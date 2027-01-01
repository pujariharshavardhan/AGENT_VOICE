"""system-power-display: lock / display off / sleep, gated restart-shutdown, brightness, theme, Settings deep links
and network status. Every host backend is a fake — nothing here touches the real machine."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from aria.orchestration import policy
from aria.tools.registry import Manifest
from aria.tools.servers import device_system as ds
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

SKILLS = Path(__file__).resolve().parent.parent / "skills"
MINE = ["system.session", "system.sleep", "system.power", "system.power_cancel", "display.brightness",
        "system.theme", "settings.open", "network.status"]


def load(name: str) -> Manifest:
    raw = yaml.safe_load((SKILLS / f"{name}.yaml").read_text(encoding="utf-8"))
    m = Manifest(**{k: v for k, v in raw.items() if k in Manifest.__dataclass_fields__})
    Draft202012Validator.check_schema(m.input_schema)
    m.validator = Draft202012Validator(m.input_schema)
    return m


def decide(name: str, args: dict, user: str = "u-sys") -> policy.Decision:
    return policy.evaluate(load(name), args, user_id=user, user_scopes=["host:apps"], enabled=True,
                           always_confirm=False, steps_used=0, step_budget=10, tainted=set())


class FakeBackend:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.brightness: int | None = 40
        self.theme = {"AppsUseLightTheme": 1, "SystemUsesLightTheme": 0}
        self.shutdown_rc = 0
        self.netsh = SAMPLE_NETSH
        self.latency: float | None = 23.4

    def lock(self): self.calls.append(("lock",))
    def display_off(self): self.calls.append(("display_off",))
    def sleep(self): self.calls.append(("sleep",))

    def run_shutdown(self, argv):
        self.calls.append(("shutdown", list(argv)))
        return self.shutdown_rc, "" if self.shutdown_rc == 0 else "Unable to abort: no shutdown was in progress."

    def brightness_get(self):
        return self.brightness

    def brightness_set(self, level):
        self.calls.append(("brightness_set", level))
        if self.brightness is None:
            return False
        self.brightness = level
        return True

    def theme_get(self):
        return dict(self.theme)

    def theme_set(self, apps, system):
        self.calls.append(("theme_set", apps, system))
        self.theme = {"AppsUseLightTheme": apps, "SystemUsesLightTheme": system}

    def open_uri(self, uri):
        self.calls.append(("open_uri", uri))

    def wlan_interfaces(self):
        return self.netsh

    def local_ipv4(self):
        return "192.168.1.42"

    async def probe(self, host, port=443, timeout=2.0):
        self.calls.append(("probe", host))
        return self.latency


SAMPLE_NETSH = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6 AX201 160MHz
    GUID                   : 0f1e2d3c-aaaa-bbbb-cccc-1234567890ab
    Physical address       : aa:bb:cc:dd:ee:ff
    Interface type         : Primary
    State                  : connected
    SSID                   : Home Mesh 5G
    AP BSSID               : 11:22:33:44:55:66
    Band                   : 5 GHz
    Channel                : 44
    Network type           : Infrastructure
    Radio type             : 802.11ax
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Connection mode        : Auto Connect
    Receive rate (Mbps)    : 1201
    Transmit rate (Mbps)   : 960.5
    Signal                 : 87%
    Profile                : Home Mesh 5G
    QoS MSCS Configured         : 0

    Hosted network status  : Not available
"""

DISCONNECTED_NETSH = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    State                  : disconnected
    Radio status           : Hardware On
                             Software On
"""


@pytest.fixture
def fake(monkeypatch):
    fb = FakeBackend()
    prev = ds.set_backend(fb)
    monkeypatch.setattr(ds, "headless", lambda: False)
    monkeypatch.setattr(ds, "ACTION_DELAY_S", 0.0)
    yield fb
    ds.set_backend(prev)


CTX = ToolContext(user_id="u-sys", user_name="Test", user_email="t@example.com", groups=[], tz="Asia/Kolkata")


def run(name: str, args: dict):
    return asyncio.run(HANDLERS[name](args, CTX))


# ---------------------------------------------------------------- manifests and the policy gate

def test_every_tool_has_a_manifest_and_handler():
    for name in MINE:
        m = load(name)
        assert m.name == name and m.server == "local://host"
        assert name in HANDLERS


def test_tiers():
    assert load("system.power").risk_tier == 3
    assert load("system.sleep").risk_tier == 3
    assert load("system.session").risk_tier == 1
    assert load("system.power_cancel").risk_tier == 1
    assert load("display.brightness").risk_tier == 1 and load("display.brightness").compensate == "display.brightness"
    assert load("system.theme").risk_tier == 1 and load("system.theme").compensate == "system.theme"
    assert load("settings.open").risk_tier == 1
    assert load("network.status").risk_tier == 0
    assert load("system.power").compensate == "system.power"


def test_gate_blocks_power_and_sleep_without_approval():
    for name, args in [("system.power", {"action": "restart"}), ("system.power", {"action": "shutdown", "delay_s": 120}),
                       ("system.sleep", {})]:
        d = decide(name, args, user="u-gate-" + name)
        assert d.action == "confirm" and d.rule_id == "tier3_explicit" and d.ui_only, (name, d)


def test_gate_allows_tier1_session_and_rejects_bad_args():
    assert decide("system.session", {"action": "lock"}).action == "allow"
    assert decide("system.session", {"action": "display_off"}).action == "allow"
    assert decide("network.status", {}).action == "allow"
    assert decide("system.power", {"action": "restart", "delay_s": 5}).rule_id == "schema_invalid"
    assert decide("system.power", {"action": "restart; format c:"}).rule_id == "schema_invalid"
    assert decide("settings.open", {"page": "ms-settings:../../evil"}).rule_id == "schema_invalid"
    assert decide("display.brightness", {"mode": "set", "level": 140}).rule_id == "schema_invalid"


def test_approval_text_warns_unsaved_work():
    text = policy.effect_text("system.power", {"action": "shutdown", "delay_s": 90})
    assert "Unsaved work will be lost" in text and "90 seconds" in text
    assert "Unsaved work will be lost" in load("system.power").describe_for_model


# ---------------------------------------------------------------- power

def test_shutdown_argv_is_fixed():
    assert ds.shutdown_argv("restart", 60) == ["shutdown.exe", "/r", "/t", "60", "/c", "Requested via AYRA"]
    assert ds.shutdown_argv("shutdown", 600) == ["shutdown.exe", "/s", "/t", "600", "/c", "Requested via AYRA"]
    assert ds.shutdown_argv("cancel") == ["shutdown.exe", "/a"]
    for bad in [("restart", 5), ("restart", 601), ("restart", "60 & calc"), ("restart", 60.5), ("halt", 60)]:
        with pytest.raises(ToolError):
            ds.shutdown_argv(*bad)


def test_power_handler_runs_fixed_argv_and_returns_cancel_compensation(fake):
    out = run("system.power", {"action": "restart", "delay_s": 45})
    assert fake.calls == [("shutdown", ["shutdown.exe", "/r", "/t", "45", "/c", "Requested via AYRA"])]
    assert out.compensation == {"action": "cancel"}
    assert "45 seconds" in out.data["spoken"]
    # default delay
    run("system.power", {"action": "shutdown"})
    assert fake.calls[-1] == ("shutdown", ["shutdown.exe", "/s", "/t", "60", "/c", "Requested via AYRA"])
    # no model text in any argv
    for c in fake.calls:
        assert all(part in {"shutdown.exe", "/r", "/s", "/t", "/c", "/a", "Requested via AYRA"} or part.isdigit()
                   for part in c[1])


def test_cancel_that_aborts_pending_shutdown(fake):
    run("system.power", {"action": "restart"})
    out = run("system.power_cancel", {})
    assert fake.calls[-1] == ("shutdown", ["shutdown.exe", "/a"])
    assert out.data["cancelled"] is True
    fake.shutdown_rc = 1116
    out = run("system.power", {"action": "cancel"})
    assert out.data["cancelled"] is False


# ---------------------------------------------------------------- session

def test_lock_and_display_off_are_delayed_backend_calls(fake):
    async def go():
        a = await HANDLERS["system.session"]({"action": "lock"}, CTX)
        b = await HANDLERS["system.session"]({"action": "display_off"}, CTX)
        assert fake.calls == []          # nothing happens until the confirmation has been spoken
        await asyncio.sleep(0.1)
        return a, b
    a, b = asyncio.run(go())
    assert ("lock",) in fake.calls and ("display_off",) in fake.calls
    assert a.data["action"] == "lock" and b.data["action"] == "display_off"


def test_session_refuses_sleep_so_tier3_cannot_be_bypassed(fake):
    with pytest.raises(ToolError, match="system.sleep"):
        run("system.session", {"action": "sleep"})
    assert fake.calls == []


def test_sleep_handler_uses_backend(fake):
    async def go():
        await HANDLERS["system.sleep"]({}, CTX)
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert fake.calls == [("sleep",)]


def test_headless_blocks_host_actions(monkeypatch):
    fb = FakeBackend()
    prev = ds.set_backend(fb)
    try:
        monkeypatch.setattr(ds, "headless", lambda: True)
        for name, args in [("system.session", {"action": "lock"}), ("system.power", {"action": "restart"}),
                           ("display.brightness", {"mode": "get"}), ("system.theme", {"mode": "dark"}),
                           ("settings.open", {"page": "bluetooth"}), ("network.status", {})]:
            with pytest.raises(ToolError, match="switched off"):
                run(name, args)
        assert fb.calls == []
    finally:
        ds.set_backend(prev)


# ---------------------------------------------------------------- brightness

def test_brightness_set_change_and_compensate(fake):
    out = run("display.brightness", {"mode": "set", "level": 70})
    assert fake.brightness == 70 and out.compensation == {"mode": "restore", "level": 40}
    out = run("display.brightness", {"mode": "change", "delta": 50})
    assert fake.brightness == 100 and out.compensation == {"mode": "restore", "level": 70}
    # undo = invoke the compensating action with the recorded args
    run("display.brightness", out.compensation)
    assert fake.brightness == 70
    assert run("display.brightness", {"mode": "get"}).data["level"] == 70


def test_brightness_script_only_carries_integer():
    s = ds.brightness_set_script(55)
    assert "Brightness=55}" in s and "WmiMonitorBrightnessMethods" in s
    with pytest.raises(ToolError):
        ds.brightness_set_script("55; Remove-Item C:\\")


def test_brightness_unsupported_display(fake):
    fake.brightness = None
    with pytest.raises(ToolError, match="doesn't support brightness"):
        run("display.brightness", {"mode": "set", "level": 50})


# ---------------------------------------------------------------- theme

def test_theme_dark_toggle_and_restore(fake):
    out = run("system.theme", {"mode": "dark"})
    assert fake.theme == {"AppsUseLightTheme": 0, "SystemUsesLightTheme": 0}
    assert out.compensation == {"mode": "restore", "apps_light": True, "system_light": False}
    run("system.theme", out.compensation)
    assert fake.theme == {"AppsUseLightTheme": 1, "SystemUsesLightTheme": 0}
    out = run("system.theme", {"mode": "toggle"})
    assert out.data["theme"] == "dark"
    out = run("system.theme", {"mode": "dark"})
    assert out.data["changed"] is False and out.compensation is None


# ---------------------------------------------------------------- settings

def test_settings_open_uses_allow_listed_uri(fake):
    run("settings.open", {"page": "bluetooth"})
    run("settings.open", {"page": "privacy-microphone"})
    assert fake.calls == [("open_uri", "ms-settings:bluetooth"), ("open_uri", "ms-settings:privacy-microphone")]
    with pytest.raises(ToolError):
        run("settings.open", {"page": "regedit"})
    enum = load("settings.open").input_schema["properties"]["page"]["enum"]
    assert set(enum) == set(ds.SETTINGS_PAGES) and len(enum) >= 15


# ---------------------------------------------------------------- network

def test_netsh_parser_sample():
    w = ds.parse_netsh_wlan(SAMPLE_NETSH)
    assert w["connected"] is True and w["ssid"] == "Home Mesh 5G"   # not the BSSID line
    assert w["signal_pct"] == 87 and w["receive_mbps"] == 1201 and w["transmit_mbps"] == 960.5
    assert w["band"] == "5 GHz" and w["radio"] == "802.11ax" and w["interface"] == "Wi-Fi"
    d = ds.parse_netsh_wlan(DISCONNECTED_NETSH)
    assert d["connected"] is False and d["ssid"] is None
    assert ds.parse_netsh_wlan("There is no wireless interface on the system.")["connected"] is False
    assert ds.parse_netsh_wlan("")["connected"] is False


def test_network_status_tool(fake, monkeypatch):
    monkeypatch.setenv(ds.PROBE_HOST_ENV, "example.org")
    out = run("network.status", {})
    assert out.data["wifi"]["ssid"] == "Home Mesh 5G" and out.data["ipv4"] == "192.168.1.42"
    assert out.data["online"] and out.data["latency_ms"] == 23.4
    assert ("probe", "example.org") in fake.calls
    assert "Home Mesh 5G" in out.data["spoken"] and "excellent" in out.data["spoken"]
    fake.latency, fake.netsh = None, DISCONNECTED_NETSH
    out = run("network.status", {})
    assert not out.data["online"] and "Ethernet" in out.data["spoken"]


def test_probe_host_rejects_junk(monkeypatch):
    monkeypatch.setenv(ds.PROBE_HOST_ENV, "evil host; rm -rf")
    assert ds.probe_host() == ds.PROBE_HOST_DEFAULT
