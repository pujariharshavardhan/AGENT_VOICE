"""Turn a local file of (almost) any everyday format into text the assistant can read.

    extract(path_or_bytes, ext) -> {"text", "kind", "pages" | "sheets" | "slides", "meta"}

kind is one of: pdf, docx, sheet (xlsx/csv/tsv), slides, json, html, text, image.

- PDF uses pymupdf (a core dependency); every page carries a ``[p.N]`` locator.
- DOCX/XLSX/PPTX use python-docx / openpyxl / python-pptx from the optional ``docs`` extra. They are imported
  lazily. If one is missing, a small built-in Office Open XML reader (zipfile + ElementTree) still gets the text
  out, and ``meta.note`` suggests the extra. Pass ``allow_fallback=False`` to get a ``MissingDependency`` instead.
- Images are not read: they come back as ``kind="image"`` so the caller can hand them to a vision model.

``to_markdown(...)`` renders the same formats as ingestion-ready markdown. Spreadsheets become ~50-row blocks
with the header repeated, each under a heading like ``Sheet1!A1:F50``. Slides sit under ``Slide N`` headings.
``refine_locator`` maps those headings to citation locators (``Sheet1!A1:F50`` / ``s.N``)."""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree as ET

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
TEXT_EXT = {".txt", ".md", ".markdown", ".log", ".rst", ".ini", ".cfg", ".toml", ".yaml", ".yml", ".xml"}
SHEET_EXT = {".xlsx", ".xlsm", ".csv", ".tsv"}
SUPPORTED_EXT = {".pdf", ".docx", ".pptx", ".json", ".html", ".htm"} | SHEET_EXT | TEXT_EXT | IMAGE_EXT
LEGACY = {".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx"}

PREVIEW_ROWS = 50            # header + this many rows per sheet in extract()
CHUNK_ROWS = 50              # rows per ingestion block (the header is repeated in each)
MAX_INGEST_ROWS = 20_000     # per sheet, so a giant export can't flood the index
MAX_CELL = 200
DOCS_HINT = "install the optional 'docs' extra (python-docx, openpyxl, python-pptx) — pip install -e '.[docs]'"


class ExtractError(ValueError):
    """The file can't be turned into text (corrupt, encrypted, unsupported)."""


class MissingDependency(ExtractError):
    """An optional reader library isn't installed."""

    def __init__(self, ext: str, package: str):
        super().__init__(f"reading {ext} files needs the '{package}' package from the 'docs' extra — {DOCS_HINT}")
        self.ext, self.package = ext, package


# ------------------------------------------------------------------------------------------------- helpers
def _load(src: str | Path | bytes, ext: str | None) -> tuple[bytes, str, str]:
    stem = ""
    if isinstance(src, (bytes, bytearray)):
        data = bytes(src)
    else:
        p = Path(src)
        data, stem = p.read_bytes(), p.stem
        ext = ext or p.suffix
    e = (ext or "").strip().lower()
    return data, ("." + e if e and not e.startswith(".") else e), stem


def _need(module: str, package: str, ext: str):
    import importlib

    try:
        return importlib.import_module(module)
    except ImportError as e:
        raise MissingDependency(ext, package) from e


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()
    return s if len(s) <= MAX_CELL else s[: MAX_CELL - 1] + "…"


def _md_table(header: list[str], rows: Iterable[list[str]]) -> str:
    width = len(header)
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * width]
    for r in rows:
        r = (list(r) + [""] * width)[:width]
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def col_letter(n: int) -> str:
    """1 → A, 26 → Z, 27 → AA."""
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out or "A"


def _trim(rows: list[list[Any]]) -> list[list[str]]:
    """Cells to strings; drop fully-empty trailing rows and trailing empty columns."""
    out = [[_cell(c) for c in r] for r in rows]
    while out and not any(out[-1]):
        out.pop()
    width = max((max((i + 1 for i, c in enumerate(r) if c), default=0) for r in out), default=0)
    return [(r + [""] * width)[:width] for r in out]


MAX_XML_BYTES = 150 * 1024 * 1024   # one decompressed part of an Office file (zip-bomb guard)
MAX_COLS = 16_384                   # Excel's own column limit


def _zread(z: zipfile.ZipFile, name: str) -> bytes:
    """Read one part of an Office zip, refusing parts that would decompress to something absurd."""
    info = z.getinfo(name)
    if info.file_size > MAX_XML_BYTES:
        raise ExtractError(f"that file is too large to read once unpacked ({info.file_size // (1024 * 1024)} MB)")
    return z.read(info)


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


