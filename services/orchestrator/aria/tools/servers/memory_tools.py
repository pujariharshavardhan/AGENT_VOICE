"""Memory tools — the user's own long-term memory by voice (memory-profile-tools).

  memory.recall    tier 0  "what do you know about me" → grouped overview; "what's my sister's name" → top facts
  memory.remember  tier 0  "remember that my sister is Priya" → saved at once (confirmed, high confidence)
  memory.forget    tier 1  "forget that" → policy asks first; one match is deleted with a tombstone, several come
                           back as choices

Every read and write is scoped to ctx.user_id: a memory id belonging to someone else behaves exactly like a missing
one, and retrieval results are re-checked against the record before they are returned.

Screens on remember are the same promises the automatic writer makes (memory/writer.py patterns): secrets and
ID/card numbers are never stored; sensitive categories need the user's opt-in."""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from ...db import Entity, Memory, Relation, Tombstone, as_utc, db, iso, new_id, utcnow
from ...memory import profile as profile_mod
from ...memory.embeddings import content_tokens
from ...memory.store import add_memory, assert_relation, delete_memory, graph_history, list_memories, update_memory
from ...memory.writer import PII_PATTERNS, SECRETS, SENSITIVE
from .base import ToolContext, ToolError, ToolResult, tool

log = logging.getLogger("aria.tools.memory")

RECALL_LIMIT = 6
OVERVIEW_TOP = 2
RECENT_WINDOW = timedelta(minutes=30)       # "forget that" → the fact saved in the last half hour
_PRONOUN = {"", "that", "it", "this", "the last one", "that one", "what i just said", "the last thing", "last one"}
# relations a person can hold more than once: a new value adds, it doesn't replace
_MULTI = {"sister", "brother", "friend", "best friend", "kid", "child", "son", "daughter", "cousin", "colleague",
          "hobby", "hobbies", "pet", "dog", "cat", "favourite", "favorite", "niece", "nephew", "aunt", "uncle"}
_PERSONISH = {"sister", "brother", "friend", "best friend", "kid", "child", "son", "daughter", "cousin", "colleague",
              "wife", "husband", "partner", "mother", "mom", "mum", "father", "dad", "manager", "boss", "niece",
              "nephew", "aunt", "uncle", "grandmother", "grandfather", "fiance", "fiancee", "roommate", "doctor"}

# category inference when the fact carries none (attrs.category always wins)
_CATS: list[tuple[str, re.Pattern]] = [
    ("family", re.compile(r"\b(sister|brother|mother|mom|mum|father|dad|wife|husband|partner|son|daughter|kid|"
                          r"child(ren)?|cousin|aunt|uncle|niece|nephew|grand(mother|father|ma|pa)|family|parents?|"
                          r"fianc[eé]e?)\b", re.I)),
    ("work", re.compile(r"\b(work|job|office|manager|boss|reports? to|team|colleague|company|employer|client|"
                        r"project|occupation|role|title|owns)\b", re.I)),
    ("places", re.compile(r"\b(based in|lives? in|living in|from|home|city|address|desk|floor|hometown)\b", re.I)),
    ("health", re.compile(r"\b(allerg|diet|vegetarian|vegan|gym|workout|run(s|ning)?|sleep|health)\b", re.I)),
    ("preferences", re.compile(r"\b(prefers?|likes?|loves?|dislikes?|hates?|favou?rite|usually|always|never|"
                               r"enjoys?)\b", re.I)),
    ("identity", re.compile(r"\b(name|birthday|born|age|nickname|pronouns?|call me)\b", re.I)),
]


def infer_category(content: str, kind: str = "semantic", attrs: dict | None = None) -> str:
    cat = (attrs or {}).get("category") if isinstance(attrs, dict) else None
    if cat:
        return str(cat).strip().lower()
    if kind == "procedural":
        return "preferences"
    for name, rx in _CATS:
        if rx.search(content or ""):
            return name
    return "general"


def _norm(s: str) -> str:
    return " ".join((s or "").lower().split()).strip(" .!?,")


def _cap(s: str) -> str:
    s = s.strip().rstrip(".!?")
    return s[:1].upper() + s[1:]


def _own(mid: str, subject: str) -> Memory | None:
    """The memory, only if it belongs to this subject."""
    with db() as s:
        m = s.get(Memory, mid)
        if not m or m.subject != subject:
            return None
        s.expunge(m)
        return m


def _item(m: Memory) -> dict[str, Any]:
    return {"id": m.id, "content": m.content, "kind": m.kind, "createdAt": iso(m.created_at),
            "confidence": round(float(m.confidence or 0), 2), "category": infer_category(m.content, m.kind, m.attrs)}


