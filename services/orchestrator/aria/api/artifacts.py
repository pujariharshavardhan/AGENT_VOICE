"""v1.4 canvas artifacts: read, user edits (new version, author "user"), Run (through the gateway so the normal
policy gate / approval card / audit applies), and the per-session list."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..code import artifacts
from ..code.artifacts import MAX_CONTENT
from ..db import User
from ..orchestration.common import session_emitter, tool_ctx, user_emitter
from ..session.manager import sessions
from ..tools.gateway import gateway
from ..tools.servers import code as _code_server  # noqa: F401  (registers artifact.save / code.run handlers)
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["v1.4"])


def _emitter(user_id: str, session_id: str | None):
    sess = sessions.get(session_id) if session_id else None
    return session_emitter(sess, None) if sess is not None else user_emitter(user_id)


@router.get("/artifacts/{artifact_id}")
async def get_artifact(artifact_id: str, user: User = Depends(current_user)):
    art = artifacts.get_latest(artifact_id, user.id)
    if art is None:
        raise HTTPException(404, "not found")
    return art


@router.get("/artifacts/{artifact_id}/versions")
async def artifact_versions(artifact_id: str, user: User = Depends(current_user)):
    h = artifacts.history(artifact_id, user.id)
    if h is None:
        raise HTTPException(404, "not found")
    return h


class EditIn(BaseModel):
    content: str = Field(max_length=MAX_CONTENT)


@router.put("/artifacts/{artifact_id}")
async def edit_artifact(artifact_id: str, body: EditIn, user: User = Depends(current_user)):
    art = artifacts.add_version(artifact_id, user.id, body.content, author="user")
    if art is None:
        raise HTTPException(404, "not found")
    m = artifacts.meta(artifact_id, user.id)
    # keep every open surface of this user in sync (the editing surface just sees a version bump)
    await _emitter(user.id, m["sessionId"] if m else None)({"t": "artifact", "turnId": None, "artifact": art})
    return art


@router.post("/artifacts/{artifact_id}/run")
async def run_artifact(artifact_id: str, user: User = Depends(current_user)):
    m = artifacts.meta(artifact_id, user.id)
    if m is None:
        raise HTTPException(404, "not found")
    if m["kind"] != "code" or not m["runnable"]:
        raise HTTPException(409, "this artifact is not runnable")
    args = {"artifact_id": artifact_id, "language": m["language"] or "python"}
    if args["language"] not in ("python", "javascript"):
        raise HTTPException(409, f"running {args['language']} is not supported")
    ctx = tool_ctx(user, m["sessionId"], None)
    emit = _emitter(user.id, m["sessionId"])
    out = await gateway.invoke("code.run", args, ctx, user_scopes=list(user.scopes or []), emit=emit,
                               agent="canvas")
    if out.status == "awaiting_approval":
        return {"status": "awaiting_approval", "approvalId": out.approval_id}
    if out.status == "blocked":
        raise HTTPException(403, out.summary)
    if out.ok and out.result and isinstance(out.result.data, dict):
        from ..code.events import emit_result_events
        await emit_result_events(emit, None, out.result.data)
        return {"status": "ok", "card": out.result.data.get("card")}
    return {"status": out.status, "error": out.summary}


@router.get("/sessions/{session_id}/artifacts")
async def session_artifacts(session_id: str, user: User = Depends(current_user)):
    return artifacts.list_for_session(session_id, user.id)
