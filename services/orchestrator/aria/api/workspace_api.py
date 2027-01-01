"""Workspace rules over REST: GET /v1/workspace/brief?path=… returns the folder's assistant rules (AGENTS.md,
CLAUDE.md, CONTRIBUTING.md, .cursorrules — redacted), quick stack facts and, when there are no rules files, a short
cached brief. The path goes through the same allowed-root and secret-folder checks as the local file tools.
Without ``path``, the chat's working folder (``session``) is used."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from ..code import guide
from ..db import User
from ..tools.servers import localfs
from ..tools.servers.base import ToolError
from .deps import current_user

router = APIRouter(prefix="/v1/workspace", tags=["workspace"])


@router.get("/brief")
async def workspace_brief(path: str | None = Query(None, max_length=500),
                          session: str | None = Query(None, max_length=100),
                          generate: bool = True, user: User = Depends(current_user)):
    raw = (path or "").strip()
    if not raw:
        ws = localfs.WORKSPACES.get(session or "")
        if ws is None:
            raise HTTPException(422, "give a folder path, or set a working folder for this chat first")
        raw = str(ws)
    try:
        folder = localfs.resolve(raw)
    except ToolError as e:
        raise HTTPException(403 if "couldn't find" not in str(e) else 404, str(e))
    if not folder.is_dir():
        folder = folder.parent
    try:
        return await guide.workspace_rules(folder, llm=guide.default_llm if generate else None, generate=True)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
