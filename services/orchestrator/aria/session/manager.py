"""Session lifecycle and the per-session event stream (§8.2, §8.4).

Connection → Session → Turn → Task. A session survives several connections: events are kept in a bounded
replay log so a reconnecting client resyncs from its last `seq` (GET /v1/sessions/{id}/events?after=seq)."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..contracts.events import validate_event
from ..db import SessionRow, db, iso, new_id, utcnow
from ..events.bus import bus

log = logging.getLogger("aria.session")
REPLAY = 2000


@dataclass
class LiveSession:
    id: str
    user_id: str
    surface: str
    seq: int = 0
    log: deque = field(default_factory=lambda: deque(maxlen=REPLAY))
    queues: set[asyncio.Queue] = field(default_factory=set)
    state: str = "idle"
    active_turn: str | None = None
    cancel: asyncio.Event | None = None          # set on barge-in
    current_task: asyncio.Task | None = None
    endpointing_hint: str = "default"
    in_flight_tools: int = 0
    last_partial: str = ""
    pending_metrics: dict = field(default_factory=dict)
    prefetch_text: str = ""                      # speculative retrieval on partials (§2.3 step 4)
    prefetch_job: Any = None   # client first-audio arriving before the turn row
    voice_tone: str = ""                         # tone hint for the next spoken turn (front-end estimate)
    voice_bridge: str = ""                       # what the front model already said aloud for the next turn
    from_live: bool = False                      # the current turn was asked by the live voice front end
    current_text: str = ""
    last_agent_id: str | None = None             # follow-up edits stay with the agent that built the thing
    last_active: float = field(default_factory=time.monotonic)   # last event emitted (idle detection)
    summarised_at: float = 0.0                   # monotonic time of the last session summary (0 = never)


def _idle_after_s() -> float:
    """Seconds with no connected client before a session counts as idle and gets summarised (0 disables).
    Off in the unit-test environment unless configured explicitly."""
    from ..config import get_settings
    s = get_settings()
    val = getattr(s, "session_summary_idle_s", None)
    if val is None:
        return 0.0 if getattr(s, "env", "dev") == "test" else 300.0
    try:
        return max(0.0, float(val))
    except (TypeError, ValueError):
        return 0.0


class SessionManager:
    def __init__(self) -> None:
        self.sessions: dict[str, LiveSession] = {}
        self._idle_timers: dict[str, asyncio.TimerHandle] = {}
        self._idle_jobs: set[asyncio.Task] = set()     # strong refs: an unreferenced task can be collected mid-run

    def open(self, user_id: str, surface: str = "web") -> LiveSession:
        sid = new_id("s")
        with db() as s:
            s.add(SessionRow(id=sid, user_id=user_id, surface=surface))
        sess = LiveSession(id=sid, user_id=user_id, surface=surface)
        self.sessions[sid] = sess
        return sess

    def get(self, sid: str) -> LiveSession | None:
        sess = self.sessions.get(sid)
        if sess is None:  # resume a session the process forgot (restart): state lives in the stores
            with db() as s:
                row = s.get(SessionRow, sid)
                if row:
                    sess = LiveSession(id=row.id, user_id=row.user_id, surface=row.surface)
                    self.sessions[sid] = sess
        return sess

    def for_user(self, user_id: str) -> list[LiveSession]:
        return [s for s in self.sessions.values() if s.user_id == user_id]

    async def emit(self, sess: LiveSession, event: dict[str, Any], turn_id: str | None = None) -> dict:
        validate_event(event)
        sess.seq += 1
        sess.last_active = time.monotonic()
        env = {"sessionId": sess.id, "turnId": turn_id if turn_id is not None else sess.active_turn,
               "seq": sess.seq, "ts": iso(utcnow()), **event}
        if event["t"] == "state":
            sess.state = event["state"]
        sess.log.append(env)
        for q in list(sess.queues):
            try:
                q.put_nowait(env)
            except asyncio.QueueFull:  # slow consumer: it will resync by seq
                pass
        await bus.publish(f"session.{event['t']}", {"userId": sess.user_id, **env})
        return env

    async def state(self, sess: LiveSession, state: str) -> None:
        if sess.state != state:
            await self.emit(sess, {"t": "state", "state": state})

    async def broadcast_user(self, user_id: str, event: dict, turn_id: str | None = None) -> None:
        for sess in self.for_user(user_id):
            await self.emit(sess, event, turn_id)

    def subscribe(self, sess: LiveSession) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        sess.queues.add(q)
        return q

    def unsubscribe(self, sess: LiveSession, q: asyncio.Queue) -> None:
        sess.queues.discard(q)
        if not sess.queues:
            self._arm_idle(sess)

    # ------------------------------------------------------------------ close / idle → session summary
    def _arm_idle(self, sess: LiveSession) -> None:
        """The last client left: if nobody comes back within the idle window, summarise the session."""
        delay = _idle_after_s()
        if delay <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        old = self._idle_timers.pop(sess.id, None)
        if old:
            old.cancel()

        def fire() -> None:
            self._idle_timers.pop(sess.id, None)
            if sess.queues or time.monotonic() - sess.last_active < delay * 0.9:
                return                               # someone reconnected or the session is busy again
            job = loop.create_task(self.on_idle(sess))
            self._idle_jobs.add(job)
            job.add_done_callback(self._idle_jobs.discard)

        self._idle_timers[sess.id] = loop.call_later(delay, fire)

    async def on_idle(self, sess: LiveSession) -> Any:
        """Session went idle: flush the model extractor's window and write/refresh the session summary."""
        return await self._summarise(sess)

    async def close(self, sid: str) -> Any:
        """Session ended: summarise it, then drop the in-process state (the record stays in the stores)."""
        sess = self.sessions.get(sid)
        if sess is None:
            return None
        timer = self._idle_timers.pop(sid, None)
        if timer:
            timer.cancel()
        try:
            return await self._summarise(sess)
        finally:
            self.sessions.pop(sid, None)

    async def _summarise(self, sess: LiveSession) -> Any:
        if sess.summarised_at and sess.summarised_at >= sess.last_active:
            return None                              # nothing happened since the last summary
        try:
            from .. import preferences
            if not preferences.get(sess.user_id).get("saveMemories", True):
                return None                          # the user turned memory off: no summaries either
            from ..memory.writer import writer
            try:
                await writer.flush_session(sess.id, sess.user_id)
            except Exception:
                log.warning("memory window flush failed for %s", sess.id, exc_info=True)
            m = await writer.summarise_session(sess)
            sess.summarised_at = time.monotonic()
            return m
        except Exception:
            log.warning("session summary failed for %s", sess.id, exc_info=True)
            return None

    def replay(self, sess: LiveSession, after: int) -> list[dict]:
        return [e for e in sess.log if e["seq"] > after]


sessions = SessionManager()
