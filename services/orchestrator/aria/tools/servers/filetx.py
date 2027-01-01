"""File transforms on this computer: conversions, folder tidy-up (plan → approve → apply → undo) and archives.

"Make this photo smaller", "convert data.csv to json", "only the rows where city is Pune", "tidy my desktop",
"unzip the download", "zip these up". Safety rules:

- Every path goes through localfs.resolve (allowed roots only, secrets and system folders refused).
- Outputs are written beside the source and NEVER overwrite: a taken name gets a -2, -3 … suffix.
- Conversions use a fixed allow-list of operations (no free-form commands, nothing reaches a shell).
- Organising is two steps: a read-only plan (tier 0) the user sees as a card, then an apply (tier 2, the user
  approves) that moves files as one journaled batch; folders.undo_organize moves that batch back.
- Archive extraction validates every member before writing anything: absolute paths, drive letters, '..' parts,
  links and device entries are refused, each member must land inside the destination, and member count and total
  unpacked size are capped (zip-bomb guard, enforced on the bytes actually written too).
- Each operation is journaled: through aria.tools.file_journal.record when that module exists, and always in this
  module's own JSON journal under the data folder (the organize undo reads it)."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import shutil
import tarfile
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from .base import ToolContext, ToolError, ToolResult, tool
from .localfs import _blocked, resolve

# ------------------------------------------------------------------------------------------------ limits & paths
MAX_INPUT_BYTES = 200 * 1024 * 1024         # biggest source file a conversion will read
MAX_TABLE_ROWS = 200_000
MAX_IMAGE_PIXELS = 80_000_000
MAX_ARCHIVE_MEMBERS = 5_000
MAX_ARCHIVE_TOTAL = 2 * 1024 * 1024 * 1024  # 2 GB unpacked / packed
MAX_RATIO = 200                             # unpacked:packed per zip member (bomb guard)
MAX_ORGANIZE_FILES = 2_000
RECENT_SECONDS = 600                        # files touched in the last 10 minutes are left alone
PLAN_TTL_SECONDS = 3600

JOURNAL_DIR: Path | None = None             # tests override; None → $ARIA_DATA_DIR or <service>/data
_SERVICE_ROOT = Path(__file__).resolve().parents[3]
_LOCK = threading.Lock()
_PLAN_LOCK = threading.Lock()
PLANS: dict[str, dict[str, Any]] = {}


def _data_dir() -> Path:
    if JOURNAL_DIR is not None:
        p = Path(JOURNAL_DIR)
    else:
        env = os.environ.get("ARIA_DATA_DIR")
        p = Path(env) if env else _SERVICE_ROOT / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _journal_file() -> Path:
    return _data_dir() / "file-transform-journal.json"


def _load_journal() -> list[dict[str, Any]]:
    f = _journal_file()
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_journal(entries: list[dict[str, Any]]) -> None:
    f = _journal_file()
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries[-500:], ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


def _journal(kind: str, ctx: ToolContext, **entry: Any) -> str:
    """Record one operation; returns its journal id. The shared file journal (file-ops-undo) is best effort."""
    jid = entry.pop("id", None) or uuid.uuid4().hex[:12]
    rec = {"id": jid, "kind": kind, "user": ctx.user_id, "session": ctx.session_id,
           "at": datetime.now().isoformat(timespec="seconds"), **entry}
    with _LOCK:
        items = _load_journal()
        items.append(rec)
        _save_journal(items)
    created = (entry.get("undo") or {}).get("paths") if isinstance(entry.get("undo"), dict) else None
    if created:                                              # "undo that" (files.undo) can remove what we made
        try:
            from .. import file_journal
            for path in created:
                file_journal.record(ctx.user_id, ctx.session_id, "create",
                                    {"path": path, "existed": False, "after": file_journal.fingerprint(path),
                                     "source_op": kind})
        except Exception:                                    # the shared journal is best effort
            pass
    return jid


def _update_journal(jid: str, **changes: Any) -> None:
    with _LOCK:
        items = _load_journal()
        for it in items:
            if it.get("id") == jid:
                it.update(changes)
        _save_journal(items)


# ------------------------------------------------------------------------------------------------ helpers
def _pretty(p: Path) -> str:
    try:
        from .localfs import _pretty as lp
        return lp(p)
    except Exception:
        return str(p)


def _size(n: int | None) -> str:
    if n is None:
        return ""
    v = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{n} B"


def _unique(p: Path) -> Path:
    """p itself when free, else p-2, p-3 … (outputs never overwrite anything)."""
    if not p.exists():
        return p
    stem, suffix = (p.name, "") if p.is_dir() or not p.suffix else (p.stem, p.suffix)
    for i in range(2, 10_000):
        cand = p.with_name(f"{stem}-{i}{suffix}")
        if not cand.exists():
            return cand
    raise ToolError("too many files with that name already")


def _safe_out(p: Path) -> Path:
    """Re-check an output path against the same safety rules, then pick a free name."""
    why = _blocked(p)
    if why:
        raise ToolError(why)
    return _unique(p)


def _source(raw: str, ctx: ToolContext) -> Path:
    p = resolve(raw, ctx)
    if p.is_dir():
        raise ToolError(f"{p.name} is a folder — I need a file for that")
    if p.stat().st_size > MAX_INPUT_BYTES:
        raise ToolError(f"{p.name} is too big for me to convert ({_size(p.stat().st_size)})")
    return p


def _out_path(src: Path, op: str, ext: str) -> Path:
    tag = op.split(".", 1)[1].replace("_", "-")
    return _safe_out(src.with_name(f"{src.stem}-{tag}.{ext.lstrip('.')}"))


# ------------------------------------------------------------------------------------------------ images
_IMG_FORMATS = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG", "webp": "WEBP", "bmp": "BMP", "gif": "GIF",
                "tif": "TIFF", "tiff": "TIFF", "ico": "ICO"}


def _pil():
    try:
        from PIL import Image, ImageOps
    except ImportError as e:
        raise ToolError("image tools aren't installed here (Pillow is missing)") from e
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    return Image, ImageOps


def _open_image(src: Path):
    Image, ImageOps = _pil()
    try:
        img = Image.open(src)
        img.load()
    except Exception as e:
        raise ToolError(f"I couldn't read {src.name} as an image") from e
    try:
        img = ImageOps.exif_transpose(img)                  # keep the visible orientation once EXIF is gone
    except Exception:
        pass
    return img


def _save_image(img, out: Path, fmt: str, quality: int | None = None) -> None:
    """Save without metadata: the pixels are copied into a fresh image so EXIF/GPS/comments never carry over."""
    if fmt in ("JPEG", "BMP") and img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif fmt == "WEBP" and img.mode not in ("RGB", "RGBA", "L"):
        img = img.convert("RGBA")
    clean = img.copy()
    clean.info = {}                                          # drops exif / xmp / icc / comments
    if hasattr(clean, "_exif"):
        clean._exif = None  # type: ignore[attr-defined]
    kw: dict[str, Any] = {"exif": b""} if fmt in ("JPEG", "WEBP", "PNG") else {}
    if fmt in ("JPEG", "WEBP"):
        kw["quality"] = int(quality or 85)
        kw["optimize"] = fmt == "JPEG"
    elif fmt == "PNG":
        kw["optimize"] = True
    clean.save(out, format=fmt, **kw)


def _image_resize(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    img = _open_image(src)
    w0, h0 = img.size
    width, height, scale = p.get("width"), p.get("height"), p.get("scale")
    if scale:
        s = float(scale)
        if not 0.01 <= s <= 10:
            raise ToolError("scale should be between 0.01 and 10")
        w, h = round(w0 * s), round(h0 * s)
    elif width and height:
        w, h = int(width), int(height)
    elif width:
        w = int(width)
        h = round(h0 * w / w0)
    elif height:
        h = int(height)
        w = round(w0 * h / h0)
    else:
        raise ToolError("tell me the new width, height or a scale")
    if not (1 <= w <= 20_000 and 1 <= h <= 20_000):
        raise ToolError("that size is out of range")
    Image, _ = _pil()
    out_img = img.resize((max(1, w), max(1, h)), Image.LANCZOS)
    ext = src.suffix.lower().lstrip(".")
    fmt = _IMG_FORMATS.get(ext, "PNG")
    out = _out_path(src, "image.resize", ext if ext in _IMG_FORMATS else "png")
    _save_image(out_img, out, fmt, p.get("quality"))
    return out, {"from": [w0, h0], "to": [w, h]}


def _image_convert(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    to = str(p.get("to") or "").lower().lstrip(".")
    if to not in _IMG_FORMATS:
        raise ToolError(f"I can convert images to {', '.join(sorted(set(_IMG_FORMATS)))}")
    img = _open_image(src)
    out = _out_path(src, "image.convert", to)
    _save_image(img, out, _IMG_FORMATS[to], p.get("quality"))
    return out, {"format": to}


def _image_compress(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    img = _open_image(src)
    quality = int(p.get("quality") or 70)
    if not 5 <= quality <= 95:
        raise ToolError("quality should be between 5 and 95")
    ext = src.suffix.lower().lstrip(".")
    to = str(p.get("to") or ("webp" if ext == "webp" else "jpg")).lower()
    if to not in ("jpg", "jpeg", "webp", "png"):
        raise ToolError("compressed images can be jpg, webp or png")
    max_side = p.get("max_side")
    if max_side:
        Image, _ = _pil()
        img = img.copy()
        img.thumbnail((int(max_side), int(max_side)), Image.LANCZOS)
    out = _out_path(src, "image.compress", to)
    _save_image(img, out, _IMG_FORMATS[to], quality)
    return out, {"quality": quality, "format": to}


# ------------------------------------------------------------------------------------------------ tables
_TABLE_EXT = {"csv", "tsv", "json", "xlsx"}


def _cell(v: Any) -> Any:
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return "" if v is None else v


def _read_table(src: Path) -> tuple[list[str], list[dict[str, Any]]]:
    ext = src.suffix.lower().lstrip(".")
    if ext in ("csv", "tsv", "txt"):
        text = src.read_text(encoding="utf-8-sig", errors="replace")
        delim = "\t" if ext == "tsv" else ","
        if ext != "tsv":
            try:
                delim = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
            except csv.Error:
                delim = ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        rows = []
        for i, r in enumerate(reader):
            if i >= MAX_TABLE_ROWS:
                raise ToolError(f"that table has more than {MAX_TABLE_ROWS:,} rows")
            rows.append({k: v for k, v in r.items() if k is not None})
        return list(reader.fieldnames or []), rows
    if ext == "json":
        try:
            data = json.loads(src.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise ToolError(f"{src.name} isn't valid JSON") from e
        return _records(data)
    if ext == "xlsx":
        try:
            import openpyxl  # type: ignore
        except ImportError as e:
            raise ToolError("reading Excel files needs openpyxl, which isn't installed here") from e
        wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        header = [str(h) if h is not None else f"column{i + 1}" for i, h in enumerate(next(it, []) or [])]
        rows = []
        for i, r in enumerate(it):
            if i >= MAX_TABLE_ROWS:
                raise ToolError(f"that sheet has more than {MAX_TABLE_ROWS:,} rows")
            rows.append({header[j]: v for j, v in enumerate(r) if j < len(header)})
        wb.close()
        return header, rows
    raise ToolError(f"I can work with csv, tsv, json and xlsx tables, not .{ext}")


def _records(data: Any) -> tuple[list[str], list[dict[str, Any]]]:
    """JSON → rows: a list of objects, or an object holding one such list."""
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        data = lists[0] if len(lists) == 1 else [data]
    if not isinstance(data, list):
        raise ToolError("that JSON isn't a list of records")
    if len(data) > MAX_TABLE_ROWS:
        raise ToolError(f"that JSON has more than {MAX_TABLE_ROWS:,} records")
    header: list[str] = []
    rows = []
    for item in data:
        row = item if isinstance(item, dict) else {"value": item}
        for k in row:
            if k not in header:
                header.append(str(k))
        rows.append({str(k): v for k, v in row.items()})
    return header, rows


def _write_table(out: Path, header: list[str], rows: list[dict[str, Any]]) -> None:
    ext = out.suffix.lower().lstrip(".")
    if ext in ("csv", "tsv"):
        with open(out, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=header, delimiter="\t" if ext == "tsv" else ",", extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({k: _cell(r.get(k)) for k in header})
    elif ext == "json":
        out.write_text(json.dumps([{k: r.get(k) for k in header} for r in rows], ensure_ascii=False, indent=2,
                                  default=str), encoding="utf-8")
    elif ext == "xlsx":
        try:
            import openpyxl  # type: ignore
        except ImportError as e:
            raise ToolError("writing Excel files needs openpyxl, which isn't installed here") from e
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(header)
        for r in rows:
            ws.append([_cell(r.get(k)) for k in header])
        wb.save(out)
    else:
        raise ToolError(f"I can write csv, tsv, json or xlsx, not .{ext}")


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def _matches(cell: Any, operator: str, value: Any) -> bool:
    if operator == "eq":
        a, b = _num(cell), _num(value)
        if a is not None and b is not None:
            return a == b
        return str(_cell(cell)).strip().lower() == str(value).strip().lower()
    if operator == "contains":
        return str(value).lower() in str(_cell(cell)).lower()
    a, b = _num(cell), _num(value)
    if a is None or b is None:
        if cell in (None, ""):
            return False
        a, b = str(cell).lower(), str(value).lower()  # type: ignore[assignment]
    return a > b if operator == "gt" else a < b  # type: ignore[operator]


def _column(header: list[str], name: Any) -> str:
    want = str(name or "").strip()
    if not want:
        raise ToolError("which column?")
    for h in header:
        if h == want:
            return h
    for h in header:
        if h.lower() == want.lower():
            return h
    raise ToolError(f"there's no column called “{want}” (columns: {', '.join(header[:12])})")


def _table_convert(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    to = str(p.get("to") or "").lower().lstrip(".")
    if to not in _TABLE_EXT:
        raise ToolError("tables convert to csv, tsv, json or xlsx")
    if to == src.suffix.lower().lstrip("."):
        raise ToolError(f"{src.name} is already .{to}")
    header, rows = _read_table(src)
    out = _out_path(src, "table.convert", to)
    _write_table(out, header, rows)
    return out, {"rows": len(rows), "columns": len(header), "format": to}


def _table_filter(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    header, rows = _read_table(src)
    col = _column(header, p.get("column"))
    operator = str(p.get("operator") or "eq").lower()
    if operator not in ("eq", "contains", "gt", "lt"):
        raise ToolError("filters can be eq, contains, gt or lt")
    if "value" not in p:
        raise ToolError("filter by what value?")
    kept = [r for r in rows if _matches(r.get(col), operator, p["value"])]
    ext = src.suffix.lower().lstrip(".")
    out = _out_path(src, "table.filter", ext if ext in _TABLE_EXT else "csv")
    _write_table(out, header, kept)
    return out, {"rows_in": len(rows), "rows_out": len(kept), "column": col, "operator": operator}


def _table_sort(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    header, rows = _read_table(src)
    col = _column(header, p.get("by") or p.get("column"))
    desc = bool(p.get("descending"))
    nums = [r for r in rows if _num(r.get(col)) is not None]
    numeric = rows and len(nums) == len([r for r in rows if r.get(col) not in (None, "")])

    def key(r: dict[str, Any]):
        v = r.get(col)
        blank = v in (None, "")
        if numeric:
            return (blank, _num(v) or 0.0)
        return (blank, str(_cell(v)).lower())

    blanks = [r for r in rows if r.get(col) in (None, "")]
    filled = sorted([r for r in rows if r.get(col) not in (None, "")], key=key, reverse=desc)
    ordered = filled + blanks                                 # empty cells always go last
    ext = src.suffix.lower().lstrip(".")
    out = _out_path(src, "table.sort", ext if ext in _TABLE_EXT else "csv")
    _write_table(out, header, ordered)
    return out, {"rows": len(rows), "by": col, "descending": desc, "numeric": bool(numeric)}


# ------------------------------------------------------------------------------------------------ json & pdf
def _json_format(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    try:
        data = json.loads(src.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise ToolError(f"{src.name} isn't valid JSON") from e
    indent = int(p.get("indent", 2))
    if p.get("minify"):
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=bool(p.get("sort_keys")))
    else:
        text = json.dumps(data, ensure_ascii=False, indent=max(0, min(indent, 8)), sort_keys=bool(p.get("sort_keys")))
    out = _out_path(src, "json.format", "json")
    out.write_text(text + "\n", encoding="utf-8")
    return out, {"minified": bool(p.get("minify"))}


def _json_to_csv(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    try:
        data = json.loads(src.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise ToolError(f"{src.name} isn't valid JSON") from e
    header, rows = _records(data)
    out = _out_path(src, "json.to_csv", "csv")
    _write_table(out, header, rows)
    return out, {"rows": len(rows), "columns": len(header)}


def _fitz():
    try:
        import fitz  # type: ignore  # pymupdf
    except ImportError as e:
        raise ToolError("PDF tools aren't installed here (pymupdf is missing)") from e
    return fitz


def _pdf_pages(src: Path) -> list[str]:
    fitz = _fitz()
    try:
        doc = fitz.open(str(src))
    except Exception as e:
        raise ToolError(f"I couldn't open {src.name} as a PDF") from e
    try:
        if doc.needs_pass:
            raise ToolError(f"{src.name} is password-protected")
        return [page.get_text("text") for page in doc]
    finally:
        doc.close()


def _pdf_to_text(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    pages = _pdf_pages(src)
    text = "\n\n".join(f"--- page {i + 1} ---\n{t.strip()}" for i, t in enumerate(pages))
    out = _out_path(src, "pdf.to_text", "txt")
    out.write_text(text, encoding="utf-8")
    return out, {"pages": len(pages), "chars": len(text),
                 "note": "" if text.strip(" -\n0123456789page") else "no selectable text — it may be a scan"}


def _pdf_to_docx(src: Path, p: dict[str, Any]) -> tuple[Path, dict]:
    try:
        import docx  # type: ignore  # python-docx
    except ImportError as e:
        raise ToolError("PDF to Word needs python-docx, which isn't installed here — I can make a text file instead "
                        "(pdf.to_text)") from e
    pages = _pdf_pages(src)
    d = docx.Document()
    for i, t in enumerate(pages):
        for para in re.split(r"\n\s*\n", t.strip()):
            if para.strip():
                d.add_paragraph(" ".join(para.split()))
        if i < len(pages) - 1:
            d.add_page_break()
    out = _out_path(src, "pdf.to_docx", "docx")
    d.save(str(out))
    return out, {"pages": len(pages), "note": "text only — layout and images aren't kept"}


OPERATIONS = {
    "image.resize": _image_resize, "image.convert": _image_convert, "image.compress": _image_compress,
    "table.convert": _table_convert, "table.filter": _table_filter, "table.sort": _table_sort,
    "json.format": _json_format, "json.to_csv": _json_to_csv,
    "pdf.to_text": _pdf_to_text, "pdf.to_docx": _pdf_to_docx,
}


@tool("files.convert")
async def files_convert(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_files_convert_sync, args, ctx)


def _files_convert_sync(args, ctx: ToolContext) -> ToolResult:
    op = str(args.get("op") or "").strip().lower()
    fn = OPERATIONS.get(op)
    if fn is None:
        raise ToolError(f"I can do these conversions: {', '.join(OPERATIONS)}")
    src = _source(args["path"], ctx)
    params = dict(args.get("params") or {})
    before = src.stat().st_size
    out, info = fn(src, params)
    after = out.stat().st_size if out.exists() else None
    _journal("convert", ctx, op=op, source=str(src), output=str(out), before=before, after=after,
             undo={"action": "delete_created", "paths": [str(out)]})
    change = ""
    if after is not None and before:
        pct = round((after - before) * 100 / before)
        change = f" ({'+' if pct > 0 else ''}{pct}%)"
    return ToolResult(
        summary=f"{op}: {src.name} → {out.name} ({_size(before)} → {_size(after)})",
        episode=f"Converted {_pretty(src)} with {op} into {out.name}",
        data={"op": op, "source": str(src), "output": str(out), "before_bytes": before, "after_bytes": after,
              "before": _size(before), "after": _size(after), **info,
              "card": {"kind": "action", "title": f"Made {out.name}",
                       "detail": f"{_size(before)} → {_size(after)}{change} · beside {src.name}", "icon": "file"},
              "spoken": f"Done — I saved {out.name} next to the original."})


# ------------------------------------------------------------------------------------------------ organize
CATEGORIES: dict[str, set[str]] = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".svg", ".tif", ".tiff", ".ico", ".raw"},
    "PDFs": {".pdf"},
    "Documents": {".doc", ".docx", ".odt", ".rtf", ".txt", ".md", ".pages", ".epub"},
    "Spreadsheets": {".xls", ".xlsx", ".ods", ".csv", ".tsv", ".numbers"},
    "Presentations": {".ppt", ".pptx", ".odp", ".key"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma"},
    "Video": {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm", ".m4v"},
    "Code": {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".cs", ".go", ".rs", ".html", ".css",
             ".json", ".yaml", ".yml", ".xml", ".sql", ".sh", ".ps1", ".ipynb"},
    "Installers": {".exe", ".msi", ".msix", ".appx", ".dmg", ".pkg", ".deb", ".rpm", ".apk"},
}
_SKIP_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
_FOLDER_NAME = re.compile(r"^[^<>:\"/\\|?*\x00-\x1f]{1,80}$")


def _category(p: Path) -> str:
    ext = p.suffix.lower()
    return next((c for c, exts in CATEGORIES.items() if ext in exts), "Other")


def _hidden(p: Path) -> bool:
    if p.name.startswith("."):
        return True
    try:
        attrs = getattr(p.stat(), "st_file_attributes", 0)
        return bool(attrs & 0x2)                             # FILE_ATTRIBUTE_HIDDEN on Windows
    except OSError:
        return True


def _working_folders() -> list[Path]:
    try:
        from .localfs import WORKSPACES
        return [Path(w).resolve() for w in WORKSPACES.values()]
    except Exception:
        return []


def _skip_reason(p: Path, now: float, protected: list[Path]) -> str | None:
    if p.is_symlink() or not p.is_file():
        return "folder" if p.is_dir() else "link"
    low = p.name.lower()
    if low.endswith(".lnk") or low.endswith(".url"):
        return "shortcut"
    if low in _SKIP_NAMES or _hidden(p):
        return "hidden"
    if _blocked(p):
        return "protected"
    rp = p.resolve()
    if any(rp == w or rp.is_relative_to(w) for w in protected):
        return "working folder"
    try:
        if now - p.stat().st_mtime < RECENT_SECONDS:
            return "recent"
    except OSError:
        return "unreadable"
    return None


def _target_for(p: Path, mode: str, sweep: str) -> str:
    if mode == "by_type":
        return _category(p)
    if mode == "by_month":
        return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m")
    return sweep


def _purge_plans() -> None:
    cutoff = time.time() - PLAN_TTL_SECONDS
    for k in [k for k, v in PLANS.items() if v["created"] < cutoff]:
        PLANS.pop(k, None)


@tool("folders.organize_plan")
async def organize_plan(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_organize_plan_sync, args, ctx)


def _organize_plan_sync(args, ctx: ToolContext) -> ToolResult:
    root = resolve(args.get("path") or "desktop", ctx)
    if not root.is_dir():
        raise ToolError(f"{root.name} is a file, not a folder")
    mode = str(args.get("mode") or "by_type")
    if mode not in ("by_type", "by_month", "sweep"):
        raise ToolError("I can organise by type, by month, or sweep everything into one folder")
    sweep = str(args.get("folder") or f"Sorted {datetime.now():%Y-%m-%d}").strip()
    if mode == "sweep" and (not _FOLDER_NAME.match(sweep) or sweep in (".", "..") or sweep.endswith((".", " "))):
        raise ToolError("that folder name isn't allowed")
    protected = _working_folders()
    if any(root == w or root.is_relative_to(w) for w in protected):
        raise ToolError(f"{root.name} is the folder I'm working in, so I won't rearrange it")
    now = time.time()
    moves: list[dict[str, str]] = []
    skipped: dict[str, int] = {}
    try:
        children = sorted(root.iterdir(), key=lambda x: x.name.lower())
    except PermissionError as e:
        raise ToolError(f"Windows didn't let me read {root.name}") from e
    for c in children:
        why = _skip_reason(c, now, protected)
        if why:
            if why != "folder":
                skipped[why] = skipped.get(why, 0) + 1
            continue
        target = _target_for(c, mode, sweep)
        moves.append({"src": str(c), "dst": str(root / target / c.name), "folder": target})
        if len(moves) >= MAX_ORGANIZE_FILES:
            break
    groups: dict[str, dict[str, Any]] = {}
    for m in moves:
        g = groups.setdefault(m["folder"], {"folder": m["folder"], "count": 0, "samples": []})
        g["count"] += 1
        if len(g["samples"]) < 4:
            g["samples"].append(Path(m["src"]).name)
    targets = sorted(groups.values(), key=lambda g: (-g["count"], g["folder"]))
    plan_id = "op_" + uuid.uuid4().hex[:10]
    with _PLAN_LOCK:
        _purge_plans()
        PLANS[plan_id] = {"id": plan_id, "user": ctx.user_id, "root": str(root), "mode": mode, "moves": moves,
                          "created": now}
    if not moves:
        spoken = f"{root.name} already looks tidy — nothing I'd move."
    else:
        top = ", ".join(f"{g['count']} into {g['folder']}" for g in targets[:3])
        spoken = (f"Here's the plan for {root.name}: {len(moves)} files — {top}"
                  f"{' and more' if len(targets) > 3 else ''}. Shall I go ahead?")
    return ToolResult(
        summary=f"plan {plan_id}: {len(moves)} files in {_pretty(root)} → {len(targets)} folders ({mode})",
        data={"plan_id": plan_id, "path": str(root), "mode": mode, "total": len(moves), "targets": targets,
              "skipped": skipped, "dry_run": True,
              "card": {"kind": "plan", "title": f"Tidy {root.name}", "icon": "folder",
                       "detail": f"{len(moves)} files → {len(targets)} folders",
                       "items": [{"title": g["folder"], "detail": f"{g['count']} · " + ", ".join(g["samples"])}
                                 for g in targets]},
              "spoken": spoken})


@tool("folders.organize_apply")
async def organize_apply(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_organize_apply_sync, args, ctx)


def _organize_apply_sync(args, ctx: ToolContext) -> ToolResult:
    with _PLAN_LOCK:                                         # claim the plan: two applies never both run it
        _purge_plans()
        pid = str(args.get("plan_id") or "")
        plan = PLANS.get(pid)
        if plan is None or plan["user"] != ctx.user_id:
            raise ToolError("that tidy-up plan has expired — let me make a fresh one")
        PLANS.pop(pid, None)
    root = resolve(plan["root"], ctx)
    done: list[dict[str, str]] = []
    created: list[str] = []
    skipped = 0
    for m in plan["moves"]:
        try:
            src = resolve(m["src"], ctx)
        except ToolError:
            skipped += 1
            continue
        if not src.is_file():
            skipped += 1
            continue
        folder = root / m["folder"]
        if not folder.exists():
            folder.mkdir(parents=True)
            created.append(str(folder))
        elif not folder.is_dir():
            skipped += 1
            continue
        dst = _safe_out(folder / src.name)
        try:
            shutil.move(str(src), str(dst))
        except OSError:
            skipped += 1
            continue
        done.append({"src": str(src), "dst": str(dst)})
    PLANS.pop(plan["id"], None)
    jid = _journal("organize", ctx, id="org_" + uuid.uuid4().hex[:10], plan_id=plan["id"], root=str(root),
                   mode=plan["mode"], moves=done, created_dirs=created, undone=False)
    return ToolResult(
        summary=f"moved {len(done)} files in {_pretty(root)} ({skipped} skipped) — batch {jid}",
        episode=f"Organised {_pretty(root)} ({plan['mode']}): moved {len(done)} files",
        compensation={"batch_id": jid},
        data={"batch_id": jid, "moved": len(done), "skipped": skipped, "folders_created": len(created),
              "card": {"kind": "action", "title": f"Tidied {root.name}", "icon": "folder",
                       "detail": f"{len(done)} files moved · say “undo the tidy-up” to put them back"},
              "spoken": f"Done — I moved {len(done)} files. Say undo if you want them back where they were."})


@tool("folders.undo_organize")
async def undo_organize(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_undo_organize_sync, args, ctx)


def _undo_organize_sync(args, ctx: ToolContext) -> ToolResult:
    want = args.get("batch_id")
    with _LOCK:
        items = _load_journal()
    batch = next((it for it in reversed(items)
                  if it.get("kind") == "organize" and it.get("user") == ctx.user_id and not it.get("undone")
                  and (not want or it.get("id") == want)), None)
    if batch is None:
        raise ToolError("there's no tidy-up for me to undo")
    restored, missing = 0, 0
    for m in reversed(batch.get("moves") or []):
        try:
            dst = resolve(m["dst"], ctx)
            src = resolve(m["src"], ctx, must_exist=False)
        except ToolError:
            missing += 1
            continue
        if not dst.is_file():
            missing += 1
            continue
        back = src if not src.exists() else _safe_out(src)
        try:
            back.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(back))
        except OSError:
            missing += 1
            continue
        restored += 1
    removed = 0
    for d in reversed(batch.get("created_dirs") or []):
        try:
            Path(d).rmdir()                                  # only if empty — never deletes a user's files
            removed += 1
        except OSError:
            pass
    _update_journal(batch["id"], undone=True, undone_at=datetime.now().isoformat(timespec="seconds"))
    _journal("organize_undo", ctx, batch_id=batch["id"], restored=restored, missing=missing)
    return ToolResult(
        summary=f"put back {restored} files ({missing} no longer there) from batch {batch['id']}",
        episode=f"Undid the tidy-up of {batch.get('root')}",
        data={"batch_id": batch["id"], "restored": restored, "missing": missing, "folders_removed": removed,
              "card": {"kind": "action", "title": "Tidy-up undone", "icon": "folder",
                       "detail": f"{restored} files back where they were"},
              "spoken": f"Okay — I put {restored} files back where they were."})


# ------------------------------------------------------------------------------------------------ archives
_ARCHIVE_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".tar", ".zip")


def _archive_kind(p: Path) -> str:
    low = p.name.lower()
    if low.endswith(".zip") or zipfile.is_zipfile(p):
        return "zip"
    if any(low.endswith(s) for s in _ARCHIVE_SUFFIXES):
        return "tar"
    try:
        if tarfile.is_tarfile(p):
            return "tar"
    except OSError:
        pass
    raise ToolError(f"{p.name} isn't a zip or tar archive I can open (rar and 7z aren't supported)")


def _archive_stem(p: Path) -> str:
    low = p.name.lower()
    for s in _ARCHIVE_SUFFIXES:
        if low.endswith(s):
            return p.name[: -len(s)] or "archive"
    return p.stem or "archive"


_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.[^.]*)?$", re.I)   # Windows device names


def _safe_member(name: str) -> PurePosixPath:
    """Reject anything that could escape the destination folder."""
    n = name.replace("\\", "/")
    if not n or "\x00" in n:
        raise ToolError("the archive has an entry with an empty or invalid name")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        raise ToolError(f"the archive has an absolute path ({name}) — I won't extract it")
    parts = [x for x in n.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise ToolError(f"the archive tries to write outside its folder ({name}) — I won't extract it")
    if any(re.search(r'[<>:"|?*\x00-\x1f]', x) or x != x.rstrip(". ") or _RESERVED.match(x) for x in parts):
        raise ToolError(f"the archive has a name Windows can't use ({name})")
    return PurePosixPath(*parts) if parts else PurePosixPath(".")


def _members(p: Path, kind: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if kind == "zip":
        with zipfile.ZipFile(p) as z:
            for i in z.infolist():
                mode = (i.external_attr >> 16) & 0o170000
                out.append({"name": i.filename, "size": i.file_size, "packed": i.compress_size,
                            "dir": i.is_dir(), "link": mode == 0o120000, "special": False})
                if len(out) > MAX_ARCHIVE_MEMBERS:
                    break
    else:
        with tarfile.open(p) as t:
            for m in t:
                out.append({"name": m.name, "size": m.size, "packed": m.size, "dir": m.isdir(),
                            "link": m.issym() or m.islnk(), "special": not (m.isfile() or m.isdir() or m.issym()
                                                                            or m.islnk())})
                if len(out) > MAX_ARCHIVE_MEMBERS:
                    break
    return out


def _check_archive(members: list[dict[str, Any]], dest: Path) -> int:
    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise ToolError(f"that archive has more than {MAX_ARCHIVE_MEMBERS:,} entries — too many to unpack safely")
    total = 0
    base = dest.resolve()
    for m in members:
        rel = _safe_member(m["name"])
        if m["link"] or m["special"]:
            raise ToolError(f"the archive contains a link or special file ({m['name']}) — I won't extract it")
        target = (base / Path(*rel.parts)).resolve() if rel.parts else base
        if not (target == base or target.is_relative_to(base)):
            raise ToolError(f"the archive tries to write outside its folder ({m['name']})")
        if _blocked(target):
            raise ToolError(f"the archive would write a protected file ({m['name']})")
        total += int(m["size"] or 0)
        if m["packed"] and m["size"] and m["size"] > 1_000_000 and m["size"] / max(1, m["packed"]) > MAX_RATIO:
            raise ToolError("that archive expands suspiciously (it looks like a zip bomb) — I won't unpack it")
        if total > MAX_ARCHIVE_TOTAL:
            raise ToolError(f"that archive unpacks to more than {_size(MAX_ARCHIVE_TOTAL)} — too big to unpack")
    return total


def _copy_capped(fin, fout, budget: list[int]) -> None:
    while True:
        chunk = fin.read(1024 * 1024)
        if not chunk:
            return
        budget[0] -= len(chunk)
        if budget[0] < 0:
            raise ToolError(f"that archive unpacks to more than {_size(MAX_ARCHIVE_TOTAL)} — stopped")
        fout.write(chunk)


def _extract(p: Path, kind: str, dest: Path) -> int:
    budget = [MAX_ARCHIVE_TOTAL]
    count = 0
    base = dest.resolve()
    if kind == "zip":
        with zipfile.ZipFile(p) as z:
            for i in z.infolist():
                rel = _safe_member(i.filename)
                target = base.joinpath(*rel.parts) if rel.parts else base
                if i.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(i) as fin, open(target, "xb") as fout:
                    _copy_capped(fin, fout, budget)
                count += 1
    else:
        with tarfile.open(p) as t:
            for m in t:
                rel = _safe_member(m.name)
                target = base.joinpath(*rel.parts) if rel.parts else base
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not m.isfile():
                    raise ToolError(f"the archive contains a link or special file ({m.name})")
                target.parent.mkdir(parents=True, exist_ok=True)
                fin = t.extractfile(m)
                if fin is None:
                    continue
                with fin, open(target, "xb") as fout:
                    _copy_capped(fin, fout, budget)
                count += 1
    return count


@tool("files.archive_list")
async def archive_list(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_archive_list_sync, args, ctx)


def _archive_list_sync(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx)
    if p.is_dir():
        raise ToolError(f"{p.name} is a folder, not an archive")
    kind = _archive_kind(p)
    try:
        members = _members(p, kind)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as e:
        raise ToolError(f"{p.name} looks damaged") from e
    files = [m for m in members if not m["dir"]]
    total = sum(int(m["size"] or 0) for m in files)
    items = [{"name": m["name"], "size": m["size"], "sizeText": _size(m["size"])} for m in files[:200]]
    return ToolResult(
        summary=f"{len(files)} files in {p.name} ({_size(total)} unpacked)",
        data={"path": str(p), "format": kind, "count": len(files), "unpacked_bytes": total,
              "unpacked": _size(total), "items": items, "truncated": len(files) > 200,
              "tainted": ["file:" + str(p)],
              "spoken": f"{p.name} holds {len(files)} files, about {_size(total)} once unpacked."})


@tool("files.archive")
async def archive(args, ctx: ToolContext) -> ToolResult:
    return await asyncio.to_thread(_archive_sync, args, ctx)


def _archive_sync(args, ctx: ToolContext) -> ToolResult:
    action = str(args.get("action") or "").lower()
    if action == "extract":
        return _do_extract(args, ctx)
    if action == "create":
        return _do_create(args, ctx)
    raise ToolError("I can extract an archive or create a zip")


def _do_extract(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    if not args.get("path"):
        raise ToolError("which archive should I unpack?")
    p = resolve(args["path"], ctx)
    if p.is_dir():
        raise ToolError(f"{p.name} is a folder, not an archive")
    kind = _archive_kind(p)
    dest = _safe_out(p.with_name(_archive_stem(p)))
    try:
        members = _members(p, kind)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as e:
        raise ToolError(f"{p.name} looks damaged") from e
    total = _check_archive(members, dest)                   # everything is checked before a byte is written
    dest.mkdir(parents=True)
    try:
        count = _extract(p, kind, dest)
    except Exception as e:
        shutil.rmtree(dest, ignore_errors=True)              # only the folder we just created
        if isinstance(e, ToolError):
            raise
        raise ToolError(f"I couldn't unpack {p.name}: {e}") from e
    _journal("archive_extract", ctx, source=str(p), output=str(dest), files=count, bytes=total,
             undo={"action": "delete_created", "paths": [str(dest)]})
    return ToolResult(
        summary=f"extracted {count} files from {p.name} into {_pretty(dest)}",
        episode=f"Unzipped {_pretty(p)} into {dest.name}",
        data={"source": str(p), "output": str(dest), "files": count, "unpacked_bytes": total,
              "card": {"kind": "action", "title": f"Unpacked {p.name}", "icon": "folder",
                       "detail": f"{count} files · {_size(total)} → {dest.name}"},
              "spoken": f"Unpacked {count} files into the {dest.name} folder."})


def _do_create(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    raw = args.get("sources") or ([args["path"]] if args.get("path") else [])
    if not raw:
        raise ToolError("which files or folders should I zip?")
    sources = [resolve(s, ctx) for s in raw[:50]]
    entries: list[tuple[Path, str]] = []
    total = 0
    for s in sources:
        if s.is_file():
            pairs = [(s, s.name)]
        else:
            pairs = []
            for dirpath, dirnames, filenames in os.walk(s):
                dirnames[:] = [d for d in dirnames if not _blocked(Path(dirpath) / d)]
                for fn in filenames:
                    f = Path(dirpath) / fn
                    if not _blocked(f) and f.is_file() and not f.is_symlink():
                        pairs.append((f, str(PurePosixPath(s.name, *f.relative_to(s).parts))))
        for f, arc in pairs:
            total += f.stat().st_size
            entries.append((f, arc))
            if len(entries) > MAX_ARCHIVE_MEMBERS or total > MAX_ARCHIVE_TOTAL:
                raise ToolError("that's too much to zip in one go")
    if not entries:
        raise ToolError("there's nothing to zip there")
    name = str(args.get("name") or (sources[0].stem if len(sources) == 1 else "archive")).strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:80].removesuffix(".zip") or "archive"
    parent = sources[0].parent
    try:
        resolve(str(parent), ctx)                            # an allowed root itself: zip inside it instead
    except ToolError:
        parent = sources[0] if sources[0].is_dir() else parent
        resolve(str(parent), ctx)
    out = _safe_out(parent / f"{name}.zip")
    try:
        with zipfile.ZipFile(out, "x", compression=zipfile.ZIP_DEFLATED) as z:
            seen: set[str] = set()
            for f, arc in entries:
                if arc in seen:
                    continue
                seen.add(arc)
                z.write(f, arc)
    except Exception as e:
        out.unlink(missing_ok=True)
        raise ToolError(f"I couldn't create the zip: {e}") from e
    after = out.stat().st_size
    _journal("archive_create", ctx, sources=[str(s) for s in sources], output=str(out), files=len(entries),
             before=total, after=after, undo={"action": "delete_created", "paths": [str(out)]})
    return ToolResult(
        summary=f"zipped {len(entries)} files into {_pretty(out)} ({_size(total)} → {_size(after)})",
        episode=f"Created {_pretty(out)}",
        data={"output": str(out), "files": len(entries), "before_bytes": total, "after_bytes": after,
              "card": {"kind": "action", "title": f"Created {out.name}", "icon": "file",
                       "detail": f"{len(entries)} files · {_size(total)} → {_size(after)}"},
              "spoken": f"Zipped {len(entries)} files into {out.name}."})
