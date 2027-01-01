"""Pure, network-free parsing for AYRA's web sources: a tiny lenient DOM over stdlib `html.parser`, result
extraction for DuckDuckGo / Bing / YouTube, a reader-view extractor, Google News RSS, WMO weather codes,
Wikidata value formatting and extractive sentence selection. Everything here is unit-testable offline."""
from __future__ import annotations

import base64
import html as _html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Iterator
from urllib.parse import parse_qs, urljoin, urlsplit

# ================================================================ mini DOM

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
        "track", "wbr"}
SKIP_TEXT = {"script", "style", "noscript", "template", "svg", "head", "iframe", "button", "select"}
BLOCK = {"p", "div", "section", "article", "main", "ul", "ol", "li", "table", "tr", "td", "th", "h1", "h2",
         "h3", "h4", "h5", "h6", "header", "footer", "nav", "aside", "form", "blockquote", "pre", "figure",
         "figcaption", "dl", "dt", "dd", "br", "hr"}
_CLOSES_P = BLOCK - {"br"}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "Node | None" = None):
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node | str] = []
        self.parent = parent

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def iter(self) -> Iterator["Node"]:
        stack: list[Node] = [self]
        while stack:
            n = stack.pop()
            yield n
            stack.extend(c for c in reversed(n.children) if isinstance(c, Node))

    def find_all(self, tag: str | None = None, cls: str | None = None) -> list["Node"]:
        return [n for n in self.iter() if (tag is None or n.tag == tag) and (cls is None or cls in n.classes)]

    def find(self, tag: str | None = None, cls: str | None = None) -> "Node | None":
        for n in self.iter():
            if n is not self and (tag is None or n.tag == tag) and (cls is None or cls in n.classes):
                return n
        return None

    def ancestors(self) -> Iterator["Node"]:
        p = self.parent
        while p is not None:
            yield p
            p = p.parent

    def text(self) -> str:
        out: list[str] = []
        _collect_text(self, out)
        return clean_ws("".join(out))


def _collect_text(n: Node, out: list[str]) -> None:
    if n.tag in SKIP_TEXT:
        return
    if n.tag in BLOCK:
        out.append(" ")
    for c in n.children:
        if isinstance(c, str):
            out.append(c)
        else:
            _collect_text(c, out)
    if n.tag in BLOCK:
        out.append(" ")


def clean_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.cur = self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _CLOSES_P or tag == "p":
            self._implicit_close("p")
        if tag == "li":
            self._implicit_close("li", stop={"ul", "ol"})
        node = Node(tag, {k: (v or "") for k, v in attrs}, self.cur)
        self.cur.children.append(node)
        if tag not in VOID:
            self.cur = node

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.cur.children.append(Node(tag, {k: (v or "") for k, v in attrs}, self.cur))

    def _implicit_close(self, tag: str, stop: set[str] | None = None) -> None:
        n: Node | None = self.cur
        while n is not None and n is not self.root:
            if n.tag == tag:
                self.cur = n.parent or self.root
                return
            if stop and n.tag in stop or n.tag in ("div", "article", "section", "main", "td", "body"):
                return
            n = n.parent

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        n: Node | None = self.cur
        while n is not None and n is not self.root:
            if n.tag == tag:
                self.cur = n.parent or self.root
                return
            n = n.parent

    def handle_data(self, data: str) -> None:
        self.cur.children.append(data)


def parse_html(html: str) -> Node:
    b = _Builder()
    try:
        b.feed(html)
        b.close()
    except Exception:  # html.parser is lenient; never let a weird page crash a turn
        pass
    return b.root


def site_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


# ================================================================ search engines

def decode_ddg_href(href: str) -> str:
    """DuckDuckGo wraps results as //duckduckgo.com/l/?uddg=<percent-encoded url>&rut=..."""
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    if "duckduckgo.com" in (parts.hostname or "") and parts.path.startswith("/l/"):
        q = parse_qs(parts.query)
        if q.get("uddg"):
            return q["uddg"][0]
    return href


