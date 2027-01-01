"""Local files & folders on this computer: open, list, find, read, write — and a per-chat working folder.

"Open my Downloads", "what's in this folder", "find my resume", "read notes.txt", "create todo.md on my Desktop",
"work in C:\\projects\\site" (later requests use that folder). Safety rules:

- Paths resolve to real absolute paths (symlinks followed) and must sit inside an allowed root: the user's home
  folder, plus any folders listed in ARIA_WORKSPACE_ROOTS (separated by ';'). System folders are never reachable.
- Secrets are off limits even inside the home folder: .ssh/.aws/.gnupg, AppData, browser profiles, .env files,
  private keys, credential and cookie stores. They are neither listed, read, nor written.
- Reading is risk tier 0 (results are untrusted data to the model); writing is tier 2 (the user confirms each write,
  and existing files are only replaced when the request says so).
- File management: move / rename (tier 2), copy / new folder (tier 1), trash (tier 2; tier 3 via files.trash_bulk for
  more than 10 items or any folder). Nothing is ever overwritten — a taken name fails with a free 'name (2).ext'
  suggestion — and nothing is permanently deleted: trash goes to the Windows Recycle Bin.
- Every change is journaled (aria/tools/file_journal.py) with a snapshot of overwritten content, so files.undo
  ("undo that") can put it back.
- Model output never reaches a shell: folders open via the OS file manager on a validated path."""
from __future__ import annotations

import asyncio
import fnmatch
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from .. import file_journal
from .base import ToolContext, ToolError, ToolResult, tool
from .host import headless

IS_WINDOWS = platform.system() == "Windows"
MAX_READ = 200_000
MAX_WRITE = 500_000
MAX_LIST = 200

# A working folder per chat session ("work in this folder"); relative paths resolve against it.
WORKSPACES: dict[str, Path] = {}

_DENY_PARTS = {".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", "appdata", "application data", ".git-credentials",
               "local settings", "ntuser.dat", "$recycle.bin", "system volume information"}
_DENY_NAMES = re.compile(r"^(\.env(\..*)?|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|.*\.(pem|key|pfx|p12|kdbx|keychain)|"
                         r"credentials(\..*)?|.*cookies.*|login data|web data|\.netrc|\.npmrc|\.pypirc)$", re.I)
_SYSTEM = re.compile(r"^[a-z]:[\\/](windows|program files|program files \(x86\)|programdata)([\\/]|$)", re.I)
_TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".htm", ".css",
             ".js", ".ts", ".tsx", ".jsx", ".py", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".rb", ".php",
             ".sh", ".ps1", ".bat", ".sql", ".ini", ".toml", ".cfg", ".log", ".rst", ".tex", ".kt", ".swift", ".vue",
             ".svelte", ".r", ".m", ".scala", ".dart", ".lua", ".pl", ".gitignore", ".editorconfig"}


def home() -> Path:
    return Path(os.path.expanduser("~")).resolve()


def roots() -> list[Path]:
    extra = [Path(p.strip()).expanduser() for p in os.environ.get("ARIA_WORKSPACE_ROOTS", "").split(";") if p.strip()]
    out = [home()]
    for p in extra:
        try:
            out.append(p.resolve())
        except OSError:
            pass
    return out


def _known(name: str) -> Path | None:
    """Desktop / Documents / Downloads … (OneDrive-redirected folders included)."""
    h = home()
    names = {"desktop": "Desktop", "documents": "Documents", "my documents": "Documents", "docs": "Documents",
             "downloads": "Downloads", "download": "Downloads", "pictures": "Pictures", "photos": "Pictures",
             "images": "Pictures", "music": "Music", "videos": "Videos", "movies": "Videos", "home": "",
             "user folder": "", "my folder": ""}
    key = name.strip().lower().removeprefix("my ").removesuffix(" folder").strip()
    if key not in names and f"my {key}" not in names:
        return None
    sub = names.get(key, names.get(f"my {key}", ""))
    if not sub:
        return h
    cands = _candidates(sub)
    return cands[0] if cands else h / sub


_SHELL_VALUE = {"Desktop": "Desktop", "Documents": "Personal", "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
                "Pictures": "My Pictures", "Music": "My Music", "Videos": "My Video"}
_SHELL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"


