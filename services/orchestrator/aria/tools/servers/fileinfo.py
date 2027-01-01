"""Understanding files on this computer: read any everyday format, and find where the disk space went.

- files.inspect — "summarise the PDF in my Downloads", "what's in budget.xlsx", "look at screenshot.png". Text comes
  from knowledge/extract.py (PDF, Word, Excel, CSV, PowerPoint, JSON, HTML, plain text) and is handed to the model
  as untrusted DATA. Images aren't read here: the result carries ``data.attachment`` so the turn can pass the
  picture to the vision model. Long documents (> 40k characters) are also indexed into the user's PRIVATE corpus
  so follow-up questions can use documents.search with page/sheet/slide citations.
- files.stats — "what's taking up space", "biggest files in Downloads", "how full is my disk", "how big is this
  folder". Read-only, time-boxed walks that skip protected folders; the answer includes a bar chart spec.

Every path goes through localfs.resolve / localfs._blocked, so the same safe roots and secret deny-list apply."""
from __future__ import annotations

import asyncio
import heapq
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ...knowledge import extract as extractor
from ...security.guardrails import wrap_external
from .base import ToolContext, ToolError, ToolResult, tool
from .localfs import _DENY_NAMES, _DENY_PARTS, _blocked, _pretty, _size, resolve

MAX_FILE_BYTES = 60 * 1024 * 1024      # don't pull anything bigger into memory
IMAGE_VISION_MAX = 5 * 1024 * 1024     # what the turn loop's image hook forwards to the vision model
DEFAULT_CHARS = 4_500                  # the turn loop currently truncates a tool result at ~6000 characters
MAX_CHARS = 40_000
INGEST_OVER = 40_000                   # longer documents are indexed for retrieval
WALK_SECONDS = 6.0
USAGE_TTL = 600.0
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", ".cache", ".tox", "$recycle.bin",
              "system volume information"}
_USAGE_CACHE: dict[str, tuple[float, dict]] = {}
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
         ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff", ".heic": "image/heic"}
_KIND_WORD = {"pdf": "PDF", "docx": "Word document", "sheet": "spreadsheet", "slides": "slide deck", "json": "JSON file",
              "html": "web page", "text": "text file", "image": "image"}


def _private_corpus(user_id: str) -> str:
    return "private_" + re.sub(r"[^a-z0-9]", "", user_id.lower())[:20]


def _ingest_private(p: Path, text: str, ctx: ToolContext) -> dict:
    """Index a long document into the caller's private corpus (ACL user:<id>) — same corpus as chat uploads."""
    from ...config import get_settings
    from ...knowledge.uploads import ingest_upload, save_markdown

    corpus = _private_corpus(ctx.user_id)
    path = save_markdown(get_settings().corpus_dir, filename=p.name, body=text, corpus=corpus,
                         acl=[f"user:{ctx.user_id}"], owner=ctx.user_name)
    doc_id, chunks, _ = ingest_upload(path, corpus, p.name)
    return {"docId": doc_id, "corpus": corpus, "chunks": chunks}


def _locator_hint(kind: str) -> str:
    return {"pdf": "[p.N] marks page N", "sheet": "each sheet shows its header and first rows",
            "slides": "each slide is headed 'Slide N'"}.get(kind, "")


