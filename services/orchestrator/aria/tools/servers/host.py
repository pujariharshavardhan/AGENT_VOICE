"""Host actions: open a web page in Chrome, launch an allow-listed desktop app — on the machine AYRA runs on.

These are the "Jarvis, open …" capabilities. Isolation rules (§5.4, §10.1 improper output handling):
- Only http(s) URLs reach the browser; never file://, javascript:, custom schemes or shell strings.
- Apps come from a fixed allow-list mapped to fixed argv vectors; model output never reaches a shell.
- In a headless/server deployment (no desktop) the tools report that clearly instead of failing silently."""
from __future__ import annotations

import asyncio
import os
import platform
import re
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

from ...host import processes as hp
from ...host import windows as hw
from ...host.win32 import HostApi, WindowInfo, get_api
from .base import ToolContext, ToolError, ToolResult, tool

IS_WINDOWS = platform.system() == "Windows"
CHROME_CANDIDATES = [
    os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome", "/usr/bin/chromium",
]

# name → argv (Windows). Fixed vectors only.
APPS_WIN: dict[str, list[str]] = {
    "notepad": ["notepad.exe"], "calculator": ["calc.exe"], "paint": ["mspaint.exe"],
    "explorer": ["explorer.exe"], "terminal": ["wt.exe"], "task-manager": ["taskmgr.exe"],
    "settings": ["explorer.exe", "ms-settings:"], "camera": ["explorer.exe", "microsoft.windows.camera:"],
    "clock": ["explorer.exe", "ms-clock:"], "edge": ["explorer.exe", "microsoft-edge:"],
    "spotify": ["explorer.exe", "spotify:"], "vscode": ["code"], "word": ["winword.exe"],
    "excel": ["excel.exe"], "powerpoint": ["powerpnt.exe"], "outlook": ["outlook.exe"],
}
APP_LABELS = {"vscode": "VS Code", "task-manager": "Task Manager", "powerpoint": "PowerPoint"}


ALIASES = {"calc": "calculator", "vs code": "vscode", "visual studio code": "vscode", "code": "vscode",
           "cmd": "terminal", "command prompt": "terminal", "powershell": "terminal", "file explorer": "explorer",
           "files": "explorer", "task manager": "task-manager", "google chrome": "chrome", "microsoft edge": "edge",
           "ms word": "word", "microsoft word": "word", "ms excel": "excel", "microsoft excel": "excel"}
_START_MENUS = [os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs"),
                os.path.expandvars(r"%AppData%\Microsoft\Windows\Start Menu\Programs")]
_SKIP_LNK = re.compile(r"uninstall|readme|help|documentation|release notes|website|license|manual", re.I)


def find_start_menu_app(name: str) -> Path | None:
    """Best Start-menu shortcut for an app name ("whatsapp", "zoom", "android studio"); None if nothing fits."""
    want = re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()
    if not want:
        return None
    best: tuple[float, Path] | None = None
    for root in _START_MENUS:
        if not root or not Path(root).is_dir():
            continue
        for lnk in Path(root).rglob("*.lnk"):
            if _SKIP_LNK.search(lnk.stem):
                continue
            have = re.sub(r"[^a-z0-9 ]", " ", lnk.stem.lower()).split()
            if not all(any(h.startswith(w) for h in have) for w in want):
                continue
            score = len(want) / max(len(have), 1) + (1.0 if " ".join(have) == " ".join(want) else 0.0)
            if best is None or score > best[0]:
                best = (score, lnk)
    return best[1] if best else None


_APPS_CACHE: tuple[float, list[tuple[str, str]]] = (0.0, [])
_APP_ID = re.compile(r"^[\w .!{}\\:+()-]{1,200}$")


