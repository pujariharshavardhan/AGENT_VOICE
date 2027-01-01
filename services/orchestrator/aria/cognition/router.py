"""T0 router (§4.1 'How the router decides'). Scores each turn on four axes — reasoning steps implied, tools likely
needed, context size required, and risk tier of the probable action — then picks a tier, with three overrides:
an explicit user request ("think carefully"), a retry after a failed T1 attempt, and a hard budget ceiling.
The decision, its features and its outcome are logged on every turn: router quality is tuned with data.

Design rule 3: the fast path is sacred. Classification is local rules, well under a millisecond."""
from __future__ import annotations

import re
from dataclasses import dataclass

STEP_MARKERS = re.compile(r"\b(and then|then|after that|and (put|post|send|email|share|create|book)|, and)\b", re.I)
TOOL_VERBS = re.compile(r"\b(check|find|pull|search|look up|send|post|email|book|create|delete|remind|set|open|"
                        r"summari[sz]e|analy[sz]e|compare|query|draft)\b", re.I)
RISK2 = re.compile(r"\b(send|post|email|book|create|share|publish)\b", re.I)
RISK3 = re.compile(r"\b(delete|remove permanently|pay|transfer|grant|revoke|wipe)\b", re.I)
DEEP = re.compile(r"\b(think (carefully|hard)|in depth|thorough|analy[sz]e|recurring|trend|root cause|compare|"
                  r"top \w+ (issues|reasons))\b", re.I)
TRIVIAL = re.compile(r"^(hi|hello|hey|thanks|thank you|yes|no|ok|okay|stop|cancel|undo)\b", re.I)


@dataclass
class Route:
    tier: str
    reason: str
    features: dict[str, float]
    ack: str | None = None


ACKS = ["Right — on it.", "Let me check that.", "One moment.", "Got it — working on that now."]


def route(text: str, *, retry: bool = False, budget_exhausted: bool = False) -> Route:
    t = text.strip()
    steps = 1 + len(STEP_MARKERS.findall(t))
    tools = len(TOOL_VERBS.findall(t))
    ctx_size = min(len(t) / 400, 1.0)
    risk = 3 if RISK3.search(t) else 2 if RISK2.search(t) else 0
    features = {"steps": float(steps), "tools": float(tools), "context": round(ctx_size, 2), "risk": float(risk)}
    if budget_exhausted:
        return Route("T1", "budget ceiling — held at fast tier", features)
    if TRIVIAL.match(t) and len(t) < 30:
        return Route("T0", "trivial turn — reflex tier", features)
    if retry:
        return Route("T2", "retry after a failed T1 attempt", features, ack=ACKS[1])
    if DEEP.search(t) or steps >= 2 and tools >= 2:
        return Route("T2", "multi-step planning / analysis", features, ack=ACKS[0])
    if tools >= 3 or ctx_size > 0.6:
        return Route("T2", "several tools or long context", features, ack=ACKS[1])
    return Route("T1", "conversational — fast tier", features)
