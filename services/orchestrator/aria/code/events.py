"""Tool result → session events. One helper so the live turn and the approval-resume path emit the same events.

    await emit_result_events(emit, turn_id, out.result.data)

emits `{"t": "card", ...}` for `data.card` / `data.cards[]` and `{"t": "artifact", ...}` for `data.artifact`."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

Emit = Callable[[dict[str, Any]], Awaitable[None]]


async def emit_result_events(emit: Emit, turn_id: str | None, data: Any, *, cards: bool = True,
                             artifacts: bool = True) -> int:
    if not isinstance(data, dict):
        return 0
    n = 0
    if artifacts and isinstance(data.get("artifact"), dict) and data["artifact"].get("id"):
        await emit({"t": "artifact", "turnId": turn_id, "artifact": data["artifact"]})
        n += 1
    if cards:
        for card in [data.get("card"), *(data.get("cards") or [])]:
            if isinstance(card, dict) and card.get("kind"):
                await emit({"t": "card", "turnId": turn_id, "card": card})
                n += 1
    return n
