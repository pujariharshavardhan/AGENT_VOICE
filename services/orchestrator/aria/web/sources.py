"""AYRA's key-less web sources. Every function returns plain dicts shaped like the `Card` union in
contracts/session-events.ts:

    {"card": <Card>, "spoken": "<1-3 sentences for TTS>", "sources": [{"title": ..., "url": ...}]}

(`answer` returns {"cards": [...], "spoken", "sources"}), or raises `WebError` with a sentence AYRA can say."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import httpx

from . import http
from .http import WebError, get, get_json, is_public_url_async
from .facts import rank_titles, relation_answer
from .parsers import (
    clean_ws, ddg_is_challenge, extract_reader, extract_sentences, extract_yt_initial_data, first_sentences,
    format_quantity, format_wikidata_time, keyword_query, parse_bing, parse_ddg, parse_rss, parse_youtube,
    relevant_results, site_of, speakable, split_sentences, wmo,
)

Result = dict[str, Any]
MAX_PAGE_BYTES = 2 * 1024 * 1024


def _link(title: str, url: str) -> dict[str, str]:
    return {"title": title, "url": url}


# ======================================================================= entity (Wikipedia + Wikidata)

_WD_FACTS: list[tuple[str, str, int]] = [  # (property, label, max values)
    ("P569", "Born", 1), ("P19", "Birthplace", 1), ("P106", "Occupation", 3), ("P39", "Position", 2),
    ("P17", "Country", 1), ("P1082", "Population", 1), ("P571", "Founded", 1), ("P856", "Website", 1),
]


def _best_claims(claims: list[dict[str, Any]], n: int, current_only: bool = False) -> list[dict[str, Any]]:
    claims = [c for c in claims if c.get("rank") != "deprecated" and c.get("mainsnak", {}).get("datavalue")]
    preferred = [c for c in claims if c.get("rank") == "preferred"]
    if current_only:  # positions: prefer ones without an end time (P582)
        cur = [c for c in claims if "P582" not in (c.get("qualifiers") or {})]
        pool = [c for c in preferred if c in cur] or cur or preferred or claims[-n:][::-1]
    else:
        pool = preferred or claims
    return pool[:n]


async def _wikidata_facts(qid: str) -> list[dict[str, str]]:
    """Readable facts from Wikidata Special:EntityData, with item labels resolved in one wbgetentities call."""
    data = await get_json(f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json", source="Wikidata", headers=http.WIKIMEDIA_HEADERS)
    ent = (data.get("entities") or {}).get(qid) or next(iter((data.get("entities") or {}).values()), {})
    claims = ent.get("claims") or {}
    raw: list[tuple[str, list[Any]]] = []
    need: set[str] = set()
    is_human = any(((c.get("mainsnak") or {}).get("datavalue") or {}).get("value", {}).get("id") == "Q5"
                   for c in claims.get("P31") or [] if isinstance(((c.get("mainsnak") or {}).get("datavalue") or {})
                                                                .get("value"), dict))
    for prop, label, n in _WD_FACTS:
        if is_human and prop in {"P1082", "P571", "P17"}:   # place/organisation facts never describe a person
            continue
        cs = claims.get(prop)
        if not cs:
            continue
        if prop == "P1082":  # latest population figure is usually last or preferred
            picked = _best_claims(cs, 1) if any(c.get("rank") == "preferred" for c in cs) else cs[-1:]
        else:
            picked = _best_claims(cs, n, current_only=(prop == "P39"))
        vals: list[Any] = []
        for c in picked:
            dv = c["mainsnak"]["datavalue"]
            t, v = dv.get("type"), dv.get("value")
            if t == "wikibase-entityid":
                need.add(v["id"])
                vals.append(("id", v["id"]))
            elif t == "time":
                vals.append(("s", format_wikidata_time(v)))
            elif t == "quantity":
                vals.append(("s", format_quantity(v)))
            elif t == "string":
                vals.append(("s", v))
            elif t == "monolingualtext":
                vals.append(("s", v.get("text", "")))
        if vals:
            raw.append((label, vals))
    labels: dict[str, str] = {}
    if need:
        try:
            lj = await get_json("https://www.wikidata.org/w/api.php", source="Wikidata", headers=http.WIKIMEDIA_HEADERS, params={
                "action": "wbgetentities", "ids": "|".join(sorted(need)[:50]), "props": "labels",
                "languages": "en", "format": "json"})
            for k, e in (lj.get("entities") or {}).items():
                lab = ((e.get("labels") or {}).get("en") or {}).get("value")
                if lab:
                    labels[k] = lab
        except WebError:
            pass
    facts: list[dict[str, str]] = []
    for label, vals in raw:
        strs = [labels.get(v, "") if kind == "id" else v for kind, v in vals]
        strs = [s for s in strs if s]
        if strs:
            value = ", ".join(dict.fromkeys(strs))
            facts.append({"label": label, "value": value[:1].upper() + value[1:] if label == "Occupation" else value})
    return facts


async def entity(query: str) -> Result:
    """Person/place/thing lookup. Sources: Wikipedia search API → Wikipedia REST page summary (description,
    image) → Wikidata EntityData (facts). Disambiguation pages are skipped in favour of the next hit."""
    query = re.sub(r"^(?:the|a|an)\s+", "", clean_ws(query).strip(" ?.!,"), flags=re.I)
    if not query:
        raise WebError("Who or what should I look up?")
    sj = await get_json("https://en.wikipedia.org/w/api.php", source="Wikipedia", headers=http.WIKIMEDIA_HEADERS, params={
        "action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 8})
    hits = ((sj.get("query") or {}).get("search")) or []
    if not hits:
        raise WebError(f"I couldn't find anything on Wikipedia about {query}.")
    # Exact title first, then "<query> (qualifier)" — "Python" → Python (programming language), not Monty Python.
    hits = rank_titles(hits, query)
    summary: dict[str, Any] | None = None
    for h in hits[:5]:
        title = h.get("title", "")
        try:
            s = await get_json(f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'), safe='')}",
                               source="Wikipedia", headers=http.WIKIMEDIA_HEADERS)
        except WebError:
            continue
        if s.get("type") == "disambiguation" or not s.get("extract"):
            continue
        summary = s
        break
    if summary is None:
        raise WebError(f"Wikipedia only had ambiguous results for {query}.")
    title = summary.get("title") or summary.get("titles", {}).get("normalized", query)
    page_url = ((summary.get("content_urls") or {}).get("desktop") or {}).get("page") or \
        f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
    orig, thumb = summary.get("originalimage") or {}, summary.get("thumbnail") or {}
    image = None
    if orig.get("source") and max(orig.get("width", 0), orig.get("height", 0)) <= 1600:
        image = orig["source"]
    elif thumb.get("source"):
        image = thumb["source"]
    elif orig.get("source"):
        image = orig["source"]
    facts: list[dict[str, str]] = []
    qid = summary.get("wikibase_item")
    intro_t = asyncio.create_task(_intro_safe(title))     # longer intro, for "tell me more"
    if qid:
        try:
            facts = await _wikidata_facts(qid)
        except (WebError, KeyError, TypeError, ValueError):
            facts = []
    extract = clean_ws(summary.get("extract", ""))
    intro = await intro_t
    card: dict[str, Any] = {"kind": "entity", "title": title, "description": extract, "image": image,
                            "facts": facts, "source": _link(f"Wikipedia: {title}", page_url)}
    if summary.get("description"):
        card["subtitle"] = summary["description"]
    sources = [_link(f"Wikipedia: {title}", page_url)]
    if qid:
        sources.append(_link(f"Wikidata: {qid}", f"https://www.wikidata.org/wiki/{qid}"))
    spoken_sents = split_sentences(speakable(extract))[:2]
    kind = "place" if summary.get("coordinates") else \
        "person" if any(f["label"] == "Born" for f in facts) else "thing"
    more = [s for s in split_sentences(speakable(intro or extract)) if s not in spoken_sents
            and not any(s in x or x in s for x in spoken_sents)][:9]
    return {"card": card, "spoken": " ".join(spoken_sents), "sources": sources,
            "ref": {"title": re.sub(r"\s*\(.*\)$", "", title), "kind": kind, "more": more}}


async def _intro_safe(title: str) -> str:
    """The article's whole lead section as plain text (the REST summary is only its first paragraph)."""
    try:
        j = await get_json("https://en.wikipedia.org/w/api.php", source="Wikipedia", headers=http.WIKIMEDIA_HEADERS,
                           params={"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
                                   "titles": title, "redirects": 1, "format": "json"})
        pages = ((j.get("query") or {}).get("pages") or {}).values()
        return clean_ws(next(iter(pages), {}).get("extract", ""))
    except (WebError, StopIteration, AttributeError):
        return ""


