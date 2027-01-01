"""documents.create — make a real Word (.docx), Excel (.xlsx) or PowerPoint (.pptx) file from structured content the
model writes ("make a PPT on solar energy", "put my expenses in an Excel sheet", "write a leave letter in Word"),
save it under the user's Documents folder (never overwriting anything) and open it.

python-docx / openpyxl / python-pptx are optional extras ("docs"); without them the tool says what to install."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from .base import ToolContext, ToolError, ToolResult, tool
from .localfs import _blocked, _open_with_os, _pretty, resolve

EXT = {"docx": ".docx", "word": ".docx", "xlsx": ".xlsx", "excel": ".xlsx", "pptx": ".pptx", "powerpoint": ".pptx",
       "ppt": ".pptx"}
LABEL = {".docx": "Word document", ".xlsx": "Excel workbook", ".pptx": "PowerPoint presentation"}
MAX_ITEMS = 200


def _safe_name(title: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title).strip(" .")
    s = re.sub(r"\s+", " ", s)[:80]
    return s or "Untitled"


def _unique(folder: Path, stem: str, ext: str) -> Path:
    p = folder / f"{stem}{ext}"
    n = 2
    while p.exists():
        p = folder / f"{stem} ({n}){ext}"
        n += 1
    return p


def _strs(v: Any, limit: int = MAX_ITEMS) -> list[str]:
    if isinstance(v, str):
        v = [v]
    return [str(x) for x in (v or [])][:limit]


def _cell(v: Any) -> Any:
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    s = str(v)
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s.replace(",", "")) and len(s) < 16:
        n = float(s.replace(",", ""))
        return int(n) if n.is_integer() else n
    return s


def _write_docx(path: Path, title: str, args: dict) -> int:
    try:
        import docx  # type: ignore
    except ImportError as e:
        raise ToolError("Word files need the python-docx package (pip install python-docx)") from e
    d = docx.Document()
    d.add_heading(title, level=0)
    n = 0
    for sec in (args.get("sections") or [])[:MAX_ITEMS]:
        if sec.get("heading"):
            d.add_heading(str(sec["heading"]), level=1)
        for para in _strs(sec.get("paragraphs")):
            d.add_paragraph(para)
        for b in _strs(sec.get("bullets")):
            d.add_paragraph(b, style="List Bullet")
        rows = sec.get("table") or []
        if rows:
            rows = [_strs(r, 30) for r in rows[:MAX_ITEMS]]
            width = max(len(r) for r in rows)
            t = d.add_table(rows=len(rows), cols=width)
            t.style = "Table Grid"
            for i, r in enumerate(rows):
                for j in range(width):
                    t.cell(i, j).text = r[j] if j < len(r) else ""
        n += 1
    d.save(str(path))
    return n


def _write_xlsx(path: Path, title: str, args: dict) -> int:
    try:
        import openpyxl  # type: ignore
        from openpyxl.styles import Font
        from openpyxl.utils import get_column_letter
    except ImportError as e:
        raise ToolError("Excel files need the openpyxl package (pip install openpyxl)") from e
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    sheets = (args.get("sheets") or [])[:20] or [{"name": title, "columns": [], "rows": []}]
    for i, sh in enumerate(sheets):
        name = re.sub(r"[\[\]:*?/\\]", " ", str(sh.get("name") or f"Sheet{i + 1}"))[:31] or f"Sheet{i + 1}"
        ws = wb.create_sheet(name)
        cols = _strs(sh.get("columns"), 50)
        if cols:
            ws.append(cols)
            for c in ws[1]:
                c.font = Font(bold=True)
            ws.freeze_panes = "A2"
        for row in (sh.get("rows") or [])[:5000]:
            ws.append([_cell(v) for v in (row if isinstance(row, list) else [row])][:50])
        for j in range(1, ws.max_column + 1):
            width = max((len(str(c.value)) for c in ws[get_column_letter(j)] if c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(j)].width = min(60, max(10, width + 2))
    wb.save(str(path))
    return len(sheets)


def _write_pptx(path: Path, title: str, args: dict) -> int:
    try:
        from pptx import Presentation  # type: ignore
        from pptx.util import Pt
    except ImportError as e:
        raise ToolError("PowerPoint files need the python-pptx package (pip install python-pptx)") from e
    prs = Presentation()
    first = prs.slides.add_slide(prs.slide_layouts[0])          # title slide
    first.shapes.title.text = title
    if args.get("subtitle") and len(first.placeholders) > 1:
        first.placeholders[1].text = str(args["subtitle"])
    slides = (args.get("slides") or [])[:60]
    for sl in slides:
        s = prs.slides.add_slide(prs.slide_layouts[1])          # title + content
        s.shapes.title.text = str(sl.get("title") or "")
        body = s.placeholders[1].text_frame
        bullets = _strs(sl.get("bullets"), 12)
        body.text = bullets[0] if bullets else ""
        for b in bullets[1:]:
            p = body.add_paragraph()
            p.text = b
        for p in body.paragraphs:
            for r in p.runs:
                r.font.size = Pt(20 if len(bullets) > 6 else 24)
        if sl.get("notes"):
            s.notes_slide.notes_text_frame.text = str(sl["notes"])
    prs.save(str(path))
    return len(slides) + 1


WRITERS = {".docx": _write_docx, ".xlsx": _write_xlsx, ".pptx": _write_pptx}


@tool("documents.create")
async def documents_create(args, ctx: ToolContext) -> ToolResult:
    ext = EXT.get(str(args.get("format", "")).lower())
    if not ext:
        raise ToolError("format should be docx, xlsx or pptx")
    title = str(args.get("title") or "Untitled").strip()
    folder = resolve(args.get("folder") or "Documents", ctx)
    if not folder.is_dir():
        raise ToolError(f"{folder.name} is not a folder")
    if _blocked(folder):
        raise ToolError("that location is off limits")
    path = _unique(folder, _safe_name(args.get("filename") or title), ext)
    count = await asyncio.to_thread(WRITERS[ext], path, title, args)
    opened = False
    if args.get("open", True):
        try:
            _open_with_os(path)
            opened = True
        except Exception:  # the file exists either way; opening is a convenience
            opened = False
    unit = {".docx": "section", ".xlsx": "sheet", ".pptx": "slide"}[ext]
    what = LABEL[ext]
    spoken = f"I made the {what} “{path.stem}” with {count} {unit}{'s' if count != 1 else ''}" + \
             (" and opened it." if opened else f". It's in {_pretty(folder)}.")
    return ToolResult(summary=f"created {_pretty(path)} ({count} {unit}s)" + ("; opened" if opened else ""),
                      data={"created": True, "opened": opened, "path": str(path), "format": ext.lstrip("."),
                            "card": {"kind": "action", "title": f"Created {path.name}",
                                     "detail": f"{what} in {_pretty(folder)}", "icon": "folder"},
                            "spoken": spoken})
