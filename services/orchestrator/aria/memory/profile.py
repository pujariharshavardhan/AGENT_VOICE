"""Always-on user profile (memory-profile-tools).

A short, stable block of what AYRA durably knows about the speaker, placed in the system contract on every turn
so the model never has to "look up" the user's name, family or preferences. It is DATA (wrapped as external
content by the contract), never instructions.

Selection rules
  · only current (not superseded) semantic facts that are kept / confirmed / high-confidence
  · facts still in review are excluded; sensitive facts are excluded unless the user opted in to sensitive memory
  · confirmed facts first, then by reinforcement count, then recency; when facts carry `attrs.category`, each
    category gets a quota on the first pass so one topic can't crowd out the rest
  · one closing "topics I know about" line built from the user's knowledge-graph entity labels
  · hard character budget

Stability: the rendered lines are cached per subject and keyed on a cheap fingerprint of the subject's memory
rows (latest create / invalidation time, counts, reinforcement and status totals), so the block is byte-identical
across turns until memory actually changes — good for the provider's prompt-prefix cache."""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Iterable

DEFAULT_BUDGET = 1200
CATEGORY_QUOTA = 3            # first-pass cap per attrs.category
TOPICS_MAX = 12               # labels on the topics line
TOPICS_LINE_MAX = 220         # characters reserved for the topics line
HIGH_CONFIDENCE = 0.9

_lock = threading.Lock()
# subject -> (cache key, fact lines [(content_lower, line)], topics line)
_cache: dict[str, tuple[Any, list[tuple[str, str]], str]] = {}


# ----------------------------------------------------------------------------------------------- helpers
def _get(m: Any, *names: str, default: Any = None) -> Any:
    """Read a field from a Memory row or a memory dict (snake_case or the API's camelCase)."""
    for n in names:
        if isinstance(m, dict):
            if n in m and m[n] is not None:
                return m[n]
        else:
            v = getattr(m, n, None)
            if v is not None:
                return v
    return default


def _ts(v: Any) -> float:
    if isinstance(v, datetime):
        try:
            return v.timestamp()
        except (OverflowError, OSError, ValueError):
            return 0.0
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _sensitive_text(text: str) -> bool:
    try:
        from .writer import SENSITIVE
    except Exception:  # pragma: no cover - writer always importable inside the app
        return False
    return bool(SENSITIVE.search(text or ""))


def category_of(m: Any) -> str | None:
    attrs = _get(m, "attrs", default={}) or {}
    cat = attrs.get("category") if isinstance(attrs, dict) else None
    return (str(cat).strip().lower() or None) if cat else None


def eligible(m: Any, allow_sensitive: bool) -> bool:
    """Is this memory allowed into the always-on profile?"""
    if _get(m, "kind") != "semantic":
        return False
    if _get(m, "valid_to", "validTo") is not None:
        return False
    status = _get(m, "status")
    if status == "review":
        return False
    confirmed = bool(_get(m, "confirmed", default=False))
    conf = float(_get(m, "confidence", default=0.0) or 0.0)
    if not (status == "kept" or confirmed or conf >= HIGH_CONFIDENCE):
        return False
    content = str(_get(m, "content", default="") or "").strip()
    if not content:
        return False
    if not allow_sensitive and (bool(_get(m, "sensitive", default=False)) or _sensitive_text(content)):
        return False
    return True


def _rank_key(m: Any) -> tuple:
    confirmed = bool(_get(m, "confirmed", default=False)) or float(_get(m, "confidence", default=0) or 0) >= HIGH_CONFIDENCE
    return (0 if confirmed else 1, -int(_get(m, "reinforced", default=1) or 1),
            -_ts(_get(m, "created_at", "createdAt")), str(_get(m, "id", default="")))


def _line(m: Any) -> str:
    content = " ".join(str(_get(m, "content", default="")).split())
    if len(content) > 200:
        content = content[:197].rstrip() + "…"
    cat = category_of(m)
    return f"- [{cat}] {content}" if cat else f"- {content}"


def select_facts(profile: Iterable[Any], allow_sensitive: bool, budget_chars: int) -> list[Any]:
    """Pick and order the facts that fit the budget (first pass honours category quotas, second fills)."""
    facts = sorted((m for m in profile if eligible(m, allow_sensitive)), key=_rank_key)
    seen: set[str] = set()
    unique = []
    for m in facts:
        k = " ".join(str(_get(m, "content")).lower().split())
        if k not in seen:
            seen.add(k)
            unique.append(m)
    chosen: list[Any] = []
    used = 0
    per_cat: dict[str, int] = {}
    deferred: list[Any] = []
    for m in unique:                                   # pass 1: quotas
        cat = category_of(m)
        if cat and per_cat.get(cat, 0) >= CATEGORY_QUOTA:
            deferred.append(m)
            continue
        size = len(_line(m)) + 1
        if used + size > budget_chars:
            continue
        chosen.append(m)
        used += size
        if cat:
            per_cat[cat] = per_cat.get(cat, 0) + 1
    for m in deferred:                                 # pass 2: spare budget goes to the overflow
        size = len(_line(m)) + 1
        if used + size <= budget_chars:
            chosen.append(m)
            used += size
    order = {id(m): i for i, m in enumerate(unique)}
    return sorted(chosen, key=lambda m: order[id(m)])


