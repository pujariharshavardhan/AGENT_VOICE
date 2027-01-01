"""v1.4 chat attachments and conversation management.

Images (png/jpeg/webp/gif, ≤ 10 MB) are stored under data/media and sent to a vision-capable model with the turn.
Documents (.pdf .md .txt, plus .docx .csv .xlsx .pptx .json .html converted to markdown by knowledge/extract.py)
are indexed into a PRIVATE corpus (ACL `user:<id>`) so only their owner can retrieve
them, and the turn is told which document was attached."""
from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from ..config import SERVICE_ROOT, get_settings
from ..db import SessionRow, Turn, Upload, User, db, new_id
from ..knowledge.uploads import DOC_EXT, IMAGE_MAX_BYTES, ingest_upload, limits, save_upload
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["v1.4"])
MEDIA_DIR = SERVICE_ROOT / "data" / "media"
IMAGE_MIME = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
MAGIC = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"RIFF": "image/webp", b"GIF8": "image/gif"}


def _sniff(data: bytes) -> str | None:
    for sig, mime in MAGIC.items():
        if data.startswith(sig) and (mime != "image/webp" or data[8:12] == b"WEBP"):
            return mime
    return None


@router.get("/uploads/limits")
async def upload_limits(user: User = Depends(current_user)):
    """What the composer and the documents panel may send — the UI reads this instead of hard-coding it."""
    return limits()


@router.post("/uploads")
async def upload(file: UploadFile = File(...), user: User = Depends(current_user)):
    data = await file.read()
    name = Path(file.filename or "file").name[:200]
    if not data:
        raise HTTPException(422, "empty file")
    mime = _sniff(data)
    if mime:                                                     # trust the bytes, not the declared type
        if len(data) > IMAGE_MAX_BYTES:
            raise HTTPException(422, f"images must be {IMAGE_MAX_BYTES // (1024 * 1024)} MB or smaller")
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        fname = hashlib.sha1(data).hexdigest() + "." + IMAGE_MIME[mime]
        (MEDIA_DIR / fname).write_bytes(data)
        up = Upload(id=new_id("up"), owner=user.id, kind="image", name=name, mime=mime, path=str(MEDIA_DIR / fname),
                    url=f"/v1/media/{fname}", size=len(data))
    elif Path(name).suffix.lower() in DOC_EXT:
        try:
            corpus = "private_" + re.sub(r"[^a-z0-9]", "", user.id.lower())[:20]
            # extraction + chunking + embedding of a 25 MB document is CPU/IO work: keep it off the event loop
            path = await asyncio.to_thread(save_upload, get_settings().corpus_dir, filename=name, data=data,
                                           corpus=corpus, acl=[f"user:{user.id}"], owner=user.name)
            doc_id, _, _ = await asyncio.to_thread(ingest_upload, path, corpus, name)
        except ValueError as e:
            raise HTTPException(422, str(e))
        up = Upload(id=new_id("up"), owner=user.id, kind="document", name=name,
                    mime=file.content_type or "application/octet-stream", path=str(path), doc_id=doc_id, size=len(data))
    else:
        raise HTTPException(422, "attach an image (png, jpg, webp, gif) or a document ("
                                 + ", ".join(e.lstrip(".") for e in sorted(DOC_EXT)) + ")")
    with db() as s:
        s.add(up)
    return {"id": up.id, "kind": up.kind, "name": up.name, "url": up.url, "size": up.size}


def resolve_attachments(user_id: str, ids: list[str]) -> list[dict]:
    """Owner-checked lookup used by the turn graph."""
    if not ids:
        return []
    with db() as s:
        rows = s.execute(select(Upload).where(Upload.id.in_(ids[:8]), Upload.owner == user_id)).scalars().all()
    return [{"id": u.id, "kind": u.kind, "name": u.name, "mime": u.mime, "path": u.path, "url": u.url,
             "docId": u.doc_id} for u in rows]


class SessionPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


def _own_session(sid: str, user: User) -> None:
    with db() as s:
        row = s.get(SessionRow, sid)
        if not row or row.user_id != user.id:
            raise HTTPException(404, "conversation not found")


@router.patch("/sessions/{sid}")
async def rename_session(sid: str, body: SessionPatch, user: User = Depends(current_user)):
    _own_session(sid, user)
    with db() as s:
        s.get(SessionRow, sid).title = body.title.strip()
    return {"ok": True}


@router.delete("/sessions/{sid}")
async def delete_session(sid: str, user: User = Depends(current_user)):
    """Deletes the conversation's turns (the transcript) and hides it from history. Audit records are retained per
    policy (§10.4); memories extracted earlier stay until deleted on the Memory screen."""
    _own_session(sid, user)
    with db() as s:
        s.execute(delete(Turn).where(Turn.session_id == sid))
        s.get(SessionRow, sid).deleted = True
    from ..memory.store import working
    working.drop(sid)
    return {"ok": True}


@router.get("/agents")
async def agents_catalogue():
    """The specialist catalogue for the Agents gallery and the composer's agent picker."""
    from .. import agents as agent_layer
    return [agent_layer.to_public(a) for a in agent_layer.list_agents()]
