"""Direct answers to relation questions from Wikidata — "what is the capital of Australia", "who is the CEO of
Tesla", "who wrote Pride and Prejudice", "how old is Narendra Modi", "where was Sundar Pichai born", "who is Barack
Obama's wife". Without an LLM, extractive web answers rarely *lead* with the answer; a structured lookup does, and
it is far faster than reading pages.

Pipeline: parse (relation, subject phrase) → Wikipedia search resolves the subject to Wikidata items (exact title
first, disambiguation pages skipped) → `wbgetclaims` for the relation's property on each candidate until one has it
→ labels for item values → a one-sentence, answer-first spoken line. Returns None when the question isn't a
relation question or Wikidata has no answer, so the caller falls back to web research."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import quote

from . import http
from .http import WebError, get_json
from .parsers import clean_ws, format_quantity, format_wikidata_time

Result = dict[str, Any]


@dataclass(frozen=True)
class Relation:
    key: str
    props: tuple[str, ...]
    template: str            # {s} subject, {a} answer
    subject_kind: str = "thing"   # person | place | thing — what the subject must be for pronoun follow-ups
    many: int = 1            # how many values to speak


REL: dict[str, Relation] = {r.key: r for r in [
    Relation("capital", ("P36",), "The capital of {s} is {a}.", "place"),
    Relation("pm", ("P6",), "The prime minister of {s} is {a}.", "place"),
    Relation("head_gov", ("P6",), "The head of government of {s} is {a}.", "place"),
    Relation("president", ("P35",), "The president of {s} is {a}.", "place"),
    Relation("ceo", ("P169",), "The CEO of {s} is {a}."),
    Relation("founder", ("P112",), "{S} was founded by {a}.", many=3),
    Relation("author", ("P50",), "{S} was written by {a}.", many=2),
    Relation("inventor", ("P61",), "The invention of {s} is credited to {a}.", many=3),
    Relation("painter", ("P170",), "{S} was painted by {a}.", many=2),
    Relation("creator", ("P170", "P84", "P112"), "{S} was created by {a}.", many=2),
    Relation("director", ("P57",), "{S} was directed by {a}.", many=2),
    Relation("population", ("P1082",), "{S} has a population of about {a}.", "place"),
    Relation("height", ("P2048", "P2044"), "{S} is {a} tall.", "thing"),
    Relation("born_when", ("P569",), "{S} was born on {a}.", "person"),
    Relation("born_where", ("P19",), "{S} was born in {a}.", "person"),
    Relation("age", ("P569",), "", "person"),
    Relation("spouse", ("P26",), "{S}'s {role} is {a}.", "person", many=2),
    Relation("located", ("P131", "P17"), "{S} is in {a}.", "place"),
    Relation("currency", ("P38",), "The currency of {s} is the {a}.", "place"),
    Relation("language", ("P37",), "The official language of {s} is {a}.", "place", many=3),
    Relation("founded_when", ("P571",), "{S} was founded in {a}.", "thing"),
    Relation("father", ("P22",), "{S}'s father is {a}.", "person"),
    Relation("mother", ("P25",), "{S}'s mother is {a}.", "person"),
    Relation("children", ("P40",), "{S}'s children include {a}.", "person", many=4),
]}

_S = r"(?P<s>[\w .,'&-]{2,60}?)"
PATTERNS: list[tuple[re.Pattern[str], str]] = [(re.compile(p, re.I), k) for p, k in [
    (rf"\bcapital(?: city)? of {_S}$", "capital"),
    (rf"^{_S}'?s? capital(?: city)?$", "capital"),
    (rf"\b(?:prime minister|pm|premier) of {_S}$", "pm"),
    (rf"\bhead of (?:the )?government of {_S}$", "head_gov"),
    (rf"\bpresident of {_S}$", "president"),
    (rf"\b(?:ceo|chief executive(?: officer)?|boss) of {_S}$", "ceo"),
    (rf"\bwho (?:runs|leads) {_S}$", "ceo"),
    (rf"\bwho (?:founded|started|established) {_S}$", "founder"),
    (rf"\b(?:founder|founders|co-?founder) of {_S}$", "founder"),
    (rf"\bwho (?:wrote|authored|penned) {_S}$", "author"),
    (rf"\b(?:author|writer) of {_S}$", "author"),
    (rf"\bwho (?:invented|discovered|came up with) {_S}$", "inventor"),
    (rf"\b(?:inventor|discoverer) of {_S}$", "inventor"),
    (rf"\bwho painted {_S}$", "painter"),
    (rf"\bwho (?:created|made|designed|built|architected) {_S}$", "creator"),
    (rf"\bwho directed {_S}$", "director"),
    (rf"\b(?:director) of (?:the )?(?:film |movie )?{_S}$", "director"),
    (rf"\bpopulation of {_S}$", "population"),
    (rf"\bhow many people (?:live|are there) in {_S}$", "population"),
    (rf"\bhow (?:tall|high) is {_S}$", "height"),
    (rf"\bheight of {_S}$", "height"),
    (rf"\bwhen was {_S} born$", "born_when"),
    (rf"\b(?:birthday|date of birth|birth date) of {_S}$", "born_when"),
    (rf"^(?:when is |what is |what's )?{_S}'s (?:birthday|date of birth)$", "born_when"),
    (rf"\bwhere (?:was|is) {_S} (?:born|from)$", "born_where"),
    (rf"\bbirth ?place of {_S}$", "born_where"),
    (rf"\bhow old is {_S}$", "age"),
    (rf"\b(?:what is |what's )?(?:the )?age of {_S}$", "age"),
    (rf"^(?:what is |what's )?{_S}'s age$", "age"),
    (rf"\bwho is {_S} married to$", "spouse"),
    (rf"\b(?:wife|husband|spouse) of {_S}$", "spouse"),
    (rf"^(?:who is |who's |what about |and |tell me about |what is the name of )?{_S}'s (?P<role>wife|husband|spouse|partner)$", "spouse"),
    (rf"^(?:who is |who's |what about |and )?{_S}'s (?P<role>father|mother|dad|mom|mum)$", "parent"),
    (rf"^(?:who are |what about |and )?{_S}'s (?:children|kids|sons|daughters)$", "children"),
    (rf"^where(?: is|'s) {_S}(?: located)?$", "located"),
    (rf"\bin which (?:city|state|country) is {_S}$", "located"),
    (rf"\bcurrency of {_S}$", "currency"),
    (rf"\bwhat (?:currency|money) (?:is used|do they use) in {_S}$", "currency"),
    (rf"\b(?:official )?languages? (?:of|spoken in) {_S}$", "language"),
    (rf"\bwhat languages? (?:is|are|do they) (?:spoken |speak )?in {_S}$", "language"),
    (rf"\bwhen was {_S} (?:founded|established|started|formed)$", "founded_when"),
]]
_LEAD = re.compile(r"^(?:hey aria,?\s*|ok(?:ay)?,?\s*|so,?\s*|and\s+|also\s+|tell me\s+|do you know\s+|"
                   r"what about\s+|can you tell me\s+)+", re.I)
_Q_PREFIX = re.compile(r"^(?:what|who|which|where|when)(?:'s| is| are| was| were)\s+(?:the\s+)?(?:current\s+)?", re.I)
UNITS = {"Q11573": ("metre", "metres"), "Q828224": ("kilometre", "kilometres"), "Q174728": ("centimetre", "centimetres"),
         "Q3710": ("foot", "feet"), "Q11570": ("kilogram", "kilograms")}


def parse(question: str) -> tuple[Relation, str, dict[str, str]] | None:
    """(relation, subject phrase, extras) for a relation question, else None."""
    q = clean_ws(question).strip(" ?.!")
    q = _LEAD.sub("", q)
    for pat, key in PATTERNS:
        m = pat.search(q)
        if not m:
            continue
        subj = m.group("s").strip(" ,.'")
        subj = re.sub(r"^(?:a|an)\s+", "", subj, flags=re.I)   # "the" is kept for display, dropped for search
        subj = re.sub(r"\s+(?:right now|now|today|currently|these days)$", "", subj, flags=re.I).strip()
        if not subj or len(subj) < 2 or subj.lower() in {"it", "he", "she", "him", "her", "they", "them", "this",
                                                         "that", "there", "you", "me", "i", "we", "my"}:
            return None
        extras: dict[str, str] = {}
        if subj.lower().startswith(("my ", "your ", "our ")):
            return None   # "where is my phone" / "my manager's wife" are not encyclopedia questions
        if key == "spouse":
            role = m.groupdict().get("role")
            if not role:
                mm = re.search(r"\b(wife|husband|spouse)\b", q, re.I)
                role = mm.group(1) if mm else "spouse"
            extras["role"] = "spouse" if role.lower() == "partner" else role.lower()
        if key == "parent":
            role = m.group("role").lower()
            key = "mother" if role in {"mother", "mom", "mum"} else "father"
        if key == "ceo" and re.search(r"\bboss\b", q, re.I) and re.search(r"\bmy\b", q, re.I):
            return None   # "who is my boss" is a memory question
        return REL[key], subj, extras
    return None


def _value_claims(claims: list[dict[str, Any]], current: bool) -> list[dict[str, Any]]:
    claims = [c for c in claims if c.get("rank") != "deprecated" and (c.get("mainsnak") or {}).get("datavalue")]
    if not claims:
        return []
    preferred = [c for c in claims if c.get("rank") == "preferred"]
    if current:
        cur = [c for c in claims if "P582" not in (c.get("qualifiers") or {})]
        return [c for c in preferred if c in cur] or preferred or cur or claims
    return preferred or claims


def _latest(claims: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Most recent value by its point-in-time qualifier (P585) — for population figures."""
    claims = [c for c in claims if c.get("rank") != "deprecated" and (c.get("mainsnak") or {}).get("datavalue")]
    if not claims:
        return None
    pref = [c for c in claims if c.get("rank") == "preferred"]
    if pref:
        return pref[0]

    def when(c: dict[str, Any]) -> str:
        q = (c.get("qualifiers") or {}).get("P585") or []
        return str(((q[0].get("datavalue") or {}).get("value") or {}).get("time", "")) if q else ""
    return max(claims, key=when)