# ======================================================================= web search (DuckDuckGo → Bing)

async def _wiki_search(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Wikipedia full-text search with intro extracts (one call). Used as the last-resort search backend and
    as extra grounding for `answer`."""
    j = await get_json("https://en.wikipedia.org/w/api.php", source="Wikipedia", headers=http.WIKIMEDIA_HEADERS,
                       params={"action": "query", "generator": "search", "gsrsearch": query, "gsrlimit": limit,
                               "prop": "extracts|info|pageimages", "inprop": "url", "exintro": 1,
                               "explaintext": 1, "exlimit": limit, "piprop": "thumbnail", "pithumbsize": 800,
                               "redirects": 1, "format": "json"})
    pages = sorted(((j.get("query") or {}).get("pages") or {}).values(), key=lambda p: p.get("index", 0))
    return [{"title": p.get("title", ""), "url": p.get("fullurl") or
             f"https://en.wikipedia.org/wiki/{quote(p.get('title', '').replace(' ', '_'))}",
             "extract": clean_ws(p.get("extract", "")), "image": (p.get("thumbnail") or {}).get("source")}
            for p in pages if p.get("extract")]


DDG_TIMEOUT_S = 2.5
DDG_BACKOFF_S = 600.0
_DDG_BACKOFF_UNTIL = 0.0


async def _search_results(query: str, limit: int) -> list[dict[str, str]]:
    """DuckDuckGo HTML → Bing HTML (as asked, then as keywords) → Wikipedia search. Each engine's results are
    filtered for relevance, because both engines serve unrelated filler to clients they think are bots."""
    key = f"search {limit} {query.lower()}"
    hit = http.cache_get(key)
    if hit is not None:
        return list(hit)
    best: list[dict[str, str]] = []
    global _DDG_BACKOFF_UNTIL
    if time.monotonic() >= _DDG_BACKOFF_UNTIL:
        # DuckDuckGo often answers bots with a 202 challenge or simply hangs; a short timeout plus a back-off keeps
        # every search from paying an 8-second stall before Bing is tried.
        try:
            r = await get("https://html.duckduckgo.com/html/", params={"q": query, "kl": "in-en"},
                          source="DuckDuckGo", ok_statuses=(200, 202), cache=False, timeout=DDG_TIMEOUT_S)
            if ddg_is_challenge(r.status, r.text):
                _DDG_BACKOFF_UNTIL = time.monotonic() + DDG_BACKOFF_S
            else:
                best = relevant_results(parse_ddg(r.text, limit + 4), query)
        except WebError:
            _DDG_BACKOFF_UNTIL = time.monotonic() + DDG_BACKOFF_S
    if len(best) < 2:
        kw = keyword_query(query)
        for q in dict.fromkeys([query, kw]):
            try:
                r = await get("https://www.bing.com/search", params={"q": q, "setlang": "en", "cc": "IN"},
                              source="Bing", cache=False)
            except WebError:
                continue
            got = relevant_results(parse_bing(r.text, limit + 4), query)
            if len(got) > len(best):
                best = got
            if len(best) >= 2:
                break
    if len(best) < 2:
        try:
            wiki = await _wiki_search(keyword_query(query), 3)
        except WebError:
            wiki = []
        seen = {r["url"] for r in best}
        best += [{"title": w["title"], "url": w["url"], "snippet": " ".join(w["extract"].split(". ")[:2])[:300],
                  "site": "en.wikipedia.org"} for w in wiki if w["url"] not in seen]
    seen_urls: set[str] = set()
    results = []
    for r in best:
        if r["url"] not in seen_urls:
            seen_urls.add(r["url"])
            results.append(r)
    results = results[:limit]
    if results:
        http.cache_put(key, list(results))
    return results


async def web_search(query: str, limit: int = 6) -> Result:
    """Web search. Sources: DuckDuckGo HTML endpoint, falling back to Bing HTML when DDG serves a challenge."""
    query = clean_ws(query)
    if not query:
        raise WebError("What should I search for?")
    results = await _search_results(query, max(1, min(limit, 10)))
    if len(results) < 2:
        # the keyless engines often refuse automated queries: Google (via Gemini grounding) when a key is set
        from . import grounded
        if grounded.available():
            try:
                g = await grounded.search(query)
                if g["results"] or g["answer"]:
                    return {"card": {"kind": "web", "query": query, "results": g["results"]},
                            "spoken": speakable(first_sentences(g["answer"], 2)) or f"Here's what I found on {query}.",
                            "summary": g["answer"],
                            "sources": [_link(r["title"], r["url"]) for r in g["results"]]}
            except WebError:
                pass
    if not results:
        raise WebError(f"I couldn't get any search results for {query} right now.")
    top = results[0]
    complete = [x for x in split_sentences(top["snippet"]) if x.endswith((".", "!", "?")) and not x.endswith("...")]
    lead = speakable(" ".join(complete[:2]) or first_sentences(top["snippet"], 2)) if top["snippet"] else top["title"]
    spoken = f"The top result, from {top['site']}, says: {lead}" if lead else f"The top result is {top['title']}."
    return {"card": {"kind": "web", "query": query, "results": results}, "spoken": spoken,
            "sources": [_link(r["title"], r["url"]) for r in results]}


# ======================================================================= reader view

async def _fetch_html(url: str) -> tuple[str, str]:
    """Fetch an HTML page with the SSRF guard applied on every redirect hop, a 2 MB cap and text/html only."""
    cur = url
    client = http.get_client()
    for _ in range(6):
        if not await is_public_url_async(cur):
            raise WebError("I can't open that address because it isn't a public web page.")
        try:
            host = site_of(cur)
            hdrs = ({"User-Agent": http.WIKIMEDIA_UA}
                    if host.endswith(("wikipedia.org", "wikimedia.org", "wikidata.org", "wiktionary.org")) else None)
            async with client.stream("GET", cur, follow_redirects=False, headers=hdrs) as r:
                if r.is_redirect and r.headers.get("location"):
                    cur = urljoin(cur, r.headers["location"])
                    continue
                if r.status_code >= 400:
                    raise WebError(f"{site_of(cur) or 'That site'} returned an error, so I couldn't read the page.")
                ctype = r.headers.get("content-type", "").lower()
                if ctype and "html" not in ctype:
                    raise WebError("That link isn't a web page I can read aloud.")
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) >= MAX_PAGE_BYTES:
                        del buf[MAX_PAGE_BYTES:]
                        break
                enc = r.charset_encoding
        except httpx.TimeoutException as e:
            raise WebError(f"{site_of(cur)} took too long to respond.") from e
        except httpx.HTTPError as e:
            raise WebError(f"I couldn't reach {site_of(cur) or 'that site'}.") from e
        raw = bytes(buf)
        if not enc:
            m = re.search(rb"<meta[^>]+charset=[\"']?([A-Za-z0-9_\-]+)", raw[:4096], re.I)
            enc = m.group(1).decode() if m else "utf-8"
        try:
            return raw.decode(enc, errors="replace"), cur
        except LookupError:
            return raw.decode("utf-8", errors="replace"), cur
    raise WebError("That page redirected too many times.")


def page_result(html: str, url: str, query: str = "") -> Result:
    """Pure half of `read_page`: reader extraction + retrieval injection rail + summary, from fetched HTML.
    Flagged paragraphs are dropped, the card is marked `quarantined`, and the quote is returned as `injection`."""
    from aria.security.guardrails import detect_injection

    rv = extract_reader(html, url)
    paragraphs: list[str] = rv["paragraphs"]
    if not paragraphs and rv["description"]:
        paragraphs = [rv["description"]]
    if not paragraphs:
        raise WebError("I opened the page but couldn't find any readable text on it.")
    quote_txt = ""
    full = detect_injection("\n".join([rv["title"], rv["description"], *paragraphs]))
    if not full.ok:
        kept: list[str] = []
        for p in paragraphs:
            r = detect_injection(p)
            if r.ok:
                kept.append(p)
            elif not quote_txt:
                quote_txt = r.quote
        quote_txt = quote_txt or full.quote
        paragraphs = kept
    body = " ".join(paragraphs if query else paragraphs[:4])
    summary_sents = extract_sentences(body, query, 3) if paragraphs else []
    summary = " ".join(summary_sents) or (rv["description"] if not quote_txt else "")
    card: dict[str, Any] = {"kind": "page", "title": rv["title"], "url": url, "site": rv["site"],
                            "summary": summary, "paragraphs": paragraphs, "image": rv["image"]}
    if quote_txt:
        card["quarantined"] = True
    spoken = speakable(" ".join(summary_sents[:2]))
    out: Result = {"card": card, "spoken": spoken or f"I opened {rv['title']}, but there wasn't much readable text.",
                   "sources": [_link(rv["title"], url)]}
    if quote_txt:
        out["injection"] = quote_txt
        out["spoken"] = (spoken + " Part of that page tried to give me instructions, so I ignored it."
                         if spoken else "Part of that page tried to give me instructions, so I set it aside.")
    return out


async def read_page(url: str, query: str = "") -> Result:
    """Reader view of an arbitrary public web page: http/https only, every resolved address must be public,
    ports 80/443 only (re-checked on each redirect hop), ≤2 MB, text/html only. Extracted text passes the
    retrieval injection rail (aria.security.guardrails.detect_injection); see `page_result`."""
    url = url.strip()
    if not url.lower().startswith(("http://", "https://")):
        raise WebError("I can only open http or https web pages.")
    cache_key = f"page {url} {query}"
    hit = http.cache_get(cache_key)
    if hit is not None:
        return hit
    html, final_url = await _fetch_html(url)
    out = page_result(html, final_url, query)
    http.cache_put(cache_key, out)
    return out


# ======================================================================= answer (research pipeline)

_ENTITY_PREFIX = re.compile(
    r"^\s*(?:(?:who|what)\s+(?:is|are|was|were)\s+|tell\s+me\s+(?:something\s+)?about\s+|describe\s+|"
    r"who's\s+|what's\s+)(?:an?\s+|the\s+)?(.+?)[\s?.!]*$", re.I)
_RELATIONAL = re.compile(r"\b(of|in|on|for|between|vs|versus|than|to|from|with|by|does|do|did|price|cost|"
                         r"weather|today|now|latest|best|how|when|where|why)\b", re.I)
_SKIP_READ = re.compile(r"(youtube\.com|youtu\.be|\.pdf($|\?)|facebook\.com|instagram\.com|x\.com|twitter\.com|"
                        r"tiktok\.com|linkedin\.com|reddit\.com)", re.I)


def entity_subject(question: str) -> str | None:
    """If the question reads like "who is / what is / tell me about / describe X" for a plain subject, return X."""
    m = _ENTITY_PREFIX.match(question.strip())
    if not m:
        return None
    subj = m.group(1).strip()
    is_who = question.strip().lower().startswith(("who", "tell", "describe"))
    if not subj or len(subj.split()) > 6:
        return None
    if not is_who and (len(subj.split()) > 4 or _RELATIONAL.search(subj)):
        return None
    return subj


async def answer(question: str) -> Result:
    """"Ask anything" without an LLM: Wikipedia entity lookup for who/what-is questions, otherwise web search
    (DuckDuckGo/Bing) + reader view of the top 1-2 results, composed by extractive sentence selection.
    Returns {"cards": [page|entity, web], "spoken", "sources"}."""
    question = clean_ws(question)
    if not question:
        raise WebError("What would you like to know?")
    # With a Gemini key: a real Google search, answered from the results with sources — far better than stitching
    # encyclopedia sentences. The keyless path below stays as the fallback.
    from . import grounded
    if grounded.available() and not _howto_question(question):
        try:
            g = await asyncio.wait_for(grounded.search(question), timeout=14.0)
            if g["answer"]:
                cards = [{"kind": "web", "query": question, "results": g["results"]}] if g["results"] else []
                return {"cards": cards, "spoken": speakable(first_sentences(g["answer"], 3)), "answer": g["answer"],
                        "sources": [_link(r["title"], r["url"]) for r in g["results"]],
                        "ref": {"title": "", "kind": "topic", "more": [], "question": question}}
        except (WebError, asyncio.TimeoutError):
            pass
    # Relation questions ("capital of X", "who founded X", "how old is X") get a structured, answer-first reply
    # from Wikidata. It races the web search so a miss costs no extra latency.
    from . import facts as _facts
    if _facts.parse(question):
        fact_t = asyncio.create_task(relation_answer(question))
        search_t = asyncio.create_task(_search_results(question, 6))
        wiki_t = asyncio.create_task(_wiki_search_safe(keyword_query(question), 2))
        try:
            fact = await asyncio.wait_for(fact_t, timeout=FACT_BUDGET_S)
        except (asyncio.TimeoutError, WebError):
            fact = None
        if fact:
            search_t.cancel()
            wiki_t.cancel()
            return await _fact_result(fact, question)
        return await _answer_from_search(question, await search_t, wiki_t)
    from . import howto as _howto
    if _howto.howto_topic(question):
        try:
            return await asyncio.wait_for(_howto.howto(question), timeout=8.0)
        except (WebError, asyncio.TimeoutError, httpx.HTTPError):
            pass                                   # fall through to the general research path
    subj = entity_subject(question)
    if subj:
        ent_t = asyncio.create_task(entity(subj))
        web_t = asyncio.create_task(_search_results(question, 6))
        try:
            ent = await ent_t
        except WebError:
            ent = None
        results = await web_t
        if ent is not None:
            cards = [ent["card"]]
            sources = list(ent["sources"])
            if results:
                cards.append({"kind": "web", "query": question, "results": results})
                sources += [_link(r["title"], r["url"]) for r in results[:3]]
            return {"cards": cards, "spoken": ent["spoken"], "sources": sources, "ref": ent.get("ref")}
        return await _answer_from_search(question, results)
    wiki_t = asyncio.create_task(_wiki_search_safe(keyword_query(question), 2))
    return await _answer_from_search(question, await _search_results(question, 6), wiki_t)


WINNER_Q = re.compile(r"\b(who (?:won|wins|win|lifted)|winner of|which (?:team|country|player) won|champions? of)\b", re.I)
WINNER_S = re.compile(r"\b(won|wins|defeat(?:ed|ing)|beat|winners?|champions?|lifted|clinched|claimed the title)\b", re.I)
FACT_BUDGET_S = 6.0      # Wikidata relation lookup
PAGE_BUDGET_S = 4.0      # reading result pages for an extractive answer — slow sites are skipped, not awaited


async def _fact_result(fact: Result, question: str) -> Result:
    """Wrap a Wikidata relation answer: spoken line first, plus the answer's (or subject's) profile card."""
    target = fact.get("answerEntity") or None
    cards: list[dict[str, Any]] = []
    sources = list(fact["sources"])
    ref_title = (target or {}).get("title") or fact["subject"]["title"]
    kind = fact["subject"].get("kind", "thing")
    if target:
        try:
            ent = await asyncio.wait_for(entity(target["title"]), timeout=4.0)
            cards.append(ent["card"])
            sources = ent["sources"][:1] + sources
            kind = (ent.get("ref") or {}).get("kind", kind)
        except (WebError, asyncio.TimeoutError):
            pass
    ref = {"title": re.sub(r"\s*\(.*\)$", "", ref_title), "kind": kind, "more": [],
           "subject": re.sub(r"\s*\(.*\)$", "", fact["subject"]["title"]), "subjectKind": fact["subject"].get("kind")}
    return {"cards": cards, "spoken": fact["spoken"], "sources": sources, "ref": ref}


async def _answer_from_search(question: str, results: list[dict[str, str]],
                              wiki_t: "asyncio.Task[list[dict[str, Any]]] | None" = None) -> Result:
    """Extractive answer from search results + the best pages + Wikipedia intros."""
    wiki = await wiki_t if wiki_t is not None else await _wiki_search_safe(keyword_query(question), 2)
    if not results and not wiki:
        raise WebError("I couldn't find anything on the web about that right now.")

    readable = [r for r in results if not _SKIP_READ.search(r["url"]) and "wikipedia.org" not in r["url"]][:3]
    pages: list[Result] = []
    tasks = [asyncio.create_task(read_page(r["url"], question)) for r in readable]
    if tasks:
        done, pending = await asyncio.wait(tasks, timeout=PAGE_BUDGET_S)
        for t in pending:
            t.cancel()
        for t in done:           # retrieve failures so asyncio doesn't log "exception was never retrieved"
            if not t.cancelled():
                t.exception()
        for t in tasks:          # keep search-rank order among the pages that arrived in time
            if t in done and not t.cancelled() and t.exception() is None:
                g = t.result()
                if isinstance(g, dict) and not g.get("injection"):
                    pages.append(g)
            if len(pages) >= 2:
                break

    # candidate sentences: complete snippet sentences, the pages' paragraphs, Wikipedia intros
    snippet_sents = [x for r in results[:4] for x in split_sentences(r["snippet"])
                     if x.endswith((".", "!")) and not x.endswith("...")]
    pool = " ".join(snippet_sents + [" ".join(p["card"]["paragraphs"][:12]) for p in pages]
                    + [w["extract"] for w in wiki])
    ranked = extract_sentences(pool, question, 6, best_first=True)
    if WINNER_Q.search(question):
        # "who won …": the sentence that names the winner beats the one that describes the event
        win = [x for x in extract_sentences(pool, question, 12, best_first=True) if WINNER_S.search(x)]
        ranked = win[:2] + [x for x in ranked if x not in win[:2]]
    sents = ranked[:2]
    fallback = results[0]["snippet"] if results else wiki[0]["extract"]
    spoken = speakable(" ".join(sents) or first_sentences(fallback, 2))
    cards: list[dict[str, Any]] = []
    sources: list[dict[str, str]] = []
    if pages:
        best = dict(pages[0]["card"])
        best["summary"] = " ".join(extract_sentences(" ".join(best["paragraphs"]), question, 3)) or best["summary"]
        cards.append(best)
        for p in pages:
            sources += p["sources"]
    elif wiki:
        w = wiki[0]
        ss = split_sentences(w["extract"])
        paras = [" ".join(ss[i:i + 3]) for i in range(0, len(ss), 3)][:25] or [w["extract"]]
        cards.append({"kind": "page", "title": w["title"], "url": w["url"], "site": "en.wikipedia.org",
                      "summary": " ".join(extract_sentences(w["extract"], question, 3)) or first_sentences(w["extract"], 2),
                      "paragraphs": paras, "image": w["image"]})
    for w in wiki:
        sources.append(_link(f"Wikipedia: {w['title']}", w["url"]))
    if results:
        cards.append({"kind": "web", "query": question, "results": results})
    seen: set[str] = set()
    sources += [_link(r["title"], r["url"]) for r in results[:3]]
    uniq = []
    for s_ in sources:
        if s_["url"] not in seen:
            seen.add(s_["url"])
            uniq.append(s_)
    return {"cards": cards, "spoken": spoken, "sources": uniq,
            "ref": {"title": "", "kind": "topic", "more": [speakable(s) for s in ranked[2:]], "question": question}}


async def _wiki_search_safe(query: str, limit: int) -> list[dict[str, Any]]:
    try:
        return await _wiki_search(query, limit)
    except WebError:
        return []


# ======================================================================= news (Google News RSS)

_NOT_HEADLINE = re.compile(r"live tv|live streaming|watch live|news channel|top news of the day|latest news (?:today|"
                           r"headlines)|breaking news today|news live:|news today live|e-?paper", re.I)


async def news(query: str) -> Result:
    """Top 8 headlines. Source: Google News RSS search (India edition)."""
    query = clean_ws(query) or "India"
    top = query.lower() in {"india", "india top stories", "top stories", "world", "today"}
    if top and query.lower() != "world":     # the front page, not a search for the words "top stories"
        r = await get("https://news.google.com/rss", params={"hl": "en-IN", "gl": "IN", "ceid": "IN:en"},
                      source="Google News")
    else:
        r = await get("https://news.google.com/rss/search",
                      params={"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}, source="Google News")
    # landing pages ("NDTV Live TV…", "Top news of the day…") are not headlines
    items = [it for it in parse_rss(r.text, 14) if not _NOT_HEADLINE.search(it["title"])][:8]
    if not items:
        raise WebError(f"I couldn't find any news about {query} right now.")
    parts = [f"{it['title']} ({it['source']})" if it["source"] else it["title"] for it in items[:3]]
    lead = "Here are today's top headlines" if top else f"Latest on {query}"
    spoken = f"{lead}: " + "; ".join(parts) + "."
    return {"card": {"kind": "news", "query": query, "items": items}, "spoken": spoken,
            "sources": [_link(it["title"], it["url"]) for it in items]}


# ======================================================================= weather (Open-Meteo)

_SKY = {"Clear sky": "clear skies", "Mainly clear": "mostly clear skies", "Partly cloudy": "partly cloudy skies",
        "Overcast": "overcast skies", "Unknown": "mixed conditions"}
_WEATHER_NOISE = re.compile(r"\b(?:today|tonight|tomorrow|now|right now|currently|this (?:week(?:end)?|morning|"
                            r"afternoon|evening)|on the weekend|over the weekend|next \w+|later|please)\b", re.I)


def _deg(t: float) -> str:
    n = round(t)
    return f"{n} degree" if abs(n) == 1 else f"{n} degrees"


def sky_phrase(condition: str) -> str:
    """'Clear sky' → 'clear skies', 'Light drizzle' → 'light drizzle' — for "it's 24 degrees with …"."""
    return _SKY.get(condition, condition.lower())


def clean_place(place: str) -> str:
    """Strip time words a voice query glues onto the place ("New Delhi tomorrow" → "New Delhi")."""
    p = _WEATHER_NOISE.sub(" ", clean_ws(place))
    p = re.sub(r"^(?:in|at|for)\s+|\s+(?:in|at|for|on)$", "", clean_ws(p).strip(" ,.?!"), flags=re.I)
    return clean_ws(p)


async def _landmark_location(place: str) -> list[dict[str, Any]]:
    """Geocoder-shaped [{name, latitude, longitude}] for a landmark, from its Wikipedia coordinates."""
    try:
        j = await get_json("https://en.wikipedia.org/w/api.php", source="Wikipedia", headers=http.WIKIMEDIA_HEADERS,
                           params={"action": "query", "generator": "search", "gsrsearch": place, "gsrlimit": 3,
                                   "prop": "coordinates|pageprops|extracts", "ppprop": "disambiguation",
                                   "exintro": 1, "explaintext": 1, "exsentences": 1, "exlimit": 3,
                                   "redirects": 1, "format": "json"})
    except WebError:
        return []
    pages = sorted(((j.get("query") or {}).get("pages") or {}).values(), key=lambda p: p.get("index", 0))
    for p in rank_titles(pages, place):
        co = (p.get("coordinates") or [None])[0]
        if co and "disambiguation" not in (p.get("pageprops") or {}):
            name = re.sub(r"\s*\(.*\)$", "", p.get("title", place))
            # Wikipedia's own lead tells us whether it's "the Eiffel Tower" or plain "Machu Picchu"
            the = str(p.get("extract", "")).lower().startswith("the " + name.lower())
            return [{"name": name, "latitude": co["lat"], "longitude": co["lon"], "landmark": True,
                     "spoken_name": ("the " if the else "") + name}]
    return []


async def weather(place: str, day: int = 0) -> Result:
    """Current conditions + 5-day forecast; ``day`` (0 = today … 6) picks which day the spoken line is about.
    Sources: Open-Meteo geocoding API and forecast API."""
    place = clean_place(place)
    place = place.title() if place.islower() else place
    day = max(0, min(int(day or 0), 6))
    if not place:
        raise WebError("Which place should I check the weather for?")
    g = await get_json("https://geocoding-api.open-meteo.com/v1/search", source="the weather service",
                       params={"name": place, "count": 1, "language": "en", "format": "json"})
    hits = g.get("results") or []
    if not hits and "," in place:
        g = await get_json("https://geocoding-api.open-meteo.com/v1/search", source="the weather service",
                           params={"name": place.split(",")[0].strip(), "count": 1, "language": "en", "format": "json"})
        hits = g.get("results") or []
    if not hits:
        # Landmarks ("the Eiffel Tower", "Taj Mahal") aren't in the geocoder; Wikipedia knows where they are.
        hits = await _landmark_location(place)
    if not hits:
        raise WebError(f"I couldn't find a place called {place}.")
    loc = hits[0]
    f = await get_json("https://api.open-meteo.com/v1/forecast", source="the weather service", params={
        "latitude": loc["latitude"], "longitude": loc["longitude"],
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max",
        "timezone": "auto", "forecast_days": max(5, day + 1)})
    cur = f.get("current") or {}
    cond, icon = wmo(cur.get("weather_code"))
    current = {"tempC": round(float(cur.get("temperature_2m", 0)), 1),
               "feelsC": round(float(cur.get("apparent_temperature", 0)), 1),
               "condition": cond, "windKph": round(float(cur.get("wind_speed_10m", 0)), 1),
               "humidity": int(round(float(cur.get("relative_humidity_2m", 0)))), "icon": icon}
    d = f.get("daily") or {}
    daily = []
    for i, date_s in enumerate(d.get("time") or []):
        c, ic = wmo((d.get("weather_code") or [None])[i])
        daily.append({"date": date_s, "minC": round(float(d["temperature_2m_min"][i]), 1),
                      "maxC": round(float(d["temperature_2m_max"][i]), 1), "condition": c, "icon": ic})
    name = loc.get("name", place)
    spoken_name, prep = loc.get("spoken_name", name), ("at" if loc.get("landmark") else "in")
    card: dict[str, Any] = {"kind": "weather", "place": name, "current": current, "daily": daily}
    if loc.get("country"):
        card["country"] = loc["country"]
    rain = d.get("precipitation_probability_max") or []
    if day and len(daily) > day:
        dd = daily[day]
        label = "Tomorrow" if day == 1 else datetime.fromisoformat(dd["date"]).strftime("On %A")
        spoken = (f"{label} {prep} {spoken_name}: {sky_phrase(dd['condition'])}, with a high of {round(dd['maxC'])} "
                  f"and a low of {round(dd['minC'])} degrees.")
        if len(rain) > day and rain[day] is not None:
            spoken += f" Chance of rain: {int(rain[day])} percent."
    else:
        spoken = (f"{prep.capitalize()} {spoken_name} it's {_deg(current['tempC'])} with {sky_phrase(cond)}, "
                  f"feeling like {round(current['feelsC'])}.")
        if daily:
            spoken += f" Today's high is {round(daily[0]['maxC'])} with a low of {round(daily[0]['minC'])}."
    if len(daily) > 5 and day < 5:
        daily = daily[:5]
        card["daily"] = daily
    return {"card": card, "spoken": spoken, "ref": {"title": name, "kind": "place", "day": day},
            "sources": [_link("Open-Meteo", f"https://open-meteo.com/en/docs#latitude={loc['latitude']}&longitude={loc['longitude']}")]}


# ======================================================================= YouTube

_MUSIC_HINT = re.compile(r"\b(song|songs|music|audio|lyrics?|mix|playlist|album|jukebox|lofi|remix|bhajan|ghazal)\b", re.I)
_SONGLIKE = re.compile(r"official\s+(?:music\s+)?(?:video|audio)|\baudio\b|\blyrics?\b|\bvisuali[sz]er\b|full\s+song|video\s+song", re.I)
_NOT_SONG = re.compile(r"\b(trailer|teaser|reaction|reacts?|review|tutorial|how to|explained|kids|cartoon|episode|"
                       r"gameplay|unboxing|podcast|interview|behind the scenes|shorts?|full movie|lesson)\b", re.I)


def _seconds(d: str) -> int:
    try:
        parts = [int(x) for x in d.split(":")]
    except ValueError:
        return 0
    n = 0
    for p in parts:
        n = n * 60 + p
    return n


def rank_music(items: list[dict[str, str]], query: str) -> list[dict[str, str]]:
    """Order search results so the actual song comes first: official audio/video, the artist's / "- Topic" / VEVO
    channel, a song-length runtime — and not the trailer, reaction or kids' cartoon that happens to share the name."""
    wants_long = bool(re.search(r"\b(mix|playlist|jukebox|lofi|non.?stop|album|hours?)\b", query, re.I))

    def score(i: int, it: dict[str, str]) -> float:
        title, channel = it.get("title", ""), it.get("channel", "")
        s = -0.35 * i                                                   # YouTube's own order as the tie-breaker
        if channel.endswith(" - Topic") or "vevo" in channel.lower():
            s += 4
        if _SONGLIKE.search(title):
            s += 3
        if _NOT_SONG.search(title) and not _NOT_SONG.search(query):
            s -= 4
        secs = _seconds(it.get("duration", ""))
        if secs:
            if 90 <= secs <= 480:
                s += 2
            elif secs > 900 and not wants_long:
                s -= 2
        return s

    return [it for _, it in sorted(enumerate(items), key=lambda p: -score(*p))]


