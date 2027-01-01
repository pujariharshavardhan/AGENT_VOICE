"""Memory WRITE path (§6.2 Figure 4) — asynchronous, after the turn closes, never on the critical path.

turn closes → salience filter → fact extraction → deduplicate → entity + relation → commit (provenance,
confidence, valid-from).  Store extracted facts, not transcripts.

The extractor is a slot: `RuleExtractor` is deterministic and dependency-free and always runs first (it is also the
offline fallback). `LlmExtractor` makes one cheap model call over a short window of turns and catches natural
phrasings the rules miss ("my sister Priya is visiting next week"). Mode: settings.memory_extractor = rule|llm|hybrid.
Every candidate — rule or model — passes the same secret / PII / sensitive screen and the same dedup step, and every
fact carries attrs.category.

Session continuity: `summarise_session` writes a short episodic summary when a session closes or goes idle, and
`take_recap` hands the newest unsurfaced one to the next session exactly once."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from ..db import Memory, Turn, as_utc, db, iso, utcnow
from .embeddings import cosine_sparse, hash_embed
from .store import (CATEGORIES, add_memory, assert_relation, index_memory, infer_category, list_memories,
                    normalise_category, update_memory)

log = logging.getLogger("aria.memory.write")

from ..security.guardrails import PII_PATTERNS  # noqa: E402

# Never stored, regardless of opt-in: credentials, one-time codes, card/ID numbers (Settings → Memory promise).
SECRETS = re.compile(r"\b(password|passcode|passphrase|pin|otp|one[- ]time code|cvv|cvc|api[ _-]?key|secret|"
                     r"token|ssn|aadhaar|pan (?:no|number)|card number)\b|\b\d{4,}\b.*\b(code|pin)\b", re.I)
SENSITIVE = re.compile(r"\b(diagnos|medicat|therap|pregnan|illness|disease|salary|debt|loan|bank balance|"
                       r"credit score|divorce|girlfriend|boyfriend|religio|caste|politic)", re.I)


def screen(text: str, *, allow_sensitive: bool = False) -> str | None:
    """Why `text` must not be stored, or None when it may be. Shared by the extractors, manual add and import."""
    if not text or not text.strip():
        return "Empty memory"
    if SECRETS.search(text) or any(p.search(text) for p in PII_PATTERNS.values()):
        return "Secrets and ID/card numbers are never stored"
    if SENSITIVE.search(text) and not allow_sensitive:
        return "Sensitive category not stored (opt-in required)"
    return None


@dataclass
class Fact:
    kind: str                     # semantic | episodic | procedural
    content: str
    confidence: float
    confirmed: bool = False
    relation: tuple[tuple[str, str], str, tuple[str, str], bool] | None = None  # (src, rel, dst, functional)
    attrs: dict[str, Any] = field(default_factory=dict)
    salience: float = 0.5
    status: str | None = None     # None → the store decides from confidence; model guesses land in "review"


def _with_category(f: Fact) -> Fact:
    cat = normalise_category(f.attrs.get("category"))
    if cat is None:
        cat = infer_category(f.content, f.kind, f.relation[1] if f.relation else None)
    f.attrs = {**f.attrs, "category": cat}
    if f.relation and "relation" not in f.attrs:
        f.attrs["relation"] = f.relation[1]
    return f


def _cap(s: str) -> str:
    s = s.strip().rstrip(".!?")
    return s[:1].upper() + s[1:]


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().rstrip(".!?,")


class RuleExtractor:
    VERB3 = {"prefer": "Prefers", "like": "Likes", "love": "Loves", "hate": "Dislikes", "dislike": "Dislikes",
             "usually": "Usually", "always": "Always", "never": "Never", "work": "Works", "live": "Lives"}

    def extract(self, user_text: str, executed: list[dict[str, Any]], user_name: str) -> list[Fact]:
        text = _clean(user_text)
        low = text.lower()
        facts: list[Fact] = []
        explicit = bool(re.match(r"^(please )?(remember|note|keep in mind)( that)?\b", low))
        body = re.sub(r"^(please )?(remember|note|keep in mind)( that)?\s*", "", text, flags=re.I) if explicit else text
        conf = 0.95 if explicit else 0.8

        m = re.search(r"\bmy ([a-z][a-z ]{1,30}?) (?:is|are) ([A-Za-z0-9][\w .,'&-]{1,60})$", body, re.I)
        if m:
            attr, val = _clean(m.group(1)).lower(), _clean(m.group(2))
            facts.append(Fact("semantic", f"{_cap(attr)} is {val}", conf, explicit,
                              ((user_name, "person"), attr.replace(" ", "_"), (val, "thing"), True), salience=0.9))
        m = re.search(r"\bi (?:now )?report(?:s)? to ([A-Z][\w]+(?: [A-Z][\w]+)?)", body)
        if m:
            facts.append(Fact("semantic", f"Reports to {m.group(1)}", conf, explicit,
                              ((user_name, "person"), "reports_to", (m.group(1), "person"), True), salience=0.9))
        m = re.search(r"\b([A-Z][\w]+) (?:owns|runs|leads|manages) (?:the )?([\w ]{3,40})", body)
        if m and m.group(1).lower() not in {"i", "she", "he", "they", "it", "aria"}:
            facts.append(Fact("semantic", f"{m.group(1)} owns {_clean(m.group(2))}", conf, explicit,
                              ((m.group(1), "person"), "owns", (_clean(m.group(2)), "thing"), True), salience=0.8))
        m = re.search(r"\bi(?:'m| am) (?:based|located|living) in ([A-Z][\w ]+)", body)
        if m:
            facts.append(Fact("semantic", f"Based in {_clean(m.group(1))}", conf, explicit,
                              ((user_name, "person"), "based_in", (_clean(m.group(1)), "place"), True), salience=0.8))
        m = re.search(r"\bi (?:really )?(prefer|like|love|hate|dislike|usually|always|never) (.{3,80})", body, re.I)
        if m and not facts:
            facts.append(Fact("semantic", f"{self.VERB3[m.group(1).lower()]} {_clean(m.group(2))}", conf, explicit,
                              salience=0.75))
        m = re.search(r"\b(keep (it|answers|summaries|replies) (short|brief|under \d+ words)|"
                      r"summar(y|ies) under \d+ words|be (more )?(concise|brief))", low)
        if m:
            n = re.search(r"under (\d+) words", low)
            facts.append(Fact("procedural",
                              f"Prefers summaries under {n.group(1)} words" if n else "Prefers short, concise answers",
                              0.85 if not explicit else 0.95, explicit, salience=0.8))
        if explicit and not facts and len(body) > 3:
            facts.append(Fact("semantic", _cap(body), 0.95, True, salience=0.9))

        # Episodic: what happened — only outcomes with side effects are worth remembering.
        for ex in executed:
            ep = ex.get("episode")
            if ep:
                facts.append(Fact("episodic", ep, 0.97, True, attrs={"tool": ex["tool"], "args": ex["args"]},
                                  salience=0.95))
        return [_with_category(f) for f in facts]


# ------------------------------------------------------------------------------------- model extractor
LlmCall = Callable[[str], Any]      # prompt → str, or an awaitable of str (None/"" = no answer)

_EXTRACT_INSTRUCTIONS = (
    "You maintain the long-term memory of a personal voice assistant. Read the user's recent messages below and "
    "list only durable facts worth remembering about the user: who they are, what they like, the people in their "
    "life, their projects, their plans and wishes, and things they asked to be noted. Skip small talk, one-off "
    "requests, questions and anything already obvious. Never include passwords, codes, account or card numbers.\n"
    "Reply with JSON only: a list of objects with keys kind (semantic|episodic|procedural), category "
    "(identity|preferences|projects|people|wishes|notes|other), content (short third-person statement without the "
    "user's name, e.g. \"Sister Priya is visiting next week\"), salience (0-1, how useful later) and, when it is a "
    "relationship, relation {subject, relation, object, functional}. Reply [] when there is nothing to keep.")


def _parse_items(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        data: Any = raw
    else:
        text = str(raw or "").strip()
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)        # reasoning-tag leakage
        text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
        data = None
        for opener, closer in (("[", "]"), ("{", "}")):
            a, b = text.find(opener), text.rfind(closer)
            if a != -1 and b > a:
                try:
                    data = json.loads(text[a:b + 1])
                    break
                except ValueError:
                    continue
    if isinstance(data, dict):
        data = data.get("facts") or data.get("items") or data.get("memories") or []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _num(v: Any, default: float) -> float:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return default


class LlmExtractor:
    """One cheap JSON call per window (≈3 turns, or the remainder at session end). `llm` is injectable; without
    one the configured remote brain is used, and with no brain at all the extractor returns nothing (the rule
    extractor already ran)."""

    KINDS = {"semantic", "episodic", "procedural"}

    def __init__(self, llm: LlmCall | None = None, window: int = 3) -> None:
        self.llm = llm
        self.window = window

    def prompt(self, turns: list[str], user_name: str) -> str:
        lines = "\n".join(f"- {_clean(t)[:600]}" for t in turns if t and t.strip())
        return f"{_EXTRACT_INSTRUCTIONS}\n\nThe user is {user_name}. Their messages:\n{lines}\n"

    def to_facts(self, items: list[dict[str, Any]], user_name: str) -> list[Fact]:
        facts: list[Fact] = []
        for it in items[:12]:
            content = _clean(str(it.get("content") or ""))[:300]
            if len(content) < 3:
                continue
            kind = str(it.get("kind") or "semantic").lower()
            kind = kind if kind in self.KINDS else "semantic"
            sal = _num(it.get("salience"), 0.6)
            relation = None
            rel = it.get("relation")
            if isinstance(rel, dict) and rel.get("relation") and rel.get("object"):
                src = str(rel.get("subject") or "").strip()
                src = user_name if not src or src.lower() in {"user", "i", "me", "the user", "you"} else src
                name = re.sub(r"[^a-z0-9]+", "_", str(rel["relation"]).lower()).strip("_")[:40]
                if name:
                    relation = ((src, "person"), name, (str(rel["object"]).strip()[:120], "thing"),
                                bool(rel.get("functional", False)))
            elif isinstance(rel, (list, tuple)) and len(rel) >= 3:
                name = re.sub(r"[^a-z0-9]+", "_", str(rel[1]).lower()).strip("_")[:40]
                if name:
                    relation = ((str(rel[0]) or user_name, "person"), name, (str(rel[2]), "thing"), False)
            confident = sal >= 0.9
            f = Fact(kind, _cap(content), confidence=round(0.9 if confident else min(0.85, 0.5 + sal / 2), 2),
                     confirmed=False, relation=relation, salience=sal,
                     attrs={"extractor": "llm", "category": normalise_category(it.get("category"))},
                     status=None if confident else "review")
            if f.attrs["category"] is None:
                f.attrs.pop("category")
            facts.append(_with_category(f))
        return facts

    async def aextract(self, turns: list[str] | str, executed: list[dict[str, Any]] | None = None,
                       user_name: str = "you") -> list[Fact]:
        turns = [turns] if isinstance(turns, str) else list(turns)
        if not any(t and t.strip() for t in turns):
            return []
        llm = self.llm or _default_llm
        try:
            raw = llm(self.prompt(turns, user_name))
            if inspect.isawaitable(raw):
                raw = await raw
        except Exception:
            log.warning("llm fact extraction failed; rule extractor result stands", exc_info=True)
            return []
        return self.to_facts(_parse_items(raw), user_name) if raw else []

    def extract(self, user_text: str, executed: list[dict[str, Any]], user_name: str) -> list[Fact]:
        """Same signature as RuleExtractor.extract. A sync llm is called directly; an async one is driven to
        completion when no event loop is running (inside a loop, use `aextract`)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aextract([user_text], executed, user_name))
        llm = self.llm
        if llm is None or inspect.iscoroutinefunction(llm):
            log.debug("LlmExtractor.extract called inside an event loop with an async llm; use aextract")
            return []
        try:
            raw = llm(self.prompt([user_text], user_name))
        except Exception:
            return []
        if inspect.isawaitable(raw):
            if hasattr(raw, "close"):
                raw.close()
            return []
        return self.to_facts(_parse_items(raw), user_name) if raw else []


