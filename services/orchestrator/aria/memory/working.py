"""Working memory (§6.1): the current session — turns, references, scratch results, the active plan.
Loaded whole, never searched. Redis in production (so a rolling deploy or a device hand-off keeps the
conversation), in-process dict in dev. Expires after 30 minutes idle (§8.4)."""
from __future__ import annotations

import json
import time
from typing import Any

SESSION_TTL_S = 30 * 60
MAX_TURNS = 20


class InProcessWorkingMemory:
    def __init__(self) -> None:
        self._data: dict[str, tuple[float, dict]] = {}

    def get(self, session_id: str) -> dict[str, Any]:
        item = self._data.get(session_id)
        if not item or time.time() - item[0] > SESSION_TTL_S:
            return {"turns": [], "refs": {}, "scratch": {}, "plan": None}
        return item[1]

    def put(self, session_id: str, state: dict[str, Any]) -> None:
        state["turns"] = state.get("turns", [])[-MAX_TURNS:]
        self._data[session_id] = (time.time(), state)

    def drop(self, session_id: str) -> None:
        self._data.pop(session_id, None)

    def drop_subject(self, subject: str) -> int:
        doomed = [k for k, (_, v) in self._data.items() if v.get("subject") == subject]
        for k in doomed:
            self._data.pop(k, None)
        return len(doomed)


class RedisWorkingMemory:  # pragma: no cover - requires a Redis server
    def __init__(self, url: str) -> None:
        import redis  # type: ignore

        self.r = redis.Redis.from_url(url, decode_responses=True)

    def get(self, session_id: str) -> dict[str, Any]:
        raw = self.r.get(f"aria:wm:{session_id}")
        return json.loads(raw) if raw else {"turns": [], "refs": {}, "scratch": {}, "plan": None}

    def put(self, session_id: str, state: dict[str, Any]) -> None:
        state["turns"] = state.get("turns", [])[-MAX_TURNS:]
        self.r.set(f"aria:wm:{session_id}", json.dumps(state, default=str), ex=SESSION_TTL_S)
        if state.get("subject"):
            self.r.sadd(f"aria:wm:subject:{state['subject']}", session_id)

    def drop(self, session_id: str) -> None:
        self.r.delete(f"aria:wm:{session_id}")

    def drop_subject(self, subject: str) -> int:
        ids = self.r.smembers(f"aria:wm:subject:{subject}")
        for sid in ids:
            self.r.delete(f"aria:wm:{sid}")
        self.r.delete(f"aria:wm:subject:{subject}")
        return len(ids)


def make_working_memory(redis_url: str | None):
    if redis_url:
        try:
            wm = RedisWorkingMemory(redis_url)
            wm.r.ping()
            return wm
        except Exception:
            pass
    return InProcessWorkingMemory()
