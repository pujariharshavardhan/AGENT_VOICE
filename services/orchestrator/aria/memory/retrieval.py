"""Memory READ path (§6.2 Figure 4) — synchronous, 120 ms budget, runs in parallel with LLM prefill.

query expansion → parallel fan-out (vector+lexical over documents, semantic + episodic memory, working)
→ fuse + rerank → budget + cite.

Retrieval rail (§10.2) runs here: any candidate carrying injection markers is stripped from the context,
its indicators recorded as tainted, and the attempt surfaced to the user."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..config import get_settings
from ..security.guardrails import detect_injection, tainted_indicators
from .embeddings import content_tokens
from .index import Hit
from .store import index, reranker

_s = get_settings()


@dataclass
class Retrieved:
    chunks: list[dict[str, Any]] = field(default_factory=list)       # grounded document chunks w/ citations
    memories: list[dict[str, Any]] = field(default_factory=list)     # semantic + episodic
    procedural: list[str] = field(default_factory=list)
    quarantined: list[dict[str, Any]] = field(default_factory=list)  # stripped for injection
    tainted: set[str] = field(default_factory=set)
    restricted_matches: int = 0                                      # relevant docs the caller cannot see
    expanded_query: str = ""
    timings: dict[str, float] = field(default_factory=dict)
    candidates: int = 0

    @property
    def grounded(self) -> bool:
        return bool(self.chunks)


def expand_query(q: str, working: dict[str, Any], now: datetime) -> str:
    """Resolve pronouns, relative dates and references against working memory (§6.3 Retrieve)."""
    out = q
    refs = working.get("refs", {})
    if refs.get("topic") and re.search(r"\b(it|that|this|them|those|the same)\b", q, re.I):
        out += f" {refs['topic']}"
    if re.search(r"\btomorrow\b", q, re.I):
        out += " " + (now + timedelta(days=1)).strftime("%A %d %B")
    if re.search(r"\btoday\b", q, re.I):
        out += " " + now.strftime("%A %d %B")
    return out


def retrieve(query: str, *, subject: str, groups: list[str], working: dict[str, Any],
             now: datetime, want_docs: bool = True, want_memory: bool = True) -> Retrieved:
    t0 = time.perf_counter()
    r = Retrieved(expanded_query=expand_query(query, working, now))
    q = r.expanded_query
    gset = set(groups)

    def doc_ok(p: dict) -> bool:          # ACL enforced inside traversal
        return p.get("type") == "chunk" and bool(gset & set(p.get("acl", [])))

    def mem_ok(p: dict) -> bool:          # memory scoped by speaker — never another subject's
        return p.get("type") == "memory" and p.get("subject") == subject

    cands: list[Hit] = []
    if want_docs:
        cands += index.search(q, doc_ok, limit=_s.rerank_candidates)
    if want_memory:
        cands += index.search(q, mem_ok, limit=20)
    r.candidates = len(cands)
    r.timings["fanout_ms"] = round((time.perf_counter() - t0) * 1000, 2)

    t1 = time.perf_counter()
    ranked = reranker.score(q, cands)
    r.timings["rerank_ms"] = round((time.perf_counter() - t1) * 1000, 2)

    qterms = set(content_tokens(query))
    for h in ranked:
        p = h.payload
        if p["type"] == "chunk":
            if h.score < _s.grounding_min_score or len(r.chunks) >= _s.context_chunks:
                continue
            inj = detect_injection(h.text)
            if p.get("quarantined") or not inj.ok:
                inj = inj if not inj.ok else detect_injection(h.text)
                r.quarantined.append({"id": h.id, "title": p["title"], "locator": p.get("locator", ""),
                                      "quote": inj.quote or h.text[:200]})
                r.tainted |= tainted_indicators(h.text)
                continue
            r.chunks.append({"id": h.id, "docId": p["doc_id"], "title": p["title"], "locator": p.get("locator", ""),
                             "uri": p.get("uri", ""), "section": p.get("section", ""), "text": h.text,
                             "score": h.score, "corpus": p.get("corpus", "")})
        else:
            if h.score < 0.12 or len(r.memories) >= 6:
                continue
            r.memories.append({"id": h.id, "kind": p.get("kind"), "content": h.text, "score": h.score})

    # Does a relevant document exist that this user may not see? Say so rather than answer worse (§6.3).
    if want_docs and len(r.chunks) < 2 and qterms:
        hidden = index.search(q, lambda p: p.get("type") == "chunk" and not (gset & set(p.get("acl", []))), limit=5)
        r.restricted_matches = sum(1 for h in reranker.score(q, hidden) if h.score >= _s.grounding_min_score + 0.1)
    r.timings["total_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return r