def _rank(m: Memory) -> tuple:
    ts = as_utc(m.created_at).timestamp() if m.created_at else 0.0
    return (-(m.reinforced or 1), -ts)


def _sensitive_ok(subject: str) -> bool:
    from ...db import User
    with db() as s:
        u = s.get(User, subject)
        return bool(u and "all" in (u.sensitive_optin or []))


def _visible(m: Memory, allow_sensitive: bool) -> bool:
    return m.valid_to is None and (allow_sensitive or not (m.sensitive or SENSITIVE.search(m.content or "")))


async def _emit(ctx: ToolContext, ev: dict[str, Any]) -> None:
    """Tell the user's surfaces a memory changed (same event the automatic writer emits). Never fails the tool."""
    try:
        from ...memory.writer import writer
        if writer.on_written and ctx.session_id:
            await writer.on_written(ctx.session_id, {**ev, "turnId": ctx.turn_id})
            return
        from ...orchestration.common import user_emitter
        await user_emitter(ctx.user_id, ctx.turn_id)({"t": "memory", **ev})
    except Exception:            # no live session (tests, background) — the change itself already happened
        log.debug("memory event not delivered", exc_info=True)


# ------------------------------------------------------------------------------------------------ recall
def overview(subject: str) -> dict[str, Any]:
    allow = _sensitive_ok(subject)
    mems = [m for m in list_memories(subject) if m.kind in {"semantic", "procedural"} and m.status != "review"
            and _visible(m, allow)]
    groups: dict[str, list[Memory]] = {}
    for m in mems:
        groups.setdefault(infer_category(m.content, m.kind, m.attrs), []).append(m)
    cats = []
    for name, items in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        top = sorted(items, key=_rank)[:OVERVIEW_TOP]
        cats.append({"name": name, "count": len(items), "top": [_item(m) for m in top]})
    return {"total": len(mems), "categories": cats}


def _spoken_overview(ov: dict[str, Any]) -> str:
    if not ov["total"]:
        return "I don't have anything saved about you yet — tell me something and say 'remember that'."
    parts = []
    for c in ov["categories"][:4]:
        facts = "; ".join(t["content"] for t in c["top"])
        parts.append(f"{c['name']}: {facts}")
    n = ov["total"]
    return f"I know {n} thing{'s' if n != 1 else ''} about you. " + ". ".join(parts) + "."


def _relations(subject: str, query: str) -> list[dict[str, Any]]:
    q = set(content_tokens(query))
    if not q:
        return []
    out = []
    for r in graph_history(subject):
        if r.get("validTo"):
            continue
        text = f"{r.get('source') or ''} {(r.get('relation') or '').replace('_', ' ')} {r.get('target') or ''}"
        if q & set(content_tokens(text)):
            out.append({"source": r.get("source"), "relation": r.get("relation"), "target": r.get("target"),
                        "validFrom": r.get("validFrom")})
    return out[:RECALL_LIMIT]


@tool("memory.recall")
async def recall(args, ctx: ToolContext) -> ToolResult:
    query = str(args.get("query") or "").strip()
    subject = ctx.user_id
    if not query or _norm(query) in {"me", "about me", "everything", "all", "myself", "what you know about me"}:
        ov = overview(subject)
        card = {"kind": "memory_overview", "total": ov["total"], "categories": ov["categories"]}
        return ToolResult(summary=f"{ov['total']} memories in {len(ov['categories'])} categories",
                          data={"overview": True, **ov, "card": card, "spoken": _spoken_overview(ov)})
    from ...memory.retrieval import retrieve
    allow = _sensitive_ok(subject)
    found: list[Memory] = []
    try:
        r = retrieve(query, subject=subject, groups=list(ctx.groups or []), working={}, now=ctx.now(),
                     want_docs=False, want_memory=True)
        hits = r.memories
    except Exception:
        log.warning("memory retrieval failed; falling back to the record", exc_info=True)
        hits = []
    for h in hits:
        m = _own(str(h.get("id")), subject)       # re-check ownership against the record, never trust the index
        if m and _visible(m, allow) and all(f.id != m.id for f in found):
            found.append(m)
    if len(found) < RECALL_LIMIT:                  # lexical fallback over the user's own record
        q = set(content_tokens(query))
        extra = [m for m in list_memories(subject) if _visible(m, allow) and m.kind != "episodic"
                 and q & set(content_tokens(m.content)) and all(f.id != m.id for f in found)]
        found += sorted(extra, key=_rank)
    found = found[:RECALL_LIMIT]
    items = [_item(m) for m in found]
    rels = _relations(subject, query)
    if not items and not rels:
        return ToolResult(summary="nothing remembered about that",
                          data={"items": [], "relations": [], "spoken": "I don't have anything saved about that."})
    spoken = "; ".join(i["content"] for i in items[:3]) or "; ".join(
        f"{x['relation'].replace('_', ' ')}: {x['target']}" for x in rels[:3])
    return ToolResult(summary=f"{len(items)} memories, {len(rels)} relations",
                      data={"items": items, "relations": rels, "spoken": spoken})