# ------------------------------------------------------------------------------------------------- PDF
def _pdf(data: bytes) -> tuple[str, dict]:
    try:
        import pymupdf
    except ImportError as e:  # pragma: no cover - core dependency
        raise MissingDependency(".pdf", "pymupdf") from e
    parts = []
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ExtractError("that PDF is password-protected")
            n = doc.page_count
            meta = {k: v for k, v in (doc.metadata or {}).items() if v and k in {"title", "author", "subject"}}
            for i, page in enumerate(doc, start=1):
                t = page.get_text().strip()
                if t:
                    parts.append(f"# Page {i}\n[p.{i}] {t}")
    except ExtractError:
        raise
    except Exception as e:
        raise ExtractError(f"couldn't read that PDF ({type(e).__name__})") from e
    return "\n\n".join(parts), {"pages": n, "meta": meta | ({"scanned": True} if n and not parts else {})}


# ------------------------------------------------------------------------------------------------- DOCX
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _heading_level(style: str) -> int:
    s = (style or "").lower().replace(" ", "")
    if s == "title":
        return 1
    m = re.match(r"heading(\d)", s)
    return min(int(m.group(1)), 6) if m else 0


def _docx_lib(data: bytes) -> str:
    docx = _need("docx", "python-docx", ".docx")
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(io.BytesIO(data))
    out: list[str] = []
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(el, d)
            text = para.text.strip()
            if not text:
                continue
            lvl = _heading_level(para.style.name if para.style is not None else "")
            out.append(("#" * lvl + " " + text) if lvl else text)
        elif tag == "tbl":
            rows = _trim([[c.text for c in r.cells] for r in Table(el, d).rows])
            if rows:
                out.append(_md_table(rows[0], rows[1:]))
    return "\n\n".join(out)


def _docx_builtin(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ET.fromstring(_zread(z, "word/document.xml"))
    body = root.find(f"{_W}body")
    out: list[str] = []
    for el in list(body if body is not None else []):
        if el.tag == f"{_W}p":
            text = "".join(t.text or "" for t in el.iter(f"{_W}t")).strip()
            if not text:
                continue
            st = el.find(f"{_W}pPr/{_W}pStyle")
            lvl = _heading_level(st.get(f"{_W}val", "") if st is not None else "")
            out.append(("#" * lvl + " " + text) if lvl else text)
        elif el.tag == f"{_W}tbl":
            rows = _trim([["".join(t.text or "" for t in tc.iter(f"{_W}t")) for tc in tr.iter(f"{_W}tc")]
                          for tr in el.iter(f"{_W}tr")])
            if rows:
                out.append(_md_table(rows[0], rows[1:]))
    return "\n\n".join(out)


# ------------------------------------------------------------------------------------------------- sheets
def _sheets_xlsx_lib(data: bytes, limit: int) -> list[dict]:
    openpyxl = _need("openpyxl", "openpyxl", ".xlsx")
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    try:
        for ws in wb.worksheets:
            rows: list[list[Any]] = []
            total = 0
            for r in ws.iter_rows(values_only=True):
                total += 1
                if len(rows) <= limit:
                    rows.append(list(r))
            out.append(_sheet(ws.title, rows, total))
    finally:
        wb.close()
    return out


_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _sheets_xlsx_builtin(data: bytes, limit: int) -> list[dict]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(_zread(z, "xl/sharedStrings.xml")).iter(f"{_S}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{_S}t")))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(_zread(z, "xl/_rels/workbook.xml.rels")).iter(f"{_PR}Relationship")}
        out = []
        for sh in ET.fromstring(_zread(z, "xl/workbook.xml")).iter(f"{_S}sheet"):
            target = rels.get(sh.get(f"{_R}id"), "")
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            if target not in names:
                continue
            rows: list[list[Any]] = []
            total = 0
            for row in ET.fromstring(_zread(z, target)).iter(f"{_S}row"):
                total += 1
                if len(rows) > limit:
                    continue
                cells: list[Any] = []
                for c in row.iter(f"{_S}c"):
                    idx = _col_index(c.get("r")) if c.get("r") else len(cells)
                    if not 0 <= idx < MAX_COLS:
                        continue
                    v = c.find(f"{_S}v")
                    t = c.get("t")
                    if t == "s" and v is not None:
                        val: Any = shared[int(v.text)] if v.text and int(v.text) < len(shared) else ""
                    elif t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(f"{_S}t"))
                    else:
                        val = v.text if v is not None else ""
                    cells += [""] * (idx - len(cells))
                    cells.append(val)
                rows.append(cells)
            out.append(_sheet(sh.get("name") or f"Sheet{len(out) + 1}", rows, total))
    return out


