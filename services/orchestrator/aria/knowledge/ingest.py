"""Knowledge pipeline (§6.3): ingest → chunk → embed → index → (retrieve/rerank/ground elsewhere) → refresh.

- Every document keeps source URI, owner, ACL and version.
- Chunking is structure-aware: split on headings, 300–600 tokens with ~15% overlap, and the document title and
  section path are prepended so an isolated chunk is still interpretable.
- Change feed: a checksum per document; when a source changes, its chunks are invalidated and rebuilt. Stale
  citations are worse than missing ones.
- Ingestion-time retrieval rail: chunks with injection markers are flagged `quarantined` up front."""
from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import delete, func, select

from ..db import Chunk, Document, db, iso, utcnow
from ..memory.store import index
from ..security.guardrails import detect_injection

log = logging.getLogger("aria.ingest")
MAX_TOKENS, MIN_TOKENS, OVERLAP = 420, 60, 0.15


def _front_matter(raw: str) -> tuple[dict[str, Any], str]:
    if raw.startswith("---"):
        _, fm, body = raw.split("---", 2)
        return yaml.safe_load(fm) or {}, body.strip()
    return {}, raw


def chunk_markdown(title: str, body: str) -> list[dict[str, str]]:
    sections: list[tuple[list[str], list[str]]] = []
    path: list[str] = []
    buf: list[str] = []
    for line in body.splitlines():
        m = re.match(r"^(#{1,4})\s+(.*)", line)
        if m:
            if buf:
                sections.append((list(path), buf))
                buf = []
            level = len(m.group(1))
            path = path[: level - 1] + [m.group(2).strip()]
        else:
            buf.append(line)
    if buf:
        sections.append((list(path), buf))

    chunks: list[dict[str, str]] = []
    page = 1
    for sec_path, lines in sections:
        text = "\n".join(lines).strip()
        pm = re.findall(r"\[p\.(\d+)\]", text)
        if pm:
            page = int(pm[0])
        text = re.sub(r"\[p\.\d+\]\s*", "", text)
        if not text:
            continue
        words = text.split()
        step = int(MAX_TOKENS * (1 - OVERLAP))
        starts = range(0, max(len(words) - int(MAX_TOKENS * OVERLAP), 1), step) if len(words) > MAX_TOKENS else [0]
        for st in starts:
            piece = " ".join(words[st: st + MAX_TOKENS])
            section = " › ".join(sec_path)
            header = f"{title}" + (f" › {section}" if section else "")
            chunks.append({"section": section, "locator": f"p.{page}" + (f" §{sec_path[-1].split()[0]}" if sec_path and
                           re.match(r'^\d', sec_path[-1]) else ""), "text": f"{header}\n{piece}"})
    # merge tiny tail chunks into their predecessor
    merged: list[dict[str, str]] = []
    for c in chunks:
        if merged and len(c["text"].split()) < MIN_TOKENS // 3 and merged[-1]["section"] == c["section"]:
            merged[-1]["text"] += "\n" + c["text"].split("\n", 1)[-1]
        else:
            merged.append(c)
    return merged


def ingest_file(path: Path, corpus: str) -> tuple[str, int, bool]:
    raw = path.read_text(encoding="utf-8")
    fm, body = _front_matter(raw)
    checksum = hashlib.sha256(raw.encode()).hexdigest()[:32]
    doc_id = "d_" + hashlib.blake2b(f"{corpus}/{path.name}".encode(), digest_size=6).hexdigest()
    title = fm.get("title", path.stem)
    with db() as s:
        doc = s.get(Document, doc_id)
        if doc and doc.checksum == checksum:
            return doc_id, 0, False
        old_ids = [c.id for c in s.execute(select(Chunk).where(Chunk.document_id == doc_id)).scalars()]
        s.execute(delete(Chunk).where(Chunk.document_id == doc_id))
        if doc is None:
            doc = Document(id=doc_id, corpus=corpus, title=title, uri="")
            s.add(doc)
        doc.title, doc.owner = title, fm.get("owner", "")
        doc.acl = fm.get("acl", ["all"])
        doc.uri = fm.get("uri", f"aria://{corpus}/{path.name}")
        doc.version, doc.checksum, doc.updated_at = str(fm.get("version", "1")), checksum, utcnow()
        rows = []
        for i, c in enumerate(chunk_markdown(title, body)):
            quarantined = not detect_injection(c["text"]).ok
            rows.append(Chunk(id=f"{doc_id}_c{i}", document_id=doc_id, corpus=corpus, title=title,
                              section=c["section"], locator=c["locator"], text=c["text"], acl=doc.acl,
                              quarantined=quarantined))
        s.add_all(rows)
        acl, uri = doc.acl, doc.uri
    index.delete(old_ids)
    index.upsert([(r.id, r.text, {"type": "chunk", "acl": acl, "corpus": corpus, "doc_id": doc_id, "title": title,
                                  "locator": r.locator, "section": r.section, "uri": uri,
                                  "quarantined": r.quarantined}) for r in rows])
    return doc_id, len(rows), True


def ingest_corpora(root: Path) -> dict[str, int]:
    stats: dict[str, int] = {}
    if not root.exists():
        return stats
    for corpus_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        n = 0
        for f in sorted(corpus_dir.glob("*.md")):
            _, count, changed = ingest_file(f, corpus_dir.name)
            n += count if changed else 0
        stats[corpus_dir.name] = n
    return stats


def rebuild_index_from_record() -> int:
    """The index is derived: rebuild it from Postgres (e.g. after a restart or embedding-model change)."""
    with db() as s:
        rows = s.execute(select(Chunk, Document).join(Document, Document.id == Chunk.document_id)).all()
    index.upsert([(c.id, c.text, {"type": "chunk", "acl": c.acl, "corpus": c.corpus, "doc_id": c.document_id,
                                  "title": c.title, "locator": c.locator, "section": c.section, "uri": d.uri,
                                  "quarantined": c.quarantined}) for c, d in rows])
    return len(rows)


def corpora_summary() -> list[dict[str, Any]]:
    with db() as s:
        docs = s.execute(select(Document)).scalars().all()
        counts = dict(s.execute(select(Chunk.corpus, func.count()).group_by(Chunk.corpus)).all())
    out: dict[str, dict[str, Any]] = {}
    for d in docs:
        c = out.setdefault(d.corpus, {"id": d.corpus, "name": d.corpus.replace("_", " ").title(), "owner": d.owner,
                                      "acl": set(), "docs": 0, "chunks": counts.get(d.corpus, 0),
                                      "updatedAt": iso(d.updated_at), "documents": []})
        c["docs"] += 1
        c["acl"] |= set(d.acl)
        c["documents"].append({"id": d.id, "title": d.title, "uri": d.uri, "acl": d.acl, "version": d.version})
        if iso(d.updated_at) > c["updatedAt"]:
            c["updatedAt"] = iso(d.updated_at)
    for c in out.values():
        c["acl"] = sorted(c["acl"])
    return list(out.values())