# ----------------------------------------------------------------------------------------------- files.inspect
@tool("files.inspect")
async def files_inspect(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx)
    if p.is_dir():
        raise ToolError(f"{p.name} is a folder — I can list it or tell you how big it is instead")
    size = p.stat().st_size
    ext = p.suffix.lower()
    if ext in extractor.IMAGE_EXT:
        mime = _MIME.get(ext, "image/" + ext.lstrip("."))
        data: dict[str, Any] = {"path": str(p), "display": _pretty(p), "kind": "image", "size": size,
                                "sizeText": _size(size), "tainted": ["file:" + str(p)]}
        if size > IMAGE_VISION_MAX:
            data["spoken"] = (f"{p.name} is {_size(size)}, too large for me to look at "
                              f"(the limit is {IMAGE_VISION_MAX // (1024 * 1024)} MB).")
            return ToolResult(summary=f"{_pretty(p)} is an image too large to view ({_size(size)})", data=data)
        data["attachment"] = {"kind": "image", "path": str(p), "name": p.name, "mime": mime}
        data["spoken"] = f"Let me take a look at {p.name}."
        return ToolResult(summary=f"image {_pretty(p)} ({_size(size)}) attached for vision", data=data)
    if size > MAX_FILE_BYTES:
        raise ToolError(f"{p.name} is {_size(size)} — too big for me to read in one go")
    try:
        out = await asyncio.to_thread(extractor.extract, p)
    except extractor.ExtractError as e:
        raise ToolError(str(e)) from e
    except PermissionError as e:
        raise ToolError(f"Windows didn't let me read {p.name}") from e
    text = out["text"] or ""
    kind = out["kind"]
    limit = max(500, min(int(args.get("max_chars") or DEFAULT_CHARS), MAX_CHARS))
    offset = max(0, min(int(args.get("offset") or 0), len(text)))
    shown = text[offset: offset + limit]
    end = offset + len(shown)
    word = _KIND_WORD.get(kind, "file")
    # content first: the turn loop truncates long tool results from the end
    data = {"content": wrap_external("file", "file:" + str(p), shown), "kind": kind, "chars": len(text),
            "range": [offset, end], "truncated": end < len(text) or offset > 0,
            **({"nextOffset": end} if end < len(text) else {}),
            "path": str(p), "display": _pretty(p), "size": size, "sizeText": _size(size),
            "meta": {k: v for k, v in out.get("meta", {}).items() if k != "titles"},
            "tainted": ["file:" + str(p)]}
    for k in ("pages", "sheets", "slides"):
        if k in out:
            data[k] = out[k]
    if hint := _locator_hint(kind):
        data["locators"] = hint
    if not text.strip():
        data["note"] = ("no selectable text — it may be a scanned document" if kind == "pdf"
                        else "the file has no readable text")
    if len(text) > INGEST_OVER:
        try:
            data["ingested"] = await asyncio.to_thread(_ingest_private, p, text, ctx)
            data["note"] = (f"Characters {offset:,}–{end:,} of {len(text):,} are shown. The full document is "
                            "indexed privately — use documents.search for specific parts (answers cite the page, "
                            "sheet range or slide), or call again with offset=nextOffset to keep reading.")
        except Exception as e:                          # retrieval is a bonus; the preview still answers
            data["note"] = (f"Characters {offset:,}–{end:,} of {len(text):,} are shown (indexing failed: {e}); "
                            "call again with offset=nextOffset to keep reading.")
    elif data["truncated"]:
        data["note"] = (f"Characters {offset:,}–{end:,} of {len(text):,} are shown"
                        + ("; call again with offset=nextOffset to keep reading." if end < len(text) else "."))
    extent = (f", {out['pages']} pages" if "pages" in out else f", {out['slides']} slides" if "slides" in out
              else f", {len(out['sheets'])} sheet(s)" if "sheets" in out else "")
    return ToolResult(summary=f"read {word} {_pretty(p)} ({_size(size)}{extent})",
                      data=data | {"spoken": f"I've read {p.name}."})


# ----------------------------------------------------------------------------------------------- files.stats
def _skip_dir(entry: os.DirEntry) -> bool:
    low = entry.name.lower()
    if low in _SKIP_DIRS or low in _DENY_PARTS:
        return True
    try:
        return _blocked(Path(entry.path)) is not None
    except (OSError, ValueError):
        return True


def _walk(base: Path, deadline: float, on_file) -> tuple[int, bool]:
    """Iterative scandir walk; never follows links, skips protected and unreadable folders. → (files, timed_out)."""
    stack, n = [base], 0
    while stack:
        if time.monotonic() > deadline:
            return n, True
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if not _skip_dir(e):
                                stack.append(Path(e.path))
                        elif e.is_file(follow_symlinks=False):
                            if _DENY_NAMES.match(e.name):
                                continue
                            n += 1
                            on_file(e)
                    except OSError:
                        continue
        except (PermissionError, FileNotFoundError, NotADirectoryError, OSError):
            continue
    return n, False


def _largest(base: Path, top: int, seconds: float = WALK_SECONDS) -> dict:
    heap: list[tuple[int, str]] = []

    def on_file(e: os.DirEntry) -> None:
        sz = e.stat(follow_symlinks=False).st_size
        if len(heap) < top:
            heapq.heappush(heap, (sz, e.path))
        elif sz > heap[0][0]:
            heapq.heapreplace(heap, (sz, e.path))

    scanned, timed_out = _walk(base, time.monotonic() + seconds, on_file)
    items = []
    for sz, path in sorted(heap, reverse=True):
        q = Path(path)
        try:
            mod = datetime.fromtimestamp(q.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            mod = ""
        items.append({"name": q.name, "path": path, "display": _pretty(q), "size": sz, "sizeText": _size(sz),
                      "modified": mod})
    return {"items": items, "scanned": scanned, "timedOut": timed_out}


def _tree_size(base: Path, deadline: float) -> tuple[int, int, bool]:
    total = [0]

    def on_file(e: os.DirEntry) -> None:
        total[0] += e.stat(follow_symlinks=False).st_size

    n, timed_out = _walk(base, deadline, on_file)
    return total[0], n, timed_out


def _usage(base: Path, seconds: float = WALK_SECONDS) -> dict:
    key = str(base).lower()
    hit = _USAGE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < USAGE_TTL:
        return hit[1] | {"cached": True}
    du = shutil.disk_usage(base)
    deadline = time.monotonic() + seconds
    folders, loose, timed_out = [], 0, False
    try:
        entries = sorted(os.scandir(base), key=lambda e: e.name.lower())
    except OSError as e:
        raise ToolError(f"I couldn't read {base.name}: {e}") from e
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False):
                if _skip_dir(e):
                    continue
                if time.monotonic() > deadline:
                    timed_out = True
                    folders.append({"name": e.name, "path": e.path, "size": None, "sizeText": "not measured"})
                    continue
                sz, files, partial = _tree_size(Path(e.path), deadline)
                timed_out |= partial
                folders.append({"name": e.name, "path": e.path, "size": sz, "sizeText": _size(sz), "files": files,
                                **({"partial": True} if partial else {})})
            elif e.is_file(follow_symlinks=False) and not _DENY_NAMES.match(e.name):
                loose += e.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    folders.sort(key=lambda f: f["size"] or -1, reverse=True)
    out = {"disk": {"total": du.total, "used": du.used, "free": du.free, "usedPct": round(du.used / du.total * 100, 1)
                    if du.total else 0, "totalText": _size(du.total), "freeText": _size(du.free)},
           "folders": folders, "looseFiles": loose, "looseFilesText": _size(loose), "timedOut": timed_out}
    _USAGE_CACHE[key] = (time.monotonic(), out)
    return out