def parse_ddg(html: str, limit: int = 6) -> list[dict[str, str]]:
    """Organic results from html.duckduckgo.com (ads skipped)."""
    root = parse_html(html)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for res in root.find_all(cls="result"):
        if "result--ad" in res.classes or "result--ad--small" in res.classes:
            continue
        a = res.find("a", "result__a")
        if a is None:
            continue
        url = decode_ddg_href(a.attrs.get("href", ""))
        if not url.startswith(("http://", "https://")) or "duckduckgo.com/y.js" in url or url in seen:
            continue
        sn = res.find(cls="result__snippet")
        seen.add(url)
        out.append({"title": a.text(), "url": url, "snippet": sn.text() if sn else "", "site": site_of(url)})
        if len(out) >= limit:
            break
    return out


def ddg_is_challenge(status: int, html: str) -> bool:
    return status == 202 or "anomaly-modal" in html or "challenge-form" in html or "result__a" not in html


def decode_bing_href(href: str) -> str:
    """Bing sometimes wraps results as /ck/a?...&u=a1<base64url(url)>."""
    parts = urlsplit(href)
    if "bing.com" in (parts.hostname or "") and parts.path.startswith("/ck/"):
        u = parse_qs(parts.query).get("u", [""])[0]
        if u.startswith("a1"):
            raw = u[2:]
            try:
                return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                pass
    return href


def parse_bing(html: str, limit: int = 6) -> list[dict[str, str]]:
    """Organic results from bing.com/search (li.b_algo)."""
    root = parse_html(html)
    out: list[dict[str, str]] = []
    for li in root.find_all("li", "b_algo"):
        h2 = li.find("h2")
        a = h2.find("a") if h2 else li.find("a")
        if a is None:
            continue
        url = decode_bing_href(a.attrs.get("href", ""))
        if not url.startswith(("http://", "https://")):
            continue
        cap = li.find(cls="b_caption")
        p = (cap.find("p") if cap else None) or li.find("p")
        snippet = p.text() if p else (cap.text() if cap else "")
        snippet = re.sub(r"^Web\s+", "", snippet)
        out.append({"title": a.text(), "url": url, "snippet": snippet, "site": site_of(url)})
        if len(out) >= limit:
            break
    return out


# ================================================================ YouTube

def extract_yt_initial_data(html: str) -> dict[str, Any] | None:
    m = re.search(r"ytInitialData\"?\]?\s*=\s*", html)
    if not m:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(html, m.end())
    except ValueError:
        return None
    if isinstance(data, str):  # some variants embed it as a JSON string
        try:
            data = json.loads(data)
        except ValueError:
            return None
    return data if isinstance(data, dict) else None


def _walk(obj: Any, key: str) -> Iterator[Any]:
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            if key in o:
                yield o[key]
            stack.extend(reversed(list(o.values())))
        elif isinstance(o, list):
            stack.extend(reversed(o))


def _runs(o: Any) -> str:
    if not isinstance(o, dict):
        return ""
    if "simpleText" in o:
        return str(o["simpleText"])
    return "".join(str(r.get("text", "")) for r in o.get("runs", []) if isinstance(r, dict))


