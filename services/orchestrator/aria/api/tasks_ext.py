"""Background-task controls for model-driven tasks (kind='agent' and registered kinds): wrap up now, steer with a
new instruction, and download the Markdown report. Both POST actions are audited."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..db import Task, User, db
from ..orchestration import task_sandbox
from ..orchestration.tasks import runner, task_dict
from ..security import audit
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["tasks"])


class SteerIn(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


def _own(tid: str, user: User) -> Task:
    with db() as s:
        t = s.get(Task, tid)
    if t is None or t.user_id != user.id:
        raise HTTPException(404, "task not found")
    return t


@router.post("/tasks/{tid}/finish")
async def finish_task(tid: str, user: User = Depends(current_user)):
    _own(tid, user)
    ok = await runner.finish(tid, user_id=user.id)
    audit.write(actor=user.id, agent="human", tool="tasks.finish", args={"taskId": tid}, decision="allow",
                rule_id="task_control", ok=ok, result_summary="wrap-up requested" if ok else "not running",
                trace_id=tid)
    if not ok:
        raise HTTPException(409, "this task is not running, or it can't be wrapped up")
    return {"ok": True, "task": task_dict(_own(tid, user))}


@router.post("/tasks/{tid}/steer")
async def steer_task(tid: str, body: SteerIn, user: User = Depends(current_user)):
    _own(tid, user)
    note = body.note.strip()
    if not note:
        raise HTTPException(422, "note is empty")
    ok = await runner.steer(tid, note, user_id=user.id)
    audit.write(actor=user.id, agent="human", tool="tasks.steer", args={"taskId": tid, "note": note[:200]},
                decision="allow", rule_id="task_control", ok=ok,
                result_summary="instruction queued" if ok else "not running", trace_id=tid)
    if not ok:
        raise HTTPException(409, "this task is not running, or it can't take instructions")
    return {"ok": True, "task": task_dict(_own(tid, user))}


@router.get("/tasks/{tid}/report", response_class=PlainTextResponse)
async def task_report(tid: str, user: User = Depends(current_user)):
    t = _own(tid, user)
    raw = (t.result or {}).get("report_path")
    if not raw:
        raise HTTPException(404, "no report for this task yet")
    path = Path(raw).resolve()
    root = task_sandbox.reports_dir().resolve()
    if root not in path.parents or not path.is_file():       # only ever serve files from data/reports
        raise HTTPException(404, "report not found")
    name = path.name.replace('"', "")
    return PlainTextResponse(path.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
