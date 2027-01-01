"""Cognition plane interface (§2.2 plane 4). Produces the next token, the next tool call or the next plan.
It has no side effects — it can only emit intentions, which orchestration decides whether to execute."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, AsyncIterator, Protocol


@dataclass
class ProposedCall:
    id: str
    name: str                      # registry name, e.g. "calendar.read"
    args: dict[str, Any]
    # provider-specific data that must travel back with this call on the next request (e.g. Gemini's
    # thought_signature in "extra_content" — without it the follow-up request is rejected)
    extra: dict[str, Any] | None = None


@dataclass
class ToolObservation:
    call_id: str
    name: str
    args: dict[str, Any]
    status: str                    # ok | failed | blocked | awaiting_approval
    summary: str
    data: Any = None
    approval_id: str | None = None
    risk_tier: int = 0


@dataclass
class GenContext:
    """Structured view of the turn. Remote models see it serialised into the system contract; the local engine
    reads it directly."""
    user_text: str
    user_id: str
    user_name: str
    now: datetime
    modality: str = "voice"
    tier: str = "T1"
    chunks: list[dict[str, Any]] = field(default_factory=list)
    memories: list[dict[str, Any]] = field(default_factory=list)
    procedural: list[str] = field(default_factory=list)
    profile: list[dict[str, Any]] = field(default_factory=list)      # durable facts about the speaker
    working: dict[str, Any] = field(default_factory=dict)
    tools_in_scope: list[str] = field(default_factory=list)
    observations: list[ToolObservation] = field(default_factory=list)
    quarantined: list[dict[str, Any]] = field(default_factory=list)
    restricted_matches: int = 0
    contacts: dict[str, str] = field(default_factory=dict)
    attachments: list[dict[str, Any]] = field(default_factory=list)   # {kind: image|document, name}
    # The specialist the user picked (sidebar / @mention). When set, the turn stays inside that agent's tools.
    agent: dict[str, Any] | None = None       # {id, name, description, tools}


@dataclass
class GenChunk:
    text: str = ""
    calls: list[ProposedCall] = field(default_factory=list)
    done: bool = False
    tokens_in: int = 0
    tokens_out: int = 0


class LLMProvider(Protocol):
    name: str

    def stream(self, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
               ctx: GenContext) -> AsyncIterator[GenChunk]: ...

    async def health(self) -> bool: ...


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)