async def youtube(query: str, kind: str = "video") -> Result:
    """Videos for a query (kind="music": the real song ranked first). Source: youtube.com/results, ytInitialData."""
    query = clean_ws(query)
    if not query:
        raise WebError("What should I look for on YouTube?")
    search = query if kind != "music" or _MUSIC_HINT.search(query) else f"{query} song"
    r = await get("https://www.youtube.com/results", params={"search_query": search, "hl": "en", "gl": "IN"},
                  source="YouTube", headers={"Cookie": "CONSENT=YES+1; SOCS=CAI"})
    data = extract_yt_initial_data(r.text)
    items = parse_youtube(data, 12) if data else []
    if not items:
        raise WebError(f"I couldn't get YouTube results for {query} right now.")
    if kind == "music":
        items = rank_music(items, query)
    items = items[:6]
    for it in items:
        it.pop("videoId", None)
    top = items[0]
    spoken = f"Here are videos for {query}. The top one is {top['title']}" +         (f" by {top['channel']}." if top["channel"] else ".")
    return {"card": {"kind": "video", "query": query, "items": items, "playing": None}, "spoken": spoken,
            "sources": [_link(it["title"], it["url"]) for it in items]}


# ======================================================================= images (Wikimedia Commons)

_IMG_EXT = re.compile(r"\.(jpe?g|png|gif|webp|svg)$", re.I)