def _sheets_csv(data: bytes, ext: str, name: str, limit: int) -> list[dict]:
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|") if ext != ".tsv" else csv.excel_tab
    except csv.Error:
        dialect = csv.excel
    rows: list[list[Any]] = []
    total = 0
    for r in csv.reader(io.StringIO(text), dialect):
        total += 1
        if len(rows) <= limit:
            rows.append(r)
    return [_sheet(name or "data", rows, total)]


def _sheet(name: str, raw: list[list[Any]], total: int) -> dict:
    rows = _trim(raw)
    cols = len(rows[0]) if rows else 0
    return {"name": name, "rows": rows, "totalRows": total, "cols": cols,
            "dims": f"A1:{col_letter(cols)}{total}" if cols and total else ""}


def _sheets(data: bytes, ext: str, name: str, limit: int, allow_fallback: bool) -> tuple[list[dict], str]:
    if ext in {".csv", ".tsv"}:
        return _sheets_csv(data, ext, name, limit), "csv"
    return _office(lambda: _sheets_xlsx_lib(data, limit), lambda: _sheets_xlsx_builtin(data, limit), allow_fallback)


def _sheet_preview(s: dict, n: int) -> str:
    head = f"## {s['name']} ({s['totalRows']} rows × {s['cols']} columns, {s['dims'] or 'empty'})"
    if not s["rows"]:
        return head + "\n(empty)"
    body = _md_table(s["rows"][0], s["rows"][1: n + 1])
    more = s["totalRows"] - 1 - n
    return f"{head}\n{body}" + (f"\n… {more} more rows" if more > 0 else "")


def _compact_row(cells: list[str], width: int) -> str:
    return "|" + "|".join((list(cells) + [""] * width)[:width]) + "|"


def _sheet_blocks(s: dict, per: int = CHUNK_ROWS, budget: int = 380) -> list[str]:
    """Ingestion blocks of up to `per` spreadsheet rows (fewer for wide sheets, so a block stays one chunk), each
    with the header repeated and headed by its A1-style range. Excel row numbers: the header is row 1."""
    rows = s["rows"]
    if len(rows) < 2:
        return []
    width, cols = s["cols"], col_letter(s["cols"])
    header = _compact_row(rows[0], width)
    head_tokens = len(header.split())
    blocks = []
    i = 1                                                       # index into rows == excel row number - 1
    while i < len(rows):
        first, used, body = i, head_tokens, []
        cap = per - 1 if first == 1 else per                    # block ranges line up on A1:..50, A51:..100
        while i < len(rows) and len(body) < cap:
            line = _compact_row(rows[i], width)
            cost = len(line.split())
            if body and used + cost > budget:
                break
            body.append(line)
            used += cost
            i += 1
        top = 1 if first == 1 else first + 1                    # the first block's range includes the header row
        blocks.append(f"# {s['name']}!A{top}:{cols}{i}\n" + "\n".join([header, "|" + "---|" * width, *body]))
    return blocks


# ------------------------------------------------------------------------------------------------- PPTX
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def _slides_lib(data: bytes) -> list[dict]:
    pptx = _need("pptx", "python-pptx", ".pptx")
    prs = pptx.Presentation(io.BytesIO(data))
    out = []
    for i, slide in enumerate(prs.slides, start=1):
        title_shape = slide.shapes.title
        title = (title_shape.text_frame.text.strip() if title_shape is not None and title_shape.has_text_frame else "")
        body: list[str] = []
        for sh in slide.shapes:
            if title_shape is not None and sh.shape_id == title_shape.shape_id:
                continue
            if getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip():
                body.append(sh.text_frame.text.strip())
            elif getattr(sh, "has_table", False):
                rows = _trim([[c.text for c in r.cells] for r in sh.table.rows])
                if rows:
                    body.append(_md_table(rows[0], rows[1:]))
        notes = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
        out.append({"n": i, "title": title, "body": body, "notes": notes})
    return out