def _candidates(sub: str) -> list[Path]:
    """Where a known folder really is: Windows' own setting first (User Shell Folders), then the usual places
    (a OneDrive-backed copy and the plain one can both exist)."""
    h = home()
    out: list[Path] = []
    if IS_WINDOWS and sub in _SHELL_VALUE:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SHELL_KEY) as k:
                v, _ = winreg.QueryValueEx(k, _SHELL_VALUE[sub])
            reg = Path(os.path.expandvars(v)).resolve()
            if reg.is_dir() and any(reg == r or reg.is_relative_to(r) for r in roots()):
                out.append(reg)
        except OSError:
            pass
    for base in (h, h / "OneDrive"):
        p = base / sub
        if p.is_dir() and p.resolve() not in out:
            out.append(p.resolve())
    return out


def _blocked(p: Path) -> str | None:
    # judge only the part below the allowed root it sits in (a root itself may live anywhere)
    root = next((r for r in roots() if p == r or p.is_relative_to(r)), None)
    rel = p.relative_to(root).parts if root else p.parts
    parts = {x.lower() for x in rel}
    if parts & _DENY_PARTS:
        return "that location holds app data or credentials, so I don't open or read it"
    if _DENY_NAMES.match(p.name):
        return "that file looks like a secret (keys, passwords or cookies), so I won't touch it"
    return None


def resolve(raw: str, ctx: ToolContext | None = None, *, must_exist: bool = True) -> Path:
    """User words or a path → a safe absolute path inside an allowed root (raises ToolError otherwise)."""
    s = (raw or "").strip().strip('"').strip("'")
    if not s:
        raise ToolError("which folder or file?")
    known = _known(s)
    if known is not None:
        p = known
    else:
        m = re.match(r"^(desktop|documents|downloads|pictures|music|videos)[\\/](.+)$", s, re.I)
        if m:
            # "Desktop/projects/x": the copy of Desktop where that path actually exists (else where its parent does)
            sub = _known(m.group(1))
            cands = (_candidates(sub.name) if sub is not None else []) or [sub or home()]
            full = [c / m.group(2) for c in cands]
            p = next((f for f in full if f.exists()), None) or next((f for f in full if f.parent.exists()), full[0])
        else:
            if s == "~" or s.startswith(("~/", "~\\")):
                s = str(home()) + s[1:]
            p = Path(os.path.expandvars(s))
            if not p.is_absolute():
                base = WORKSPACES.get((ctx.session_id or "") if ctx else "") or home()
                p = base / p
    try:
        p = p.resolve(strict=False)
    except OSError as e:
        raise ToolError(f"that path isn't valid: {e}") from e
    if not any(p == r or p.is_relative_to(r) for r in roots()):
        raise ToolError("I can only work inside your user folders (and folders you add in ARIA_WORKSPACE_ROOTS)")
    if _SYSTEM.match(str(p)):
        raise ToolError("that's a system folder, so I don't touch it")
    why = _blocked(p)
    if why:
        raise ToolError(why)
    if must_exist and not p.exists():
        raise ToolError(f"I couldn't find “{raw}”")
    return p


def _pretty(p: Path) -> str:
    try:
        return "~\\" + str(p.relative_to(home())) if IS_WINDOWS else "~/" + str(p.relative_to(home()))
    except ValueError:
        return str(p)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _entry(p: Path) -> dict:
    try:
        st = p.stat()
        return {"name": p.name, "type": "folder" if p.is_dir() else "file", "size": None if p.is_dir() else st.st_size,
                "sizeText": "" if p.is_dir() else _size(st.st_size),
                "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"), "path": str(p)}
    except OSError:
        return {"name": p.name, "type": "unknown", "path": str(p)}


def _open_with_os(p: Path) -> None:
    if headless():
        raise ToolError("host actions are switched off on this deployment")
    if IS_WINDOWS:
        os.startfile(str(p))                                   # validated path; no shell involved
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


# ----------------------------------------------------------------------------------------------------- tools
@tool("folders.open")
async def folders_open(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx)
    _open_with_os(p)
    kind = "folder" if p.is_dir() else "file"
    return ToolResult(summary=f"opened {_pretty(p)}",
                      data={"opened": True, "path": str(p),
                            "card": {"kind": "action", "title": f"Opened {p.name or str(p)}",
                                     "detail": f"{_pretty(p)} — on this computer", "icon": "folder"},
                            "spoken": f"Opening the {p.name} {kind}."})