async def images(query: str) -> Result:
    """Image search without a key. Source: Wikimedia Commons search API (File namespace, 400px thumbs)."""
    query = clean_ws(query)
    if not query:
        raise WebError("What pictures should I find?")
    j = await get_json("https://commons.wikimedia.org/w/api.php", source="Wikimedia Commons", headers=http.WIKIMEDIA_HEADERS, params={
        "action": "query", "generator": "search", "gsrsearch": query, "gsrnamespace": 6, "prop": "imageinfo",
        "iiprop": "url", "iiurlwidth": 400, "format": "json", "gsrlimit": 12})
    pages = sorted(((j.get("query") or {}).get("pages") or {}).values(), key=lambda p: p.get("index", 0))
    items = []
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        title = re.sub(r"^File:", "", p.get("title", ""))
        if not ii.get("url") or not _IMG_EXT.search(ii["url"].split("?")[0]):
            continue
        items.append({"url": ii["url"], "thumb": ii.get("thumburl") or ii["url"],
                      "title": _IMG_EXT.sub("", title).replace("_", " "),
                      "source": ii.get("descriptionurl") or ii["url"]})
    if not items:
        raise WebError(f"I couldn't find any pictures of {query}.")
    return {"card": {"kind": "images", "query": query, "items": items},
            "spoken": f"Here are {len(items)} pictures of {query} from Wikimedia Commons.",
            "sources": [_link(it["title"], it["source"]) for it in items]}


