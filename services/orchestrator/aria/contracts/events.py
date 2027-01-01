"""Python mirror of contracts/session-events.ts. Events are additive only (§8.2)."""
from __future__ import annotations

from typing import Literal

AgentState = Literal["idle", "listening", "thinking", "acting", "speaking", "attention"]

CORE_EVENT_TYPES = {
    "state", "asr.partial", "asr.final", "llm.token", "tool.start", "tool.end", "approval",
    "citation", "memory", "telemetry", "error",
}
EXT_EVENT_TYPES = {
    "turn.start", "ack", "llm.done", "turn.end", "approval.resolved", "context", "route", "security",
    "task", "proactive", "endpointing", "artefact", "brief", "card", "agent", "artifact", "secret.request", "secret.resolved", "ui",
    "ptt",
}
ALL_EVENT_TYPES = CORE_EVENT_TYPES | EXT_EVENT_TYPES
CLIENT_MESSAGE_TYPES = {"asr.partial", "asr.final", "interrupt", "metric", "ping"}

CONTRACT_VERSION = "1.4.0"


def validate_event(ev: dict) -> None:
    t = ev.get("t")
    if t not in ALL_EVENT_TYPES:
        raise ValueError(f"unknown event type {t!r} — add it to contracts/session-events.ts first")
