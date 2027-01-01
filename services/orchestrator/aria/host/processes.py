"""Running apps as the user thinks of them: top-level windows grouped by program, matched against spoken names,
with AYRA itself always recognised so it can never be closed or shuffled by accident.

Matching (`score`) goes exact → prefix → token overlap → phonetic fold, so "whats app", "VS code", "word" and
"crome" all land on the right program."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .win32 import HostApi, WindowInfo, get_api

# Friendly names for common executables (exe stem → label, extra spoken aliases). Anything else gets a tidied stem.
KNOWN_EXES: dict[str, tuple[str, tuple[str, ...]]] = {
    "chrome": ("Chrome", ("google chrome", "browser")),
    "msedge": ("Edge", ("microsoft edge", "browser")),
    "firefox": ("Firefox", ("mozilla firefox", "browser")),
    "brave": ("Brave", ("brave browser", "browser")),
    "opera": ("Opera", ("browser",)),
    "vivaldi": ("Vivaldi", ("browser",)),
    "code": ("VS Code", ("visual studio code", "vscode", "code")),
    "devenv": ("Visual Studio", ()),
    "winword": ("Word", ("microsoft word", "ms word")),
    "excel": ("Excel", ("microsoft excel", "ms excel")),
    "powerpnt": ("PowerPoint", ("microsoft powerpoint", "ppt")),
    "outlook": ("Outlook", ("microsoft outlook", "mail")),
    "olk": ("Outlook", ("new outlook", "mail")),
    "explorer": ("File Explorer", ("explorer", "files", "folder")),
    "notepad": ("Notepad", ()),
    "notepad++": ("Notepad++", ("notepad plus plus",)),
    "windowsterminal": ("Terminal", ("windows terminal", "command prompt", "powershell")),
    "cmd": ("Command Prompt", ("cmd", "terminal")),
    "powershell": ("PowerShell", ("terminal",)),
    "mspaint": ("Paint", ()),
    "taskmgr": ("Task Manager", ()),
    "spotify": ("Spotify", ("music",)),
    "whatsapp": ("WhatsApp", ("whatsapp desktop",)),
    "ms-teams": ("Teams", ("microsoft teams",)),
    "teams": ("Teams", ("microsoft teams",)),
    "slack": ("Slack", ()),
    "discord": ("Discord", ()),
    "zoom": ("Zoom", ("zoom meetings",)),
    "telegram": ("Telegram", ()),
    "vlc": ("VLC", ("vlc player", "media player")),
    "obs64": ("OBS", ("obs studio",)),
    "acrobat": ("Acrobat", ("adobe acrobat", "pdf reader")),
    "systemsettings": ("Settings", ("windows settings",)),
}
BROWSER_EXES = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc"}
# UWP apps all live under this host process; their window title is the only useful name.
FRAME_HOSTS = {"applicationframehost"}
# A window belongs to AYRA if its title names her or the dev UI. "Arial" etc. don't match (word boundary).
SELF_TITLE = re.compile(r"\b(?:ayra|aria)\b|localhost:5173|127\.0\.0\.1:5173", re.I)
SELF_WORDS = {"ayra", "aria", "yourself", "you", "jarvis", "assistant"}


# ── name matching ──────────────────────────────────────────────────────────────────────────────────────────────
def norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+]+", " ", text.lower()).split())


def fold(text: str) -> str:
    """Rough phonetic key: spacing, doubled letters and look-alike sounds stop mattering ("whats app" ≈ "WhatsApp",
    "crome" ≈ "chrome", "fotos" ≈ "photos")."""
    s = re.sub(r"[^a-z0-9]", "", text.lower())
    for a, b in (("ph", "f"), ("ck", "k"), ("ch", "k"), ("qu", "kw"), ("wh", "w"), ("x", "ks"), ("z", "s"),
                 ("c", "k"), ("v", "w"), ("y", "i")):
        s = s.replace(a, b)
    s = s.replace("h", "")
    s = re.sub(r"(.)\1+", r"\1", s)
    return s[:1] + re.sub(r"[aeiou]", "", s[1:]) if s else s


def name_score(query: str, name: str) -> float:
    """0 (no match) … 1 (exact) for one spoken query against one name."""
    q, n = norm(query), norm(name)
    if not q or not n:
        return 0.0
    if q == n:
        return 1.0
    if n.startswith(q) or q.startswith(n):
        shorter, longer = sorted((len(q), len(n)))
        if shorter >= 2:
            return 0.75 + 0.2 * shorter / longer
    qt, nt = set(q.split()), set(n.split())
    common = qt & nt
    if common:
        return 0.4 + 0.3 * len(common) / len(qt | nt)
    fq, fn = fold(q), fold(n)
    if fq and fq == fn:
        return 0.8
    if len(fq) >= 3 and fn.startswith(fq):
        return 0.55
    return 0.0


def names_of(candidate: Any) -> list[str]:
    if isinstance(candidate, str):
        return [candidate]
    return list(getattr(candidate, "names", None) or [str(candidate)])


def score(name: str, candidates: Iterable[Any]) -> list[tuple[float, Any]]:
    """Rank candidates (strings, or objects with `.names`) for a spoken name, best first; zero scores dropped."""
    ranked: list[tuple[float, Any]] = []
    for c in candidates:
        s = max((name_score(name, n) for n in names_of(c)), default=0.0)
        if s > 0:
            ranked.append((round(s, 4), c))
    ranked.sort(key=lambda t: -t[0])
    return ranked


def top_ties(ranked: Sequence[tuple[float, Any]], eps: float = 1e-3) -> list[Any]:
    if not ranked:
        return []
    best = ranked[0][0]
    return [c for s, c in ranked if best - s <= eps]


# ── windows & groups ───────────────────────────────────────────────────────────────────────────────────────────
def label_for(exe_stem: str, title: str = "") -> str:
    if exe_stem in FRAME_HOSTS:
        return title_app_part(title) or "App"
    known = KNOWN_EXES.get(exe_stem)
    if known:
        return known[0]
    return re.sub(r"[_-]+", " ", exe_stem).strip().title() or (title_app_part(title) or "App")


def title_app_part(title: str) -> str:
    """Most apps title their windows "<document> - <App>"; the last segment is the app."""
    parts = [p.strip() for p in re.split(r"\s+[-–—|]\s+", title) if p.strip()]
    return parts[-1] if parts else title.strip()


# The walk up from the orchestrator stops at the desktop shell / system: those parent everything, so treating
# them as "AYRA" would hide every File Explorer window.
SHELL_STOP = {"explorer", "svchost", "services", "wininit", "winlogon", "userinit", "sihost", "system", "smss",
              "csrss", "runtimebroker"}


def ancestors(pid: int, parents: dict[int, int], limit: int = 32, stop=None) -> set[int]:
    out = {pid}
    cur = pid
    for _ in range(limit):
        nxt = parents.get(cur)
        if not nxt or nxt in out or (stop is not None and stop(nxt)):
            break
        out.add(nxt)
        cur = nxt
    return out


def _exe_stem(path: str) -> str:
    base = (path or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def self_pids(api: HostApi | None = None) -> set[int]:
    """The orchestrator and the processes that started it (uvicorn reloader, the dev launcher, the terminal),
    stopping at the shell (explorer.exe) and system processes."""
    api = api or get_api()
    exe_of = getattr(api, "process_exe", None)

    def stop(pid: int) -> bool:
        if pid <= 4:
            return True
        try:
            return bool(exe_of) and _exe_stem(exe_of(pid)) in SHELL_STOP
        except Exception:
            return False
    try:
        return ancestors(api.self_pid(), api.process_parents(), stop=stop)
    except Exception:
        return {api.self_pid()}


def is_self_window(w: WindowInfo, pids: set[int]) -> bool:
    return w.pid in pids or bool(SELF_TITLE.search(w.title))


def list_top_windows(api: HostApi | None = None, *, include_self: bool = False) -> list[WindowInfo]:
    """Visible, titled, un-owned top-level windows; AYRA's own windows are left out unless include_self."""
    api = api or get_api()
    try:
        wins = api.enum_windows()
    except Exception:
        return []
    if include_self:
        return wins
    pids = self_pids(api)
    return [w for w in wins if not is_self_window(w, pids)]


