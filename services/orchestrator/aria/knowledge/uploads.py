"""Document uploads (v1.2): user-provided files enter the same knowledge pipeline as connector content — chunked,
embedded, ACL-tagged and scanned by the retrieval rail. Front matter in an upload is never trusted: the ACL comes
from the request, and the uploader must be able to read what they upload."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml
from sqlalchemy import delete, func, select

from ..db import Chunk, Document, db
from ..memory.store import index
from . import extract as extractor

MAX_UPLOAD_BYTES = 25 * 1024 * 1024          # documents (both /v1/uploads and /v1/knowledge/documents)
IMAGE_MAX_BYTES = 10 * 1024 * 1024           # chat images sent to a vision model
TEXT_EXT = {".md", ".markdown", ".txt"}
CONVERTED_EXT = {".docx", ".csv", ".tsv", ".xlsx", ".pptx", ".json", ".html", ".htm"}
DOC_EXT = {".pdf"} | TEXT_EXT | CONVERTED_EXT


def _slug(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", Path(name).stem).strip("-").lower()[:60]
    return stem or "document"


def pdf_to_markdown(data: bytes) -> str:
    """One section per page with a [p.N] locator so citations open at the right page (§6.3 Ingest)."""
    return extractor.extract(data, ".pdf")["text"]


def limits() -> dict:
    return {"maxBytes": MAX_UPLOAD_BYTES, "imageMaxBytes": IMAGE_MAX_BYTES, "docExt": sorted(DOC_EXT),
            "imageExt": [".png", ".jpg", ".jpeg", ".webp", ".gif"]}


def _mb(n: int) -> str:
    return f"{n // (1024 * 1024)} MB"


def upload_to_markdown(filename: str, data: bytes) -> str:
    """Any supported document → markdown for chunking. Spreadsheets/slides carry locator headings."""
    ext = Path(filename).suffix.lower()
    if ext in TEXT_EXT:
        body = data.decode("utf-8", errors="replace")
        if body.startswith("---") and body.count("---") >= 2:
            body = body.split("---", 2)[-1]
        return body
    if ext not in DOC_EXT:
        raise ValueError("unsupported file type (use " + ", ".join(sorted(DOC_EXT)) + ")")
    body, _ = extractor.to_markdown(data, ext, name=filename)
    return body


def save_upload(root: Path, *, filename: str, data: bytes, corpus: str, acl: list[str], owner: str) -> Path:
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"file is larger than {_mb(MAX_UPLOAD_BYTES)}")
    body = upload_to_markdown(filename, data)          # ExtractError is a ValueError → a clear 422
    if not body.strip():
        raise ValueError("no extractable text in the file")
    return save_markdown(root, filename=filename, body=body, corpus=corpus, acl=acl, owner=owner)


def save_markdown(root: Path, *, filename: str, body: str, corpus: str, acl: list[str], owner: str) -> Path:
    """Write already-extracted text into a corpus folder with trusted front matter (ACL from the caller)."""
    target_dir = root / corpus
    target_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix.lower()
    # converted formats keep their extension in the slug so report.csv and report.docx don't overwrite each other
    path = target_dir / (f"{_slug(filename)}-{ext[1:]}.md" if ext in CONVERTED_EXT else f"{_slug(filename)}.md")
    fm = yaml.safe_dump({"title": Path(filename).name, "owner": owner, "acl": acl, "version": 1,
                         "uri": f"aria://{corpus}/{Path(filename).name}"}, sort_keys=False, allow_unicode=True)
    path.write_text(f"---\n{fm}---\n{body}\n", encoding="utf-8")
    return path


def refine_locators(doc_id: str, filename: str) -> int:
    """Spreadsheet chunks cite ``Sheet1!A1:F50`` and slide chunks ``s.N`` instead of the default page locator.
    Runs after ingest_file; updates the record and the index metadata. Returns the number of chunks changed."""
    kind = extractor.kind_for_ext(Path(filename).suffix)
    if not kind:
        return 0
    changed: list[Chunk] = []
    with db() as s:
        doc = s.get(Document, doc_id)
        if not doc:
            return 0
        uri = doc.uri
        for c in s.execute(select(Chunk).where(Chunk.document_id == doc_id)).scalars():
            loc = extractor.refine_locator(c.section or "", kind)
            if loc and loc != c.locator:
                c.locator = loc
                changed.append(c)
        rows = [(c.id, c.text, {"type": "chunk", "acl": c.acl, "corpus": c.corpus, "doc_id": doc_id, "title": c.title,
                                "locator": c.locator, "section": c.section, "uri": uri,
                                "quarantined": c.quarantined}) for c in changed]
    if rows:
        index.upsert(rows)
    return len(rows)


def ingest_upload(path: Path, corpus: str, filename: str) -> tuple[str, int, bool]:
    """ingest_file + format-aware locators. Use this for uploads instead of calling ingest_file directly."""
    from .ingest import ingest_file

    doc_id, n, changed = ingest_file(path, corpus)
    if changed:
        refine_locators(doc_id, filename)
    return doc_id, n, changed


def doc_id_for(corpus: str, filename: str) -> str:
    return "d_" + hashlib.blake2b(f"{corpus}/{filename}".encode(), digest_size=6).hexdigest()


def delete_document(root: Path, doc_id: str) -> bool:
    with db() as s:
        doc = s.get(Document, doc_id)
        if not doc:
            return False
        ids = [c.id for c in s.execute(select(Chunk).where(Chunk.document_id == doc_id)).scalars()]
        s.execute(delete(Chunk).where(Chunk.document_id == doc_id))
        corpus = doc.corpus
        s.delete(doc)
    index.delete(ids)
    folder = root / corpus
    if folder.exists():
        for f in folder.glob("*.md"):
            if doc_id_for(corpus, f.name) == doc_id:
                f.unlink()
    return True


def quarantined_count(doc_id: str) -> int:
    with db() as s:
        return s.execute(select(func.count()).select_from(Chunk).where(Chunk.document_id == doc_id,
                                                                       Chunk.quarantined.is_(True))).scalar_one()