@tool("files.open")
async def files_open(args, ctx: ToolContext) -> ToolResult:
    """Open a file (or folder) by name — "my resume", "budget.xlsx", "the project report" — in its default app.
    An exact path opens directly; otherwise the user's folders are searched and the best match is opened."""
    name = re.sub(r"^(?:the|my|a|an)\s+", "", args["name"].strip(), flags=re.I).strip(" .\"'")
    if not name:
        raise ToolError("which file should I open?")
    p: Path | None = None
    try:
        cand = resolve(name, ctx)
        if cand.exists():
            p = cand
    except ToolError:
        pass
    others = 0
    if p is None:
        q = {"query": name, **({"kind": args["kind"]} if args.get("kind") else {})}
        try:
            found = await asyncio.to_thread(_files_find, q, ctx)
        except ToolError:
            found = None
        items = (found.data.get("items") if found else None) or []
        if not items and " " in name:              # "project report" → also try "project_report" style names
            found = await asyncio.to_thread(_files_find, {**q, "query": name.replace(" ", "*")}, ctx)
            items = found.data.get("items") or []
        if not items:
            raise ToolError(f"I couldn't find a file called “{name}” in your folders")
        p = Path(items[0]["path"])
        others = len(items) - 1
    if _blocked(p):
        raise ToolError("that location is off limits")
    _open_with_os(p)
    more = f" (there are {others} other matches — say which one if this isn't it)" if others else ""
    return ToolResult(summary=f"opened {_pretty(p)}" + (f"; {others} other matches" if others else ""),
                      data={"opened": True, "path": str(p),
                            "card": {"kind": "action", "title": f"Opened {p.name}",
                                     "detail": f"{_pretty(p)} — on this computer", "icon": "folder"},
                            "spoken": f"Opening {p.name}.{more}"})


@tool("files.list")
async def files_list(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args.get("path") or ".", ctx)
    if not p.is_dir():
        raise ToolError(f"{p.name} is a file, not a folder")
    pattern = args.get("pattern") or "*"
    items = []
    try:
        for c in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if c.name.startswith(".") and not args.get("include_hidden"):
                continue
            if _blocked(c) or not fnmatch.fnmatch(c.name.lower(), pattern.lower()):
                continue
            items.append(_entry(c))
            if len(items) >= MAX_LIST:
                break
    except PermissionError as e:
        raise ToolError(f"Windows didn't let me read {p.name}") from e
    folders = sum(1 for i in items if i["type"] == "folder")
    return ToolResult(summary=f"{len(items)} items in {_pretty(p)}",
                      data={"folder": str(p), "display": _pretty(p), "items": items, "truncated": len(items) >= MAX_LIST,
                            "spoken": f"{_pretty(p)} has {folders} folders and {len(items) - folders} files."})


KINDS: dict[str, set[str]] = {
    "document": {".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".xls", ".xlsx", ".ods", ".csv", ".ppt",
                 ".pptx", ".odp", ".epub", ".pages", ".numbers", ".key"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff", ".svg", ".raw",
              ".cr2", ".nef", ".ico"},
    "video": {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm", ".m4v", ".flv", ".mpg", ".mpeg", ".3gp"},
    "audio": {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".wma", ".opus", ".aiff"},
    "archive": {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".iso", ".cab"},
    "code": {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".rb", ".php",
             ".sh", ".ps1", ".bat", ".sql", ".kt", ".swift", ".vue", ".svelte", ".scala", ".dart", ".lua", ".pl",
             ".html", ".css", ".json", ".yaml", ".yml", ".toml", ".ipynb"},
}
FIND_LIMIT = 50
GREP_MAX_FILE = 5 * 1024 * 1024
GREP_MAX_FILES = 200
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "appdata", "$recycle.bin", ".cache"}