async def _candidates(subject: str, limit: int = 4) -> list[dict[str, str]]:
    """Wikipedia search → [{title, qid}] with the exact-title match first and disambiguation pages dropped."""
    j = await get_json("https://en.wikipedia.org/w/api.php", source="Wikipedia", headers=http.WIKIMEDIA_HEADERS,
                       params={"action": "query", "generator": "search", "gsrsearch": subject, "gsrlimit": 6,
                               "prop": "pageprops", "ppprop": "wikibase_item|disambiguation", "redirects": 1,
                               "format": "json"})
    pages = sorted(((j.get("query") or {}).get("pages") or {}).values(), key=lambda p: p.get("index", 0))
    out = [{"title": p.get("title", ""), "qid": (p.get("pageprops") or {}).get("wikibase_item", "")}
           for p in pages if "disambiguation" not in (p.get("pageprops") or {})
           and (p.get("pageprops") or {}).get("wikibase_item")]
    return rank_titles(out, subject)[:limit]


def rank_titles(hits: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Exact title first, then titles that *are* the query plus a qualifier ("Python (programming language)",
    "Mercury (planet)"), then search order. Stops "What is Python?" landing on Monty Python."""
    ql = re.sub(r"^(?:the|a|an)\s+", "", query.strip().lower())

    def rank(i_h: tuple[int, dict[str, Any]]) -> tuple[int, int]:
        i, h = i_h
        t = h.get("title", "").lower()
        base = re.sub(r"\s*\(.*\)$", "", t)
        if t == ql:
            return (0, i)
        if base == ql:
            return (1, i)
        if t.startswith(ql + ",") or t.startswith(ql + " ("):
            return (1, i)
        return (2, i)
    return [h for _, h in sorted(enumerate(hits), key=rank)]


async def _claims(qid: str, prop: str) -> list[dict[str, Any]]:
    j = await get_json("https://www.wikidata.org/w/api.php", source="Wikidata", headers=http.WIKIMEDIA_HEADERS,
                       params={"action": "wbgetclaims", "entity": qid, "property": prop, "format": "json"})
    return (j.get("claims") or {}).get(prop) or []


async def _labels(ids: list[str]) -> dict[str, dict[str, Any]]:
    """{qid: {"label", "title" (enwiki), "description"}}."""
    if not ids:
        return {}
    j = await get_json("https://www.wikidata.org/w/api.php", source="Wikidata", headers=http.WIKIMEDIA_HEADERS,
                       params={"action": "wbgetentities", "ids": "|".join(ids[:40]), "props": "labels|sitelinks|descriptions",
                               "languages": "en", "sitefilter": "enwiki", "format": "json"})
    out: dict[str, dict[str, Any]] = {}
    for k, e in (j.get("entities") or {}).items():
        out[k] = {"label": ((e.get("labels") or {}).get("en") or {}).get("value", ""),
                  "title": ((e.get("sitelinks") or {}).get("enwiki") or {}).get("title", ""),
                  "description": ((e.get("descriptions") or {}).get("en") or {}).get("value", "")}
    return out


def _join(names: list[str]) -> str:
    names = [n for n in dict.fromkeys(names) if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _quantity(v: dict[str, Any]) -> str:
    unit = str(v.get("unit", "")).rsplit("/", 1)[-1]
    num = format_quantity(v)
    if unit in UNITS:
        try:
            amt = float(str(v.get("amount", "0")).lstrip("+"))
        except ValueError:
            amt = 0.0
        word = UNITS[unit][0] if amt == 1 else UNITS[unit][1]
        s = f"{num} {word}"
        if unit == "Q11573" and amt >= 3:
            s += f" (about {round(amt * 3.28084):,} feet)"
        return s
    return num


def spoken_number(v: dict[str, Any]) -> str:
    """Large counts read better rounded: 1,326,093,247 → "1.33 billion"."""
    try:
        n = float(str(v.get("amount", "")).lstrip("+"))
    except ValueError:
        return format_quantity(v)
    if n >= 1e9:
        return f"{n / 1e9:.2f}".rstrip("0").rstrip(".") + " billion"
    if n >= 1e6:
        return f"{n / 1e6:.1f}".rstrip("0").rstrip(".") + " million"
    return format_quantity(v)


def _age(born: dict[str, Any], today: date) -> int | None:
    m = re.match(r"\+(\d{4})-(\d\d)-(\d\d)", str(born.get("time", "")))
    if not m or int(born.get("precision", 11)) < 11:
        return None
    y, mo, d = (int(x) for x in m.groups())
    return today.year - y - ((today.month, today.day) < (mo, d))


def _display(subject: str, title: str) -> tuple[str, str]:
    """(mid-sentence form, sentence-start form): "the telephone"/"The telephone", "Australia"/"Australia"."""
    t = re.sub(r"\s*\(.*\)$", "", title) or subject
    had_article = bool(re.match(r"^the\s", subject, re.I))
    if had_article:
        bare = re.sub(r"^the\s+", "", subject, flags=re.I)
        name = t if any(ch.isupper() for ch in t[1:]) else bare   # "the United States", but "the telephone"
        mid = "the " + name
    else:
        mid = t
    return mid, mid[:1].upper() + mid[1:]


async def relation_answer(question: str, today: date | None = None) -> Result | None:
    """Answer a relation question from Wikidata, or None. Raises nothing for "no answer" — only returns None."""
    parsed = parse(question)
    if not parsed:
        return None
    rel, subject, extras = parsed
    today = today or date.today()
    try:
        cands = await _candidates(re.sub(r"^the\s+", "", subject, flags=re.I))
    except WebError:
        return None
    for cand in cands[:3]:
        qid = cand["qid"]
        for prop in rel.props:
            try:
                claims = await _claims(qid, prop)
            except WebError:
                return None
            if not claims:
                continue
            res = await _compose(rel, prop, claims, subject, cand, extras, today)
            if res:
                return res
    return None


async def _compose(rel: Relation, prop: str, claims: list[dict[str, Any]], subject: str, cand: dict[str, str],
                   extras: dict[str, str], today: date) -> Result | None:
    s_mid, s_start = _display(subject, cand["title"])
    answer_ids: list[str] = []
    answer_text = ""
    if rel.key == "population":
        c = _latest(claims)
        if not c:
            return None
        answer_text = spoken_number(c["mainsnak"]["datavalue"]["value"])
        pit = ((c.get("qualifiers") or {}).get("P585") or [{}])[0].get("datavalue", {}).get("value")
        if pit:
            answer_text += f" (as of {format_wikidata_time({**pit, 'precision': 9})})"
    else:
        picked = _value_claims(claims, current=rel.key in {"pm", "head_gov", "president", "ceo", "spouse", "capital"})
        vals = [c["mainsnak"]["datavalue"] for c in picked][: rel.many]
        if not vals:
            return None
        if vals[0].get("type") == "wikibase-entityid":
            answer_ids = [v["value"]["id"] for v in vals if isinstance(v.get("value"), dict)]
        elif vals[0].get("type") == "time":
            if rel.key == "age":
                age = _age(vals[0]["value"], today)
                if age is None:
                    return None
                died = await _claims(cand["qid"], "P570")
                born_s = format_wikidata_time(vals[0]["value"])
                died = _value_claims(died, False)
                if died:
                    d = died[0]["mainsnak"]["datavalue"]["value"]
                    dm = re.match(r"\+(\d{4})-(\d\d)-(\d\d)", str(d.get("time", "")))
                    age_d = _age(vals[0]["value"], date(*(int(x) for x in dm.groups()))) \
                        if dm and int(d.get("precision", 11)) >= 11 and int(dm.group(2)) and int(dm.group(3)) else None
                    spoken = f"{s_start} died on {format_wikidata_time(d)}" + (f", aged {age_d}." if age_d else ".")
                else:
                    spoken = f"{s_start} is {age} years old — born on {born_s}."
                return _result(spoken, s_start, cand, None, rel)
            answer_text = format_wikidata_time(vals[0]["value"])
        elif vals[0].get("type") == "quantity":
            answer_text = _quantity(vals[0]["value"])
        elif vals[0].get("type") in {"string", "monolingualtext"}:
            v = vals[0]["value"]
            answer_text = v.get("text", "") if isinstance(v, dict) else str(v)
    labels: dict[str, dict[str, Any]] = {}
    if answer_ids:
        try:
            labels = await _labels(answer_ids)
        except WebError:
            return None
        names = [labels.get(i, {}).get("label", "") for i in answer_ids]
        if rel.key == "located" and prop == "P131":   # "Agra, India" reads better than a bare district
            try:
                country = await _claims(cand["qid"], "P17")
                cid = _value_claims(country, True)[0]["mainsnak"]["datavalue"]["value"]["id"] if country else None
                if cid:
                    clab = (await _labels([cid])).get(cid, {}).get("label", "")
                    names = [names[0] + (f", {clab}" if clab and clab not in names[0] else "")]
            except (WebError, KeyError, IndexError, TypeError):
                pass
        answer_text = _join(names)
    if not answer_text:
        return None
    spoken = rel.template.format(s=s_mid, S=s_start, a=answer_text, role=extras.get("role", "spouse"))
    first = answer_ids[0] if answer_ids else None
    answer_ent = None
    if first and labels.get(first, {}).get("title"):
        answer_ent = {"title": labels[first]["title"], "qid": first, "description": labels[first].get("description", "")}
    return _result(spoken, s_start, cand, answer_ent, rel)


def _result(spoken: str, s_start: str, cand: dict[str, str], answer_ent: dict[str, Any] | None, rel: Relation) -> Result:
    page = f"https://en.wikipedia.org/wiki/{quote(cand['title'].replace(' ', '_'))}"
    sources = [{"title": f"Wikidata: {cand['title']}", "url": f"https://www.wikidata.org/wiki/{cand['qid']}"},
               {"title": f"Wikipedia: {cand['title']}", "url": page}]
    return {"spoken": spoken, "sources": sources, "relation": rel.key, "subject": {**cand, "kind": rel.subject_kind},
            "answerEntity": answer_ent}
