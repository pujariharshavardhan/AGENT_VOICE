"""Memory stores behind one interface (§6.2): Postgres record (memories, entities, relations), the hybrid
vector index (derived), and the temporal graph (derived, rebuildable from Postgres).

Governance (§6.2): every memory is inspectable, carries provenance, is scoped by subject, sensitive categories
are opt-in, and right-to-forget is a first-class hard delete across all stores with a tombstone."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sqlalchemy import delete, or_, select

from ..config import get_settings
from ..db import Entity, Memory, Note, Outbox, Relation, Tombstone, Turn, db, iso, new_id, utcnow
from .embeddings import Embedder
from .index import LocalHybridIndex, LocalReranker, QdrantIndex
from .working import make_working_memory

_s = get_settings()
embedder = Embedder(_s.embedding_provider, _s.llm_base_url, _s.llm_api_key, _s.embedding_model)
index = QdrantIndex(_s.qdrant_url, embedder) if _s.qdrant_url else LocalHybridIndex(embedder)
reranker = LocalReranker()
working = make_working_memory(_s.redis_url)


# ------------------------------------------- categories -------------------------------------------
# A small, user-facing taxonomy (Memory screen chips, recall filters). Stored in attrs.category; memories written
# before categories existed get one inferred on read, so nothing needs a migration.
CATEGORIES: tuple[str, ...] = ("identity", "preferences", "projects", "people", "wishes", "notes", "other")

_REL_CATEGORY: dict[str, str] = {
    "name": "identity", "birthday": "identity", "age": "identity", "based_in": "identity", "lives_in": "identity",
    "hometown": "identity", "job": "identity", "job_title": "identity", "role": "identity", "title": "identity",
    "pronouns": "identity", "nationality": "identity", "language": "identity", "email": "identity",
    "reports_to": "people", "owns": "people", "manager": "people", "boss": "people", "team": "people",
    "project": "projects", "works_on": "projects", "working_on": "projects", "deadline": "projects",
    "favourite": "preferences", "favorite": "preferences", "prefers": "preferences", "likes": "preferences",
    "wants": "wishes", "goal": "wishes", "wishes": "wishes",
}
_PEOPLE = re.compile(r"\b(sister|brother|mother|mom|mum|father|dad|wife|husband|partner|son|daughter|friend|"
                     r"colleague|cousin|uncle|aunt|grand(?:ma|pa|mother|father)|niece|nephew|boss|manager|"
                     r"reports? to|teammate|family|kids?|child(?:ren)?)\b", re.I)
_WISHES = re.compile(r"\b(want(?:s)? to|wish(?:es)?|hope(?:s)? to|dream(?:s)? of|goal|would (?:love|like) to|"
                     r"plan(?:s|ning)? to|someday|one day|bucket list|aspir)", re.I)
_PREFS = re.compile(r"^(prefers|likes|loves|dislikes|hates|usually|always|never)\b|\b(favou?rite|prefer)", re.I)
_PROJECTS = re.compile(r"\b(project|repo(?:sitory)?|codebase|launch|release|deadline|sprint|milestone|"
                       r"working on|building|startup|client|roadmap|ticket)\b", re.I)
_IDENTITY = re.compile(r"^(name|birthday|age|email|phone|role|job|title|pronouns|nationality|hometown)\b|"
                       r"^based in\b|^lives in\b|\bmy name is\b|\bi am a\b|\bwork(?:s)? as\b", re.I)


def infer_category(content: str, kind: str | None = None, relation: str | None = None) -> str:
    """Keyword/relation heuristic used when a memory has no explicit category (or the extractor gave none)."""
    rel = (relation or "").lower().strip()
    if rel:
        if rel in _REL_CATEGORY:
            return _REL_CATEGORY[rel]
        if _PEOPLE.search(rel.replace("_", " ")):
            return "people"
    text = content or ""
    if kind == "procedural":
        return "preferences"
    if _IDENTITY.search(text):
        return "identity"
    if _PREFS.search(text):
        return "preferences"
    if _WISHES.search(text):
        return "wishes"
    if _PEOPLE.search(text):
        return "people"
    if _PROJECTS.search(text):
        return "projects"
    if kind == "episodic":
        return "notes"
    return "other"


def normalise_category(value: Any) -> str | None:
    v = str(value or "").strip().lower()
    if v in {"preference", "pref", "prefs"}:
        v = "preferences"
    elif v in {"person", "relationships", "relationship", "family", "contacts"}:
        v = "people"
    elif v in {"project", "work"}:
        v = "projects"
    elif v in {"wish", "goals", "goal"}:
        v = "wishes"
    elif v in {"note", "episodes", "events"}:
        v = "notes"
    return v if v in CATEGORIES else None


def category_of(m: Memory) -> str:
    attrs = m.attrs or {}
    explicit = normalise_category(attrs.get("category"))
    if explicit:
        return explicit
    return infer_category(m.content, m.kind, attrs.get("relation"))


def memory_to_dict(m: Memory) -> dict[str, Any]:
    cat = category_of(m)
    return {"id": m.id, "subject": m.subject, "kind": m.kind, "content": m.content,
            "confidence": round(m.confidence, 2), "status": m.status, "sourceTurn": m.source_turn,
            "createdAt": iso(m.created_at), "validFrom": iso(m.valid_from), "validTo": iso(m.valid_to),
            "confirmed": m.confirmed, "sensitive": m.sensitive, "reinforced": m.reinforced,
            "category": cat, "attrs": {**(m.attrs or {}), "category": cat}}


def index_memory(m: Memory) -> None:
    if m.valid_to is None:
        index.upsert([(m.id, m.content, {"type": "memory", "subject": m.subject, "kind": m.kind})])
    else:
        index.delete([m.id])


def add_memory(*, subject: str, kind: str, content: str, confidence: float, source_turn: str | None,
               confirmed: bool = False, sensitive: bool = False, attrs: dict | None = None,
               status: str | None = None, created_at: datetime | None = None) -> Memory:
    m = Memory(id=new_id("m"), subject=subject, kind=kind, content=content, confidence=confidence,
               status=status or ("kept" if confirmed or confidence >= 0.9 else "review"), confirmed=confirmed,
               sensitive=sensitive, source_turn=source_turn, attrs=attrs or {},
               created_at=created_at or utcnow(), valid_from=created_at or utcnow())
    with db() as s:
        s.add(m)
    index_memory(m)
    return m


def list_memories(subject: str, kind: str | None = None, q: str | None = None,
                  include_invalid: bool = False, category: str | None = None) -> list[Memory]:
    with db() as s:
        stmt = select(Memory).where(Memory.subject == subject)
        if kind:
            stmt = stmt.where(Memory.kind == kind)
        if not include_invalid:
            stmt = stmt.where(Memory.valid_to.is_(None))
        if q:
            stmt = stmt.where(Memory.content.ilike(f"%{q}%"))
        rows = list(s.execute(stmt.order_by(Memory.created_at.desc())).scalars().all())
    cat = normalise_category(category) if category else None
    if category and cat is None:
        return []
    return [m for m in rows if category_of(m) == cat] if cat else rows


def set_category(mid: str, subject: str, category: str) -> Memory | None:
    """Pin a memory to a category (user edit). Returns None for unknown ids, other subjects or bad categories."""
    cat = normalise_category(category)
    if cat is None:
        return None
    with db() as s:
        m = s.get(Memory, mid)
        if not m or m.subject != subject:
            return None
        m.attrs = {**(m.attrs or {}), "category": cat}       # reassign: JSON columns don't track in-place edits
    return m


def update_memory(mid: str, subject: str, **fields: Any) -> Memory | None:
    with db() as s:
        m = s.get(Memory, mid)
        if not m or m.subject != subject:
            return None
        for k, v in fields.items():
            if v is not None:
                setattr(m, k, v)
        if fields.get("status") == "kept":
            m.confirmed = True
            m.confidence = max(m.confidence, 0.95)
    index_memory(m)
    return m


def delete_memory(mid: str, subject: str) -> bool:
    with db() as s:
        m = s.get(Memory, mid)
        if not m or m.subject != subject:
            return False
        s.delete(m)
        s.execute(delete(Relation).where(Relation.memory_id == mid))
    index.delete([mid])
    return True


# ------------------------------------------- temporal graph -------------------------------------------
def _entity(s, subject: str, label: str, type_: str) -> Entity:
    e = s.execute(select(Entity).where(Entity.subject == subject, Entity.label == label)).scalar_one_or_none()
    if not e:
        e = Entity(id=new_id("e"), subject=subject, label=label, type=type_)
        s.add(e)
        s.flush()
    return e


def assert_relation(subject: str, src: tuple[str, str], relation: str, dst: tuple[str, str],
                    memory_id: str | None, functional: bool = True, at: datetime | None = None) -> list[str]:
    """Add an edge. If the relation is functional (one value at a time, e.g. 'manager'), any current edge with a
    different target is *invalidated* (valid_to = now) rather than deleted, so point-in-time questions remain
    answerable (§6.2 'Why a temporal graph'). Returns ids of memories superseded."""
    at = at or utcnow()
    superseded: list[str] = []
    with db() as s:
        a, b = _entity(s, subject, *src), _entity(s, subject, *dst)
        current = s.execute(select(Relation).where(Relation.subject == subject, Relation.source == a.id,
                                                   Relation.relation == relation,
                                                   Relation.valid_to.is_(None))).scalars().all()
        for r in current:
            if r.target == b.id:
                return superseded  # already true
            if functional:
                r.valid_to = at
                if r.memory_id:
                    old = s.get(Memory, r.memory_id)
                    if old and old.valid_to is None:
                        old.valid_to = at
                        superseded.append(old.id)
        s.add(Relation(id=new_id("r"), subject=subject, source=a.id, target=b.id, relation=relation,
                       memory_id=memory_id, valid_from=at))
    for mid in superseded:
        index.delete([mid])
    return superseded


def graph_at(subject: str, at: datetime | None = None) -> dict[str, Any]:
    at = at or utcnow()
    with db() as s:
        rels = s.execute(select(Relation).where(
            Relation.subject == subject, Relation.valid_from <= at,
            or_(Relation.valid_to.is_(None), Relation.valid_to > at))).scalars().all()
        ids = {r.source for r in rels} | {r.target for r in rels}
        ents = s.execute(select(Entity).where(Entity.id.in_(ids))).scalars().all() if ids else []
    return {"at": iso(at),
            "nodes": [{"id": e.id, "label": e.label, "type": e.type} for e in ents],
            "edges": [{"id": r.id, "source": r.source, "target": r.target, "relation": r.relation,
                       "validFrom": iso(r.valid_from), "validTo": iso(r.valid_to)} for r in rels]}


def graph_history(subject: str) -> list[dict[str, Any]]:
    with db() as s:
        rels = s.execute(select(Relation).where(Relation.subject == subject)).scalars().all()
        ents = {e.id: e.label for e in s.execute(select(Entity).where(Entity.subject == subject)).scalars()}
    return [{"source": ents.get(r.source), "relation": r.relation, "target": ents.get(r.target),
             "validFrom": iso(r.valid_from), "validTo": iso(r.valid_to)} for r in rels]


# ------------------------------------------- right to forget -------------------------------------------
def forget_subject(subject: str) -> dict[str, Any]:
    """Hard-delete a subject across record, vectors, graph and working memory, then write a tombstone
    proving it happened (§6.2). The audit log is retained per policy (§10.4)."""
    counts: dict[str, int] = {}
    with db() as s:
        counts["memories"] = s.execute(delete(Memory).where(Memory.subject == subject)).rowcount
        counts["relations"] = s.execute(delete(Relation).where(Relation.subject == subject)).rowcount
        counts["entities"] = s.execute(delete(Entity).where(Entity.subject == subject)).rowcount
        counts["turns"] = s.execute(delete(Turn).where(Turn.user_id == subject)).rowcount
        counts["notes"] = s.execute(delete(Note).where(Note.owner == subject)).rowcount
        counts["drafts"] = s.execute(delete(Outbox).where(Outbox.owner == subject, Outbox.status == "draft")).rowcount
        # business records (bookings, sent mail, tickets) belong to their source systems, not to AYRA's memory
    counts["vectors"] = index.delete_where(lambda p: p.get("type") == "memory" and p.get("subject") == subject)
    counts["working_sessions"] = working.drop_subject(subject)
    tomb = Tombstone(id=new_id("tomb"), subject=subject, counts=counts)
    with db() as s:
        s.add(tomb)
    return {"tombstone": tomb.id, "counts": counts}