def parse_size(v) -> int | None:
    """10485760 · '10 MB' · '500kb' · '1.5G' → bytes."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return max(0, int(v))
    m = re.match(r"^\s*([\d.]+)\s*([kmgt]?)i?b?\s*$", str(v).lower())
    if not m:
        raise ToolError(f"I didn't understand the size “{v}” — try something like '10 MB'")
    return int(float(m.group(1)) * 1024 ** " kmgt".index(m.group(2) or " "))


def _since(within: str | None, ctx: ToolContext) -> float | None:
    if not within:
        return None
    w = within.strip().lower()
    now = ctx.now()
    if w == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    m = re.match(r"^(\d+)\s*d$", w)
    if m:
        return now.timestamp() - int(m.group(1)) * 86400
    raise ToolError("modified_within should be today, 7d or 30d")


def _grep(p: Path, needle: str) -> bool:
    try:
        if p.stat().st_size > GREP_MAX_FILE:
            return False
        with open(p, "rb") as f:
            raw = f.read(GREP_MAX_FILE)
    except OSError:
        return False
    if b"\x00" in raw[:4096]:
        return False
    return needle in raw.decode("utf-8", errors="ignore").lower()


@tool("files.find")
async def files_find(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_files_find, args, ctx)      # disk work stays off the event loop


def _files_find(args, ctx: ToolContext) -> ToolResult:
    base = resolve(args.get("path") or "~", ctx)
    q = (args.get("query") or "").strip().lower()
    kind = (args.get("kind") or "").lower() or None
    if kind and kind not in KINDS:
        raise ToolError(f"kind should be one of {', '.join(KINDS)}")
    exts = {("." + e.strip().lower().lstrip(".")) for e in re.split(r"[,\s]+", args.get("ext") or "") if e.strip()}
    since = _since(args.get("modified_within"), ctx)
    min_size = parse_size(args.get("min_size"))
    contains = (args.get("contains") or "").strip().lower() or None
    if not (q or kind or exts or since or min_size or contains):
        raise ToolError("what should I look for — a name, a kind of file, or some text inside it?")
    files_only = bool(kind or exts or min_size or contains)
    glob = any(ch in q for ch in "*?[")
    words = [w for w in re.split(r"[\s_.-]+", q) if w] if q and not glob else []

    deadline = time.monotonic() + 6.0
    cands: list[tuple[Path, float, int, int]] = []          # path, mtime, size, depth
    base_depth = len(base.parts)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS and not d.startswith(".")
                       and d.lower() not in _DENY_PARTS]
        if time.monotonic() > deadline or len(cands) >= 2000:
            break
        names = filenames if files_only else dirnames + filenames
        for name in names:
            low = name.lower()
            if q and not (fnmatch.fnmatch(low, q) if glob else all(w in low for w in words)):
                continue
            ext = os.path.splitext(low)[1]
            if kind and ext not in KINDS[kind]:
                continue
            if exts and ext not in exts:
                continue
            full = Path(dirpath) / name
            if _blocked(full):
                continue
            try:
                st = full.stat()
            except OSError:
                continue
            if since is not None and st.st_mtime < since:
                continue
            if min_size is not None and (full.is_dir() or st.st_size < min_size):
                continue
            cands.append((full, st.st_mtime, st.st_size, len(full.parts) - base_depth))
    scanned = 0
    if contains:
        cands.sort(key=lambda c: -c[1])                     # newest first: the 200-file budget goes to likely ones
        kept = []
        for c in cands:
            if scanned >= GREP_MAX_FILES:
                break
            if c[2] > GREP_MAX_FILE:
                continue
            scanned += 1
            if _grep(c[0], contains):
                kept.append(c)
        cands = kept

    def name_score(p: Path) -> int:
        if not words:
            return 0
        stem, low = p.stem.lower(), p.name.lower()
        s = sum(low.count(w) for w in words)
        if stem == q or low == q:
            s += 10
        elif low.startswith(words[0]):
            s += 3
        return s

    cands.sort(key=lambda c: (-name_score(c[0]), -c[1], c[3]))
    hits = [_entry(c[0]) for c in cands[:FIND_LIMIT]]
    label = args.get("query") or args.get("contains") or kind or ", ".join(sorted(exts)) or "files"
    spoken = (f"I found {len(cands)} match{'es' if len(cands) != 1 else ''}"
              + (f"; the best is {hits[0]['name']}." if hits else ".")) if hits else "I didn't find anything like that."
    return ToolResult(summary=f"{len(cands)} matches for “{label}”",
                      data={"query": args.get("query") or "", "searched": _pretty(base), "items": hits,
                            "total": len(cands), "truncated": len(cands) > FIND_LIMIT,
                            **({"scanned": scanned} if contains else {}), "spoken": spoken})


@tool("files.read")
async def files_read(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx)
    if p.is_dir():
        raise ToolError(f"{p.name} is a folder — I can list it instead")
    if p.suffix.lower() not in _TEXT_EXT and p.suffix:
        raise ToolError(f"I can read text files; {p.suffix} files need their own app (I can open it for you)")
    size = p.stat().st_size
    with open(p, "rb") as f:
        raw = f.read(MAX_READ)
    if b"\x00" in raw[:4096]:
        raise ToolError("that looks like a binary file, not text")
    text = raw.decode("utf-8", errors="replace")
    return ToolResult(summary=f"read {_pretty(p)} ({_size(size)})",
                      data={"path": str(p), "display": _pretty(p), "content": text, "truncated": size > MAX_READ,
                            "tainted": ["file:" + str(p)]})


@tool("files.write")
async def files_write(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx, must_exist=False)
    mode = args.get("mode", "create")
    content = args["content"]
    if len(content.encode("utf-8")) > MAX_WRITE:
        raise ToolError("that's too much text for one file write")
    if p.exists() and p.is_dir():
        raise ToolError(f"{p.name} is a folder")
    if p.exists() and mode == "create":
        raise ToolError(f"{p.name} already exists — say “overwrite” or “append” if you want to change it")
    if not p.parent.exists():
        resolve(str(p.parent.parent), ctx)                    # the grandparent must be a safe, existing place
        p.parent.mkdir(parents=True, exist_ok=True)
    if p.suffix.lower() not in _TEXT_EXT and p.suffix:
        raise ToolError(f"I only write text files, not {p.suffix}")
    existed = p.exists()
    blob = file_journal.snapshot(p) if existed else None    # the previous content, so "undo that" can restore it
    with open(p, "a" if mode == "append" else "w", encoding="utf-8", newline="") as f:
        f.write(content)
    jid = _journal(ctx, "write", {"path": str(p), "mode": mode, "existed": existed, "snapshot": blob},
                   reversible=(not existed) or blob is not None, target=p)
    verb = {"create": "Created", "overwrite": "Updated", "append": "Added to"}[mode]
    return ToolResult(summary=f"{verb.lower()} {_pretty(p)}", episode=f"{verb} file {_pretty(p)}",
                      data={"path": str(p), "journalId": jid,
                            "card": _card(f"{verb} {p.name}", _pretty(p), "file", jid,
                                          undoable=(not existed) or blob is not None),
                            "spoken": f"{verb} {p.name}."})


@tool("workspace.set")
async def workspace_set(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx)
    if not p.is_dir():
        raise ToolError(f"{p.name} is a file, not a folder")
    WORKSPACES[ctx.session_id or ""] = p
    n = sum(1 for _ in p.iterdir()) if p.exists() else 0
    return ToolResult(summary=f"working in {_pretty(p)}",
                      data={"folder": str(p), "display": _pretty(p),
                            "spoken": f"Okay — I'm working in {p.name} now ({n} items). File requests will use this folder."})


# ------------------------------------------------------------------------------------------- file management
COPY_MAX_BYTES = 500 * 1024 * 1024        # a folder copy is refused above this …
COPY_MAX_FILES = 2000                     # … or this many files
TRASH_BULK_ITEMS = 10                     # more than this (or any folder) needs files.trash_bulk (tier 3)
TRASH_PREVIEW = 20
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


def _journal(ctx: ToolContext, op: str, payload: dict, *, reversible: bool = True, target: Path | None = None) -> str:
    if target is not None:
        payload = {**payload, "after": file_journal.fingerprint(target)}
    return file_journal.record(ctx.user_id, ctx.session_id, op, payload, reversible=reversible)


def _card(title: str, detail: str, icon: str, jid: str, *, undoable: bool = True) -> dict:
    card = {"kind": "action", "title": title, "detail": detail, "icon": icon, "journalId": jid}
    if undoable:
        card["undo"] = {"journalId": jid, "endpoint": f"/v1/files/undo/{jid}"}
    return card


def free_name(p: Path) -> Path:
    """'report.pdf' → 'report (2).pdf' (the first name not taken in that folder)."""
    stem, suffix = (p.name, "") if p.is_dir() else (p.stem, p.suffix)
    m = re.match(r"^(.*) \((\d+)\)$", stem)
    if m:
        stem = m.group(1)
    for i in range(2, 1000):
        cand = p.with_name(f"{stem} ({i}){suffix}")
        if not cand.exists():
            return cand
    raise ToolError(f"{p.name} already exists there")


def _conflict(dst: Path) -> ToolError:
    return ToolError(f"“{dst.name}” already exists in {dst.parent.name or str(dst.parent)} and I never overwrite — "
                     f"want me to use “{free_name(dst).name}” instead?")


def _is_root(p: Path) -> bool:
    return any(p == r for r in roots())


def _is_protected(p: Path) -> bool:
    """An allowed root or one of the user's main folders (Desktop, Documents, Downloads …)."""
    return _is_root(p) or any(p == c for c in _known_folders())


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _destination(src: Path, raw: str, ctx: ToolContext) -> Path:
    """Where src should land: into an existing folder (keeping its name), or at the full path given."""
    dst = resolve(raw, ctx, must_exist=False)
    if dst.is_dir():
        dst = dst / src.name
        resolve(str(dst), ctx, must_exist=False)              # the final name must pass the deny rules too
    if not dst.parent.exists():
        raise ToolError(f"the folder {dst.parent.name} doesn't exist — I can create it first if you like")
    if dst == src:
        return dst
    if src.is_dir() and (dst == src or dst.is_relative_to(src)):
        raise ToolError("I can't put a folder inside itself")
    if dst.exists() and not _same_file(src, dst):
        raise _conflict(dst)
    return dst