LLM_TIMEOUT_S = 30.0


async def _default_llm(prompt: str, max_chars: int = 4000) -> str | None:
    """Ask the configured remote brain once (fast model, low effort). None when there is no remote brain."""
    try:
        from ..cognition.providers.base import GenContext
        from ..orchestration.turn import portfolio
    except Exception:
        return None
    if portfolio.remote is None or not await portfolio.remote_ok():
        return None
    model = portfolio.models().get("T0", "")
    ctx = GenContext(user_text=prompt[:200], user_id="memory", user_name="memory", now=utcnow(), modality="voice",
                     tier="T0")
    out: list[str] = []

    async def collect() -> None:
        async for chunk in portfolio.remote.stream(model=model, messages=[
                {"role": "system", "content": "You are a careful note-taker. Follow the output format exactly."},
                {"role": "user", "content": prompt}], tools=[], ctx=ctx):
            if chunk.text:
                out.append(chunk.text)
            if sum(len(x) for x in out) > max_chars:
                break

    # bounded: a stalled provider must never wedge the single memory-writer worker or a session close
    await asyncio.wait_for(collect(), timeout=LLM_TIMEOUT_S)
    return "".join(out).strip() or None


def extractor_mode() -> str:
    from ..config import get_settings
    mode = str(getattr(get_settings(), "memory_extractor", "rule") or "rule").lower()
    return mode if mode in {"rule", "llm", "hybrid"} else "rule"