def parse_youtube(data: dict[str, Any], limit: int = 6) -> list[dict[str, str]]:
    """First `limit` videoRenderers from ytInitialData (search results page)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for vr in _walk(data, "videoRenderer"):
        vid = vr.get("videoId") if isinstance(vr, dict) else None
        if not vid or vid in seen:
            continue
        seen.add(vid)
        thumbs = (vr.get("thumbnail") or {}).get("thumbnails") or []
        thumb = thumbs[-1]["url"] if thumbs else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        item = {
            "title": _runs(vr.get("title")),
            "url": f"https://www.youtube.com/watch?v={vid}",
            "thumbnail": thumb.split("?")[0] if "i.ytimg.com" in thumb else thumb,
            "channel": _runs(vr.get("ownerText")) or _runs(vr.get("longBylineText")),
            "videoId": vid,
        }
        dur = _runs(vr.get("lengthText"))
        if dur:
            item["duration"] = dur
        out.append(item)
        if len(out) >= limit:
            break
    return out


# ================================================================ reader view

_BOILER = re.compile(
    r"(cookie|subscribe|sign up|sign in|log in|newsletter|all rights reserved|javascript|advertisement|"
    r"privacy policy|terms of (use|service)|share this|follow us|click here|read more|accept)", re.I)
_SKIP_CONTAINERS = {"nav", "footer", "header", "aside", "form", "menu"}
_SKIP_CLASS = re.compile(r"(nav|menu|footer|sidebar|comment|cookie|banner|promo|related|share|social|"
                         r"breadcrumb|subscribe|newsletter|advert|\bad\b|popup|modal)", re.I)


def _meta(root: Node, *names: str) -> str:
    for m in root.find_all("meta"):
        k = (m.attrs.get("property") or m.attrs.get("name") or "").lower()
        if k in names and m.attrs.get("content"):
            return clean_ws(m.attrs["content"])
    return ""


def extract_reader(html: str, url: str) -> dict[str, Any]:
    """Reader view: title, site, og:image, description and main paragraphs (≤25), using the article/main
    element when present, else the container holding the most paragraph text."""
    root = parse_html(html)
    title_node = root.find("title")
    title = _meta(root, "og:title", "twitter:title") or (title_node.text() if title_node else "")
    site = _meta(root, "og:site_name") or site_of(url)
    image = _meta(root, "og:image", "og:image:url", "twitter:image") or None
    if image:
        image = urljoin(url, image)
    description = _meta(root, "og:description", "description", "twitter:description")

    cands: list[tuple[Node, str, bool]] = []
    for p in root.find_all("p"):
        anc = list(p.ancestors())
        if any(a.tag in _SKIP_CONTAINERS or a.tag in SKIP_TEXT for a in anc):
            continue
        if any(_SKIP_CLASS.search((a.attrs.get("class", "") + " " + a.attrs.get("id", ""))) for a in anc
               if a.tag not in ("body", "html", "article", "main")):
            continue
        t = re.sub(r"\[\d+\]|\[citation needed\]", "", p.text()).strip()
        if len(t) < 40 or (len(t) < 140 and _BOILER.search(t)):
            continue
        in_main = any(a.tag in ("article", "main") or a.attrs.get("role") == "main"
                      or a.attrs.get("itemprop") == "articleBody" for a in anc)
        cands.append((p, t, in_main))

    chosen = [t for _, t, m in cands if m]
    if sum(len(t) for t in chosen) < 300:
        by_parent: dict[int, list[str]] = {}
        parents: dict[int, Node] = {}
        for p, t, _ in cands:
            par = p.parent or root
            by_parent.setdefault(id(par), []).append(t)
            parents[id(par)] = par
        if by_parent:
            best = max(by_parent.values(), key=lambda ts: sum(len(t) for t in ts))
            chosen = best if len(best) >= 3 else [t for _, t, _ in cands]
        else:
            chosen = []
    if sum(len(t) for t in chosen) < 200:
        # List-shaped pages (disambiguation pages, link hubs, recipes): fall back to substantive list items in the
        # main content, so "read this page" never comes back empty when the page plainly has text.
        items: list[str] = []
        for li in root.find_all("li"):
            anc = list(li.ancestors())
            if any(a.tag in _SKIP_CONTAINERS or a.tag in SKIP_TEXT for a in anc):
                continue
            if any(_SKIP_CLASS.search((a.attrs.get("class", "") + " " + a.attrs.get("id", ""))) for a in anc
                   if a.tag not in ("body", "html", "article", "main")):
                continue
            t = re.sub(r"\[\d+\]", "", li.text()).strip()
            if 25 <= len(t) <= 400 and not _BOILER.search(t):
                items.append(t)
        if sum(len(t) for t in items) > sum(len(t) for t in chosen):
            chosen = chosen + items
    paragraphs: list[str] = []
    seen: set[str] = set()
    for t in chosen:
        k = t.lower()
        if k not in seen:
            seen.add(k)
            paragraphs.append(t)
        if len(paragraphs) >= 25:
            break
    if title and " | " in title and len(title) > 60:
        title = title.split(" | ")[0]
    return {"title": title or site, "site": site, "image": image, "description": description,
            "paragraphs": paragraphs}


# ================================================================ RSS

def parse_rss(xml_text: str, limit: int = 8) -> list[dict[str, str]]:
    """Items from an RSS 2.0 feed (Google News shape: 'Headline - Source' titles + <source>)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[dict[str, str]] = []
    for item in root.iter("item"):
        title = clean_ws(item.findtext("title") or "")
        src_el = item.find("source")
        source = clean_ws(src_el.text or "") if src_el is not None else ""
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3].rstrip()
        elif not source and " - " in title:
            title, source = title.rsplit(" - ", 1)
        published = ""
        raw = item.findtext("pubDate") or ""
        if raw:
            try:
                published = parsedate_to_datetime(raw).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            except (TypeError, ValueError):
                published = raw
        link = clean_ws(item.findtext("link") or "")
        if title and link:
            out.append({"title": title, "url": link, "source": source, "published": published})
        if len(out) >= limit:
            break
    return out