def _is_link(p: Path) -> bool:
    try:
        return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
    except OSError:
        return True


def _tree_size(p: Path, *, max_files: int | None = None, max_bytes: int | None = None) -> tuple[int, int, bool]:
    """(bytes, files, over_limit) for a file or folder; stops early once a limit is passed."""
    if p.is_file():
        try:
            return p.stat().st_size, 1, bool(max_bytes and p.stat().st_size > max_bytes)
        except OSError:
            return 0, 1, False
    total = files = 0
    for dirpath, _dirs, names in os.walk(p):
        for n in names:
            files += 1
            try:
                total += (Path(dirpath) / n).stat().st_size
            except OSError:
                pass
            if (max_files and files > max_files) or (max_bytes and total > max_bytes):
                return total, files, True
    return total, files, False


@tool("files.move")
async def files_move(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_files_move, args, ctx)      # disk work stays off the event loop


def _files_move(args, ctx: ToolContext) -> ToolResult:
    src = resolve(args["source"], ctx)
    if _is_protected(src):
        raise ToolError("I won't move one of your main folders")
    dst = _destination(src, args["destination"], ctx)
    if dst == src:
        raise ToolError(f"{src.name} is already there")
    shutil.move(str(src), str(dst))
    jid = _journal(ctx, "move", {"src": str(src), "dst": str(dst), "dir": dst.is_dir()}, target=dst)
    return ToolResult(summary=f"moved {src.name} to {_pretty(dst.parent)}", episode=f"Moved {_pretty(src)} to {_pretty(dst)}",
                      data={"from": str(src), "path": str(dst), "journalId": jid,
                            "card": _card(f"Moved {src.name}", f"{_pretty(src.parent)} → {_pretty(dst.parent)}",
                                          "folder", jid),
                            "spoken": f"Moved {src.name} to {dst.parent.name}."})