def _slides_builtin(data: bytes) -> list[dict]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        order: list[str] = []
        if "ppt/presentation.xml" in names and "ppt/_rels/presentation.xml.rels" in names:
            rels = {r.get("Id"): r.get("Target") for r in
                    ET.fromstring(_zread(z, "ppt/_rels/presentation.xml.rels")).iter(f"{_PR}Relationship")}
            for sid in ET.fromstring(_zread(z, "ppt/presentation.xml")).iter(f"{_P}sldId"):
                t = rels.get(sid.get(f"{_R}id"), "")
                order.append(t.lstrip("/") if t.startswith("/") else "ppt/" + t)
        if not order:
            order = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                           key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
        out = []
        for i, path in enumerate((p for p in order if p in names), start=1):
            root = ET.fromstring(_zread(z, path))
            title, body = "", []
            for sp in root.iter(f"{_P}sp"):
                ph = sp.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
                paras = ["".join(t.text or "" for t in p.iter(f"{_A}t")) for p in sp.iter(f"{_A}p")]
                text = "\n".join(x for x in paras if x.strip()).strip()
                if not text:
                    continue
                if ph is not None and ph.get("type") in {"title", "ctrTitle"} and not title:
                    title = text
                else:
                    body.append(text)
            notes = ""
            rel_path = path.rsplit("/", 1)[0] + "/_rels/" + path.rsplit("/", 1)[1] + ".rels"
            if rel_path in names:
                for r in ET.fromstring(_zread(z, rel_path)).iter(f"{_PR}Relationship"):
                    if r.get("Type", "").endswith("/notesSlide"):
                        npath = "ppt/" + r.get("Target", "").replace("../", "")
                        if npath in names:
                            nroot = ET.fromstring(_zread(z, npath))
                            chunks = []
                            for sp in nroot.iter(f"{_P}sp"):
                                ph = sp.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
                                if ph is not None and ph.get("type") == "body":
                                    chunks.append("\n".join("".join(t.text or "" for t in p.iter(f"{_A}t"))
                                                            for p in sp.iter(f"{_A}p")).strip())
                            notes = "\n".join(c for c in chunks if c)
            out.append({"n": i, "title": title, "body": body, "notes": notes})
    return out


def _slide_md(s: dict) -> str:
    head = f"# Slide {s['n']}" + (f" — {s['title']}" if s["title"] else "")
    parts = [head, *s["body"]]
    if s["notes"]:
        parts.append("Speaker notes: " + s["notes"])
    return "\n".join(parts)