# ================================================================ weather

_WMO: dict[int, tuple[str, str]] = {
    0: ("Clear sky", "sun"), 1: ("Mainly clear", "sun"), 2: ("Partly cloudy", "cloud-sun"), 3: ("Overcast", "cloud"),
    45: ("Fog", "fog"), 48: ("Freezing fog", "fog"),
    51: ("Light drizzle", "drizzle"), 53: ("Drizzle", "drizzle"), 55: ("Heavy drizzle", "drizzle"),
    56: ("Freezing drizzle", "drizzle"), 57: ("Heavy freezing drizzle", "drizzle"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"), 67: ("Heavy freezing rain", "rain"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"), 77: ("Snow grains", "snow"),
    80: ("Light showers", "rain"), 81: ("Showers", "rain"), 82: ("Violent showers", "rain"),
    85: ("Snow showers", "snow"), 86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorm", "storm"), 96: ("Thunderstorm with hail", "storm"), 99: ("Severe thunderstorm with hail", "storm"),
}


def wmo(code: int | None) -> tuple[str, str]:
    """Map a WMO weather interpretation code (Open-Meteo `weather_code`) to (condition text, icon keyword)."""
    if code is None:
        return ("Unknown", "cloud")
    return _WMO.get(int(code), ("Unknown", "cloud"))


# ================================================================ Wikidata

_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]


def format_wikidata_time(v: dict[str, Any]) -> str:
    t = str(v.get("time", ""))
    m = re.match(r"([+-])(\d+)-(\d\d)-(\d\d)", t)
    if not m:
        return t
    sign, y, mo, d = m.groups()
    year = int(y)
    prec = int(v.get("precision", 11))
    era = " BC" if sign == "-" else ""
    if prec >= 11 and int(mo) and int(d):
        return f"{int(d)} {_MONTHS[int(mo) - 1]} {year}{era}"
    if prec == 10 and int(mo):
        return f"{_MONTHS[int(mo) - 1]} {year}{era}"
    return f"{year}{era}"


def format_quantity(v: dict[str, Any]) -> str:
    try:
        amt = float(str(v.get("amount", "")).lstrip("+"))
    except ValueError:
        return str(v.get("amount", ""))
    return f"{int(amt):,}" if amt.is_integer() else f"{amt:,.2f}"


# ================================================================ sentences

STOPWORDS = set("""a an the is are was were be been being am do does did of in on at to for from by with about
as into than then that this these those it its it's what which who whom whose when where why how i me my we our
you your he she they them his her their there here and or but not no so if can could would should will shall
may might must tell describe explain please give show find search know define meaning much many some any
also just more most other such only own same very s t don now""".split())