@tool("files.rename")
async def files_rename(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_files_rename, args, ctx)      # disk work stays off the event loop


def _files_rename(args, ctx: ToolContext) -> ToolResult:
    src = resolve(args["path"], ctx)
    if _is_protected(src):
        raise ToolError("I won't rename one of your main folders")
    new = (args["new_name"] or "").strip().rstrip(". ")
    if not new or new in (".", "..") or _BAD_NAME.search(new) or _RESERVED.match(new):
        raise ToolError("that isn't a valid file name (no slashes or : * ? \" < > |)")
    if src.is_file() and src.suffix and not Path(new).suffix:
        new += src.suffix                                    # "rename report to final" keeps .pdf
    dst = resolve(str(src.with_name(new)), ctx, must_exist=False)
    if dst.name == src.name:
        raise ToolError(f"it's already called {src.name}")
    if dst.exists() and not _same_file(src, dst):            # a case-only rename on Windows is the same file
        raise _conflict(dst)
    src.rename(dst)
    jid = _journal(ctx, "rename", {"src": str(src), "dst": str(dst)}, target=dst)
    return ToolResult(summary=f"renamed {src.name} to {dst.name}", episode=f"Renamed {_pretty(src)} to {dst.name}",
                      data={"from": str(src), "path": str(dst), "journalId": jid,
                            "card": _card(f"Renamed to {dst.name}", f"was {src.name} · {_pretty(dst.parent)}", "file", jid),
                            "spoken": f"Renamed it to {dst.name}."})