# ---------------------------------------------------------------------------------------------- remember
_PREFIX = re.compile(r"^\s*(please\s+)?(remember|note|keep in mind|don'?t forget)(\s+that)?\s*[:,-]?\s*", re.I)
_MY = re.compile(r"^my ([a-z][a-z' ]{1,30}?) (is|are|was) (.{1,80})$", re.I)


def normalise_fact(text: str) -> tuple[str, tuple[str, str, bool] | None]:
    """'remember that my sister is Priya' → ('Sister is Priya', ('sister', 'Priya', multi)). The content shape
    matches what the automatic writer produces so the two paths de-duplicate."""
    body = _PREFIX.sub("", " ".join((text or "").split())).strip().rstrip(".!?,")
    m = _MY.match(body)
    if m:
        attr, val = m.group(1).strip().lower(), m.group(3).strip().rstrip(".!?,")
        return f"{_cap(attr)} {m.group(2).lower()} {val}", (attr, val, attr in _MULTI)
    body = re.sub(r"^i am\b", "I'm", body, flags=re.I)
    return _cap(body), None


def _screen(content: str, allow_sensitive: bool) -> str | None:
    if SECRETS.search(content) or any(p.search(content) for p in PII_PATTERNS.values()):
        return ("I won't save that — passwords, codes and ID or card numbers are never stored in memory. "
                "Keep them in a password manager.")
    if SENSITIVE.search(content) and not allow_sensitive:
        return ("That sounds personal and sensitive, so I haven't saved it. If you want me to remember things like "
                "that, turn on sensitive memories in Settings → Memory.")
    return None


@tool("memory.remember")
async def remember(args, ctx: ToolContext) -> ToolResult:
    from ... import preferences
    subject = ctx.user_id
    if not preferences.get(subject).get("saveMemories", True):
        msg = ("Saving memories is turned off in your privacy settings, so I won't keep that. "
               "You can switch it back on in Settings → Privacy.")
        return ToolResult(summary="not saved: memories are off", data={"saved": False, "reason": "disabled",
                                                                       "spoken": msg})
    raw = str(args.get("content") or "").strip()
    content, rel = normalise_fact(raw)
    if len(content) < 3:
        raise ToolError("tell me what to remember")
    allow = _sensitive_ok(subject)
    refusal = _screen(content, allow)
    if refusal:
        return ToolResult(summary="not saved: screened", data={"saved": False, "reason": "screened",
                                                               "spoken": refusal})
    category = str(args.get("category") or "").strip().lower()[:40] or infer_category(content)
    key = _norm(content)
    dup = next((m for m in list_memories(subject) if _norm(m.content) == key), None)
    if dup:
        upd = update_memory(dup.id, subject, reinforced=(dup.reinforced or 1) + 1, status="kept")
        profile_mod.invalidate(subject)
        conf = upd.confidence if upd else dup.confidence
        await _emit(ctx, {"op": "update", "summary": dup.content, "confidence": conf, "memoryId": dup.id,
                          "kind": dup.kind})
        return ToolResult(summary=f"already remembered: {dup.content}",
                          data={"saved": True, "memoryId": dup.id, "content": dup.content, "category": category,
                                "duplicate": True, "spoken": "I already had that — noted again."})
    sensitive = bool(SENSITIVE.search(content))
    m = add_memory(subject=subject, kind="semantic", content=content, confidence=0.95, source_turn=ctx.turn_id,
                   confirmed=True, sensitive=sensitive, attrs={"category": category, "source": "memory.remember"})
    if rel:
        attr, val, multi = rel
        try:
            assert_relation(subject, (ctx.user_name or "you", "person"), attr.replace(" ", "_"),
                            (val, "person" if attr in _PERSONISH else "thing"), m.id, functional=not multi)
        except Exception:
            log.warning("graph update failed for %s", m.id, exc_info=True)
    profile_mod.invalidate(subject)
    await _emit(ctx, {"op": "write", "summary": content, "confidence": 0.95, "memoryId": m.id, "kind": "semantic"})
    return ToolResult(summary=f"remembered: {content}",
                      data={"saved": True, "memoryId": m.id, "content": content, "category": category,
                            "spoken": f"Got it — I'll remember that {content[:1].lower() + content[1:]}."})