_SENT_SPLIT = re.compile(r"(?<=[.!?])[\"')\]]?\s+(?=[A-Z0-9\"'“(])")


def content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS and len(w) > 1}


# Abbreviations that end in a full stop but do not end a sentence ("c. 1503", "Dr. Kalam", "Mt. Everest").
# "etc." is deliberately absent: it usually does end the sentence.
_ABBREV_END = re.compile(r"(?:^|[\s(])(?:c|ca|approx|mr|mrs|ms|dr|st|jr|sr|vs|e\.g|i\.e|no|inc|ltd|co|gen|lt|col|"
                         r"rev|prof|mt|ft|fig|vol|op|[A-Z])\.$", re.I)


def split_sentences(text: str) -> list[str]:
    text = clean_ws(re.sub(r"\[\d+\]", "", text))
    parts = [s.strip() for s in _SENT_SPLIT.split(text) if s.strip()]
    out: list[str] = []
    for p in parts:   # re-join pieces that were split after an abbreviation ("painted c. 1503 …")
        if out and _ABBREV_END.search(out[-1]):
            out[-1] = out[-1] + " " + p
        else:
            out.append(p)
    return out


def _bad_answer_sentence(s: str) -> bool:
    """Sentences that read badly when spoken as an answer: questions echoed from a search page, fragments that
    start mid-sentence ("1498), and …"), headings glued to text, or menu/link debris."""
    st = s.strip()
    if st.endswith("?") or not st[:1].isalnum() and st[:1] not in "\"'“(":
        return True
    if st[:1].islower() or re.match(r"^\d+\)", st):
        return True
    if re.search(r"\b(click here|read more|sign up|subscribe|cookies?)\b", st, re.I):
        return True
    if _META_SENTENCE.match(st):
        return True
    return False


# Sentences about the page rather than the world ("Learn about the boiling point of water.").
_META_SENTENCE = re.compile(r"^(?:learn|discover|find out|read|explore|check out|see|watch|get|browse|this (?:article|page|"
                            r"post|guide|video)|this is (?:a list|the history|an overview)|here (?:is|are)|in this "
                            r"(?:article|post|video|guide)|below|above|related|welcome)\b", re.I)
_QUANTITY_Q = re.compile(r"\b(how (?:far|much|many|long|tall|big|high|fast|old|deep|heavy|hot|cold)|speed|distance|"
                         r"boiling|melting|freezing|temperature|population|height|weight|mass|cost|price|area|"
                         r"length|age|depth)\b", re.I)
_SUPERLATIVE_Q = re.compile(r"\b(largest|biggest|smallest|longest|shortest|highest|lowest|tallest|fastest|"
                            r"slowest|oldest|youngest|richest|deepest|hottest|coldest|heaviest|most|least|first)\b", re.I)


_DANGLING = re.compile(r"^(?:it|its|this|these|those|they|their|he|she|his|her|such|that|also|however|but|and)\b", re.I)


def _fold(words: set[str]) -> set[str]:
    """Light plural folding so "planets" matches "planet" (both sides of a comparison get the same treatment)."""
    return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words}