@tool("files.copy")
async def files_copy(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_files_copy, args, ctx)      # disk work stays off the event loop


def _files_copy(args, ctx: ToolContext) -> ToolResult:
    src = resolve(args["source"], ctx)
    dst = _destination(src, args["destination"], ctx)
    if dst == src or _same_file(src, dst):
        dst = free_name(src)                                 # "make a copy of report" → "report (2).pdf"
        resolve(str(dst), ctx, must_exist=False)
    if src.is_dir():
        size, files, over = _tree_size(src, max_files=COPY_MAX_FILES, max_bytes=COPY_MAX_BYTES)
        if over:
            raise ToolError(f"{src.name} is too big to copy in one go (limit {COPY_MAX_FILES} files / "
                            f"{_size(COPY_MAX_BYTES)})")

        def _ignore(d, names):                               # secrets inside the folder are not duplicated, and
            return [n for n in names                         # links/junctions are skipped: copytree would follow
                    if _blocked(Path(d) / n) or n.lower() in _DENY_PARTS or _is_link(Path(d) / n)]  # them out of the roots
        shutil.copytree(src, dst, ignore=_ignore)
    else:
        size, files = src.stat().st_size, 1
        shutil.copy2(src, dst)
    jid = _journal(ctx, "copy", {"src": str(src), "dst": str(dst), "dir": src.is_dir()}, target=dst)
    what = f"{files} files, {_size(size)}" if src.is_dir() else _size(size)
    return ToolResult(summary=f"copied {src.name} to {_pretty(dst)}", episode=f"Copied {_pretty(src)} to {_pretty(dst)}",
                      data={"from": str(src), "path": str(dst), "journalId": jid,
                            "card": _card(f"Copied {src.name}", f"→ {_pretty(dst)} ({what})", "file", jid),
                            "spoken": f"Copied {src.name}" + (f" as {dst.name}." if dst.name != src.name
                                                              else f" to {dst.parent.name}.")})


@tool("folders.create")
async def folders_create(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_folders_create, args, ctx)      # disk work stays off the event loop


def _folders_create(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx, must_exist=False)
    if p.exists():
        if p.is_dir():
            raise ToolError(f"a folder called {p.name} already exists there — want “{free_name(p).name}” instead?")
        raise _conflict(p)
    created: list[str] = []
    cur = p
    while not cur.exists():
        created.append(str(cur))
        cur = cur.parent
    if len(created) > 5:
        raise ToolError("that's a lot of new nested folders — create them one level at a time")
    resolve(str(cur), ctx)                                   # the existing ancestor must be a safe place
    p.mkdir(parents=True)
    jid = _journal(ctx, "mkdir", {"path": str(p), "created": created}, target=p)
    return ToolResult(summary=f"created folder {_pretty(p)}", episode=f"Created folder {_pretty(p)}",
                      data={"path": str(p), "journalId": jid,
                            "card": _card(f"New folder {p.name}", _pretty(p), "folder", jid),
                            "spoken": f"Created the {p.name} folder."})


def trash_preview(paths: list[Path]) -> dict:
    """What a trash request would remove: up to 20 items and the total size (also used for approval text)."""
    items, total, files = [], 0, 0
    for p in paths:
        size, n, _ = _tree_size(p, max_files=20000)
        total += size
        files += n
        if len(items) < TRASH_PREVIEW:
            items.append({"name": p.name, "path": str(p), "type": "folder" if p.is_dir() else "file",
                          "size": size, "sizeText": _size(size)})
    return {"items": items, "count": len(paths), "files": files, "totalBytes": total, "totalText": _size(total),
            "more": max(0, len(paths) - TRASH_PREVIEW), "folders": sum(1 for p in paths if p.is_dir())}