# ------------------------------------------------------------------------------------------------- HTML / JSON
class _HTMLText(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "section", "article", "header", "footer", "table", "ul", "ol", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self.skip += 1
        elif m := re.fullmatch(r"h([1-6])", tag):
            self.out.append("\n\n" + "#" * int(m.group(1)) + " ")
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag in {"td", "th"}:
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self.skip:
            self.out.append(data)

    def text(self) -> str:
        raw = "".join(self.out)
        lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in raw.splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _html(data: bytes) -> tuple[str, str]:
    p = _HTMLText()
    p.feed(_decode(data))
    p.close()
    return p.text(), p.title.strip()


# ------------------------------------------------------------------------------------------------- dispatch
def _office(lib, builtin, allow_fallback: bool):
    """Run the library reader. Without the library — or when it rejects an unusual but readable package — use the
    built-in OOXML reader instead."""
    builtin_errors = (zipfile.BadZipFile, KeyError, IndexError, ET.ParseError, ValueError, AttributeError)
    try:
        return lib(), "library"
    except MissingDependency:
        if not allow_fallback:
            raise
        try:
            return builtin(), "builtin"
        except ExtractError:
            raise
        except builtin_errors as e:
            raise ExtractError(f"couldn't read that file with the built-in reader — {DOCS_HINT}") from e
    except ExtractError:
        raise
    except zipfile.BadZipFile as e:
        raise ExtractError("that file is damaged or isn't really an Office document") from e
    except Exception as e:
        try:
            return builtin(), "builtin-recovery"
        except ExtractError:
            raise
        except builtin_errors:
            raise ExtractError(f"couldn't read that file ({type(e).__name__})") from e


def _fallback_note(reader: str) -> dict:
    return {"reader": reader, **({"note": "basic reader used — " + DOCS_HINT} if reader == "builtin" else {})}


def extract(src: str | Path | bytes, ext: str | None = None, *, preview_rows: int = PREVIEW_ROWS,
            allow_fallback: bool = True) -> dict[str, Any]:
    """Text + structure for one file. Raises ExtractError (or MissingDependency) when it can't."""
    data, ext, stem = _load(src, ext)
    if ext in LEGACY:
        raise ExtractError(f"the old {ext} format isn't supported — save it as {LEGACY[ext]} and try again")
    meta: dict[str, Any] = {"ext": ext, "bytes": len(data)}
    if ext in IMAGE_EXT:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as im:
                meta |= {"width": im.width, "height": im.height, "format": im.format}
        except Exception:
            pass
        return {"text": "", "kind": "image", "meta": meta}
    if ext == ".pdf":
        text, info = _pdf(data)
        return {"text": text, "kind": "pdf", "pages": info["pages"], "meta": meta | info["meta"]}
    if ext == ".docx":
        text, reader = _office(lambda: _docx_lib(data), lambda: _docx_builtin(data), allow_fallback)
        return {"text": text, "kind": "docx", "meta": meta | _fallback_note(reader)}
    if ext in SHEET_EXT:
        sheets, reader = _sheets(data, ext, stem, preview_rows, allow_fallback)
        text = "\n\n".join(_sheet_preview(s, preview_rows) for s in sheets)
        summary = [{"name": s["name"], "rows": s["totalRows"], "cols": s["cols"], "dims": s["dims"]} for s in sheets]
        return {"text": text, "kind": "sheet", "sheets": summary, "meta": meta | _fallback_note(reader)}
    if ext == ".pptx":
        slides, reader = _office(lambda: _slides_lib(data), lambda: _slides_builtin(data), allow_fallback)
        text = "\n\n".join(_slide_md(s) for s in slides)
        return {"text": text, "kind": "slides", "slides": len(slides),
                "meta": meta | _fallback_note(reader) | {"titles": [s["title"] for s in slides]}}
    if ext == ".json":
        raw = _decode(data)
        try:
            obj = json.loads(raw)
            text = json.dumps(obj, indent=2, ensure_ascii=False)
            meta["top"] = type(obj).__name__ + (f"[{len(obj)}]" if isinstance(obj, (list, dict)) else "")
        except json.JSONDecodeError:
            text, meta["invalid"] = raw, True
        return {"text": text, "kind": "json", "meta": meta}
    if ext in {".html", ".htm"}:
        text, title = _html(data)
        return {"text": text, "kind": "html", "meta": meta | ({"title": title} if title else {})}
    if ext in TEXT_EXT or not ext or b"\x00" not in data[:4096]:
        return {"text": _decode(data), "kind": "text", "meta": meta}
    raise ExtractError(f"I can't read {ext} files")


def to_markdown(src: str | Path | bytes, ext: str | None = None, *, name: str = "") -> tuple[str, str]:
    """Ingestion markdown for a document upload → (markdown, kind). Spreadsheets/slides get locator headings."""
    data, ext, stem = _load(src, ext)
    name = Path(name).stem if name else stem
    if ext in SHEET_EXT:
        sheets, _ = _sheets(data, ext, re.sub(r"[^\w .-]", "", name)[:40] or "data", MAX_INGEST_ROWS, True)
        blocks = [b for s in sheets for b in _sheet_blocks(s)]
        return "\n\n".join(blocks), "sheet"
    if ext == ".pptx":
        slides, _ = _office(lambda: _slides_lib(data), lambda: _slides_builtin(data), True)
        return "\n\n".join(_slide_md(s) for s in slides), "slides"
    out = extract(data, ext)
    if out["kind"] == "image":
        raise ExtractError("images aren't indexed as documents")
    return out["text"], out["kind"]


_SHEET_LOC = re.compile(r"^(?P<loc>.+![A-Z]+\d+:[A-Z]+\d+)$")
_SLIDE_LOC = re.compile(r"^Slide (\d+)\b")


def refine_locator(section: str, kind: str) -> str | None:
    """Heading written by to_markdown → its citation locator (or None to keep the default)."""
    last = (section or "").split(" › ")[-1].strip()
    if kind == "sheet" and (m := _SHEET_LOC.match(last)):
        return m.group("loc")
    if kind == "slides" and (m := _SLIDE_LOC.match(last)):
        return f"s.{m.group(1)}"
    return None


def kind_for_ext(ext: str) -> str | None:
    ext = ext.lower()
    if ext in SHEET_EXT:
        return "sheet"
    if ext == ".pptx":
        return "slides"
    return None
