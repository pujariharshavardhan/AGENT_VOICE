"""Event bus (§5.6). Every plane emits events (turn.*, asr.*, llm.*, tool.*, memory.*, policy.*, and domain
events like calendar.changed). Three consumers subscribe: the UI stream, telemetry and the watcher service.

In-process asyncio fan-out by default; mirrored to NATS JetStream when ARIA_NATS_URL is set and nats-py is
installed, so other services can subscribe without code changes here."""
from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable

log = logging.getLogger("aria.bus")
Handler = Callable[[str, dict], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[Handler]] = defaultdict(list)
        self._nats = None
        self._tasks: set[asyncio.Task] = set()

    async def connect(self, nats_url: str | None) -> None:
        if not nats_url:
            return
        try:  # optional dependency
            import nats  # type: ignore

            self._nats = await nats.connect(nats_url)
            log.info("event bus mirrored to NATS at %s", nats_url)
        except Exception as e:  # pragma: no cover - depends on infra
            log.warning("NATS unavailable (%s); staying in-process", e)

    def subscribe(self, pattern: str, handler: Handler) -> None:
        self._subs[pattern].append(handler)

    async def publish(self, topic: str, payload: dict[str, Any]) -> None:
        for pattern, handlers in list(self._subs.items()):
            if fnmatch.fnmatch(topic, pattern):
                for h in handlers:
                    t = asyncio.create_task(self._safe(h, topic, payload))
                    self._tasks.add(t)
                    t.add_done_callback(self._tasks.discard)
        if self._nats is not None:  # pragma: no cover
            try:
                await self._nats.publish(f"aria.{topic}", json.dumps(payload, default=str).encode())
            except Exception as e:
                log.warning("NATS publish failed: %s", e)

    @staticmethod
    async def _safe(h: Handler, topic: str, payload: dict) -> None:
        try:
            await h(topic, payload)
        except Exception:  # a broken consumer must never break the producer
            log.exception("event handler failed for %s", topic)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


bus = EventBus()