class MemoryWriter:
    """Bounded queue. Under backlog it drops low-salience extractions first; never blocks a conversation."""

    def __init__(self, maxsize: int = 500) -> None:
        self.q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self.extractor = RuleExtractor()
        self.llm_extractor = LlmExtractor()
        self.mode: str | None = None              # None → settings.memory_extractor (read per job)
        self._windows: dict[str, list[str]] = {}  # sessionId → user turns not yet seen by the model extractor
        self._worker: asyncio.Task | None = None
        self.on_written: Callable[[str, dict], Awaitable[None]] | None = None

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._worker:
            self._worker.cancel()

    def submit(self, job: dict[str, Any]) -> None:
        try:
            self.q.put_nowait(job)
        except asyncio.QueueFull:
            log.warning("memory write backlog full; dropping low-salience job for turn %s", job.get("turnId"))

    async def _run(self) -> None:
        while True:
            job = await self.q.get()
            try:
                await self.process(job)
            except Exception:
                log.exception("memory write failed")
            finally:
                self.q.task_done()

    async def _model_facts(self, job: dict[str, Any], flush: bool) -> list[Fact]:
        mode = self.mode or extractor_mode()
        if mode == "rule":
            return []
        sid = job.get("sessionId") or job["subject"]
        text = (job.get("userText") or "").strip()
        win = self._windows.setdefault(sid, [])
        if text:
            win.append(text)
        if not win or (len(win) < self.llm_extractor.window and not flush):
            return []
        turns, self._windows[sid] = list(win), []
        return await self.llm_extractor.aextract(turns, job.get("executed", []), job.get("userName", "you"))

    async def process(self, job: dict[str, Any]) -> list[dict[str, Any]]:
        subject, turn_id = job["subject"], job.get("turnId")
        rule_facts = self.extractor.extract(job.get("userText", ""), job.get("executed", []),
                                            job.get("userName", "you"))
        model_facts = await self._model_facts(job, bool(job.get("flush")))
        if model_facts and (self.mode or extractor_mode()) == "llm":
            # model owns semantic extraction; deterministic outcomes and explicit "remember …" still count
            rule_facts = [f for f in rule_facts if f.kind == "episodic" or f.confirmed]
        facts = rule_facts + model_facts
        if self.q.qsize() > self.q.maxsize * 0.8:
            facts = [f for f in facts if f.salience >= 0.85]
        written: list[dict[str, Any]] = []
        optins = set(job.get("sensitiveOptIn", []))
        existing = list_memories(subject)
        for f in facts:
            _with_category(f)
            reason = screen(f.content, allow_sensitive="all" in optins)
            if reason:
                written.append({"op": "skipped", "summary": reason, "confidence": f.confidence})
                continue
            fv = hash_embed(f.content)
            # Facts with a functional relation ("desk is on floor 5") must reach the temporal graph so a changed
            # value supersedes the old one; only an exact repeat counts as a duplicate for them.
            fuzzy_ok = f.relation is None
            dup = next((m for m in existing if m.kind == f.kind and
                        (m.content.lower() == f.content.lower() or
                         (fuzzy_ok and cosine_sparse(fv, hash_embed(m.content)) > 0.92))), None)
            if dup:
                update_memory(dup.id, subject, reinforced=dup.reinforced + 1,
                              confidence=min(1.0, max(dup.confidence, f.confidence) + 0.02))
                written.append({"op": "update", "summary": dup.content, "confidence": dup.confidence,
                                "memoryId": dup.id, "kind": dup.kind})
                continue
            m = add_memory(subject=subject, kind=f.kind, content=f.content, confidence=f.confidence,
                           source_turn=turn_id, confirmed=f.confirmed, attrs=f.attrs, status=f.status)
            existing.append(m)
            if f.relation:
                src, rel, dst, functional = f.relation
                superseded = assert_relation(subject, src, rel, dst, m.id, functional)
                for _ in superseded:
                    written.append({"op": "update", "summary": f"Superseded an older belief → {f.content}",
                                    "confidence": f.confidence, "memoryId": m.id, "kind": f.kind})
            written.append({"op": "write", "summary": f.content, "confidence": f.confidence, "memoryId": m.id,
                            "kind": f.kind, "category": f.attrs.get("category"), "status": m.status})
        if self.on_written:
            for w in written:
                await self.on_written(job.get("sessionId"), {**w, "turnId": turn_id})
        return written

    # ------------------------------------------------------------------ session continuity
    async def flush_session(self, session_id: str, subject: str, user_name: str = "you") -> list[dict[str, Any]]:
        """Run the model extractor over whatever is left in a session's window (session end)."""
        if not self._windows.get(session_id):
            return []
        return await self.process({"subject": subject, "turnId": None, "sessionId": session_id, "userText": "",
                                   "userName": user_name, "executed": [], "flush": True})

    async def summarise_session(self, session: Any, llm: LlmCall | None = None,
                                use_default_llm: bool = True) -> Memory | None:
        """Write (or refresh) the short episodic summary of one session. With a model: ~200 characters on topics,
        open items and decisions. Without one: the last three things the user asked. One summary per session."""
        sid, subject = getattr(session, "id", None), getattr(session, "user_id", None)
        if not sid or not subject:
            return None
        with db() as s:
            turns = list(s.execute(select(Turn).where(Turn.session_id == sid, Turn.user_id == subject)
                                   .order_by(Turn.created_at)).scalars().all())
        safe = [t for t in turns if t.user_text and t.user_text.strip() and not screen(t.user_text)]
        asks = [_clean(t.user_text) for t in safe]
        if not asks:
            return None
        text = await _llm_summary(safe, llm if llm is not None else (_default_llm if use_default_llm else None))
        if not text or screen(text):
            text = summary_fallback(asks)
        prior = _summary_for(subject, sid)
        attrs = {"type": "session_summary", "sessionId": sid, "surfaced": False, "category": "notes",
                 "turns": len(turns)}
        if prior is not None:
            if (prior.attrs or {}).get("turns") == len(turns):
                return prior                       # nothing new since the last summary
            with db() as s:
                m = s.get(Memory, prior.id)
                m.content, m.attrs, m.created_at = text, attrs, utcnow()
            index_memory(m)
            return m
        return add_memory(subject=subject, kind="episodic", content=text, confidence=0.9, source_turn=None,
                          confirmed=True, status="kept", attrs=attrs)


