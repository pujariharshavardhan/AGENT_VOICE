"""file-intelligence: any-format extraction, files.inspect / files.stats, and broadened uploads.

Fixtures are built programmatically. The python-docx / openpyxl / python-pptx paths are skipped when the optional
'docs' extra isn't installed; the built-in OOXML reader is always tested with hand-made minimal packages."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

from aria.knowledge import extract as X
from aria.tools.servers import fileinfo, localfs
from aria.tools.servers.base import ToolContext, ToolError

HAS_DOCX = importlib.util.find_spec("docx") is not None
HAS_XLSX = importlib.util.find_spec("openpyxl") is not None
HAS_PPTX = importlib.util.find_spec("pptx") is not None
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


# ------------------------------------------------------------------------------------------------ fixtures
def csv_bytes(n: int = 120) -> bytes:
    return ("region,month,revenue\n" + "".join(f"R{i % 4},2026-{i % 12 + 1:02d},{i * 10}\n" for i in range(1, n + 1))).encode()


def lib_docx() -> bytes:
    import docx

    d = docx.Document()
    d.add_heading("Quarterly Plan", level=1)
    d.add_paragraph("We will ship the Falcon release in March.")
    d.add_heading("Risks", level=2)
    d.add_paragraph("Hiring is behind schedule.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text, t.cell(1, 0).text, t.cell(1, 1).text = "Owner", "Task", "Asha", "Launch"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def lib_xlsx(rows: int = 120) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Region", "Month", "Units", "Price", "Revenue", "Owner"])
    for i in range(1, rows + 1):
        ws.append([f"R{i % 3}", i % 12 + 1, i, 2.5, i * 2.5, "Asha"])
    wb.create_sheet("Notes").append(["note"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def lib_pptx() -> bytes:
    from pptx import Presentation

    prs = Presentation()
    for title, body, notes in (("Welcome", "Agenda for today", "Greet everyone"), ("Roadmap", "Q3 launch", "")):
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = body
        if notes:
            s.notes_slide.notes_text_frame.text = notes
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def raw_docx() -> bytes:
    """A minimal Word package with just what the built-in reader needs."""
    body = (f'<w:document {W}><w:body>'
            '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Quarterly Plan</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>We will ship the Falcon release </w:t></w:r><w:r><w:t>in March.</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>Risks</w:t></w:r></w:p>'
            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Owner</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Task</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:p><w:r><w:t>Asha</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Launch</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
            '</w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", body)
    return buf.getvalue()


def raw_xlsx(rows: int = 60) -> bytes:
    S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    shared = ["Region", "Units"]
    sheet = [f'<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>']
    for i in range(2, rows + 2):
        sheet.append(f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>R{i}</t></is></c><c r="B{i}"><v>{i}</v></c></row>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {S} {R}><sheets><sheet name="Stock" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="x/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f'<sst {S}>' + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {S}><sheetData>{"".join(sheet)}</sheetData></worksheet>')
    return buf.getvalue()


def raw_pptx() -> bytes:
    NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')

    def sp(text: str, ph: str | None) -> str:
        phx = f'<p:ph type="{ph}"/>' if ph else ""
        return (f'<p:sp><p:nvSpPr><p:cNvPr id="1" name="x"/><p:cNvSpPr/><p:nvPr>{phx}</p:nvPr></p:nvSpPr>'
                f'<p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>')

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i, (title, body) in enumerate((("Welcome", "Agenda for today"), ("Roadmap", "Q3 launch")), start=1):
            z.writestr(f"ppt/slides/slide{i}.xml", f'<p:sld {NS}><p:cSld><p:spTree>{sp(title, "title")}{sp(body, None)}'
                                                   '</p:spTree></p:cSld></p:sld>')
        z.writestr("ppt/slides/_rels/slide1.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId2" Type="http://x/notesSlide" Target="../notesSlides/notesSlide1.xml"/>'
                   '</Relationships>')
        z.writestr("ppt/notesSlides/notesSlide1.xml",
                   f'<p:notes {NS}><p:cSld><p:spTree>{sp("Greet everyone", "body")}</p:spTree></p:cSld></p:notes>')
    return buf.getvalue()


def pdf_bytes(pages: list[str]) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for t in pages:
        doc.new_page().insert_text((72, 72), t)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Desktop", "Documents", "Downloads", ".ssh", "AppData/Roaming"):
        (h / d).mkdir(parents=True)
    (h / ".ssh" / "id_rsa").write_text("KEY")
    (h / "Documents" / ".env").write_text("SECRET=1")
    monkeypatch.setattr(localfs, "home", lambda: h.resolve())
    monkeypatch.delenv("ARIA_WORKSPACE_ROOTS", raising=False)
    fileinfo._USAGE_CACHE.clear()
    return h


def ctx(user: str = "u_harsha") -> ToolContext:
    return ToolContext(user_id=user, user_name="Harsha", user_email="h@x", groups=["all"], tz="Asia/Kolkata",
                       session_id="s1")


def run(name: str, **args):
    fn = {"files.inspect": fileinfo.files_inspect, "files.stats": fileinfo.files_stats}[name]
    return asyncio.run(fn(args, ctx()))


# ------------------------------------------------------------------------------------------------ extract()
def test_csv_preview_has_header_rows_and_dimensions():
    out = X.extract(csv_bytes(120), ".csv")
    assert out["kind"] == "sheet"
    assert out["sheets"] == [{"name": "data", "rows": 121, "cols": 3, "dims": "A1:C121"}]
    assert "| region | month | revenue |" in out["text"]
    assert "more rows" in out["text"]                     # preview stops after PREVIEW_ROWS


def test_csv_ingest_blocks_repeat_header_and_carry_ranges():
    md, kind = X.to_markdown(csv_bytes(120), ".csv", name="sales.csv")
    heads = [ln for ln in md.splitlines() if ln.startswith("# ")]
    assert kind == "sheet" and heads == ["# sales!A1:C50", "# sales!A51:C100", "# sales!A101:C121"]
    assert md.count("|region|month|revenue|") == 3
    assert X.refine_locator("sales!A51:C100", "sheet") == "sales!A51:C100"


def test_pdf_pages_have_locators():
    out = X.extract(pdf_bytes(["Alpha page text", "Beta page text"]), ".pdf")
    assert out["kind"] == "pdf" and out["pages"] == 2
    assert "[p.1] Alpha" in out["text"] and "[p.2] Beta" in out["text"]


def test_json_html_text_and_image_kinds():
    assert X.extract(b'{"a": [1, 2]}', ".json")["text"].startswith("{\n")
    h = X.extract(b"<html><head><title>T</title><style>p{}</style></head><body><h2>Hi</h2><p>a &amp; b</p>"
                  b"<script>evil()</script></body></html>", ".html")
    assert h["kind"] == "html" and "## Hi" in h["text"] and "a & b" in h["text"] and "evil" not in h["text"]
    assert h["meta"]["title"] == "T"
    assert X.extract(b"plain words", ".txt")["text"] == "plain words"
    img = X.extract(PNG, ".png")
    assert img["kind"] == "image" and img["text"] == "" and img["meta"].get("width") == 1


def test_legacy_and_damaged_office_files_raise_clear_errors():
    with pytest.raises(X.ExtractError, match="save it as .docx"):
        X.extract(b"\xd0\xcf\x11\xe0", ".doc")
    with pytest.raises(X.ExtractError):
        X.extract(b"not a zip", ".docx")


def test_builtin_docx_reader_converts_headings_and_tables():
    out = X.extract(raw_docx(), ".docx")
    t = out["text"]
    assert out["kind"] == "docx"
    assert "# Quarterly Plan" in t and "## Risks" in t and "Falcon release in March" in t
    assert "| Owner | Task |" in t and "| Asha | Launch |" in t
    if not HAS_DOCX:
        assert out["meta"]["reader"] == "builtin" and "docs" in out["meta"]["note"]


def test_builtin_xlsx_reader_reads_shared_and_inline_strings():
    if HAS_XLSX:
        pytest.skip("openpyxl installed; the library path is used instead")
    out = X.extract(raw_xlsx(60), ".xlsx")
    assert out["sheets"][0] == {"name": "Stock", "rows": 61, "cols": 2, "dims": "A1:B61"}
    assert "| Region | Units |" in out["text"] and "| R2 | 2 |" in out["text"]


def test_builtin_pptx_reader_gets_titles_and_notes():
    if HAS_PPTX:
        pytest.skip("python-pptx installed; the library path is used instead")
    out = X.extract(raw_pptx(), ".pptx")
    assert out["kind"] == "slides" and out["slides"] == 2
    assert out["meta"]["titles"] == ["Welcome", "Roadmap"]
    assert "# Slide 1 — Welcome" in out["text"] and "Speaker notes: Greet everyone" in out["text"]
    md, _ = X.to_markdown(raw_pptx(), ".pptx")
    assert X.refine_locator("Slide 2 — Roadmap", "slides") == "s.2" and "# Slide 2 — Roadmap" in md


def test_missing_library_without_fallback_names_the_docs_extra(monkeypatch):
    real = X._need

    def no_lib(module, package, ext):
        raise X.MissingDependency(ext, package)

    monkeypatch.setattr(X, "_need", no_lib)
    with pytest.raises(X.MissingDependency, match="'docs' extra"):
        X.extract(raw_docx(), ".docx", allow_fallback=False)
    assert real is not no_lib


@pytest.mark.skipif(not HAS_DOCX, reason="python-docx not installed ('docs' extra)")
def test_docx_library_path():
    out = X.extract(lib_docx(), ".docx")
    assert out["meta"]["reader"] == "library"
    assert "# Quarterly Plan" in out["text"] and "## Risks" in out["text"] and "| Asha | Launch |" in out["text"]


@pytest.mark.skipif(not HAS_XLSX, reason="openpyxl not installed ('docs' extra)")
def test_xlsx_library_path_and_ranges():
    out = X.extract(lib_xlsx(120), ".xlsx")
    assert out["sheets"][0] == {"name": "Sales", "rows": 121, "cols": 6, "dims": "A1:F121"}
    assert [s["name"] for s in out["sheets"]] == ["Sales", "Notes"]
    md, _ = X.to_markdown(lib_xlsx(120), ".xlsx")
    assert "# Sales!A1:F50" in md


@pytest.mark.skipif(not HAS_PPTX, reason="python-pptx not installed ('docs' extra)")
def test_pptx_library_path():
    out = X.extract(lib_pptx(), ".pptx")
    assert out["slides"] == 2 and out["meta"]["titles"] == ["Welcome", "Roadmap"]
    assert "Speaker notes: Greet everyone" in out["text"]


# ------------------------------------------------------------------------------------------------ files.inspect
def test_inspect_refuses_blocked_paths(home):
    with pytest.raises(ToolError):
        run("files.inspect", path=str(home / ".ssh" / "id_rsa"))
    with pytest.raises(ToolError):
        run("files.inspect", path=str(home / "Documents" / ".env"))
    with pytest.raises(ToolError, match="only work inside"):
        run("files.inspect", path=str(home.parent.parent / "elsewhere.txt"))


def test_inspect_pdf_in_downloads_is_wrapped_untrusted(home):
    p = home / "Downloads" / "report.pdf"
    p.write_bytes(pdf_bytes(["Revenue grew 12 percent", "Costs fell"]))
    r = run("files.inspect", path="Downloads/report.pdf")
    d = r.data
    assert d["kind"] == "pdf" and d["pages"] == 2
    assert d["content"].startswith('<file source="file:') and "[p.1] Revenue grew" in d["content"]
    assert d["tainted"] == ["file:" + str(p.resolve())]
    assert "attachment" not in d


def test_inspect_image_returns_vision_attachment(home):
    p = home / "Desktop" / "shot.png"
    p.write_bytes(PNG)
    d = run("files.inspect", path="Desktop/shot.png").data
    assert d["attachment"] == {"kind": "image", "path": str(p.resolve()), "name": "shot.png", "mime": "image/png"}


def test_inspect_csv_and_docx(home):
    (home / "Documents" / "sales.csv").write_bytes(csv_bytes(10))
    (home / "Documents" / "plan.docx").write_bytes(lib_docx() if HAS_DOCX else raw_docx())
    c = run("files.inspect", path="Documents/sales.csv").data
    assert c["kind"] == "sheet" and c["sheets"][0]["rows"] == 11
    d = run("files.inspect", path="Documents/plan.docx").data
    assert d["kind"] == "docx" and "# Quarterly Plan" in d["content"]


def test_inspect_long_document_is_ingested_privately(client, home):
    p = home / "Documents" / "big.txt"
    p.write_text("\n\n".join(f"## Part {i}\n" + "The zebra protocol ships in phase %d. " % i * 40 for i in range(40)))
    d = run("files.inspect", path=str(p), max_chars=2000).data
    assert d["truncated"] and len(d["content"]) < 2200
    assert d["ingested"]["corpus"] == "private_uharsha" and d["ingested"]["chunks"] > 0
    assert "documents.search" in d["note"]


# ------------------------------------------------------------------------------------------------ files.stats
def test_stats_largest_ranks_files_and_skips_protected(home):
    big = home / "Downloads" / "movie.mp4"
    big.write_bytes(b"x" * 300_000)
    (home / "Documents" / "a.bin").write_bytes(b"x" * 120_000)
    (home / "Documents" / "small.txt").write_bytes(b"x" * 10)
    (home / "AppData" / "Roaming" / "huge.dat").write_bytes(b"x" * 900_000)
    (home / ".ssh" / "id_rsa").write_bytes(b"x" * 800_000)
    r = run("files.stats", mode="largest", path=str(home), top=2)
    names = [i["name"] for i in r.data["items"]]
    assert names == ["movie.mp4", "a.bin"]
    chart = r.data["chart"]
    assert chart["type"] == "bar-horizontal" and chart["data"][0]["key"] == "movie.mp4"
    assert abs(sum(x["share"] for x in chart["data"]) - 1) < 0.01


def test_stats_largest_time_box(home, monkeypatch):
    for i in range(3):
        (home / "Desktop" / f"f{i}.txt").write_text("x")
    res = fileinfo._largest(home, 5, seconds=-1)
    assert res["timedOut"] is True and res["items"] == []


def test_stats_usage_and_cache(home, monkeypatch):
    (home / "Downloads" / "a.zip").write_bytes(b"x" * 50_000)
    (home / "Documents" / "b.txt").write_bytes(b"x" * 5_000)
    r = run("files.stats", mode="usage", path=str(home))
    d = r.data
    assert d["disk"]["total"] > 0 and d["folders"][0]["name"] == "Downloads"
    assert all(f["name"] not in {"AppData", ".ssh"} for f in d["folders"])
    assert d["chart"]["data"][0]["key"] == "Downloads"
    calls = []
    monkeypatch.setattr(fileinfo, "_tree_size", lambda *a: calls.append(a) or (0, 0, False))
    again = run("files.stats", mode="usage", path=str(home))
    assert again.data.get("cached") is True and calls == []


def test_stats_info(home):
    (home / "Documents" / "n.txt").write_bytes(b"x" * 2048)
    d = run("files.stats", mode="info", path="Documents/n.txt").data
    assert d["type"] == "file" and d["size"] == 2048 and d["sizeText"] == "2.0 KB"
    f = run("files.stats", mode="info", path="Documents").data
    assert f["type"] == "folder" and f["files"] == 1          # .env is never counted
    with pytest.raises(ToolError):
        run("files.stats", mode="bogus", path="Documents")


def test_manifests_exist_and_are_tier_zero():
    import yaml

    root = Path(__file__).resolve().parent.parent / "skills"
    for name in ("files.inspect", "files.stats"):
        m = yaml.safe_load((root / f"{name}.yaml").read_text(encoding="utf-8"))
        assert m["name"] == name and m["risk_tier"] == 0 and "files:read" in m["scopes"]


# ------------------------------------------------------------------------------------------------ uploads
def test_upload_limits_endpoint(client):
    from aria.knowledge.uploads import MAX_UPLOAD_BYTES

    lim = client.get("/v1/uploads/limits").json()
    assert lim["maxBytes"] == MAX_UPLOAD_BYTES and lim["imageMaxBytes"] == 10 * 1024 * 1024
    assert {".pdf", ".docx", ".csv", ".xlsx", ".pptx", ".json", ".html"} <= set(lim["docExt"])


def test_upload_csv_chunks_with_sheet_locators(client):
    from sqlalchemy import select

    from aria.db import Chunk, db

    r = client.post("/v1/uploads", files={"file": ("ledger.csv", csv_bytes(120), "text/csv")})
    assert r.status_code == 200, r.text
    up = r.json()
    assert up["kind"] == "document"
    from aria.api.uploads import resolve_attachments
    doc_id = resolve_attachments("u_harsha", [up["id"]])[0]["docId"]
    with db() as s:
        locs = sorted(c.locator for c in s.execute(select(Chunk).where(Chunk.document_id == doc_id)).scalars())
    assert locs == ["ledger!A101:C121", "ledger!A1:C50", "ledger!A51:C100"]


def test_upload_docx_is_indexed_not_422(client):
    from sqlalchemy import func, select

    from aria.db import Chunk, db

    body = lib_docx() if HAS_DOCX else raw_docx()
    r = client.post("/v1/uploads", files={"file": ("plan.docx", body, "application/octet-stream")})
    assert r.status_code == 200, r.text
    from aria.api.uploads import resolve_attachments
    doc_id = resolve_attachments("u_harsha", [r.json()["id"]])[0]["docId"]
    with db() as s:
        n = s.execute(select(func.count()).select_from(Chunk).where(Chunk.document_id == doc_id)).scalar_one()
    assert n >= 1


def test_upload_rejects_unknown_types_with_the_accept_list(client):
    r = client.post("/v1/uploads", files={"file": ("x.exe", b"MZ\x90\x00", "application/octet-stream")})
    assert r.status_code == 422 and "docx" in r.json()["detail"]


def test_inspect_pages_through_long_text_with_offset(home):
    p = home / "Documents" / "mid.txt"
    p.write_text("A" * 5000 + "B" * 5000)
    first = run("files.inspect", path=str(p)).data
    assert first["range"] == [0, 4500] and first["nextOffset"] == 4500 and "ingested" not in first
    nxt = run("files.inspect", path=str(p), offset=first["nextOffset"], max_chars=6000).data
    assert nxt["range"] == [4500, 10000] and "nextOffset" not in nxt and "B" * 100 in nxt["content"]


def test_inspect_large_image_has_no_attachment(home, monkeypatch):
    monkeypatch.setattr(fileinfo, "IMAGE_VISION_MAX", 10)
    (home / "Pictures").mkdir()
    (home / "Pictures" / "big.png").write_bytes(PNG)
    d = run("files.inspect", path="Pictures/big.png").data
    assert "attachment" not in d and "too large" in d["spoken"]


def test_builtin_office_reader_refuses_zip_bombs(monkeypatch):
    """A tiny upload that would decompress to something huge is refused before it is unpacked."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "<w:document xmlns:w='x'>" + " " * 4096 + "</w:document>")
    monkeypatch.setattr(X, "MAX_XML_BYTES", 1024)
    with pytest.raises(X.ExtractError, match="too large"):
        X._docx_builtin(buf.getvalue())


def test_builtin_xlsx_ignores_absurd_cell_refs():
    """A crafted cell reference far past Excel's last column must not allocate a giant row."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f"<workbook xmlns='{ns}' xmlns:r='{rel}'><sheets>"
                                      "<sheet name='S' sheetId='1' r:id='rId1'/></sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   "<Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'>"
                   "<Relationship Id='rId1' Target='worksheets/sheet1.xml'/></Relationships>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet xmlns='{ns}'><sheetData><row r='1'>"
                   "<c r='A1' t='inlineStr'><is><t>name</t></is></c>"
                   "<c r='ZZZZZZZZ1'><v>1</v></c></row></sheetData></worksheet>")
    sheets = X._sheets_xlsx_builtin(buf.getvalue(), 50)
    assert sheets[0]["rows"][0] == ["name"]
