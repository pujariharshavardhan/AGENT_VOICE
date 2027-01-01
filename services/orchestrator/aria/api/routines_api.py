"""Routines REST surface: list, create, edit/pause, delete and run-now (the Skills → Automations panel)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..db import User
from ..orchestration import routines
from ..security import audit
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["routines"])


class RoutineIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    kind: str = Field(default="ask", pattern="^(say|ask|task)$")
    name: str | None = Field(default=None, max_length=120)
    deliver: str = Field(default="speak", pattern="^(speak|notify|brief)$")
    agent: str | None = Field(default=None, max_length=64)
    quiet: bool = False
    enabled: bool = True
    trigger: dict[str, Any] | None = None       # {type: schedule, rule} | {type: startup} | {type: idle, ...}
    when: str | None = Field(default=None, max_length=200)   # or a phrase: "every weekday at 8"


class RoutinePatch(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=1000)
    kind: str | None = Field(default=None, pattern="^(say|ask|task)$")
    name: str | None = Field(default=None, max_length=120)
    deliver: str | None = Field(default=None, pattern="^(speak|notify|brief)$")
    agent: str | None = Field(default=None, max_length=64)
    quiet: bool | None = None
    enabled: bool | None = None
    trigger: dict[str, Any] | None = None
    when: str | None = Field(default=None, max_length=200)


def _audit(user: User, tool: str, args: dict[str, Any], summary: str) -> None:
    audit.write(actor=user.id, agent="human", tool=tool, args=args, decision="allow", rule_id="routine", ok=True,
                result_summary=summary[:300])


@router.get("/routines")
async def list_routines(user: User = Depends(current_user)):
    return routines.list_routines(user.id)


@router.post("/routines")
async def create_routine(body: RoutineIn, user: User = Depends(current_user)):
    trigger: Any = body.trigger or body.when
    if not trigger:
        raise HTTPException(422, "give a trigger or a 'when' phrase")
    try:
        r = routines.create(user.id, text=body.text, trigger=trigger, kind=body.kind, name=body.name,
                            deliver=body.deliver, agent=body.agent, quiet=body.quiet, enabled=body.enabled)
    except ValueError as e:
        raise HTTPException(422, str(e))
    _audit(user, "routines.create", {"routine": r["id"]}, f"{r['name']} · {r['schedule']}")
    return r


@router.patch("/routines/{rid}")
async def patch_routine(rid: str, body: RoutinePatch, user: User = Depends(current_user)):
    patch = body.model_dump(exclude_unset=True)
    when = patch.pop("when", None)
    if when and not patch.get("trigger"):
        patch["trigger"] = when
    if patch.get("trigger") is None:
        patch.pop("trigger", None)
    try:
        _, after = routines.update(user.id, rid, patch)
    except LookupError:
        raise HTTPException(404, "routine not found")
    except ValueError as e:
        raise HTTPException(422, str(e))
    _audit(user, "routines.update", {"routine": rid, "fields": sorted(patch)}, after["name"])
    return after


@router.delete("/routines/{rid}")
async def delete_routine(rid: str, user: User = Depends(current_user)):
    try:
        r = routines.delete(user.id, rid)
    except LookupError:
        raise HTTPException(404, "routine not found")
    except PermissionError as e:
        raise HTTPException(409, str(e))
    _audit(user, "routines.delete", {"routine": rid}, r["name"])
    return {"ok": True}


@router.post("/routines/{rid}/run")
async def run_routine(rid: str, user: User = Depends(current_user)):
    try:
        return await routines.run_now(rid, user.id, wait=False)
    except LookupError:
        raise HTTPException(404, "routine not found")