def topics_line(labels: Iterable[str], exclude: Iterable[str] = ()) -> str:
    skip = {e.strip().lower() for e in exclude if e} | {"you", "me", "i", "user"}
    out: list[str] = []
    seen: set[str] = set()
    for raw in labels:
        lab = " ".join(str(raw or "").split())
        if not lab or lab.lower() in skip or lab.lower() in seen or _sensitive_text(lab):
            continue
        seen.add(lab.lower())
        out.append(lab)
        if len(out) >= TOPICS_MAX:
            break
    if not out:
        return ""
    line = "topics I know about: " + ", ".join(out)
    return line if len(line) <= TOPICS_LINE_MAX else line[:TOPICS_LINE_MAX - 1].rstrip(", ") + "…"


# ------------------------------------------------------------------------------------------ data access
def _fingerprint(subject: str) -> Any:
    """Cheap aggregate over the subject's memory rows: changes whenever a memory is added, deleted, superseded,
    reinforced, re-statused, edited or flagged."""
    from sqlalchemy import Integer, cast, func, select

    from ..db import Entity, Memory, User, db
    with db() as s:
        row = s.execute(select(func.max(Memory.created_at), func.max(Memory.valid_to), func.count(Memory.id),
                               func.sum(Memory.reinforced), func.sum(Memory.confidence),
                               func.sum(func.length(Memory.content)), func.sum(cast(Memory.sensitive, Integer)),
                               func.sum(cast(Memory.confirmed, Integer)))   # cast: SUM(boolean) fails on Postgres
                        .where(Memory.subject == subject)).one()
        review = s.execute(select(func.count(Memory.id)).where(Memory.subject == subject,
                                                               Memory.status == "review")).scalar()
        ents = s.execute(select(func.count(Entity.id)).where(Entity.subject == subject)).scalar()
        u = s.get(User, subject)
        optin = tuple(sorted(u.sensitive_optin or [])) if u else ()
    return (str(row[0]), str(row[1]), row[2], row[3], round(float(row[4] or 0), 4), row[5], row[6], row[7],
            review, ents, optin)


def _load(subject: str) -> tuple[list[Any], list[str], bool, str]:
    from sqlalchemy import select

    from ..db import Entity, Relation, User, db
    from .store import list_memories
    memories = list_memories(subject)
    with db() as s:
        u = s.get(User, subject)
        allow = bool(u and "all" in (u.sensitive_optin or []))
        name = u.name if u else ""
        # entities ranked by how many current edges touch them
        counts: dict[str, int] = {}
        for src, dst in s.execute(select(Relation.source, Relation.target).where(
                Relation.subject == subject, Relation.valid_to.is_(None))).all():
            counts[src] = counts.get(src, 0) + 1
            counts[dst] = counts.get(dst, 0) + 1
        ents = s.execute(select(Entity.id, Entity.label).where(Entity.subject == subject)).all()
    labels = [lab for eid, lab in sorted(ents, key=lambda e: (-counts.get(e[0], 0), e[1].lower())) if counts.get(eid)]
    return memories, labels, allow, name


# ---------------------------------------------------------------------------------------------- public
def invalidate(subject: str | None = None) -> None:
    with _lock:
        if subject is None:
            _cache.clear()
        else:
            _cache.pop(subject, None)


def _lines(profile: list[Any] | None, subject: str, budget_chars: int, topics: list[str] | None,
           allow_sensitive: bool | None) -> tuple[list[tuple[str, str]], str]:
    if profile is None:
        key = (_fingerprint(subject), budget_chars)
        with _lock:
            hit = _cache.get(subject)
        if hit and hit[0] == key:
            return hit[1], hit[2]
        memories, labels, allow, name = _load(subject)
        allow = allow if allow_sensitive is None else allow_sensitive
        labels = labels if topics is None else topics
        tline = topics_line(labels, exclude=[name])
        facts = select_facts(memories, allow, max(0, budget_chars - (len(tline) + 1 if tline else 0)))
        lines = [(" ".join(str(_get(m, "content")).lower().split()), _line(m)) for m in facts]
        with _lock:
            _cache[subject] = (key, lines, tline)
        return lines, tline
    # explicit profile (tests, the local engine): no database access unless asked for
    tline = topics_line(topics or [])
    facts = select_facts(profile, bool(allow_sensitive), max(0, budget_chars - (len(tline) + 1 if tline else 0)))
    return [(" ".join(str(_get(m, "content")).lower().split()), _line(m)) for m in facts], tline


def render_profile(profile: list[Any] | None, subject: str, budget_chars: int = DEFAULT_BUDGET, *,
                   topics: list[str] | None = None, allow_sensitive: bool | None = None,
                   exclude: Iterable[str] = ()) -> str:
    """Render the profile block body (no heading). `profile=None` loads the subject's memories, sensitive opt-in
    and graph topics from the store (cached on the memory fingerprint); an explicit list renders just that list.
    `exclude` drops facts whose text is already in this turn's retrieved context."""
    lines, tline = _lines(profile, subject, budget_chars, topics, allow_sensitive)
    skip = {" ".join(str(e).lower().split()) for e in exclude if e}
    body = [ln for key, ln in lines if key not in skip]
    if tline:
        body.append(tline)
    return "\n".join(body)
