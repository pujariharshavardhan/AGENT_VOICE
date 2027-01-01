"""Memory continuity endpoints (memory-continuity): add a memory by hand, import memories, change a memory's
category, category counts, and the "last time" recap.

  POST  /v1/memory                     {content, kind?, category?}  → confirmed memory (same screens as the writer)
  POST  /v1/memory/import              ARIA export JSON or a list of strings → status=review, deduped, ≤500, audited
                                       (?dryRun=true previews the counts without writing)
  PATCH /v1/memory/{id}/category       {category}
  GET   /v1/memory/categories          counts per category
  GET   /v1/memory/recap               newest unsurfaced session summary (?take=true consumes it)
  POST  /v1/memory/recap/dismiss       mark it surfaced without speaking it

Everything is scoped to the calling user; nothing here reads or writes another subject's memories."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..db import Memory, User
from ..memory import store
from ..memory.embeddings import cosine_sparse, hash_embed
from ..memory.writer import peek_recap, screen, take_recap
from ..security import audit
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["memory"])

IMPORT_CAP = 500
IMPORT_MAX_ROWS = 5000          # rows looked at per request (each is screened and compared with the store)
KINDS = {"semantic", "episodic", "procedural"}


# ------------------------------------------------------------------------------------------- helpers
def _allow_sensitive(user: Any) -> bool:
    return "all" in set(getattr(user, "sensitive_optin", None) or [])


def _norm(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _is_dup(content: str, kind: str, existing: list[Memory],
            vecs: dict[str, Any] | None = None) -> Memory | None:
    """`vecs` caches embeddings by memory id, so a bulk import embeds each stored memory once, not once per row."""
    low, fv = content.lower(), hash_embed(content)
    for m in existing:
        if m.kind != kind:
            continue
        if m.content.lower() == low:
            return m
        if vecs is not None:
            mv = vecs.get(m.id)
            if mv is None:
                mv = vecs[m.id] = hash_embed(m.content)
        else:
            mv = hash_embed(m.content)
        if cosine_sparse(fv, mv) > 0.92:
            return m
    return None


def add_manual(user: Any, content: str, kind: str | None = None, category: str | None = None) -> dict[str, Any]:
    """Save one memory the user typed. Returns {memory, duplicate} or raises ValueError(reason)."""
    text = _norm(content)[:2000]
    reason = screen(text, allow_sensitive=_allow_sensitive(user))
    if reason:
        raise ValueError(reason)
    k = kind if kind in KINDS else "semantic"
    cat = store.normalise_category(category) or store.infer_category(text, k)
    existing = store.list_memories(user.id)
    dup = _is_dup(text, k, existing)
    if dup:
        return {"memory": store.memory_to_dict(dup), "duplicate": True}
    m = store.add_memory(subject=user.id, kind=k, content=text, confidence=0.97, source_turn=None, confirmed=True,
                         status="kept", attrs={"category": cat, "source": "manual"})
    audit.write(actor=user.id, agent="human", tool="memory.add", args={"kind": k, "category": cat},
                decision="allow", rule_id="manual_memory", ok=True, result_summary=text[:120])
    return {"memory": store.memory_to_dict(m), "duplicate": False}


def _candidates(payload: Any) -> list[dict[str, Any]]:
    """Accept an ARIA export ({memories:[…]}), a {items:[…]} list, a bare list of memory dicts, or strings."""
    if isinstance(payload, dict):
        for key in ("memories", "items", "facts"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            payload = [payload] if payload.get("content") else []
    if isinstance(payload, str):
        payload = [line for line in payload.splitlines()]
    if not isinstance(payload, list):
        return []
    out: list[dict[str, Any]] = []
    for item in payload:
        if isinstance(item, str):
            out.append({"content": item})
        elif isinstance(item, dict) and isinstance(item.get("content"), str):
            attrs = item.get("attrs") if isinstance(item.get("attrs"), dict) else {}
            out.append({"content": item["content"], "kind": item.get("kind"),
                        "category": item.get("category") or attrs.get("category")})
    return out


def import_memories(user: Any, payload: Any, dry_run: bool = False) -> dict[str, Any]:
    """Bulk import. Every row is screened and deduplicated (against the store and within the batch); at most
    IMPORT_CAP rows are written, all with status=review so the user confirms them."""
    all_rows = _candidates(payload)
    rows = all_rows[:IMPORT_MAX_ROWS]
    skipped_rows = len(all_rows) - len(rows)
    existing = store.list_memories(user.id)
    vecs: dict[str, Any] = {}
    allow = _allow_sensitive(user)
    imported: list[dict[str, Any]] = []
    duplicates = rejected = capped = 0
    reasons: dict[str, int] = {}
    batch: list[Memory] = []
    for row in rows:
        text = _norm(row["content"])[:2000]
        if len(text) < 2:
            continue
        reason = screen(text, allow_sensitive=allow)
        if reason:
            rejected += 1
            reasons[reason] = reasons.get(reason, 0) + 1
            continue
        kind = row.get("kind") if row.get("kind") in KINDS else "semantic"
        if _is_dup(text, kind, existing, vecs) or _is_dup(text, kind, batch, vecs):
            duplicates += 1
            continue
        if len(imported) >= IMPORT_CAP:
            capped += 1
            continue
        cat = store.normalise_category(row.get("category")) or store.infer_category(text, kind)
        if dry_run:
            batch.append(Memory(id=f"dry{len(batch)}", subject=user.id, kind=kind, content=text))
            imported.append({"content": text, "kind": kind, "category": cat})
            continue
        m = store.add_memory(subject=user.id, kind=kind, content=text, confidence=0.7, source_turn=None,
                             confirmed=False, status="review", attrs={"category": cat, "source": "import"})
        batch.append(m)
        imported.append(store.memory_to_dict(m))
    res = {"imported": len(imported), "duplicates": duplicates, "rejected": rejected,
           "capped": capped + skipped_rows, "total": len(all_rows), "reasons": reasons, "dryRun": dry_run,
           "items": imported[:20]}
    if not dry_run:
        audit.write(actor=user.id, agent="human", tool="memory.import",
                    args={"rows": len(rows), "imported": len(imported)}, decision="allow", rule_id="memory_import",
                    ok=True, result_summary=f"{len(imported)} imported, {duplicates} duplicate, {rejected} rejected, "
                                            f"{capped} over the cap")
    return res


async def _emit(user: User, ev: dict[str, Any]) -> None:
    try:
        from ..orchestration.common import user_emitter
        await user_emitter(user.id)(ev)
    except Exception:          # no live session or the event bus is down: the write itself still stands
        pass


# ------------------------------------------------------------------------------------------- routes
class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    kind: str | None = Field(default=None, pattern="^(semantic|episodic|procedural)$")
    category: str | None = Field(default=None, max_length=32)


class CategoryIn(BaseModel):
    category: str = Field(min_length=1, max_length=32)


@router.post("/memory")
async def create_memory(body: MemoryIn, user: User = Depends(current_user)):
    if body.category and store.normalise_category(body.category) is None:
        raise HTTPException(422, f"category must be one of {', '.join(store.CATEGORIES)}")
    try:
        res = add_manual(user, body.content, body.kind, body.category)
    except ValueError as e:
        raise HTTPException(422, str(e))
    m = res["memory"]
    await _emit(user, {"t": "memory", "op": "update" if res["duplicate"] else "write", "summary": m["content"],
                       "confidence": m["confidence"], "memoryId": m["id"], "kind": m["kind"]})
    return res


@router.post("/memory/import")
async def import_route(payload: Any = Body(...), dry_run: bool = Query(False, alias="dryRun"),
                       user: User = Depends(current_user)):
    res = import_memories(user, payload, dry_run=dry_run)
    if res["imported"] and not dry_run:
        await _emit(user, {"t": "memory", "op": "write", "summary": f"Imported {res['imported']} memories to review",
                           "confidence": 0.7})
    return res


@router.patch("/memory/{mid}/category")
async def set_category(mid: str, body: CategoryIn, user: User = Depends(current_user)):
    if store.normalise_category(body.category) is None:
        raise HTTPException(422, f"category must be one of {', '.join(store.CATEGORIES)}")
    m = store.set_category(mid, user.id, body.category)
    if not m:
        raise HTTPException(404, "memory not found")
    return store.memory_to_dict(m)


@router.get("/memory/categories")
async def categories(user: User = Depends(current_user)):
    counts = {c: 0 for c in store.CATEGORIES}
    for m in store.list_memories(user.id):
        counts[store.category_of(m)] += 1
    return {"categories": list(store.CATEGORIES), "counts": counts}


@router.get("/memory/recap")
async def recap(take: bool = False, user: User = Depends(current_user)):
    return {"recap": take_recap(user) if take else peek_recap(user)}


@router.post("/memory/recap/dismiss")
async def dismiss_recap(user: User = Depends(current_user)):
    return {"dismissed": take_recap(user) is not None}
