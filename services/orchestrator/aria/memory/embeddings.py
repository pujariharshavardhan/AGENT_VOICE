"""Embedding slot (§6.3 Embed). The model identity is pinned in config; changing it requires a re-index.

- `local`  : feature-hashing embedder (unigrams + bigrams + char trigrams → 384 signed dims). Zero
             dependencies, deterministic, good enough for hybrid retrieval with BM25 doing the heavy lifting.
- `openai` : any OpenAI-compatible /v1/embeddings server inside the perimeter (vLLM, TEI, Ollama)."""
from __future__ import annotations

import hashlib
import math
import re

import httpx

DIM = 384
_TOKEN = re.compile(r"[a-z0-9]+(?:[.'-][a-z0-9]+)*")
STOP = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are", "was", "were", "be", "it", "that",
    "this", "with", "as", "at", "by", "from", "we", "you", "i", "my", "our", "your", "me", "do", "did", "does",
    "what", "about", "can", "could", "would", "should", "will", "please", "hey", "aria", "tell", "us", "they",
    "them", "their", "there", "have", "has", "had", "not", "no", "so", "if", "then", "than", "which", "who",
}


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower())]


def content_tokens(text: str) -> list[str]:
    return [t for t in tokenize(text) if t not in STOP and len(t) > 1]


def _h(s: str) -> tuple[int, float]:
    d = hashlib.blake2b(s.encode(), digest_size=8).digest()
    v = int.from_bytes(d, "little")
    return v % DIM, (1.0 if (v >> 63) & 1 else -1.0)


def _stem(t: str) -> str:
    for suf in ("ing", "ies", "es", "s", "ed"):
        if len(t) > 4 and t.endswith(suf):
            return t[: -len(suf)]
    return t


def hash_embed(text: str) -> dict[int, float]:
    toks = [_stem(t) for t in content_tokens(text)]
    vec: dict[int, float] = {}

    def add(feat: str, w: float) -> None:
        i, sgn = _h(feat)
        vec[i] = vec.get(i, 0.0) + sgn * w

    for t in toks:
        add("u:" + t, 1.0)
        for k in range(len(t) - 2):
            add("c:" + t[k:k + 3], 0.25)
    for a, b in zip(toks, toks[1:]):
        add(f"b:{a}_{b}", 0.6)
    n = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {k: v / n for k, v in vec.items()}


def cosine_sparse(a: dict[int, float], b: dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(k, 0.0) for k, v in a.items())


class Embedder:
    def __init__(self, provider: str = "local", base_url: str = "", api_key: str = "", model: str = "") -> None:
        self.provider, self.base_url, self.api_key, self.model = provider, base_url, api_key, model

    def embed(self, texts: list[str]) -> list[dict[int, float]]:
        if self.provider == "openai":  # pragma: no cover - needs a server
            r = httpx.post(f"{self.base_url}/embeddings", json={"model": self.model, "input": texts},
                           headers={"Authorization": f"Bearer {self.api_key}"}, timeout=30)
            r.raise_for_status()
            out = []
            for item in r.json()["data"]:
                out.append({i: float(v) for i, v in enumerate(item["embedding"])})
            return out
        return [hash_embed(t) for t in texts]
