"""File journal over REST: today's file changes, and the Undo button on file action cards.

POST /v1/files/undo/{journal_id}[?force=1] → {status, id, op, message}. ``needs_confirmation`` (HTTP 200) means the
file changed since ARIA touched it; the client asks the user and repeats the call with ``force=1``.
GET  /v1/files/journal[?today=1&session=<id>&limit=50] → {items: [...]}."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query

from ..db import User
from ..security import audit
from ..tools import file_journal
from .deps import current_user

router = APIRouter(prefix="/v1/files", tags=["files"])


@router.post("/undo/{journal_id}")
async def undo_file_change(journal_id: str, force: bool = Query(False), user: User = Depends(current_user)):
    res = await asyncio.to_thread(file_journal.undo, journal_id, user.id, None, force=force)
    status = res.get("status")
    if status == "nothing":
        raise HTTPException(404, res.get("message") or "file change not found")
    audit.write(actor=user.id, agent="human", tool="files.undo", args={"journal": journal_id, "force": force},
                decision="allow", rule_id="file_journal_undo", ok=status == "undone",
                result_summary=res.get("message") or "")
    if status == "already_undone":
        raise HTTPException(409, res.get("message"))
    return res


@router.get("/journal")
async def file_journal_list(today: bool = Query(False), session: str | None = Query(None),
                            limit: int = Query(50, ge=1, le=200), user: User = Depends(current_user)):
    items = await asyncio.to_thread(file_journal.entries, user.id, today=today, session_id=session, limit=limit)
    return {"items": items}