def is_bulk(paths: list[Path]) -> bool:
    return len(paths) > TRASH_BULK_ITEMS or any(p.is_dir() for p in paths)


def _trash_paths(args, ctx: ToolContext) -> list[Path]:
    raw = list(args.get("paths") or []) + ([args["path"]] if args.get("path") else [])
    if not raw:
        raise ToolError("which files should I move to the Recycle Bin?")
    out: list[Path] = []
    for r in raw:
        p = resolve(r, ctx)
        if _is_protected(p):
            raise ToolError(f"I won't put your {p.name} folder in the Recycle Bin")
        if p not in out:
            out.append(p)
    return out


def _known_folders() -> list[Path]:
    out = []
    for n in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos", "OneDrive"):
        out.extend(_candidates(n) if n != "OneDrive" else [home() / "OneDrive"])
    return out


def _trash_sync(args, ctx: ToolContext, *, bulk_ok: bool) -> ToolResult:
    paths = _trash_paths(args, ctx)
    if is_bulk(paths) and not bulk_ok:
        why = "a folder" if any(p.is_dir() for p in paths) else f"{len(paths)} items"
        raise ToolError(f"that's {why}, so it needs a typed or tapped confirmation — use files.trash_bulk")
    preview = trash_preview(paths)
    try:
        file_journal.recycle([str(p) for p in paths])
    except file_journal.RecycleError as e:
        raise ToolError(str(e)) from e
    gone = [p for p in paths if not p.exists()]
    if not gone:
        raise ToolError("Windows didn't move anything to the Recycle Bin")
    jid = _journal(ctx, "trash", {"paths": [str(p) for p in gone], "totalBytes": preview["totalBytes"]},
                   reversible=False)
    n = len(gone)
    names = ", ".join(i["name"] for i in preview["items"][:3]) + (f" and {n - 3} more" if n > 3 else "")
    return ToolResult(summary=f"moved {n} item{'s' if n != 1 else ''} ({preview['totalText']}) to the Recycle Bin",
                      episode=f"Sent to the Recycle Bin: {names}",
                      data={"trashed": [str(p) for p in gone], "preview": preview, "journalId": jid,
                            "card": {**_card(f"Recycle Bin: {n} item{'s' if n != 1 else ''}",
                                             f"{names} · {preview['totalText']}", "trash", jid, undoable=False),
                                     "items": preview["items"]},
                            "spoken": f"Moved {names if n <= 3 else f'{n} items'} to the Recycle Bin. "
                                      "You can restore them from there."})


@tool("files.trash")
async def files_trash(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_trash_sync, args, ctx, bulk_ok=False)


@tool("files.trash_bulk")
async def files_trash_bulk(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_trash_sync, args, ctx, bulk_ok=True)


@tool("files.undo")
async def files_undo(args, ctx: ToolContext) -> ToolResult:
    # tier 1: only undoes a change whose target still looks exactly as ARIA left it. Undoing over the user's later
    # edits (force) is files.undo_force, tier 2, so it always goes through the user's confirmation.
    return await _undo(args, ctx, force=False)


@tool("files.undo_force")
async def files_undo_force(args, ctx: ToolContext) -> ToolResult:
    return await _undo(args, ctx, force=True)


async def _undo(args, ctx: ToolContext, *, force: bool) -> ToolResult:
    res = await asyncio.to_thread(file_journal.undo, args.get("journal_id") or None, ctx.user_id, ctx.session_id,
                                  force=force)
    status = res.get("status")
    if status == "needs_confirmation" or (status == "not_reversible" and not force and "undo anyway" in
                                          (res.get("message") or "")):
        res = {**res, "next": "files.undo_force"}
    if status in ("nothing", "failed", "already_undone"):
        raise ToolError(res.get("message") or "I couldn't undo that")
    data = {**res, "spoken": res.get("message")}
    if status == "undone":
        data["card"] = {"kind": "action", "title": "Undone", "detail": res.get("message", ""), "icon": "undo"}
        return ToolResult(summary=f"undid the last file change ({res.get('op')})", episode=res.get("message"), data=data)
    return ToolResult(summary=res.get("message") or status, data=data)
