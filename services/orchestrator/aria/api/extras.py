"""v1.2 endpoints: morning brief, document uploads, reminders/timers and conversation history."""
from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import func, select

from ..config import get_settings
from ..db import Note, SessionRow, Turn, User, db, iso
from ..knowledge import uploads
from ..orchestration import brief as brief_mod
from ..orchestration.scheduler import note_dict
from ..security import audit
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["v1.2"])
_s = get_settings()


@router.get("/brief")
async def get_brief(user: User = Depends(current_user)):
    return brief_mod.build(user)


@router.post("/knowledge/documents")
async def upload_document(file: UploadFile = File(...), corpus: str = Form("uploads"), acl: str = Form("all"),
                          user: User = Depends(current_user)):
    if not re.fullmatch(r"[a-z0-9_-]{2,32}", corpus):
        raise HTTPException(422, "corpus must be 2–32 characters of a-z, 0-9, _ or -")
    if corpus.startswith("private_") and corpus != "private_" + re.sub(r"[^a-z0-9]", "", user.id.lower())[:20]:
        raise HTTPException(403, "that corpus belongs to someone else")
    groups = [g.strip() for g in acl.split(",") if g.strip()] or ["all"]
    if not set(groups) & set(user.groups or []):
        raise HTTPException(403, "you would not be able to read a document with that ACL")
    data = await file.read()
    try:
        path = await asyncio.to_thread(uploads.save_upload, _s.corpus_dir, filename=file.filename or "upload.txt",
                                       data=data, corpus=corpus, acl=groups, owner=user.name)
        doc_id, chunks, _ = await asyncio.to_thread(uploads.ingest_upload, path, corpus, file.filename or "upload.txt")
    except ValueError as e:
        raise HTTPException(422, str(e))
    q = uploads.quarantined_count(doc_id)
    audit.write(actor=user.id, agent="human", tool="knowledge.ingest",
                args={"file": file.filename, "corpus": corpus, "acl": groups}, decision="allow", rule_id="upload",
                ok=True, result_summary=f"{chunks} chunks, {q} quarantined")
    return {"docId": doc_id, "title": file.filename, "corpus": corpus, "chunks": chunks, "quarantined": q}


@router.delete("/knowledge/documents/{doc_id}")
async def remove_document(doc_id: str, user: User = Depends(current_user)):
    if not uploads.delete_document(_s.corpus_dir, doc_id):
        raise HTTPException(404, "document not found")
    audit.write(actor=user.id, agent="human", tool="knowledge.delete", args={"docId": doc_id}, decision="allow",
                rule_id="upload", ok=True)
    return {"ok": True}


@router.get("/notes")
async def list_notes(kind: str | None = None, include_fired: bool = False, user: User = Depends(current_user)):
    with db() as s:
        stmt = select(Note).where(Note.owner == user.id, Note.deleted.is_(False))
        if kind:
            stmt = stmt.where(Note.kind.in_(kind.split(",")))
        if not include_fired:
            stmt = stmt.where(Note.fired_at.is_(None))
        rows = s.execute(stmt.order_by(Note.created_at.desc()).limit(100)).scalars().all()
    rows.sort(key=lambda n: (n.due_at is None, n.due_at or n.created_at))
    return [note_dict(n) for n in rows]


@router.delete("/notes/{nid}")
async def delete_note(nid: str, user: User = Depends(current_user)):
    with db() as s:
        n = s.get(Note, nid)
        if not n or n.owner != user.id:
            raise HTTPException(404, "note not found")
        n.deleted = True
    return {"ok": True}


@router.get("/sessions")
async def list_sessions(limit: int = Query(30, le=100), user: User = Depends(current_user)):
    with db() as s:
        stats = s.execute(select(Turn.session_id, func.count(), func.min(Turn.created_at), func.max(Turn.created_at))
                          .where(Turn.user_id == user.id).group_by(Turn.session_id)
                          .order_by(func.max(Turn.created_at).desc()).limit(limit)).all()
        out = []
        for sid, n, first_at, last_at in stats:
            row = s.get(SessionRow, sid)
            if row is not None and row.deleted:
                continue
            first = s.execute(select(Turn.user_text).where(Turn.session_id == sid).order_by(Turn.created_at)
                              .limit(1)).scalar_one_or_none()
            out.append({"id": sid, "surface": row.surface if row else "unknown", "createdAt": iso(first_at),
                        "lastActiveAt": iso(last_at), "turns": n, "preview": (first or "")[:120],
                        "title": (row.title if row and row.title else (first or "New chat")[:60])})
    return out


@router.get("/sessions/{sid}/turns")
async def session_turns(sid: str, user: User = Depends(current_user)):
    with db() as s:
        row = s.get(SessionRow, sid)
        if not row or row.user_id != user.id:
            raise HTTPException(404, "session not found")
        turns = s.execute(select(Turn).where(Turn.session_id == sid).order_by(Turn.created_at)).scalars().all()
    return [{"id": t.id, "text": t.user_text,
             "reply": t.heard_text if t.interrupted and t.heard_text else t.reply_text,
             "tier": t.tier, "createdAt": iso(t.created_at), "firstAudioMs": t.first_audio_ms,
             "interrupted": t.interrupted, "ok": t.ok} for t in turns]
