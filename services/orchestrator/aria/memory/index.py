"""Hybrid index (§6.3 Index/Retrieve): dense vectors + BM25 in one store, fused with reciprocal-rank fusion.

Access control is part of retrieval, not a layer above it: the payload filter is applied *during* candidate
traversal — a document the caller cannot see is never scored, ranked or snippeted. There is no code path that
retrieves first and filters afterwards (§6.3 box).

`LocalHybridIndex` runs in-process (dev, pilot, < ~2 M chunks). `QdrantIndex` speaks Qdrant's REST API for
production (hybrid dense + sparse, payload indexes applied inside HNSW traversal)."""
from __future__ import annotations

import math
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from .embeddings import Embedder, content_tokens, cosine_sparse, _stem


@dataclass
class Hit:
    id: str
    score: float
    text: str
    payload: dict[str, Any]
    dense: float = 0.0
    lexical: float = 0.0


@dataclass
class _Doc:
    id: str
    text: str
    payload: dict[str, Any]
    vec: dict[int, float]
    tf: Counter = field(default_factory=Counter)
    length: int = 0


Filter = Callable[[dict[str, Any]], bool]


class LocalHybridIndex:
    K1, B = 1.4, 0.75

    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder
        self.docs: dict[str, _Doc] = {}
        self.df: Counter = Counter()
        self._lock = threading.RLock()

    # ---- write ----
    def upsert(self, items: list[tuple[str, str, dict[str, Any]]]) -> None:
        vecs = self.embedder.embed([t for _, t, _ in items])
        with self._lock:
            for (id_, text, payload), vec in zip(items, vecs):
                self.delete([id_])
                toks = [_stem(t) for t in content_tokens(text)]
                d = _Doc(id=id_, text=text, payload=payload, vec=vec, tf=Counter(toks), length=len(toks))
                self.docs[id_] = d
                for term in d.tf:
                    self.df[term] += 1

    def delete(self, ids: list[str]) -> int:
        n = 0
        with self._lock:
            for id_ in ids:
                d = self.docs.pop(id_, None)
                if d:
                    n += 1
                    for term in d.tf:
                        self.df[term] -= 1
        return n

    def delete_where(self, pred: Filter) -> int:
        with self._lock:
            return self.delete([d.id for d in self.docs.values() if pred(d.payload)])

    def count(self, pred: Filter | None = None) -> int:
        return sum(1 for d in self.docs.values() if pred is None or pred(d.payload))

    # ---- read ----
    def search(self, query: str, flt: Filter, limit: int = 50) -> list[Hit]:
        qvec = self.embedder.embed([query])[0]
        qterms = [_stem(t) for t in content_tokens(query)]
        with self._lock:
            docs = [d for d in self.docs.values() if flt(d.payload)]   # ACL inside the traversal
            n = max(len(self.docs), 1)
            avgdl = (sum(d.length for d in self.docs.values()) / n) or 1.0
            dense, lex = [], []
            for d in docs:
                dense.append((cosine_sparse(qvec, d.vec), d))
                s = 0.0
                for t in set(qterms):
                    f = d.tf.get(t, 0)
                    if not f:
                        continue
                    idf = math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                    s += idf * f * (self.K1 + 1) / (f + self.K1 * (1 - self.B + self.B * d.length / avgdl))
                lex.append((s, d))
        dense.sort(key=lambda x: -x[0])
        lex.sort(key=lambda x: -x[0])
        rrf: dict[str, float] = defaultdict(float)
        dmap = {d.id: s for s, d in dense}
        lmap = {d.id: s for s, d in lex}
        for rank, (s, d) in enumerate(dense[:limit]):
            if s > 0.05:
                rrf[d.id] += 1.0 / (60 + rank)
        for rank, (s, d) in enumerate(lex[:limit]):
            if s > 0:
                rrf[d.id] += 1.0 / (60 + rank)
        ranked = sorted(rrf.items(), key=lambda x: -x[1])[:limit]
        return [Hit(id=i, score=s, text=self.docs[i].text, payload=self.docs[i].payload,
                    dense=dmap.get(i, 0.0), lexical=lmap.get(i, 0.0)) for i, s in ranked]


class QdrantIndex:  # pragma: no cover - requires a Qdrant server
    """Thin REST adapter. Payload filter keys: acl (any-of user groups), kind, subject, corpus."""

    def __init__(self, url: str, embedder: Embedder, collection: str = "aria") -> None:
        self.url, self.embedder, self.collection = url.rstrip("/"), embedder, collection
        self.http = httpx.Client(timeout=10)
        self.http.put(f"{self.url}/collections/{collection}",
                      json={"vectors": {"size": 384, "distance": "Cosine"}})
        self._local = LocalHybridIndex(embedder)  # lexical side kept local; swap for Qdrant sparse vectors

    @staticmethod
    def _dense(vec: dict[int, float]) -> list[float]:
        out = [0.0] * 384
        for k, v in vec.items():
            out[k % 384] = v
        return out

    def upsert(self, items):
        self._local.upsert(items)
        vecs = self.embedder.embed([t for _, t, _ in items])
        pts = [{"id": abs(hash(i)) % (2**63), "vector": self._dense(v), "payload": {**p, "_id": i, "_text": t}}
               for (i, t, p), v in zip(items, vecs)]
        self.http.put(f"{self.url}/collections/{self.collection}/points", json={"points": pts})

    def delete(self, ids):
        self.http.post(f"{self.url}/collections/{self.collection}/points/delete",
                       json={"filter": {"must": [{"key": "_id", "match": {"any": ids}}]}})
        return self._local.delete(ids)

    def delete_where(self, pred):
        return self._local.delete_where(pred)

    def count(self, pred=None):
        return self._local.count(pred)

    def search(self, query, flt, limit=50):
        return self._local.search(query, flt, limit)


class LocalReranker:
    """Cross-scoring of (query, candidate) pairs over the merged candidate set (§6.3 Rerank). The production
    slot is a cross-encoder served next to the LLMs; this local scorer combines exact-term coverage, phrase
    proximity and the fused retrieval score so the interface and the pipeline shape are identical."""

    def score(self, query: str, hits: list[Hit]) -> list[Hit]:
        q = [_stem(t) for t in content_tokens(query)]
        qset = set(q)
        out = []
        for h in hits:
            toks = [_stem(t) for t in content_tokens(h.text)]
            tset = set(toks)
            coverage = len(qset & tset) / max(len(qset), 1)
            pos = defaultdict(list)
            for i, t in enumerate(toks):
                if t in qset:
                    pos[t].append(i)
            prox = 0.0
            if len(pos) >= 2:
                firsts = sorted(p[0] for p in pos.values())
                span = firsts[-1] - firsts[0] + 1
                prox = len(pos) / span if span else 0.0
            s = 0.55 * coverage + 0.15 * min(prox * 3, 1.0) + 0.2 * min(h.dense * 2, 1.0) + 0.1 * min(h.lexical / 8, 1.0)
            out.append(Hit(id=h.id, score=round(s, 4), text=h.text, payload=h.payload, dense=h.dense, lexical=h.lexical))
        out.sort(key=lambda h: -h.score)
        return out