def installed_apps() -> list[tuple[str, str]]:
    """(name, AppID) for every Start-menu app incl. Store apps — Windows' Get-StartApps, cached for 5 minutes."""
    global _APPS_CACHE
    import json
    import time
    ts, apps = _APPS_CACHE
    if apps and time.monotonic() - ts < 300:
        return apps
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                              "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                             capture_output=True, text=True, timeout=8, encoding="utf-8", errors="replace").stdout
        rows = json.loads(out or "[]")
        rows = rows if isinstance(rows, list) else [rows]
        apps = [(r["Name"], r["AppID"]) for r in rows if r.get("Name") and _APP_ID.match(r.get("AppID") or "")]
    except (OSError, subprocess.SubprocessError, ValueError):
        apps = []
    _APPS_CACHE = (time.monotonic(), apps)
    return apps


def _best(name: str, candidates: list[tuple[str, str]]) -> tuple[str, str] | None:
    want = re.sub(r"[^a-z0-9+ ]", " ", name.lower()).split()
    if not want:
        return None
    best: tuple[float, tuple[str, str]] | None = None
    for label, ref in candidates:
        if _SKIP_LNK.search(label):
            continue
        have = re.sub(r"[^a-z0-9+ ]", " ", label.lower()).split()
        if not all(any(h.startswith(w) for h in have) for w in want):
            continue
        score = len(want) / max(len(have), 1) + (1.0 if have == want else 0.0)
        if best is None or score > best[0]:
            best = (score, (label, ref))
    return best[1] if best else None


def find_installed_app(name: str) -> tuple[str, str] | None:
    """Best installed app for a spoken name ("whatsapp", "vs code", "teams") → (display name, AppID)."""
    spoken = {"vs code": "visual studio code", "vscode": "visual studio code", "teams": "microsoft teams"}
    apps = installed_apps()
    want = spoken.get(name.strip().lower(), name)
    hit = _best(want, apps)
    if hit:
        return hit
    # people say the vendor, Start lists the product: "Microsoft Word" / "MS Word" → "Word", "the Chrome app" → "Chrome"
    bare = re.sub(r"^the\s+", "", want.strip(), flags=re.I)
    bare = re.sub(r"\s+(?:app|application)$", "", bare, flags=re.I)
    bare = re.sub(r"^(?:microsoft|ms|google|adobe|apple|mozilla)\s+", "", bare, flags=re.I).strip()
    return _best(bare, apps) if bare and bare.lower() != want.strip().lower() else None


def headless() -> bool:
    return os.environ.get("ARIA_HOST_ACTIONS", "on").lower() in {"off", "0", "false"}


def chrome_path() -> str | None:
    for p in CHROME_CANDIDATES:
        if p and Path(p).exists():
            return p
    return shutil.which("chrome") or shutil.which("google-chrome")