# ------------------------------------------------------------------------------------------------ forget
def match_memories(subject: str, description: str) -> list[tuple[float, Memory]]:
    """Score the subject's current memories against how the user described the fact."""
    desc, _ = normalise_fact(description)
    d = _norm(desc)
    mems = [m for m in list_memories(subject) if m.kind in {"semantic", "procedural"}]
    if _norm(description) in _PRONOUN:
        cutoff = utcnow() - RECENT_WINDOW
        recent = sorted((m for m in mems if m.created_at and as_utc(m.created_at) >= cutoff),
                        key=lambda m: as_utc(m.created_at), reverse=True)
        return [(1.0, recent[0])] if recent else []
    dt = set(content_tokens(desc))
    out: list[tuple[float, Memory]] = []
    for m in mems:
        c = _norm(m.content)
        if c == d:
            score = 2.0
        elif d and (d in c or c in d):
            score = 1.5
        else:
            mt = set(content_tokens(m.content))
            score = len(dt & mt) / len(dt) if dt else 0.0
        if score >= 0.5:
            out.append((score, m))
    out.sort(key=lambda x: (-x[0], _rank(x[1])))
    return out


def _forget_one(m: Memory, subject: str) -> dict[str, Any]:
    """Hard delete across record, index and graph edges, drop entities left orphaned, write a tombstone."""
    with db() as s:
        rels = s.execute(select(Relation).where(Relation.subject == subject, Relation.memory_id == m.id)).scalars().all()
        touched = {r.source for r in rels} | {r.target for r in rels}
    if not delete_memory(m.id, subject):
        raise ToolError("that memory is already gone")
    orphans = 0
    with db() as s:
        for eid in touched:
            still = s.execute(select(Relation.id).where(Relation.subject == subject, (Relation.source == eid) |
                                                        (Relation.target == eid))).first()
            if still is None:
                e = s.get(Entity, eid)
                if e and e.subject == subject:
                    s.delete(e)
                    orphans += 1
        tomb = Tombstone(id=new_id("tomb"), subject=subject,
                         counts={"memories": 1, "relations": len(rels), "entities": orphans, "memoryId": m.id,
                                 "via": "memory.forget"})
        s.add(tomb)
    profile_mod.invalidate(subject)
    return {"tombstone": tomb.id, "relations": len(rels), "entities": orphans}


@tool("memory.forget")
async def forget(args, ctx: ToolContext) -> ToolResult:
    subject = ctx.user_id
    mid = str(args.get("memory_id") or "").strip()
    if mid:
        m = _own(mid, subject)
        if not m:
            raise ToolError("I couldn't find that memory")     # someone else's id looks exactly like a missing one
        matches = [(2.0, m)]
    else:
        description = str(args.get("description") or "").strip()
        matches = match_memories(subject, description)
        if not matches:
            msg = ("I'm not sure which memory you mean — tell me the fact, like 'my sister is Priya'."
                   if _norm(description) in _PRONOUN else "I don't have anything saved that matches that.")
            return ToolResult(summary="nothing matched", data={"deleted": False, "choices": [], "spoken": msg})
        best = matches[0][0]
        top = [x for x in matches if x[0] >= best - 1e-9]
        if len(top) > 1 or (best < 1.5 and len(matches) > 1):
            choices = [{"id": m.id, "content": m.content} for _, m in matches[:5]]
            listing = "; ".join(f"{i + 1}. {c['content']}" for i, c in enumerate(choices))
            return ToolResult(summary=f"{len(choices)} memories match — which one?",
                              data={"deleted": False, "choices": choices,
                                    "spoken": f"A few things match: {listing}. Which one should I forget?"})
    m = matches[0][1]
    res = _forget_one(m, subject)
    await _emit(ctx, {"op": "forget", "summary": f"Forgot: {m.content}", "confidence": 1.0, "memoryId": m.id,
                      "kind": m.kind})
    return ToolResult(summary=f"forgot: {m.content}",
                      data={"deleted": True, "memoryId": m.id, "content": m.content, "tombstone": res["tombstone"],
                            "spoken": f"Done — I've forgotten that {m.content[:1].lower() + m.content[1:]}."})
