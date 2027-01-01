"""Google Search grounding through the Gemini API (when a Gemini key is configured).

The keyless engines (DuckDuckGo / Bing HTML) often refuse automated queries, which left web search empty for
shopping, prices, "best X" and fresh news. Gemini's `google_search` tool runs a real Google search and returns an
answer written from the results plus the sources it used. Used as the first choice for research answers and as the
fallback for raw web search. No key → this module reports unavailable and callers use the keyless path."""
from __future__ import annotations

import os
from typing import Any

import httpx

from ..config import get_settings
from .http import WebError

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MODEL = "gemini-3.5-flash-lite"

_client: httpx.AsyncClient | None = None


def key() -> str | None:
    s = get_settings()
    if s.llm_api_key and "generativelanguage.googleapis.com" in (s.llm_base_url or ""):
        return s.llm_api_key
    return os.environ.get("GEMINI_API_KEY") or None


def available() -> bool:
    return bool(key()) and os.environ.get("ARIA_WEB_OFFLINE", "0") not in {"1", "true"}


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=5.0))
    return _client


async def search(query: str) -> dict[str, Any]:
    """{"answer": text, "results": [{title, url, snippet, site}], "queries": [...]} — raises WebError."""
    k = key()
    if not k:
        raise WebError("Google search isn't configured")
    body = {"contents": [{"parts": [{"text": query[:800]}]}], "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900}}
    try:
        r = await _http().post(API.format(model=os.environ.get("ARIA_GROUNDING_MODEL", MODEL)), json=body,
                               headers={"x-goog-api-key": k})
    except httpx.HTTPError as e:
        raise WebError("Google search didn't respond") from e
    if r.status_code != 200:
        raise WebError(f"Google search returned an error ({r.status_code})")
    j = r.json()
    cand = (j.get("candidates") or [{}])[0]
    answer = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if isinstance(p, dict)).strip()
    gm = cand.get("groundingMetadata") or {}
    chunks = gm.get("groundingChunks") or []
    # the sentences each source supports → that source's snippet
    snippets: dict[int, list[str]] = {}
    for sup in gm.get("groundingSupports") or []:
        text = ((sup.get("segment") or {}).get("text") or "").strip()
        for i in sup.get("groundingChunkIndices") or []:
            if text and len(snippets.setdefault(i, [])) < 2:
                snippets[i].append(text)
    results, seen = [], set()
    for i, ch in enumerate(chunks):
        web = ch.get("web") or {}
        title, url = (web.get("title") or "").strip(), (web.get("uri") or "").strip()
        if not url or (title, url) in seen:
            continue
        seen.add((title, url))
        results.append({"title": title or "Source", "url": url, "site": title or "web",
                        "snippet": " ".join(snippets.get(i, []))[:300]})
    if not answer and not results:
        raise WebError("Google search found nothing for that")
    return {"answer": answer, "results": results[:8], "queries": gm.get("webSearchQueries") or []}
