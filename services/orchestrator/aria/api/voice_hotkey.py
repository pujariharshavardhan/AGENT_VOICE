"""GET/PUT /v1/voice/hotkey — the optional global push-to-talk chord (see aria/perception/hotkey.py).

Tier 0: it only reads the chord's keys and tells the user's own sessions "held / released"; it never acts on the
host. The setting belongs to the machine (one keyboard), and edges go to the user who last enabled it."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..db import User
from ..perception import hotkey
from .deps import current_user

router = APIRouter(prefix="/v1/voice", tags=["voice"])


class HotkeyIn(BaseModel):
    enabled: bool
    chord: str | None = Field(default=None, max_length=64)


@router.get("/hotkey")
async def get_hotkey(user: User = Depends(current_user)) -> dict[str, Any]:
    st = hotkey.service.status()
    if not hotkey.service.enabled:                 # not armed in this process: report what is saved
        cfg = await asyncio.to_thread(hotkey.load_config)
        if cfg.get("chord"):
            try:
                st["chord"] = hotkey.parse_chord(str(cfg["chord"])).label
            except ValueError:
                pass
    return st


@router.put("/hotkey")
async def put_hotkey(body: HotkeyIn, user: User = Depends(current_user)) -> dict[str, Any]:
    try:
        chord = hotkey.parse_chord(body.chord or hotkey.service.chord.label).label
    except ValueError as e:
        raise HTTPException(422, f"Can't use that shortcut: {e}") from e
    st = hotkey.service.configure(body.enabled, chord, user.id, asyncio.get_running_loop())
    await asyncio.to_thread(hotkey.save_config, {"enabled": body.enabled, "chord": chord, "userId": user.id})
    return st