@dataclass
class AppGroup:
    key: str
    label: str
    exe: str
    windows: list[WindowInfo] = field(default_factory=list)
    self_windows: list[WindowInfo] = field(default_factory=list)   # e.g. the browser window showing AYRA
    is_self_process: bool = False                                 # the orchestrator / its launcher
    memory_mb: float | None = None
    cpu_percent: float | None = None

    @property
    def pids(self) -> list[int]:
        return sorted({w.pid for w in self.windows + self.self_windows})

    @property
    def is_browser(self) -> bool:
        return self.key in BROWSER_EXES

    @property
    def only_self(self) -> bool:
        return self.is_self_process or (not self.windows and bool(self.self_windows))

    @property
    def names(self) -> list[str]:
        out = [self.label, self.key]
        known = KNOWN_EXES.get(self.key)
        if known:
            out.extend(known[1])
        for w in self.windows + self.self_windows:
            tail = title_app_part(w.title)
            if tail and tail not in out:
                out.append(tail)
        return out

    def public(self) -> dict[str, Any]:
        d: dict[str, Any] = {"app": self.label, "windows": len(self.windows),
                             "titles": [w.title for w in self.windows][:5],
                             "minimized": sum(1 for w in self.windows if w.minimized)}
        if self.memory_mb is not None:
            d["memory_mb"] = round(self.memory_mb)
        if self.cpu_percent is not None:
            d["cpu_percent"] = round(self.cpu_percent, 1)
        if self.self_windows:
            d["hosts_ayra"] = True
        return d


