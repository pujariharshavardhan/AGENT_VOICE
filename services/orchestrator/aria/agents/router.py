"""Supervisor: picks the specialist agent that handles a turn. Deterministic, dependency-free and fast (tens of
microseconds) so it can run on every turn before the model is called.

Decision order (first match wins):
  1. explicit ``agentId`` from the surface, or an ``@agent-id`` / ``@Name`` mention in the text (stripped);
  2. strong signals — attached image → image-analyst; tracebacks / ``FooError:`` → debugger; fenced code →
     coder / code-reviewer / code-explainer; the local intent engine's planned tool → the agent that owns it
     (or, if the best keyword match also carries that tool, that more specific agent);
  3. BM25-style keyword scoring over each agent's keywords (phrases weigh more), name and description, with IDF
     across the catalogue, length normalisation and small domain priors;
  4. fallback ``general-assistant``.

``llm_route`` is an optional, injectable hook for low-confidence turns: it shows a compact catalogue to a model
callable and accepts its pick only if it is a real agent id."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable

from .registry import DEFAULT_AGENT, Agent, AgentCatalog, catalog

LOW_CONFIDENCE = 0.45
MIN_SCORE = 1.2          # below this, keyword evidence is too weak to leave the default agent
STRONG_SCORE = 4.0       # keyword evidence strong enough to override a planned *lookup* tool
WEAK_PLAN_MIN = 3.0      # keyword evidence needed to send a planned web.answer/web.search turn to a specialist
NO_LOOKUP_DOMAINS = frozenset({"computer"})   # mirrors agents.prompt._NO_LOOKUP_DOMAINS (operators: no web lookups)


@dataclass(frozen=True)
class Routing:
    agent_id: str
    reason: str
    confidence: float
    text: str | None = None          # the utterance with any @mention stripped (None when unchanged)


# --------------------------------------------------------------------------------------- text normalisation
_TOKEN = re.compile(r"[a-z0-9+#']+")
_STOP = frozenset("""a an the and or of to in on for with from by at as is are be it its this that these those my me
i you your we our us can do does how what when where which who why will would should could please into about than
then so if not no yes just any all some more most very also over under up down out new one two get set make""".split())


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower().replace("’", "'"))


def _norm(text: str) -> str:
    return " " + " ".join(_tokens(text)) + " "


# --------------------------------------------------------------------------------------- strong signals
# Planned tool → owning agent. Tools not listed (web.answer, web.search) are weak: they only nudge scoring.
TOOL_OWNERS: dict[str, str] = {
    "image.generate": "image-artist", "images.search": "encyclopedia", "knowledge.entity": "encyclopedia",
    "apps.open": "desktop-operator", "chrome.open": "desktop-operator", "browser.open": "browser-operator",
    "browser.task": "browser-operator", "media.youtube": "music-curator", "weather.current": "weather-reporter",
    "news.search": "news-briefer", "currency.convert": "unit-converter", "dictionary.define": "dictionary",
    "translate.text": "translator",
    "timers.set": "timekeeper", "time.now": "timekeeper", "reminders.set": "task-manager",
    "notes.create": "note-taker", "notes.delete": "note-taker", "calendar.read": "calendar-assistant",
    "mail.draft": "email-drafter", "mail.send": "email-drafter", "mail.discard_draft": "email-drafter",
    "tickets.query": "ticket-triager", "tickets.create_issue": "ticket-triager",
    "tickets.delete_issue": "ticket-triager", "documents.search": "document-searcher", "home.scene": "smart-home",
    "bookings.create": "booking-agent", "bookings.cancel": "booking-agent", "chat.post": "team-communicator",
    "db.query": "sql-helper", "analysis.run": "data-analyst", "code.run": "coder", "files.delete": "file-manager",
    "web.read": "summarizer", "tasks.start": "researcher", "watchers.create": "automation-builder",
    "brief.get": "news-briefer",
    **{n: "task-manager" for n in ("reminders.list", "reminders.cancel", "reminders.snooze", "reminders.update",
                                   "routines.create", "routines.list", "routines.update", "routines.delete",
                                   "routines.run_now")},
    **{n: "researcher" for n in ("tasks.status", "tasks.result", "tasks.control", "tasks.list",
                                 "media.youtube_summary", "media.youtube_info")},
}
# Generic lookups the local engine plans for many unrelated questions; strong keyword evidence beats them.
LOOKUP_PLAN_TOOLS = frozenset({"knowledge.entity", "images.search", "web.read", "time.now", "documents.search"})
WEAK_TOOL_BOOST: dict[str, tuple[str, float]] = {"web.answer": ("researcher", 1.0), "web.search": ("researcher", 1.0)}

_ERROR = re.compile(r"traceback \(most recent call last\)|\b[A-Z]\w*(?:Error|Exception)\b|stack ?trace|segmentation "
                    r"fault|\bexit code \d+|\bnpm ERR!|\bundefined is not\b|\bcannot read propert", re.I)
_ERROR_CLASS = re.compile(r"\b[A-Z][a-z]\w*(?:Error|Exception)\b")
_FENCE = re.compile(r"```")
_ARITH = re.compile(r"\d\s*(?:[-+*/x×^]|plus|minus|times|divided by|multiplied by)\s*\d|\d\s*%\s*of\b|"
                    r"\bsquare root\b|\bpercent of\b", re.I)
_MENTION = re.compile(r"(?:^|(?<=\s))@([A-Za-z0-9][\w-]*)")
_IMAGE_GEN = re.compile(r"\b(generate|create|draw|make|design|paint|render)\b", re.I)
_BUILD = re.compile(
    r"\b(build|create|make|write|code|develop|program|implement|design|generate|give me)\b.{0,60}?"
    r"\b(website|web ?site|landing ?page|web ?page|web ?app|app|application|game|dashboard|portfolio|ui|"
    r"frontend|backend|script|program|function|class|bot|api|calculator|clone|extension|cli|component)s?\b"
    r"|\b(python|javascript|typescript|java|c\+\+|c#|golang|rust|kotlin|swift|php|ruby|html|css|react|vue|"
    r"pygame|flask|django|node|express|sql)\b.{0,40}\b(code|script|program|game|app|function)\b"
    r"|\b(code|script|program|game|app)\b.{0,30}\b(in|using|with) (python|javascript|typescript|java|c\+\+|c#|"
    r"go|rust|kotlin|swift|php|ruby|html|react|pygame|flask|django|node)\b", re.I)
_VISUAL_ONLY = re.compile(r"\b(image|picture|photo|logo|drawing|illustration|wallpaper|poster|painting|icon art)\b",
                          re.I)

# Everyday verbs that several agents legitimately list but that say little about *which* agent: the object of
# the verb ("instagram", "dockerfile") should outweigh the verb ("open", "write").
GENERIC_VERBS = frozenset({"open", "write", "launch", "play", "find", "make", "create", "edit", "review", "fix",
                           "plan", "book", "learn", "test", "draft", "post", "chat", "help", "start", "run",
                           "search", "order", "clean", "buy", "explain", "reply", "draw", "decide", "track"})
GENERIC_DAMP = 0.5

DOMAIN_PRIOR: dict[str, float] = {"conversation": 0.05, "knowledge": 0.10, "utilities": 0.10, "coding": 0.05,
                                  "productivity": 0.05, "creative": 0.0, "computer": 0.0, "learning": 0.0,
                                  "wellbeing": 0.0, "finance": 0.0}


# --------------------------------------------------------------------------------------- index
class _Index:
    K1, B = 1.2, 0.3

    def __init__(self, cat: AgentCatalog) -> None:
        self.cat = cat
        agents = cat.list()
        n = len(agents)
        self.rank = {a.id: i for i, a in enumerate(agents)}
        # keyword df (per normalised phrase)
        kw_norm: dict[str, list[str]] = {}
        df: dict[str, int] = {}
        for a in agents:
            phrases = sorted({_norm(k).strip() for k in a.keywords if _norm(k).strip()})
            kw_norm[a.id] = phrases
            for p in phrases:
                df[p] = df.get(p, 0) + 1
        avg_len = sum(len(v) for v in kw_norm.values()) / max(1, n)
        self.single: dict[str, list[tuple[str, float]]] = {}       # token -> [(agent, weight)]
        self.phrases: list[tuple[str, str, float]] = []           # (" padded phrase ", agent, weight)
        for a in agents:
            L = len(kw_norm[a.id])
            norm = (self.K1 + 1) / (1 + self.K1 * (1 - self.B + self.B * L / avg_len))
            for p in kw_norm[a.id]:
                words = p.count(" ") + 1
                w = (1 + math.log(n / df[p])) * (1 + 0.5 * (words - 1)) * norm
                if p in GENERIC_VERBS:
                    w *= GENERIC_DAMP
                if words == 1:
                    self.single.setdefault(p, []).append((a.id, w))
                else:
                    self.phrases.append((f" {p} ", a.id, w))
        # name + description content words (weaker evidence)
        ddf: dict[str, int] = {}
        dwords: dict[str, set[str]] = {}
        for a in agents:
            ws = {t for t in _tokens(a.name + " " + a.description) if t not in _STOP and len(t) > 2}
            dwords[a.id] = ws
            for t in ws:
                ddf[t] = ddf.get(t, 0) + 1
        self.desc: dict[str, list[tuple[str, float]]] = {}
        for a in agents:
            for t in dwords[a.id]:
                self.desc.setdefault(t, []).append((a.id, 0.35 * (1 + math.log(n / ddf[t]))))
        # mention aliases: id, slugified name, squashed name
        self.alias: dict[str, str] = {}
        for a in agents:
            for al in (a.id, re.sub(r"[^a-z0-9]+", "-", a.name.lower()).strip("-"),
                       re.sub(r"[^a-z0-9]+", "", a.name.lower()), a.id.replace("-", "")):
                self.alias.setdefault(al, a.id)

    def score(self, text: str) -> dict[str, float]:
        toks = _tokens(text)
        padded = " " + " ".join(toks) + " "
        tokset = set(toks)
        for t in toks:                       # light plural folding on the utterance side only
            if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
                tokset.add(t[:-1])
        scores: dict[str, float] = {}
        for t in tokset:
            for aid, w in self.single.get(t, ()):
                scores[aid] = scores.get(aid, 0.0) + w
            if t not in _STOP:
                for aid, w in self.desc.get(t, ()):
                    scores[aid] = scores.get(aid, 0.0) + w
        for p, aid, w in self.phrases:
            if p in padded:
                scores[aid] = scores.get(aid, 0.0) + w
        return scores


_INDEX: _Index | None = None


def _index() -> _Index:
    global _INDEX
    cat = catalog()
    if _INDEX is None or _INDEX.cat is not cat:
        _INDEX = _Index(cat)
    return _INDEX


# --------------------------------------------------------------------------------------- public API
def resolve_mention(text: str) -> tuple[str | None, str]:
    """Find an ``@agent`` mention; return (agent_id | None, text with the mention removed)."""
    idx = _index()
    for m in _MENTION.finditer(text):
        aid = idx.alias.get(m.group(1).lower())
        if aid:
            cleaned = (text[:m.start()] + text[m.end():]).strip()
            cleaned = re.sub(r"\s{2,}", " ", cleaned).lstrip(",:;- ").strip()
            return aid, cleaned
    return None, text


def _attachment_kinds(has_attachments: dict[str, Any] | None) -> set[str]:
    kinds: set[str] = set()
    for k, v in (has_attachments or {}).items():
        if v:
            k = k.lower()
            if k.startswith("image") or k in {"photo", "photos", "screenshot", "png", "jpg", "jpeg"}:
                kinds.add("image")
            else:
                kinds.add("document")
    return kinds


def _ranked(scores: dict[str, float], idx: _Index) -> list[tuple[str, float]]:
    cat = idx.cat
    adj = {aid: s + DOMAIN_PRIOR.get(cat.agents[aid].domain, 0.0) for aid, s in scores.items() if s > 0}
    return sorted(adj.items(), key=lambda kv: (-kv[1], idx.rank[kv[0]]))


def _confidence(top: float, second: float) -> float:
    strength = min(1.0, top / 8.0)
    margin = (top - second) / top if top > 0 else 0.0
    return round(min(0.95, 0.25 + 0.45 * strength + 0.3 * margin), 3)


def route(text: str, *, explicit_agent: str | None = None, local_plan_tool: str | None = None,
          has_attachments: dict[str, Any] | None = None) -> Routing:
    idx = _index()
    cat = idx.cat
    # 1. explicit choice / @mention
    if explicit_agent and explicit_agent in cat.agents:
        _, cleaned = resolve_mention(text)
        return Routing(explicit_agent, "explicit", 1.0, cleaned if cleaned != text else None)
    mentioned, cleaned = resolve_mention(text)
    if mentioned:
        return Routing(mentioned, "mention", 1.0, cleaned)

    low = text.lower()
    kinds = _attachment_kinds(has_attachments)
    scores = idx.score(text)
    if local_plan_tool in WEAK_TOOL_BOOST:
        aid, boost = WEAK_TOOL_BOOST[local_plan_tool]
        scores[aid] = scores.get(aid, 0.0) + boost
    if _ARITH.search(text):
        scores["calculator"] = scores.get("calculator", 0.0) + 3.0
    ranked = _ranked(scores, idx)
    top_id, top = ranked[0] if ranked else (DEFAULT_AGENT, 0.0)
    second = ranked[1][1] if len(ranked) > 1 else 0.0

    # 2. strong signals
    if "image" in kinds and not _IMAGE_GEN.search(low):
        return Routing("image-analyst", "attached image", 0.9)
    if _BUILD.search(low) and not _VISUAL_ONLY.search(low):
        # "build a landing page", "write a snake game in python", "make a todo app" — software, whatever the
        # subject words are (coffee → not a barista, game → not a trivia host); a more specific coding specialist
        # (DevOps for a Dockerfile, SQL helper for a query) still wins when the keywords point to one
        coding = [(a, sc) for a, sc in ranked if cat.agents[a].domain == "coding" and sc >= MIN_SCORE]
        if coding and coding[0][0] != "coder":
            return Routing(coding[0][0], f"build request → {cat.agents[coding[0][0]].name}", 0.85)
        return Routing("coder", "build request", 0.9)
    if _ERROR.search(text) and (_ERROR_CLASS.search(text) or _FENCE.search(text) or "error" in low
                                or "exception" in low or "trace" in low):
        return Routing("debugger", "error or stack trace in message", 0.9)
    if _FENCE.search(text):
        if re.search(r"\breview|refactor|improve|clean ?up\b", low):
            return Routing("code-reviewer", "code block + review request", 0.88)
        if re.search(r"\b(explain|what does|walk me through|understand)\b", low):
            return Routing("code-explainer", "code block + explain request", 0.88)
        if top_id in cat.agents and cat.agents[top_id].domain == "coding" and top >= MIN_SCORE:
            return Routing(top_id, "code block + keywords", 0.85)
        return Routing("coder", "code block in message", 0.85)
    # A research question must land on an agent that can look things up: operator agents (computer domain) are
    # scoped to their own tools, so "What is the speed of light?" must not go to Smart Home because of "light".
    lookup_planned = local_plan_tool in WEAK_TOOL_BOOST or local_plan_tool in LOOKUP_PLAN_TOOLS
    if lookup_planned and ranked and cat.agents[top_id].domain in NO_LOOKUP_DOMAINS:
        ranked = [(a, s) for a, s in ranked if cat.agents[a].domain not in NO_LOOKUP_DOMAINS]
        top_id, top = ranked[0] if ranked else (DEFAULT_AGENT, 0.0)
        second = ranked[1][1] if len(ranked) > 1 else 0.0
    if local_plan_tool in WEAK_TOOL_BOOST and top < WEAK_PLAN_MIN:
        # a lone description-word hit ("world" → Timekeeper) is not evidence; research questions stay general
        return Routing(DEFAULT_AGENT, f"research question ({local_plan_tool})", 0.5)
    if local_plan_tool and local_plan_tool in TOOL_OWNERS:
        owner = TOOL_OWNERS[local_plan_tool]
        if local_plan_tool in LOOKUP_PLAN_TOOLS and top >= STRONG_SCORE and top_id != owner:
            return Routing(top_id, f"keywords → {cat.agents[top_id].name} (over {local_plan_tool})",
                           _confidence(top, second))
        if top_id != owner and top >= MIN_SCORE and local_plan_tool in cat.agents[top_id].tools:
            return Routing(top_id, f"planned {local_plan_tool} + keywords", _confidence(top + 4, second))
        if owner in cat.agents:
            return Routing(owner, f"planned tool {local_plan_tool}", 0.85)
    if "document" in kinds and top < MIN_SCORE:
        return Routing("summarizer", "attached document", 0.7)

    # 3. keyword scoring
    if ranked and top >= MIN_SCORE:
        a = cat.agents[top_id]
        return Routing(top_id, f"keywords → {a.name}", _confidence(top, second))
    # 4. default
    return Routing(DEFAULT_AGENT, "default", 0.3 if not ranked else round(0.3 + 0.1 * min(1.0, top), 3))


def candidates(text: str, k: int = 8) -> list[tuple[str, float]]:
    """Top-k keyword candidates (for the LLM hook and for debugging)."""
    idx = _index()
    return _ranked(idx.score(text), idx)[:k]


def compact_catalog(agents: Iterable[Agent] | None = None) -> str:
    agents = list(agents) if agents is not None else catalog().list()
    return "\n".join(f"{a.id}: {a.description}" for a in agents)


LLMAsk = Callable[[str], Awaitable[str]]


async def llm_route(text: str, ask: LLMAsk, *, fallback: Routing | None = None, shortlist: int | None = 12) -> Routing:
    """Ask a model to choose an agent. ``ask`` takes a prompt and returns the model's raw reply. The reply is only
    trusted if it names a real agent id; otherwise the fallback (keyword routing) stands."""
    cat = catalog()
    fallback = fallback or route(text)
    if shortlist:
        ids = [aid for aid, _ in candidates(text, shortlist)]
        for must in (DEFAULT_AGENT, "companion", "researcher"):
            if must not in ids:
                ids.append(must)
        agents = [cat.agents[i] for i in ids]
    else:
        agents = cat.list()
    prompt = ("Pick the single best specialist agent for the user's message. Reply with only the agent id.\n\n"
              f"Agents:\n{compact_catalog(agents)}\n\nUser message: {text.strip()[:600]}\nAgent id:")
    try:
        reply = (await ask(prompt)) or ""
    except Exception:            # the hook must never break a turn
        return fallback
    for tok in re.findall(r"[a-z0-9][a-z0-9-]*", reply.lower()):
        if tok in cat.agents:
            if tok == fallback.agent_id:
                return Routing(tok, f"{fallback.reason} (llm agreed)", max(fallback.confidence, 0.7), fallback.text)
            return Routing(tok, "llm router", 0.7, fallback.text)
    return fallback


async def route_with_llm(text: str, *, ask: LLMAsk | None = None, threshold: float = LOW_CONFIDENCE,
                         **kwargs: Any) -> Routing:
    """Keyword route first; consult the LLM hook only when confidence is below ``threshold``."""
    r = route(text, **kwargs)
    if ask is None or r.confidence >= threshold or r.reason in {"explicit", "mention"}:
        return r
    return await llm_route(r.text or text, ask, fallback=r)
