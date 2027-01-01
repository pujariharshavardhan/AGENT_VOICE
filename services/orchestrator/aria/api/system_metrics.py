"""Live host metrics for the Deck's 'This PC' panel and the ambient screen (polled every 2 s)."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends

from ..db import User
from ..telemetry import hostmetrics
from .deps import current_user

router = APIRouter(prefix="/v1", tags=["system"])


def metrics_payload(sampler: hostmetrics.HostSampler) -> dict[str, Any]:
    current = sampler.snapshot()
    available = bool(current) and (current.get("cpuPct") is not None or current.get("ramPct") is not None)
    return {"available": available, "current": current if available else None,
            "history": sampler.history() if available else []}


@router.get("/system/metrics")
async def system_metrics(user: User = Depends(current_user)) -> dict[str, Any]:
    return await asyncio.to_thread(metrics_payload, hostmetrics.get_sampler())