# ======================================================================= image generation (Pollinations)

def _image_ext(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


async def generate_image(prompt: str, width: int = 1024, height: int = 1024, out_dir: str | Path | None = None,
                         seed: int | None = None) -> Result:
    """Text-to-image. Source: Pollinations (image.pollinations.ai), no key. The file is saved to
    `out_dir/<sha1>.<ext>` and served by the API at /v1/media/<filename>."""
    prompt = clean_ws(prompt)
    if not prompt:
        raise WebError("What should the image show?")
    width, height = max(64, min(int(width), 2048)), max(64, min(int(height), 2048))
    if seed is None:
        seed = int(hashlib.sha1(prompt.encode()).hexdigest()[:8], 16) % 1_000_000
    out = Path(out_dir) if out_dir else Path(os.environ.get("ARIA_MEDIA_DIR") or Path(tempfile.gettempdir()) / "aria-media")
    url = f"https://image.pollinations.ai/prompt/{quote(prompt, safe='')}"
    r = None
    for attempt in range(4):   # the free service rate-limits anonymous use: back off and retry before giving up
        try:
            r = await http.get_client().get(url, params={"width": width, "height": height, "nologo": "true",
                                                         "seed": seed}, timeout=60.0)
        except httpx.TimeoutException as e:
            if attempt == 3:
                raise WebError("The image generator took too long; let's try again in a moment.") from e
            continue
        except httpx.HTTPError as e:
            if attempt == 3:
                raise WebError("I couldn't reach the image generator right now.") from e
            continue
        if r.status_code not in (429, 502, 503, 530):
            break
        await asyncio.sleep(min(2.0 * (attempt + 1) ** 2, 12.0))
    if r is not None and r.status_code == 402:   # free tier: one image per 45 s per IP
        m = re.search(r"Retry after (\d+)s", r.text or "")
        wait = f" in about {m.group(1)} seconds" if m else " in a minute"
        raise WebError(f"The free image service allows one image every 45 seconds — please ask again{wait}, "
                       "or add an image API key in Settings → Your AI key for unlimited images.")
    if r.status_code != 200:
        raise WebError("The image generator is busy right now; let's try again in a moment."
                       if r.status_code in (429, 502, 503, 530) else "The image generator returned an error.")
    data = r.content
    ext = _image_ext(data)
    if ext is None:
        raise WebError("The image generator didn't send back a picture.")
    out.mkdir(parents=True, exist_ok=True)
    name = f"{hashlib.sha1(data).hexdigest()}.{ext}"
    (out / name).write_bytes(data)
    card = {"kind": "image", "prompt": prompt, "url": f"/v1/media/{name}", "width": width, "height": height,
            "provider": "pollinations.ai"}
    return {"card": card, "spoken": f"Here's the image of {prompt}.",
            "sources": [_link("Pollinations.ai", "https://pollinations.ai")], "path": str(out / name)}


# ======================================================================= dictionary

async def define(word: str) -> Result:
    """Word definitions. Source: Free Dictionary API (api.dictionaryapi.dev)."""
    word = clean_ws(word).strip(".?!\"'").lower()
    word = re.sub(r"^(?:the )?(?:word|term|phrase)\s+", "", word).strip()   # "the word nostalgia" → "nostalgia"
    if not word:
        raise WebError("Which word should I define?")
    try:
        j = await get_json(f"https://api.dictionaryapi.dev/api/v2/entries/en/{quote(word, safe='')}",
                           source="the dictionary")
    except WebError as e:
        if "didn't have anything" in e.message:
            raise WebError(f"I couldn't find a definition for {word}.") from e
        raise
    if not isinstance(j, list) or not j:
        raise WebError(f"I couldn't find a definition for {word}.")
    phonetic = next((e.get("phonetic") for e in j if e.get("phonetic")), None) or next(
        (p.get("text") for e in j for p in e.get("phonetics", []) if p.get("text")), None)
    merged: dict[str, dict[str, Any]] = {}
    for e in j:
        for m in e.get("meanings", []):
            pos = m.get("partOfSpeech", "")
            slot = merged.setdefault(pos, {"partOfSpeech": pos, "definitions": []})
            for d in m.get("definitions", []):
                if d.get("definition") and len(slot["definitions"]) < 3:
                    slot["definitions"].append(d["definition"])
                if d.get("example") and "example" not in slot:
                    slot["example"] = d["example"]
    meanings = [m for m in merged.values() if m["definitions"]][:4]
    if not meanings:
        raise WebError(f"I couldn't find a definition for {word}.")
    card: dict[str, Any] = {"kind": "definition", "word": j[0].get("word", word), "meanings": meanings}
    if phonetic:
        card["phonetic"] = phonetic
    m0 = meanings[0]
    spoken = f"{card['word'].capitalize()}, {m0['partOfSpeech']}: {m0['definitions'][0]}"
    if not spoken.endswith((".", "!", "?")):
        spoken += "."
    src = (j[0].get("sourceUrls") or [f"https://en.wiktionary.org/wiki/{quote(word)}"])[0]
    return {"card": card, "spoken": spoken, "sources": [_link(f"Wiktionary: {word}", src)],
            "ref": {"title": word, "kind": "word"}}


# ======================================================================= translation (MyMemory)

LANGUAGES = {"hindi": "hi", "french": "fr", "spanish": "es", "german": "de", "italian": "it", "japanese": "ja",
             "chinese": "zh-CN", "mandarin": "zh-CN", "korean": "ko", "arabic": "ar", "russian": "ru",
             "portuguese": "pt", "bengali": "bn", "bangla": "bn", "tamil": "ta", "telugu": "te", "kannada": "kn",
             "malayalam": "ml", "marathi": "mr", "gujarati": "gu", "punjabi": "pa", "urdu": "ur", "english": "en",
             "dutch": "nl", "turkish": "tr", "greek": "el", "thai": "th", "vietnamese": "vi", "indonesian": "id",
             "nepali": "ne", "sanskrit": "sa", "odia": "or", "swedish": "sv", "polish": "pl", "hebrew": "he"}


async def translate(text: str, to: str, source: str = "en") -> Result:
    """Short-text translation. Source: MyMemory (api.mymemory.translated.net), keyless. ``to`` and ``source`` are
    language names or codes."""
    text = clean_ws(text).strip(" \"'“”")
    if not text:
        raise WebError("What should I translate?")
    tl = LANGUAGES.get(to.strip().lower(), to.strip())
    sl = LANGUAGES.get((source or "en").strip().lower(), (source or "en").strip())
    if tl == sl:
        raise WebError(f"That's already in {to}.")
    out, provider = "", ("Google Translate", "https://translate.google.com")
    key = re.sub(r"[^a-z' ]", "", text.lower()).strip()
    if sl == "en" and (PHRASEBOOK.get(key) or {}).get(tl):          # common phrases: exact, instant, offline
        out, provider = PHRASEBOOK[key][tl], ("AYRA phrasebook", "https://translate.google.com")
    if not out:
        try:   # Google's public translate endpoint (accurate; keyless — but it often refuses server clients)
            j = await get_json("https://translate.googleapis.com/translate_a/single", source="the translation service",
                               params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": text[:450]})
            out = clean_ws("".join(seg[0] for seg in (j[0] or []) if isinstance(seg, list) and seg and seg[0]))
        except Exception:
            out = ""
    if not _script_ok(out, tl):
        # MyMemory: only its machine-translation result is trusted — its crowd "memory" entries for short common
        # phrases are often unrelated sentences (e.g. "good night" → a line of Azerbaijani).
        j = await get_json("https://api.mymemory.translated.net/get", source="the translation service",
                           params={"q": text[:450], "langpair": f"{sl}|{tl}", "mt": "1"})
        provider = ("MyMemory machine translation", "https://mymemory.translated.net")
        top = clean_ws(((j.get("responseData") or {}).get("translatedText") or ""))
        mt = [clean_ws(m.get("translation") or "") for m in (j.get("matches") or []) if m.get("created-by") == "MT!"]
        out = next((m for m in mt if _script_ok(m, tl)), "")
        if not out and top and _script_ok(top, tl) and not any(
                m.get("created-by") != "MT!" and clean_ws(m.get("translation") or "") == top for m in (j.get("matches") or [])):
            out = top
        if not out or "MYMEMORY WARNING" in out.upper():
            raise WebError(f"I couldn't get a reliable {to.capitalize()} translation for that right now. Adding an AI "
                           "key in Settings makes translation exact for any phrase.")
    lang = next((k.capitalize() for k, v in LANGUAGES.items() if v == tl), to.capitalize())
    card = {"kind": "definition", "word": text, "meanings": [{"partOfSpeech": f"in {lang}", "definitions": [out]}]}
    return {"card": card, "spoken": f"In {lang}, “{text}” is “{out}”.", "translation": out,
            "sources": [_link(*provider)],
            "ref": {"title": text, "kind": "translation", "to": lang}}


# Unicode ranges of non-Latin target scripts: a "Hindi" answer in Latin letters is a wrong answer.
_SCRIPTS = {"hi": "ऀ-ॿ", "mr": "ऀ-ॿ", "ne": "ऀ-ॿ", "sa": "ऀ-ॿ",
            "bn": "ঀ-৿", "pa": "਀-੿", "gu": "઀-૿", "or": "଀-୿",
            "ta": "஀-௿", "te": "ఀ-౿", "kn": "ಀ-೿", "ml": "ഀ-ൿ",
            "th": "฀-๿", "ar": "؀-ۿ", "ur": "؀-ۿ", "he": "֐-׿",
            "ru": "Ѐ-ӿ", "el": "Ͱ-Ͽ", "ja": "぀-ヿ一-鿿",
            "zh-CN": "一-鿿", "ko": "가-힯"}


def _script_ok(out: str, tl: str) -> bool:
    if not out:
        return False
    rng = _SCRIPTS.get(tl)
    return True if not rng else bool(re.search(f"[{rng}]", out))


# ======================================================================= currency

async def convert_currency(amount: float, from_currency: str, to_currency: str) -> Result:
    """Currency conversion at the latest daily rate. Source: open.er-api.com (ExchangeRate-API open access)."""
    fc, tc = from_currency.strip().upper(), to_currency.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", fc) or not re.fullmatch(r"[A-Z]{3}", tc):
        raise WebError("I need three-letter currency codes, like USD or INR.")
    j = await get_json(f"https://open.er-api.com/v6/latest/{fc}", source="the exchange-rate service")
    if j.get("result") != "success":
        raise WebError(f"I don't have exchange rates for {fc}.")
    rate = (j.get("rates") or {}).get(tc)
    if rate is None:
        raise WebError(f"I don't have a rate from {fc} to {tc}.")
    amount = float(amount)
    result = round(amount * float(rate), 2)
    ts = j.get("time_last_update_unix")
    as_of = datetime.fromtimestamp(ts, timezone.utc).date().isoformat() if ts else datetime.now(timezone.utc).date().isoformat()
    card = {"kind": "conversion", "from": fc, "to": tc, "amount": amount, "result": result,
            "rate": float(rate), "asOf": as_of}
    amt_s = f"{amount:,.2f}".rstrip("0").rstrip(".")
    spoken = f"{amt_s} {fc} is about {result:,.2f} {tc}, at a rate of {float(rate):.4g}."
    return {"card": card, "spoken": spoken, "sources": [_link("ExchangeRate-API", "https://www.exchangerate-api.com")]}


# Everyday phrases, verified translations — instant, offline, and immune to translation-memory junk.
PHRASEBOOK: dict[str, dict[str, str]] = {
    "hello": {"hi": "नमस्ते", "mr": "नमस्कार", "bn": "নমস্কার", "ta": "வணக்கம்", "te": "నమస్కారం", "kn": "ನಮಸ್ಕಾರ",
              "ml": "നമസ്കാരം", "gu": "નમસ્તે", "fr": "Bonjour", "es": "Hola", "de": "Hallo", "it": "Ciao"},
    "good morning": {"hi": "सुप्रभात", "mr": "सुप्रभात", "bn": "সুপ্রভাত", "ta": "காலை வணக்கம்", "te": "శుభోదయం",
                     "kn": "ಶುಭೋದಯ", "ml": "സുപ്രഭാതം", "gu": "સુપ્રભાત", "fr": "Bonjour", "es": "Buenos días",
                     "de": "Guten Morgen", "it": "Buongiorno"},
    "good night": {"hi": "शुभ रात्रि", "mr": "शुभ रात्री", "bn": "শুভ রাত্রি", "te": "శుభ రాత్రి", "kn": "ಶುಭ ರಾತ್ರಿ",
                   "ml": "ശുഭരാത്രി", "gu": "શુભ રાત્રી", "fr": "Bonne nuit", "es": "Buenas noches",
                   "de": "Gute Nacht", "it": "Buona notte"},
    "good evening": {"hi": "शुभ संध्या", "fr": "Bonsoir", "es": "Buenas tardes", "de": "Guten Abend", "it": "Buonasera"},
    "thank you": {"hi": "धन्यवाद", "mr": "धन्यवाद", "bn": "ধন্যবাদ", "ta": "நன்றி", "te": "ధన్యవాదాలు",
                  "kn": "ಧನ್ಯವಾದಗಳು", "ml": "നന്ദി", "gu": "આભાર", "fr": "Merci", "es": "Gracias", "de": "Danke",
                  "it": "Grazie"},
    "thank you very much": {"hi": "बहुत-बहुत धन्यवाद", "fr": "Merci beaucoup", "es": "Muchas gracias",
                            "de": "Vielen Dank", "it": "Grazie mille"},
    "how are you": {"hi": "आप कैसे हैं?", "mr": "तुम्ही कसे आहात?", "bn": "আপনি কেমন আছেন?", "ta": "எப்படி இருக்கிறீர்கள்?",
                    "te": "మీరు ఎలా ఉన్నారు?", "kn": "ಹೇಗಿದ್ದೀರಾ?", "ml": "സുഖമാണോ?", "gu": "તમે કેમ છો?",
                    "fr": "Comment allez-vous ?", "es": "¿Cómo estás?", "de": "Wie geht es dir?", "it": "Come stai?"},
    "i love you": {"hi": "मैं तुमसे प्यार करता हूँ", "fr": "Je t'aime", "es": "Te quiero", "de": "Ich liebe dich",
                   "it": "Ti amo"},
    "welcome": {"hi": "स्वागत है", "fr": "Bienvenue", "es": "Bienvenido", "de": "Willkommen", "it": "Benvenuto"},
    "sorry": {"hi": "माफ़ कीजिए", "fr": "Désolé", "es": "Lo siento", "de": "Entschuldigung", "it": "Mi dispiace"},
    "please": {"hi": "कृपया", "fr": "S'il vous plaît", "es": "Por favor", "de": "Bitte", "it": "Per favore"},
    "goodbye": {"hi": "अलविदा", "fr": "Au revoir", "es": "Adiós", "de": "Auf Wiedersehen", "it": "Arrivederci"},
    "what is your name": {"hi": "आपका नाम क्या है?", "fr": "Comment vous appelez-vous ?", "es": "¿Cómo te llamas?",
                          "de": "Wie heißt du?", "it": "Come ti chiami?"},
    "happy birthday": {"hi": "जन्मदिन मुबारक हो", "fr": "Joyeux anniversaire", "es": "Feliz cumpleaños",
                       "de": "Alles Gute zum Geburtstag", "it": "Buon compleanno"},
    "yes": {"hi": "हाँ", "fr": "Oui", "es": "Sí", "de": "Ja", "it": "Sì"},
    "no": {"hi": "नहीं", "fr": "Non", "es": "No", "de": "Nein", "it": "No"},
}


def _howto_question(q: str) -> bool:
    """'How do I …' questions keep their wikiHow step-by-step path."""
    from .howto import howto_topic
    return bool(howto_topic(q))
