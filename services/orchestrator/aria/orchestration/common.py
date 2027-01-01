"""Identity resolution and the emit helpers shared by the turn graph, approvals, tasks and watchers."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from ..db import HomeState, User, db, new_id
from ..perception.normalize import clause_chunks
from ..session.manager import LiveSession, sessions
from ..tools.servers.base import ToolContext

Emit = Callable[[dict[str, Any]], Awaitable[None]]


def load_user(user_id: str) -> User:
    with db() as s:
        u = s.get(User, user_id)
        if u is None:  # unknown speaker → stateless, low-privilege assistant (§3.7)
            u = User(id=user_id, name="Guest", groups=["all"], scopes=["documents:read", "home:control"])
    # personal ACL group: documents a user uploads are visible only to that user (detached copy, not persisted)
    personal = f"user:{u.id}"
    if personal not in (u.groups or []):
        u.groups = [*(u.groups or []), personal]
    return u


def contacts() -> dict[str, str]:
    with db() as s:
        st = s.get(HomeState, "contacts")
        return dict(st.value) if st else {}


def tool_ctx(user: User, session_id: str | None = None, turn_id: str | None = None,
             task_id: str | None = None) -> ToolContext:
    return ToolContext(user_id=user.id, user_name=user.name, user_email=user.email, groups=list(user.groups or []),
                       tz=user.timezone, session_id=session_id, turn_id=turn_id, task_id=task_id)


def session_emitter(sess: LiveSession, turn_id: str | None) -> Emit:
    async def emit(ev: dict[str, Any]) -> None:
        await sessions.emit(sess, ev, turn_id)
    return emit


def user_emitter(user_id: str, turn_id: str | None = None) -> Emit:
    async def emit(ev: dict[str, Any]) -> None:
        await sessions.broadcast_user(user_id, ev, turn_id)
    return emit


async def say(user_id: str, text: str, session_id: str | None = None) -> str:
    """AYRA-initiated message (approval follow-up, task report, proactive speech): a fresh turnId with no
    turn.start, streamed on clause boundaries so the client can start speaking immediately."""
    turn_id = new_id("t")
    targets = [sessions.get(session_id)] if session_id and sessions.get(session_id) else sessions.for_user(user_id)
    for sess in targets:
        if sess is None:
            continue
        for clause in clause_chunks(text):
            await sessions.emit(sess, {"t": "llm.token", "turnId": turn_id, "delta": clause + " "}, turn_id)
        await sessions.emit(sess, {"t": "llm.done", "turnId": turn_id, "text": text, "grounded": False}, turn_id)
    return turn_id
