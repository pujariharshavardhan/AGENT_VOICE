"""Secret broker (contract v1.4: `secret.request` / `secret.resolved`, `POST /v1/secrets/{requestId}`).

The browser agent asks for a secret (password, one-time code, username) by label; the user types it into the
secure prompt on their surface; the value goes straight to the driver for ONE fill and is then zeroed.

Invariants:
- The value is never returned to the agent/planner/model, never put in steps, cards, tool results, traces, logs or
  memory. Only the driver's `fill_secret` calls `take()`.
- Requests expire after 2 minutes. Cancel and expiry both resolve the waiter and emit `secret.resolved`.
- Only the user who owns the request may answer it.
- Audit records say only "secret provided for <site>".
"""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from ..db import new_id

log = logging.getLogger("aria.browser.secrets")

TTL_SECONDS = 120
UserEmit = Callable[[str, dict[str, Any]], Awaitable[None]]   # (user_id, event) -> None


class SecretError(Exception):
    pass


class SecretNotFound(SecretError):
    pass


class SecretForbidden(SecretError):
    pass


class SecretExpired(SecretError):
    pass


@dataclass(repr=False)
class _Pending:
    id: str
    user_id: str
    label: str
    purpose: str
    site: str | None
    expires_at: datetime
    loop: asyncio.AbstractEventLoop
    done: asyncio.Event
    status: str | None = None               # provided | cancelled | expired
    value: bytearray | None = field(default=None)

    def __repr__(self) -> str:              # never print the value
        return f"<SecretRequest {self.id} site={self.site} status={self.status}>"

    def wipe(self) -> None:
        if self.value is not None:
            for i in range(len(self.value)):
                self.value[i] = 0
            self.value = None


async def _default_emit(user_id: str, event: dict[str, Any]) -> None:
    from ..orchestration.common import user_emitter
    await user_emitter(user_id)(event)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class SecretBroker:
    def __init__(self) -> None:
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()
        self._emit: UserEmit = _default_emit

    def set_emitter(self, fn: UserEmit | None) -> None:
        """Override how secret events reach the user (default: broadcast to all of the user's live sessions)."""
        self._emit = fn or _default_emit

    async def _send(self, user_id: str, event: dict[str, Any]) -> None:
        try:
            await self._emit(user_id, event)
        except Exception as e:  # pragma: no cover - a dead socket must not break the flow
            log.warning("secret event %s not delivered: %s", event.get("t"), type(e).__name__)

    async def request_secret(self, user_id: str, label: str, purpose: str, site: str | None = None,
                             ttl_s: float = TTL_SECONDS) -> str:
        rid = new_id("sec")
        p = _Pending(id=rid, user_id=user_id, label=label[:120], purpose=purpose[:240], site=site,
                     expires_at=datetime.now(timezone.utc) + timedelta(seconds=ttl_s),
                     loop=asyncio.get_running_loop(), done=asyncio.Event())
        with self._lock:
            self._pending[rid] = p
        ev: dict[str, Any] = {"t": "secret.request", "requestId": rid, "label": p.label, "purpose": p.purpose,
                              "expiresAt": _iso(p.expires_at)}
        if site:
            ev["site"] = site
        await self._send(user_id, ev)
        return rid

    def info(self, request_id: str) -> dict[str, Any] | None:
        p = self._pending.get(request_id)
        if p is None:
            return None
        return {"requestId": p.id, "userId": p.user_id, "label": p.label, "site": p.site, "status": p.status,
                "expiresAt": _iso(p.expires_at)}

    async def wait(self, request_id: str) -> str:
        """Wait until the user answers, cancels, or the request expires. Returns the status (never the value)."""
        p = self._pending.get(request_id)
        if p is None:
            return "expired"
        remaining = (p.expires_at - datetime.now(timezone.utc)).total_seconds()
        try:
            await asyncio.wait_for(p.done.wait(), timeout=max(remaining, 0.01))
        except asyncio.TimeoutError:
            pass
        with self._lock:
            expired = p.status is None                         # nobody answered in time
            if expired:
                p.status = "expired"
        if expired:
            self.discard(request_id)
            await self._send(p.user_id, {"t": "secret.resolved", "requestId": request_id, "status": "expired"})
        return p.status

    async def resolve(self, request_id: str, user_id: str, value: str | None = None, cancel: bool = False) -> str:
        """Called by POST /v1/secrets/{id}. Raises SecretNotFound / SecretForbidden / SecretExpired."""
        with self._lock:
            p = self._pending.get(request_id)
            if p is None:
                raise SecretNotFound(request_id)
            if p.user_id != user_id:
                raise SecretForbidden(request_id)
            if p.status is not None:
                raise SecretExpired(request_id)
            if datetime.now(timezone.utc) >= p.expires_at:
                p.status = "expired"
            elif cancel or not value:
                p.status = "cancelled"
            else:
                p.value = bytearray(value.encode("utf-8"))
                p.status = "provided"
            status = p.status
            if status != "provided":
                self._pending.pop(request_id, None)
                p.wipe()
        try:
            p.loop.call_soon_threadsafe(p.done.set)
        except RuntimeError:          # the waiting loop is gone; nobody is waiting any more
            pass
        await self._send(user_id, {"t": "secret.resolved", "requestId": request_id, "status": status})
        if status == "expired":
            raise SecretExpired(request_id)
        return status

    def take(self, request_id: str) -> bytearray | None:
        """Single use, driver only: pop the value. The caller must zero the buffer after filling."""
        with self._lock:
            p = self._pending.pop(request_id, None)
        if p is None or p.status != "provided" or p.value is None:
            return None
        buf, p.value = p.value, None
        return buf

    def discard(self, request_id: str) -> None:
        with self._lock:
            p = self._pending.pop(request_id, None)
        if p is not None:
            p.wipe()

    def site_of(self, request_id: str) -> str | None:
        p = self._pending.get(request_id)
        return p.site if p else None


broker = SecretBroker()