SUMMARY_CHARS = 200
_SUMMARY_PROMPT = ("Summarise this conversation between a user and their voice assistant in at most {n} characters, "
                   "for the assistant to recall next time. Cover the topics, anything left open and any decisions. "
                   "Plain text, one or two short sentences, no preamble, no secrets.\n\n{dialogue}")


def summary_fallback(asks: list[str]) -> str:
    last = [a[:80] for a in asks[-3:]]
    text = "You asked about: " + "; ".join(last)
    return text if len(text) <= SUMMARY_CHARS + 60 else text[:SUMMARY_CHARS + 57].rstrip() + "..."


async def _llm_summary(turns: list[Turn], llm: LlmCall | None) -> str | None:
    if llm is None:
        return None
    dialogue = "\n".join(f"User: {_clean(t.user_text)[:300]}\nAssistant: {_clean(t.reply_text or '')[:300]}"
                          for t in turns[-12:])
    try:
        raw = llm(_SUMMARY_PROMPT.format(n=SUMMARY_CHARS, dialogue=dialogue))
        if inspect.isawaitable(raw):
            raw = await raw
    except Exception:
        log.warning("session summary via model failed; using the fallback", exc_info=True)
        return None
    text = re.sub(r"<think>.*?</think>", "", str(raw or ""), flags=re.S)
    text = re.sub(r"\s+", " ", text).strip().strip('"')
    if not text:
        return None
    return text if len(text) <= SUMMARY_CHARS + 40 else text[:SUMMARY_CHARS + 37].rstrip() + "..."


