"""'How do I …' answers as real steps. Source: wikiHow (site search + the article's step headlines), credited with a
link. General search engines refuse most automated queries, so encyclopedia intros were answering "how to make
tea" with facts about tea; wikiHow answers the question that was asked."""
from __future__ import annotations

import html as _html
import re
from typing import Any

from .http import WebError, get
from .parsers import clean_ws

HOWTO = re.compile(r"^(?:hey ayra,?\s*)?(?:how (?:to|do i|do you|can i|should i|would i|do we)|what(?:'s| is) the "
                   r"(?:best |easiest |right )?way to|steps to|tips (?:for|to|on)|ways to|"
                   r"(?:teach|show|tell) me how to)\s+(.{3,120}?)[?.!]*$", re.I)
BASE = "https://www.wikihow.com"
_SKIP = re.compile(r"/(?:Feeds|Category|Special|wikiHow|Main-Page|Experts|About|Hello|Courses|Quizzes)[/:-]?", re.I)


def howto_topic(question: str) -> str | None:
    m = HOWTO.match(question.strip())
    if not m:
        return None
    topic = re.sub(r"\b(?:at home|properly|correctly|easily|quickly|step by step|please)\b", "", m.group(1), flags=re.I)
    return clean_ws(topic) or None


def _strip(s: str) -> str:
    return clean_ws(_html.unescape(re.sub(r"<[^>]+>", " ", s)))


def parse_steps(page: str, limit: int = 6) -> tuple[str, list[str]]:
    """(title, steps) from a wikiHow article: each step's bold headline (its summary sentence)."""
    t = re.search(r"<title>(.*?)</title>", page, re.S)
    title = _strip(t.group(1)).split(":")[0].split(" - wikiHow")[0] if t else ""
    starts = [m.start() for m in re.finditer(r'<div class="step"', page)]
    steps: list[str] = []
    for i, s in enumerate(starts):
        seg = page[s:starts[i + 1] if i + 1 < len(starts) else s + 20000]
        seg = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", seg, flags=re.S | re.I)
        bold = " ".join(_strip(b) for b in re.findall(r'<b class="whb">(.*?)</b>', seg, re.S)).strip()
        text = _strip(seg)
        text = re.sub(r"\s+([,.;:!?])", r"\1", text)
        text = re.sub(r"\bif \(WH\..*$", "", text)
        text = re.sub(r"\s*\[\d+\]\s*X\b.*?(?=(?<=[.!?])\s+[A-Z]|$)", "", text)    # "[2] X Trustworthy Source …"
        text = re.sub(r"\s*\[\d+\]", "", text).strip()
        # the step's headline sentence (wikiHow bolds it), plus the next sentence only if the headline is terse
        sents = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text)
        text = sents[0] if (bold and len(sents[0]) >= 25) or len(sents) == 1 else " ".join(sents[:2])
        if len(text) > 180:
            text = text[:180].rsplit(" ", 1)[0].rstrip(",;:(") + "…"
        if len(text) < 6:
            continue
        text = text[0].upper() + text[1:]
        if not text.endswith((".", "!", "?", "…")):
            text += "."
        if text not in steps:
            steps.append(text)
        if len(steps) >= limit:
            break
    return title, steps


async def howto(question: str) -> dict[str, Any]:
    topic = howto_topic(question)
    if not topic:
        raise WebError("That isn't a how-to question.")
    r = await get(f"{BASE}/wikiHowTo", params={"search": topic}, source="wikiHow")
    links = [u for u in dict.fromkeys(re.findall(r'href="(https://www\.wikihow\.com/[A-Z][^"#?]+)"', r.text))
             if not _SKIP.search(u)]
    if not links:
        raise WebError("wikiHow had nothing for that.")
    want = set(re.findall(r"[a-z]+", topic.lower()))
    links.sort(key=lambda u: -len(want & set(re.findall(r"[a-z]+", u.lower().rsplit("/", 1)[-1]))))
    url = links[0]
    page = await get(url, source="wikiHow")
    title, steps = parse_steps(page.text)
    if len(steps) < 2:
        raise WebError("wikiHow's page for that had no clear steps.")
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
    topic = re.sub(r"\bmy\b", "your", re.sub(r"\bmyself\b", "yourself", re.sub(r"\bI\b", "you", topic)))
    if re.match(r"^(?:tips|ways)\b", question.strip(), re.I):
        lead = f"Here are some tips for {topic}:"
    else:
        lead = f"Here's how to {topic[0].lower() + topic[1:]}:"
    return {"cards": [{"kind": "page", "title": title or "How to", "url": url, "site": "wikihow.com",
                       "summary": " ".join(steps[:2]), "paragraphs": steps, "image": None}],
            "spoken": f"{lead}\n{numbered}",
            "sources": [{"title": f"wikiHow: {title}", "url": url}],
            "ref": {"title": title, "kind": "howto", "more": [], "question": question}}