def group_by_app(windows: list[WindowInfo] | None = None, api: HostApi | None = None, *,
                 with_stats: bool = False) -> list[AppGroup]:
    """Windows grouped per program. AYRA's windows are kept (as self_windows) so callers can warn about them."""
    api = api or get_api()
    wins = windows if windows is not None else list_top_windows(api, include_self=True)
    pids = self_pids(api)
    groups: dict[str, AppGroup] = {}
    for w in wins:
        stem = w.exe_stem or norm(title_app_part(w.title)).replace(" ", "") or "unknown"
        key = norm(title_app_part(w.title)) if stem in FRAME_HOSTS else stem
        g = groups.get(key)
        if g is None:
            g = groups[key] = AppGroup(key=key, label=label_for(stem, w.title), exe=w.exe)
        if w.pid in pids:
            g.is_self_process = True
            g.self_windows.append(w)
        elif SELF_TITLE.search(w.title):
            g.self_windows.append(w)
        else:
            g.windows.append(w)
    out = list(groups.values())
    if with_stats:
        try:
            stats = api.process_stats([p for g in out for p in g.pids])
        except Exception:
            stats = {}
        for g in out:
            rows = [stats[p] for p in g.pids if p in stats]
            if rows:
                g.memory_mb = sum(r.rss_mb for r in rows)
                g.cpu_percent = sum(r.cpu_percent for r in rows)
    out.sort(key=lambda g: (-(g.memory_mb or 0), -len(g.windows), g.label.lower()))
    return out


def find_groups(name: str, groups: list[AppGroup], *, min_score: float = 0.5) -> list[tuple[float, AppGroup]]:
    return [(s, g) for s, g in score(name, groups) if s >= min_score]


def is_self_request(name: str) -> bool:
    return norm(name) in SELF_WORDS or bool(SELF_TITLE.search(name))