def _summaries(subject: str) -> list[Memory]:
    with db() as s:
        rows = s.execute(select(Memory).where(Memory.subject == subject, Memory.kind == "episodic",
                                              Memory.valid_to.is_(None))
                         .order_by(Memory.created_at.desc())).scalars().all()
    return [m for m in rows if (m.attrs or {}).get("type") == "session_summary"]


def _summary_for(subject: str, session_id: str) -> Memory | None:
    return next((m for m in _summaries(subject) if (m.attrs or {}).get("sessionId") == session_id), None)


RECAP_MAX_AGE = timedelta(days=3)


def take_recap(user: Any, exclude_session: str | None = None) -> dict[str, Any] | None:
    """The newest unsurfaced session summary under three days old, marked surfaced so a new session mentions the
    previous one at most once. Older unsurfaced summaries are retired at the same time (stale by then)."""
    subject = user if isinstance(user, str) else getattr(user, "id", None)
    if not subject:
        return None
    cutoff = utcnow() - RECAP_MAX_AGE
    pending = [m for m in _summaries(subject) if not (m.attrs or {}).get("surfaced")
               and (m.attrs or {}).get("sessionId") != exclude_session]
    if not pending:
        return None
    latest = pending[0]
    fresh = (as_utc(latest.created_at) or utcnow()) >= cutoff
    with db() as s:
        for m in pending:
            row = s.get(Memory, m.id)
            if row is not None:
                row.attrs = {**(row.attrs or {}), "surfaced": True}
    if not fresh:
        return None
    return {"id": latest.id, "summary": latest.content, "sessionId": (latest.attrs or {}).get("sessionId"),
            "at": iso(latest.created_at)}


def peek_recap(user: Any) -> dict[str, Any] | None:
    """Like take_recap but read-only (for UIs that want to show it without consuming it)."""
    subject = user if isinstance(user, str) else getattr(user, "id", None)
    cutoff = utcnow() - RECAP_MAX_AGE
    for m in _summaries(subject or ""):
        if not (m.attrs or {}).get("surfaced"):
            if (as_utc(m.created_at) or utcnow()) < cutoff:
                return None
            return {"id": m.id, "summary": m.content, "sessionId": (m.attrs or {}).get("sessionId"),
                    "at": iso(m.created_at)}
    return None


writer = MemoryWriter()
