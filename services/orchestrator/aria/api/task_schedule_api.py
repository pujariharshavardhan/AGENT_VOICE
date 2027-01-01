"""Scheduled background tasks over REST: list, cancel and start-now.

Paths live under /v1/tasks/scheduled (spec) with an alias under /v1/scheduled-tasks. The alias exists because
`resources.router` declares GET /v1/tasks/{tid}: if that router is included first it would capture
GET /v1/tasks/scheduled. The web client uses the alias so it works whatever the include order."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from ..db import User
from ..orchestration import task_schedule as ts
from ..security import audit
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["tasks"])


def _list(user: User, include_done: bool):
    tz = ts.zone_of(user.timezone)
    return [ts.schedule_dict(r, tz) for r in ts.list_for(user.id, include_done=include_done)]


def _delete(user: User, sid: str):
    if not ts.cancel(user.id, sid):
        raise HTTPException(404, "scheduled task not found")
    audit.write(actor=user.id, agent="human", tool="tasks.schedule.cancel", args={"schedule": sid},
                decision="allow", rule_id="scheduled_task", ok=True)
    return {"ok": True}


async def _run_now(user: User, sid: str):
    if ts.get(user.id, sid) is None:
        raise HTTPException(404, "scheduled task not found")
    tid = await ts.run_now(user.id, sid)
    if tid is None:
        raise HTTPException(409, "the task could not be started")
    return {"ok": True, "taskId": tid}


@router.get("/tasks/scheduled")
async def list_scheduled(include_done: bool = Query(False), user: User = Depends(current_user)):
    return _list(user, include_done)


@router.delete("/tasks/scheduled/{sid}")
async def delete_scheduled(sid: str, user: User = Depends(current_user)):
    return _delete(user, sid)


@router.post("/tasks/scheduled/{sid}/run-now")
async def run_scheduled_now(sid: str, user: User = Depends(current_user)):
    return await _run_now(user, sid)


@router.get("/scheduled-tasks")
async def list_scheduled_alias(include_done: bool = Query(False), user: User = Depends(current_user)):
    return _list(user, include_done)


@router.delete("/scheduled-tasks/{sid}")
async def delete_scheduled_alias(sid: str, user: User = Depends(current_user)):
    return _delete(user, sid)


@router.post("/scheduled-tasks/{sid}/run-now")
async def run_scheduled_now_alias(sid: str, user: User = Depends(current_user)):
    return await _run_now(user, sid)