def extract_sentences(text: str, query: str, k: int = 3, best_first: bool = False) -> list[str]:
    """Pick up to k sentences from `text` that best overlap the query's content words (ties go to earlier
    sentences), without near-duplicates. Returned in their original order, or — with ``best_first`` — the single
    best sentence first (answer-first for voice) and the rest in original order. Supporting sentences must score
    at least 60% of the best one, so an answer isn't padded with loosely related filler. With no query overlap at
    all, returns the first k substantive sentences."""
    sents = [s for s in (_DATE_PREFIX.sub("", x) for x in split_sentences(text))
             if 25 <= len(s) <= 400 and not _bad_answer_sentence(s)]
    if not sents or k <= 0:
        return []
    q = _fold(content_words(query))
    wants_number = bool(_QUANTITY_Q.search(query))
    sup = _SUPERLATIVE_Q.search(query)
    scored: list[tuple[float, int, str]] = []
    for i, s in enumerate(sents):
        w = _fold(content_words(s))
        overlap = len(q & w)
        score = overlap + (0.5 * overlap / (len(w) ** 0.5) if w else 0) - i * 0.002
        if q and overlap == len(q) and len(q) >= 2:   # mentions everything asked about
            score += 0.75
        if overlap and wants_number and re.search(r"\d", s):          # "how far…" → a sentence with a figure
            score += 0.6
        if overlap and sup and re.search(rf"\b(?:is|was|are|were)\s+(?:the\s+)?{sup.group(1)}\b", s, re.I):
            score += 1.0                                               # "Jupiter is the largest planet…"
        if _DANGLING.match(s):          # "It can…", "Such definition…" — meaningless without the previous sentence
            score -= 0.6
        scored.append((score, i, s))
    top = max(sc for sc, _, _ in scored)
    if not q or top < 1:
        picked_idx = list(range(len(sents)))
    else:
        picked_idx = [i for sc, i, _ in sorted(scored, key=lambda x: (-x[0], x[1])) if sc >= max(1.0, 0.6 * top)]
    chosen: list[int] = []
    sigs: list[set[str]] = []
    for i in picked_idx:
        sig = content_words(sents[i])
        if any(sig and len(sig & o) / max(1, min(len(sig), len(o))) > 0.7 for o in sigs):
            continue
        chosen.append(i)
        sigs.append(sig)
        if len(chosen) >= k:
            break
    if best_first and chosen:
        return [sents[chosen[0]]] + [sents[i] for i in sorted(chosen[1:])]
    return [sents[i] for i in sorted(chosen)]


def keyword_query(question: str) -> str:
    """Drop question words/stopwords ("what is the capital of Australia" -> "capital Australia"). Some engines
    match stopwords literally when they suspect automation, which turns natural questions into junk results."""
    words = re.findall(r"[\w'+.#-]+", question)
    kept = [w.strip(".'") for w in words if w.lower().strip(".'") not in STOPWORDS and w.lower() not in ("what's", "who's")]
    return " ".join(w for w in kept if w) or question


def relevant_results(results: list[dict[str, str]], query: str) -> list[dict[str, str]]:
    """Keep results that share enough content words with the query (title + snippet + url), dropping the
    unrelated filler some engines return to suspected bots."""
    q = content_words(query)
    if not q:
        return results
    need = len(q) if len(q) <= 2 else 2      # "make tea": both words, or Make.com wins
    out = []
    for r in results:
        hay = content_words(" ".join([r.get("title", ""), r.get("snippet", ""), r.get("url", "").replace("/", " ")]))
        if len(q & hay) >= need:
            out.append(r)
    return out


def strip_tags(s: str) -> str:
    return clean_ws(re.sub(r"<[^>]+>", "", _html.unescape(s)))


_DATE_PREFIX = re.compile(r"^(?:[A-Z][a-z]{2} \d{1,2}, \d{4}|\d{1,2} [A-Z][a-z]{2} \d{4}|\d+ (?:hours?|days?|weeks?) ago)\s*[·\-—]\s*")


def speakable(text: str) -> str:
    """Tidy text for TTS: drop pronunciation/IPA parentheticals, citation marks, URLs and search-snippet date
    prefixes ("Sep 29, 2026 · ")."""
    t = re.sub(r"\s*\([^()]*(?:/[^/()]+/|ⓘ|IPA|listen)[^()]*\)", "", text)
    t = re.sub(r"\[\d+\]|https?://\S+", "", t)
    t = " ".join(_DATE_PREFIX.sub("", s) for s in split_sentences(t)) if t else t
    return clean_ws(t.replace(" ,", ",").replace("…", "").replace(" .", "."))


def first_sentences(text: str, n: int = 2) -> str:
    return " ".join(split_sentences(text)[:n])


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