def _chart(title: str, rows: list[tuple[str, int]]) -> dict | None:
    rows = [(k, v) for k, v in rows if v and v > 0]
    if not rows:
        return None
    total = sum(v for _, v in rows) or 1
    return {"type": "bar-horizontal", "title": title, "x": "MB", "y": "name",
            "data": [{"key": k[:60], "count": round(v / (1024 * 1024), 1), "share": round(v / total, 3)}
                     for k, v in rows]}


def _info(p: Path) -> dict:
    st = p.stat()
    out: dict[str, Any] = {"name": p.name or str(p), "path": str(p), "display": _pretty(p),
                           "type": "folder" if p.is_dir() else "file",
                           "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                           "created": datetime.fromtimestamp(st.st_ctime).strftime("%Y-%m-%d %H:%M")}
    if p.is_dir():
        sz, files, partial = _tree_size(p, time.monotonic() + WALK_SECONDS)
        out |= {"size": sz, "sizeText": _size(sz), "files": files, **({"partial": True} if partial else {})}
    else:
        out |= {"size": st.st_size, "sizeText": _size(st.st_size), "extension": p.suffix.lower()}
    return out


@tool("files.stats")
async def files_stats(args, ctx: ToolContext) -> ToolResult:
    mode = (args.get("mode") or "largest").lower()
    p = resolve(args.get("path") or "~", ctx)
    if mode == "info":
        info = await asyncio.to_thread(_info, p)
        partial = " (still counting when I stopped)" if info.get("partial") else ""
        spoken = (f"{info['name']} is {info['sizeText']}{partial}" +
                  (f" across {info['files']:,} files." if info["type"] == "folder" else
                   f", last changed {info['modified']}."))
        return ToolResult(summary=f"{_pretty(p)}: {info['sizeText']}", data={"mode": "info", **info, "spoken": spoken})
    if not p.is_dir():
        raise ToolError(f"{p.name} is a file — ask for its info instead")
    if mode == "largest":
        top = max(1, min(int(args.get("top") or 10), 50))
        res = await asyncio.to_thread(_largest, p, top)
        items = res["items"]
        chart = _chart(f"Largest files in {_pretty(p)}", [(i["name"], i["size"]) for i in items])
        if items:
            first = items[0]
            spoken = f"The biggest is {first['name']} at {first['sizeText']}."
        else:
            spoken = "I didn't find any files there."
        if res["timedOut"]:
            spoken += " That's from a partial scan — the folder is large."
        return ToolResult(summary=f"top {len(items)} of {res['scanned']:,} files in {_pretty(p)}"
                                  + (" (partial scan)" if res["timedOut"] else ""),
                          data={"mode": "largest", "folder": str(p), "display": _pretty(p), **res, "chart": chart,
                                "spoken": spoken})
    if mode == "usage":
        res = await asyncio.to_thread(_usage, p)
        d = res["disk"]
        measured = [f for f in res["folders"] if f.get("size")]
        chart = _chart(f"Space used in {_pretty(p)}", [(f["name"], f["size"]) for f in measured[:12]])
        spoken = f"The drive is {d['usedPct']:.0f}% full with {d['freeText']} free."
        if measured:
            spoken += f" In {p.name or 'this folder'}, {measured[0]['name']} is the biggest at {measured[0]['sizeText']}."
        return ToolResult(summary=f"disk {d['usedPct']}% used, {d['freeText']} free; {len(res['folders'])} folders "
                                  f"measured in {_pretty(p)}",
                          data={"mode": "usage", "folder": str(p), "display": _pretty(p), **res, "chart": chart,
                                "spoken": spoken})
    raise ToolError("mode must be largest, usage or info")
