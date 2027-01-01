"""desktop-apps-windows: app focus/close/verify, running apps and window management.
Every OS call goes to FakeHost — a fake window/process table. Nothing here touches real windows or processes."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from aria.host import processes as hp
from aria.host import windows as hw
from aria.host.win32 import ProcStats, WindowInfo, set_api
from aria.orchestration import policy
from aria.tools.registry import Manifest
from aria.tools.servers import host
from aria.tools.servers.base import ToolContext, ToolError

SKILLS = Path(__file__).resolve().parent.parent / "skills"
SELF_PID = 500
CTX = ToolContext(user_id="u-desk", user_name="T", user_email="t@example.com", groups=[], tz="Asia/Kolkata")


class FakeHost:
    available = True

    def __init__(self, windows: list[WindowInfo], parents: dict[int, int] | None = None) -> None:
        self.windows = {w.hwnd: w for w in windows}
        self.parents = parents or {SELF_PID: 400, 400: 300, 300: 4}
        self.exes = {300: "C:\\Windows\\explorer.exe"}
        self.calls: list[tuple] = []
        self.placements: dict[int, dict] = {w.hwnd: {"show": 1, "flags": 0, "min": [-1, -1], "max": [-1, -1],
                                                     "normal": [10, 10, 810, 610]} for w in windows}
        self.close_behaviour: dict[int, str] = {}      # hwnd → "close" | "stay"
        self.spawn_on_launch: list[WindowInfo] = []
        self.focus_ok = True

    def enum_windows(self):
        return list(self.windows.values())

    def process_parents(self):
        return dict(self.parents)

    def process_exe(self, pid):
        return self.exes.get(pid, "")

    def self_pid(self):
        return SELF_PID

    def is_window(self, hwnd):
        return hwnd in self.windows

    def show(self, hwnd, how):
        self.calls.append(("show", hwnd, how))
        w = self.windows[hwnd]
        w.minimized, w.maximized = how == "minimize", how == "maximize"
        return True

    def focus(self, hwnd):
        self.calls.append(("focus", hwnd))
        return self.focus_ok

    def get_placement(self, hwnd):
        return dict(self.placements[hwnd]) if hwnd in self.placements else None

    def set_placement(self, hwnd, placement):
        self.calls.append(("set_placement", hwnd, placement))
        self.placements[hwnd] = dict(placement)
        return True

    def work_area(self, hwnd):
        return (0, 0, 1920, 1040)

    def move(self, hwnd, x, y, w, h):
        self.calls.append(("move", hwnd, x, y, w, h))
        return True

    def post_close(self, hwnd):
        self.calls.append(("post_close", hwnd))
        if self.close_behaviour.get(hwnd, "close") == "close":
            self.windows.pop(hwnd, None)
        return True

    def process_stats(self, pids):
        return {p: ProcStats(rss_mb=2048.0 if p == 10 else 100.0, cpu_percent=1.0) for p in pids}


def W(hwnd, pid, title, exe, **kw) -> WindowInfo:
    return WindowInfo(hwnd=hwnd, pid=pid, title=title, exe=f"C:\\Apps\\{exe}.exe", **kw)


def desktop() -> list[WindowInfo]:
    return [
        W(1, 10, "YouTube - Google Chrome", "chrome"),
        W(2, 10, "AYRA - Google Chrome", "chrome"),
        W(3, 20, "notes.txt - Notepad", "notepad"),
        W(4, 30, "WhatsApp", "WhatsApp"),
        W(5, SELF_PID, "uvicorn aria.main", "python"),
        W(6, 400, "Windows PowerShell", "powershell"),
        W(7, 60, "main.py - project - Visual Studio Code", "Code"),
        W(13, 300, "Downloads", "explorer"),
    ]


@pytest.fixture
def fake(monkeypatch):
    f = FakeHost(desktop())
    set_api(f)
    monkeypatch.setattr(host, "POLL_S", 0.01)
    monkeypatch.setattr(host, "OPEN_VERIFY_S", 0.1)
    monkeypatch.setattr(host, "CLOSE_WAIT_S", 0.1)
    monkeypatch.delenv("ARIA_HOST_ACTIONS", raising=False)
    monkeypatch.setattr(host, "_launch", lambda app: pytest.fail("must not launch"))
    yield f
    set_api(None)


def run(name, args):
    from aria.tools.servers.base import HANDLERS
    return asyncio.run(HANDLERS[name](args, CTX))


def load(name: str) -> Manifest:
    raw = yaml.safe_load((SKILLS / f"{name}.yaml").read_text(encoding="utf-8"))
    m = Manifest(**{k: v for k, v in raw.items() if k in Manifest.__dataclass_fields__})
    Draft202012Validator.check_schema(m.input_schema)
    m.validator = Draft202012Validator(m.input_schema)
    return m


# ── scoring ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_score_order_exact_prefix_overlap_fold():
    assert hp.name_score("notepad", "Notepad") == 1.0
    prefix = hp.name_score("note", "Notepad")
    overlap = hp.name_score("studio", "Android Studio")
    folded = hp.name_score("whats app", "WhatsApp")
    assert 1.0 > prefix > overlap > 0
    assert folded > 0.5
    assert hp.name_score("crome", "chrome") > 0
    assert hp.name_score("spotify", "Notepad") == 0.0
    ranked = hp.score("notepad", ["Notepad++", "Notepad", "Paint"])
    assert ranked[0][1] == "Notepad" and all(c != "Paint" for _, c in ranked)


def test_fold_handles_spacing_and_sounds():
    assert hp.fold("whats app") == hp.fold("WhatsApp")
    assert hp.fold("fotos") == hp.fold("photos")


# ── self exclusion & grouping ──────────────────────────────────────────────────────────────────────────────────
def test_self_exclusion_pid_ancestors_and_title(fake):
    assert hp.self_pids(fake) == {SELF_PID, 400}          # walk stops at explorer.exe (the shell)
    titles = {w.title for w in hp.list_top_windows(fake)}
    assert "AYRA - Google Chrome" not in titles            # title says AYRA
    assert "uvicorn aria.main" not in titles               # the orchestrator itself
    assert "Windows PowerShell" not in titles              # its launcher (ancestor)
    assert "YouTube - Google Chrome" in titles
    assert "Downloads" in titles                           # File Explorer is not "AYRA" just for being an ancestor
    assert hp.is_self_window(W(9, 77, "localhost:5173 - Edge", "msedge"), set())
    assert not hp.is_self_window(W(9, 77, "Fonts - Arial", "notepad"), set())


def test_group_by_app_keeps_ayra_tab_as_self_window(fake):
    groups = {g.key: g for g in hp.group_by_app(api=fake, with_stats=True)}
    chrome = groups["chrome"]
    assert chrome.label == "Chrome" and [w.hwnd for w in chrome.windows] == [1]
    assert [w.hwnd for w in chrome.self_windows] == [2] and chrome.is_browser
    assert groups["python"].is_self_process and groups["python"].only_self
    assert groups["code"].label == "VS Code"
    assert chrome.memory_mb == 2048.0


# ── apps.open: focus instead of relaunch, verified launch ──────────────────────────────────────────────────────
def test_open_focuses_running_app_instead_of_launching(fake):
    r = run("apps.open", {"app": "notepad"})
    assert r.data["already_running"] is True and r.data["focused"] is True
    assert r.data["spoken"] == "Brought Notepad to the front."
    assert ("focus", 3) in fake.calls


def test_open_phonetic_running_match(fake):
    r = run("apps.open", {"app": "whats app"})
    assert r.data["already_running"] and r.data["app"] == "WhatsApp"


def test_open_focuses_app_hosting_ayra_console_but_close_refuses(fake):
    r = run("apps.open", {"app": "powershell"})          # the terminal running the orchestrator: focus is harmless
    assert r.data["already_running"] and ("focus", 6) in fake.calls
    with pytest.raises(ToolError):
        run("apps.close", {"app": "powershell"})
    assert ("post_close", 6) not in fake.calls


def test_open_verified_yes_when_window_appears(fake, monkeypatch):
    def launch(app):
        fake.windows[50] = W(50, 90, "Calculator", "ApplicationFrameHost")
        return "Calculator"
    monkeypatch.setattr(host, "_launch", launch)
    r = run("apps.open", {"app": "calculator"})
    assert r.data["already_running"] is False and r.data["verified"] == "yes"
    assert r.data["spoken"] == "Calculator is open."


def test_open_verified_unknown_when_no_window(fake, monkeypatch):
    monkeypatch.setattr(host, "_launch", lambda app: "Zoom")
    r = run("apps.open", {"app": "zoom"})
    assert r.data["verified"] == "unknown"
    assert "can't see its window yet" in r.data["spoken"]


def test_open_without_window_api_is_unknown_without_waiting(monkeypatch):
    from aria.host.win32 import NullApi
    set_api(NullApi())
    monkeypatch.delenv("ARIA_HOST_ACTIONS", raising=False)
    monkeypatch.setattr(host, "_launch", lambda app: "Paint")
    monkeypatch.setattr(host, "OPEN_VERIFY_S", 30)
    try:
        r = run("apps.open", {"app": "paint"})
    finally:
        set_api(None)
    assert r.data["verified"] == "unknown"


# ── apps.close ─────────────────────────────────────────────────────────────────────────────────────────────────
def test_close_manifest_is_tier2_and_needs_approval():
    m = load("apps.close")
    assert m.risk_tier == 2 and m.scopes == ["host:apps"]
    d = policy.evaluate(m, {"app": "notepad"}, user_id="u-desk", user_scopes=["host:apps"], enabled=True,
                        always_confirm=False, steps_used=0, step_budget=10, tainted=set())
    assert d.action != "allow"


def test_close_graceful_closed(fake):
    r = run("apps.close", {"app": "notepad"})
    assert r.data["status"] == "closed" and r.data["spoken"] == "Closed Notepad."
    assert ("post_close", 3) in fake.calls
    assert not any(c[0] in {"terminate", "kill"} for c in fake.calls)


def test_close_still_open_means_save_prompt(fake):
    fake.close_behaviour[3] = "stay"
    r = run("apps.close", {"app": "notepad"})
    assert r.data["status"] == "still_open" and "save" in r.data["spoken"]


def test_close_partially_closed(fake):
    fake.windows[8] = W(8, 20, "todo.txt - Notepad", "notepad")
    fake.close_behaviour[8] = "stay"
    r = run("apps.close", {"app": "notepad"})
    assert r.data["status"] == "partially_closed" and r.data["closed"] == 1 and r.data["remaining"] == 1


def test_close_tie_returns_choices_then_choice_resolves(fake):
    fake.windows[11] = W(11, 71, "Android Studio", "android-studio")
    fake.windows[12] = W(12, 72, "Visual Studio", "devenv")
    r = run("apps.close", {"app": "studio"})
    assert r.data["needs_choice"] and set(r.data["choices"]) == {"Android Studio", "Visual Studio"}
    assert not any(c[0] == "post_close" for c in fake.calls)
    r2 = run("apps.close", {"app": "studio", "choice": "Visual Studio"})
    assert r2.data["status"] == "closed" and ("post_close", 12) in fake.calls and 11 in fake.windows


def test_close_refuses_ayra_itself(fake):
    with pytest.raises(ToolError, match="myself"):
        run("apps.close", {"app": "AYRA"})
    with pytest.raises(ToolError):
        run("apps.close", {"app": "python"})      # the orchestrator process
    assert not any(c[0] == "post_close" for c in fake.calls)


def test_close_browser_with_ayra_tab_warns_first(fake):
    r = run("apps.close", {"app": "chrome"})
    assert r.data["warning"] == "hosts_ayra" and r.data["choices"] == ["Chrome: other windows", "Chrome: everything"]
    assert not any(c[0] == "post_close" for c in fake.calls)
    r2 = run("apps.close", {"app": "chrome", "choice": "Chrome: other windows"})
    assert r2.data["status"] == "closed" and ("post_close", 1) in fake.calls and ("post_close", 2) not in fake.calls


def test_close_unknown_app(fake):
    with pytest.raises(ToolError, match="don't see"):
        run("apps.close", {"app": "photoshop"})


# ── apps.running / windows.list ────────────────────────────────────────────────────────────────────────────────
def test_apps_running_groups_with_memory_and_flags(fake):
    r = run("apps.running", {})
    apps = {a["app"]: a for a in r.data["apps"]}
    assert set(apps) == {"Chrome", "Notepad", "WhatsApp", "VS Code", "File Explorer"}
    assert "heavy" in apps["Chrome"]["flags"] and apps["Chrome"]["hosts_ayra"]
    assert "Chrome is using the most memory" in r.data["spoken"]


def test_windows_list_excludes_ayra(fake):
    r = run("windows.list", {})
    titles = [w["title"] for w in r.data["windows"]]
    assert "AYRA - Google Chrome" not in titles and "uvicorn aria.main" not in titles
    assert "notes.txt - Notepad" in titles


# ── windows.control & undo ─────────────────────────────────────────────────────────────────────────────────────
def test_snap_left_moves_to_half_work_area_and_is_undoable(fake):
    r = run("windows.control", {"target": "vs code", "action": "snap_left"})
    assert ("move", 7, 0, 0, 960, 1040) in fake.calls
    comp = r.compensation
    assert comp == {"target": "Visual Studio Code", "action": "undo",
                    "placements": [{"hwnd": 7, "placement": {"show": 1, "flags": 0, "min": [-1, -1],
                                                              "max": [-1, -1], "normal": [10, 10, 810, 610]}}]}
    assert load("windows.control").validator.is_valid(comp)
    fake.placements[7] = {"show": 1, "flags": 0, "min": [-1, -1], "max": [-1, -1], "normal": [0, 0, 960, 1040]}
    u = run("windows.control", comp)
    assert u.data["restored"] == 1 and fake.placements[7]["normal"] == [10, 10, 810, 610]


def test_snap_right_rect():
    assert hw.half_rect((0, 0, 1921, 1040), "right") == (960, 0, 961, 1040)


def test_minimize_and_minimize_all_keep_ayra(fake):
    r = run("windows.control", {"target": "notepad", "action": "minimize"})
    assert ("show", 3, "minimize") in fake.calls and r.compensation["placements"][0]["hwnd"] == 3
    fake.calls.clear()
    r = run("windows.control", {"action": "minimize_all"})
    hwnds = {c[1] for c in fake.calls if c[:1] == ("show",)}
    assert hwnds == {1, 4, 7, 13}                                 # 3 was already minimised; 2/5/6 are AYRA
    assert {p["hwnd"] for p in r.compensation["placements"]} == {1, 4, 7, 13}


def test_focus_has_no_compensation_and_refuses_ayra(fake):
    r = run("windows.control", {"target": "whatsapp", "action": "focus"})
    assert ("focus", 4) in fake.calls and r.compensation is None
    with pytest.raises(ToolError):
        run("windows.control", {"target": "AYRA", "action": "minimize"})


def test_undo_ignores_unknown_windows(fake):
    r = run("windows.control", {"target": "*", "action": "undo", "placements": [{"hwnd": 999, "placement": {}}]})
    assert r.data["restored"] == 0 and not any(c[0] == "set_placement" for c in fake.calls)


def test_manifests_and_catalog():
    for n in ["apps.open", "apps.close", "apps.running", "windows.list", "windows.control"]:
        load(n)
    assert load("apps.running").risk_tier == 0 and load("windows.list").risk_tier == 0
    wc = load("windows.control")
    assert wc.risk_tier == 1 and wc.compensate == "windows.control"
    assert load("apps.open").latency_hint_ms * 10 / 1000 >= 10       # gateway timeout covers the 10 s verify poll
    cat = yaml.safe_load((Path(host.__file__).resolve().parents[2] / "agents/catalog/computer.yaml")
                         .read_text(encoding="utf-8"))
    desk = next(a for a in cat["agents"] if a["id"] == "desktop-operator")
    assert {"apps.close", "apps.running", "windows.list", "windows.control"} <= set(desk["tools"])
    assert {"close", "quit", "switch to", "minimize", "side by side", "show desktop", "what's open",
            "band karo"} <= set(desk["keywords"])


def test_headless_blocks_actions(fake, monkeypatch):
    monkeypatch.setenv("ARIA_HOST_ACTIONS", "off")
    with pytest.raises(ToolError):
        run("apps.close", {"app": "notepad"})
    with pytest.raises(ToolError):
        run("windows.control", {"target": "notepad", "action": "maximize"})


def test_close_refuses_when_best_match_is_self_even_if_weaker_match_exists(fake):
    fake.windows[14] = W(14, 81, "Python IDLE Shell", "pythonw")   # weaker prefix match for "python"
    with pytest.raises(ToolError, match="me"):
        run("apps.close", {"app": "python"})
    assert not any(c[0] == "post_close" for c in fake.calls)


def test_close_approval_card_states_the_effect():
    assert policy.effect_text("apps.close", {"app": "notepad"}).startswith("Close notepad")
    assert "Chrome: other windows" in policy.effect_text("apps.close", {"app": "chrome", "choice": "Chrome: other windows"})


def test_real_win32_exe_cache_is_short_lived():
    from aria.host import win32
    assert win32._EXE_TTL_S <= 5