def open_in_chrome(url: str) -> str:
    u = urlparse(url)
    if u.scheme not in {"http", "https"} or not u.netloc:
        raise ToolError("only http and https links can be opened")
    if headless():
        raise ToolError("host actions are switched off on this deployment")
    exe = chrome_path()
    if exe:
        subprocess.Popen([exe, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        return "Chrome"
    if webbrowser.open(url, new=2):
        return "the default browser"
    raise ToolError("no browser is available on this machine")


@tool("chrome.open")
async def chrome_open(args, ctx: ToolContext) -> ToolResult:
    where = open_in_chrome(args["url"])
    host = urlparse(args["url"]).netloc.removeprefix("www.")
    return ToolResult(summary=f"opened {host} in {where}",
                      data={"opened": True, "card": {"kind": "action", "title": f"Opened {host}",
                                                     "detail": f"in {where} on this computer", "url": args["url"],
                                                     "icon": "browser"},
                            "spoken": f"Opening {host} in {where}."})




# ── running apps, focus-instead-of-relaunch, graceful close, window control (package desktop-apps-windows) ───────
POLL_S = 0.4            # how often we re-check the window table
OPEN_VERIFY_S = 10.0    # how long apps.open waits for the new window before saying "unknown"
OPEN_BUDGET_S = 13.0    # whole apps.open run (launch lookup + verify) stays under the gateway's 15 s timeout
CLOSE_WAIT_S = 6.0      # how long apps.close waits for windows to go away
RUNNING_MIN_SCORE = 0.75  # apps.open only focuses a running app on a confident (exact/prefix/fold) match
HEAVY_MB = 1500


def _api() -> HostApi:
    return get_api()


def _app_card(title: str, detail: str, icon: str = "app") -> dict:
    return {"kind": "action", "title": title, "detail": detail, "icon": icon}


def _queries(app: str) -> list[str]:
    key = app.strip().lower()
    out = [app]
    if ALIASES.get(key):
        out.append(ALIASES[key].replace("-", " "))
    return out


def _best_groups(app: str, groups: list[hp.AppGroup], min_score: float) -> list[tuple[float, hp.AppGroup]]:
    best: dict[str, tuple[float, hp.AppGroup]] = {}
    for q in _queries(app):
        for s, g in hp.find_groups(q, groups, min_score=min_score):
            if g.key not in best or s > best[g.key][0]:
                best[g.key] = (s, g)
    return sorted(best.values(), key=lambda t: -t[0])


def find_running(app: str, api: HostApi | None = None) -> hp.AppGroup | None:
    """A running, non-AYRA program that confidently matches the spoken name (None if not running / no window API)."""
    api = api or _api()
    if not getattr(api, "available", False):
        return None
    try:
        groups = hp.group_by_app(api=api)
    except Exception:
        return None
    # An app that merely hosts AYRA's console (e.g. the editor whose terminal runs the server) may be focused,
    # never closed; windows titled AYRA are never candidates.
    usable = []
    for g in groups:
        wins = g.windows or ([w for w in g.self_windows if not hp.SELF_TITLE.search(w.title)] if g.is_self_process else [])
        if wins:
            usable.append(hp.AppGroup(key=g.key, label=g.label, exe=g.exe, windows=wins))
    ranked = _best_groups(app, usable, RUNNING_MIN_SCORE)
    return ranked[0][1] if ranked else None


def _launch(app: str) -> str:
    """Start the app the existing way (fixed argv / validated Start-menu AppID). Returns the label to speak."""
    label = APP_LABELS.get(app, app.capitalize())
    if app == "chrome":
        exe = chrome_path()
        if not exe:
            raise ToolError("Chrome is not installed here")
        argv = [exe]
    elif IS_WINDOWS:
        key = app.strip().lower()
        argv = APPS_WIN.get(key) or APPS_WIN.get(ALIASES.get(key, ""))
        if not argv or not (shutil.which(argv[0]) or argv[0] == "explorer.exe"):
            # anything installed: the Start menu shortcut with the best name match, opened by Windows itself
            hit = find_installed_app(app)
            if not hit:
                raise ToolError(f"I couldn't find an app called “{app}” on this computer")
            label, app_id = hit
            # Windows' own launcher with an AppID that Windows reported (validated) — model text never runs
            subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + app_id], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return label
        label = APP_LABELS.get(ALIASES.get(key, key), label)
    else:
        raise ToolError("app launching is only wired for Windows in this build")
    try:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    except OSError as e:
        raise ToolError(f"couldn't start {label}: {e.strerror or e}") from e
    return label


async def _wait_for_window(app: str, label: str, before: set[int], api: HostApi,
                           wait_s: float | None = None) -> WindowInfo | None:
    deadline = time.monotonic() + (OPEN_VERIFY_S if wait_s is None else wait_s)
    while True:
        fresh = [w for w in hp.list_top_windows(api) if w.hwnd not in before]
        if fresh:
            groups = hp.group_by_app(fresh, api=api)
            for q in {app, label, *_queries(app)}:
                ranked = hp.find_groups(q, groups, min_score=0.5)
                if ranked and ranked[0][1].windows:
                    return ranked[0][1].windows[0]
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(POLL_S)


@tool("apps.open")
async def apps_open(args, ctx: ToolContext) -> ToolResult:
    app = args["app"]
    if headless():
        raise ToolError("host actions are switched off on this deployment")
    t0 = time.monotonic()
    api = _api()
    running = find_running(app, api)
    if running:
        target = next((w for w in running.windows if not w.minimized), running.windows[0])
        # Win32 window calls can block on a hung target app; keep them off the event loop.
        focused = await asyncio.to_thread(hw.focus, target.hwnd, api)
        label = running.label
        spoken = (f"Brought {label} to the front." if focused else
                  f"{label} is already open, but Windows wouldn't let me bring it to the front — it's on your taskbar.")
        return ToolResult(summary=f"{label} was already running; " + ("focused it" if focused else "focus refused"),
                          data={"opened": True, "already_running": True, "focused": focused, "verified": "yes",
                                "app": label, "card": _app_card(f"Switched to {label}" if focused else f"{label} is open",
                                                               "already running on this computer"),
                                "spoken": spoken})
    can_watch = bool(getattr(api, "available", False))
    before = {w.hwnd for w in hp.list_top_windows(api)} if can_watch else set()
    # _launch may run Get-StartApps (PowerShell, up to 8 s): never on the event loop.
    label = await asyncio.to_thread(_launch, app)
    wait_s = min(OPEN_VERIFY_S, max(0.5, OPEN_BUDGET_S - (time.monotonic() - t0)))
    win = await _wait_for_window(app, label, before, api, wait_s) if can_watch else None
    if win is not None:
        return ToolResult(summary=f"opened {label} (window seen)",
                          data={"opened": True, "already_running": False, "verified": "yes", "app": label,
                                "window": win.title, "card": _app_card(f"Opened {label}", "on this computer"),
                                "spoken": f"{label} is open."})
    return ToolResult(summary=f"asked Windows to start {label}; no window seen yet",
                      data={"opened": True, "already_running": False, "verified": "unknown", "app": label,
                            "card": _app_card(f"Starting {label}", "launched — waiting for its window"),
                            "spoken": f"I've started {label}, but I can't see its window yet — it may still be loading."})


def _choice_names(groups: list[hp.AppGroup]) -> dict[str, hp.AppGroup]:
    seen: dict[str, int] = {}
    for g in groups:
        seen[g.label.lower()] = seen.get(g.label.lower(), 0) + 1
    return {(g.label if seen[g.label.lower()] == 1 else f"{g.label} ({g.key})"): g for g in groups}


def _say_list(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " or " + items[-1]


async def _wait_closed(targets: list[WindowInfo], api: HostApi) -> list[WindowInfo]:
    deadline = time.monotonic() + CLOSE_WAIT_S
    while True:
        remaining = [w for w in targets if api.is_window(w.hwnd)]
        if not remaining or time.monotonic() >= deadline:
            return remaining
        await asyncio.sleep(POLL_S)


@tool("apps.close")
async def apps_close(args, ctx: ToolContext) -> ToolResult:
    app = args["app"].strip()
    choice = (args.get("choice") or "").strip()
    if headless():
        raise ToolError("host actions are switched off on this deployment")
    if hp.is_self_request(app) and not choice:
        raise ToolError("that's me — I can't close myself. You can close my browser tab whenever you like")
    api = _api()
    if not getattr(api, "available", False):
        raise ToolError("closing apps is only wired for Windows in this build")
    groups = hp.group_by_app(api=api)
    named = _choice_names(groups)
    scope = None
    if choice:
        base, _, scope = choice.partition(": ")
        if scope not in {"other windows", "everything"}:
            base, scope = choice, None
        g = next((g for n, g in named.items() if n.lower() == base.lower()), None)
        ranked = [(1.0, g)] if g else _best_groups(base, groups, 0.5)
    else:
        ranked = _best_groups(app, groups, 0.5)
    if not ranked:
        raise ToolError(f"I don't see {app} running")
    # Refuse when the *best* match is AYRA (or her server/launcher) rather than quietly closing a weaker match.
    if all(g.only_self for g in hp.top_ties(ranked)):
        raise ToolError(f"the only “{app}” I can see is me — I won't close myself")
    ranked = [(s, g) for s, g in ranked if not g.only_self]
    tied = hp.top_ties(ranked)
    if len(tied) > 1 and not choice:
        names = [n for n, g in named.items() if g in tied]
        return ToolResult(summary=f"several apps match “{app}”: {', '.join(names)}",
                          data={"needs_choice": True, "choices": names, "status": "needs_choice",
                                "card": _app_card(f"Which {app}?", " · ".join(names)),
                                "spoken": f"I see a few that match — {_say_list(names)}. Which one should I close?"})
    g = ranked[0][1]
    if g.self_windows and scope is None:
        choices = [f"{g.label}: other windows", f"{g.label}: everything"]
        others = len(g.windows)
        return ToolResult(summary=f"closing {g.label} would also close AYRA's window; asked first",
                          data={"needs_choice": True, "choices": choices, "status": "needs_choice", "warning": "hosts_ayra",
                                "card": _app_card(f"{g.label} has my tab", "close the other windows, or everything?"),
                                "spoken": (f"Heads up — I'm running in {g.label}, so closing all of it closes me too. "
                                           + (f"Should I close just the other {others} window{'s' if others != 1 else ''}, or everything?"
                                              if others else "Do you want me to close it anyway?"))})
    targets = list(g.windows) + (list(g.self_windows) if scope == "everything" else [])
    if not targets:
        raise ToolError(f"the only {g.label} window open is the one I'm in — I'll leave it be")
    sent = [w for w in targets if await asyncio.to_thread(api.post_close, w.hwnd)]
    remaining = await _wait_closed(sent, api) if sent else targets
    closed = len(targets) - len(remaining)
    if not remaining:
        status, spoken = "closed", f"Closed {g.label}."
    elif closed:
        status = "partially_closed"
        spoken = (f"Closed {closed} of {len(targets)} {g.label} windows — the rest may be asking you to save something.")
    else:
        status = "still_open"
        spoken = f"{g.label} is still open — it might be asking whether to save your work."
    return ToolResult(summary=f"{g.label}: {status.replace('_', ' ')} ({closed}/{len(targets)} windows)",
                      data={"status": status, "app": g.label, "closed": closed, "remaining": len(remaining),
                            "verified": "yes" if status == "closed" else "no",
                            "still_open_titles": [w.title for w in remaining][:5],
                            "card": _app_card(f"{'Closed' if status == 'closed' else 'Closing'} {g.label}",
                                              status.replace("_", " ")),
                            "spoken": spoken},
                      episode=f"Closed {g.label}" if status == "closed" else None)


def _gb(mb: float) -> str:
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{round(mb)} MB"


@tool("apps.running")
async def apps_running(args, ctx: ToolContext) -> ToolResult:
    api = _api()
    if not getattr(api, "available", False):
        raise ToolError("I can only see running apps on Windows in this build")
    groups = [g for g in hp.group_by_app(api=api, with_stats=True) if g.windows and not g.is_self_process]
    apps = []
    for g in groups:
        row = g.public()
        flags = []
        if row["minimized"] and row["minimized"] == row["windows"]:
            flags.append("minimized")
        if (g.memory_mb or 0) >= HEAVY_MB:
            flags.append("heavy")
        row["flags"] = flags
        apps.append(row)
    if not apps:
        spoken = "Nothing else is open right now — just me."
    else:
        names = [f"{a['app']} ({a['windows']} windows)" if a["windows"] > 1 else a["app"] for a in apps[:6]]
        more = len(apps) - len(names)
        spoken = f"You've got {len(apps)} app{'s' if len(apps) != 1 else ''} open: {', '.join(names)}"
        spoken += f", and {more} more." if more > 0 else "."
        heavy = [g for g in groups if g.memory_mb]
        if heavy:
            top = max(heavy, key=lambda g: g.memory_mb or 0)
            spoken += f" {top.label} is using the most memory, about {_gb(top.memory_mb or 0)}."
    return ToolResult(summary=f"{len(apps)} apps open", data={"apps": apps, "count": len(apps), "spoken": spoken})


@tool("windows.list")
async def windows_list(args, ctx: ToolContext) -> ToolResult:
    api = _api()
    if not getattr(api, "available", False):
        raise ToolError("I can only see windows on Windows in this build")
    groups = [g for g in hp.group_by_app(api=api) if g.windows and not g.is_self_process]
    rows = [{"title": w.title, "app": g.label, "hwnd": w.hwnd, "minimized": w.minimized, "maximized": w.maximized}
            for g in groups for w in g.windows]
    spoken = (f"{len(rows)} window{'s' if len(rows) != 1 else ''} open, besides me." if rows
              else "No other windows are open.")
    return ToolResult(summary=f"{len(rows)} windows", data={"windows": rows, "count": len(rows), "spoken": spoken})


class _WinCand:
    def __init__(self, w: WindowInfo, g: hp.AppGroup) -> None:
        self.w, self.g = w, g
        self.names = [w.title, hp.title_app_part(w.title), *g.names]


def _resolve_window(target: str, api: HostApi) -> tuple[WindowInfo | None, list[str]]:
    groups = [g for g in hp.group_by_app(api=api) if g.windows and not g.is_self_process]
    cands = [_WinCand(w, g) for g in groups for w in g.windows]
    ranked = [(s, c) for s, c in hp.score(target, cands) if s >= 0.5]
    if not ranked:
        return None, []
    tied = hp.top_ties(ranked)
    if len({c.g.key for c in tied}) > 1:
        return None, [c.w.title for c in tied][:6]
    # same app, several windows: EnumWindows is z-ordered, so the first is the one used most recently
    return tied[0].w, []


@tool("windows.control")
async def windows_control(args, ctx: ToolContext) -> ToolResult:
    action = args["action"]
    target = (args.get("target") or "").strip()
    if headless():
        raise ToolError("host actions are switched off on this deployment")
    api = _api()
    if not getattr(api, "available", False):
        raise ToolError("window control is only wired for Windows in this build")
    if action == "undo":
        live = {w.hwnd for w in hp.list_top_windows(api)}
        todo = [p for p in args.get("placements") or [] if p.get("hwnd") in live]
        done = 0
        for p in todo:
            if await asyncio.to_thread(hw.set_placement, int(p["hwnd"]), p.get("placement") or {}, api):
                done += 1
        return ToolResult(summary=f"put {done} window{'s' if done != 1 else ''} back",
                          data={"restored": done, "spoken": "Put it back how it was." if done else
                                "That window isn't around any more, so there's nothing to put back."})
    if action == "minimize_all":
        undo = await asyncio.to_thread(hw.minimize_all, hp.list_top_windows(api), api)
        return ToolResult(summary=f"minimised {len(undo)} windows",
                          data={"action": action, "count": len(undo),
                                "card": _app_card("Showing the desktop", f"{len(undo)} windows minimised", "window"),
                                "spoken": "Here's your desktop." if undo else "Everything's already minimised."},
                          compensation={"target": "*", "action": "undo", "placements": undo} if undo else None)
    if not target:
        raise ToolError("tell me which window — for example “snap Chrome to the left”")
    if hp.is_self_request(target):
        raise ToolError("that's my own window — move it yourself and I'll stay put")
    win, choices = _resolve_window(target, api)
    if choices:
        return ToolResult(summary=f"several windows match “{target}”",
                          data={"needs_choice": True, "choices": choices,
                                "spoken": f"A few windows match — {_say_list(choices[:3])}. Which one?"})
    if win is None:
        raise ToolError(f"I can't see a window called {target}")
    before = hw.get_placement(win.hwnd, api)
    ok = await asyncio.to_thread(hw.apply, action, win.hwnd, api)
    label = hp.title_app_part(win.title)
    if not ok:
        raise ToolError(f"Windows didn't let me {action.replace('_', ' ')} {label}")
    verbs = {"focus": f"Switched to {label}.", "minimize": f"Minimised {label}.", "maximize": f"Maximised {label}.",
             "restore": f"Restored {label}.", "snap_left": f"Snapped {label} to the left.",
             "snap_right": f"Snapped {label} to the right."}
    comp = ({"target": label, "action": "undo", "placements": [{"hwnd": win.hwnd, "placement": before}]}
            if before is not None and action != "focus" else None)
    return ToolResult(summary=verbs[action].rstrip("."),
                      data={"action": action, "window": win.title, "verified": "yes",
                            "card": _app_card(verbs[action].rstrip("."), win.title, "window"), "spoken": verbs[action]},
                      compensation=comp)
