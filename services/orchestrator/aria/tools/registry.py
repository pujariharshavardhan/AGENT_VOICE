"""Skill registry (§5.4): one catalogue. Each tool is a versioned manifest — schema, risk tier, required scopes,
cost and latency hints, idempotency, compensating action. The agent prompt, the UI and the policy rules are all
generated from it (P4: tools are data, not code). Adding a skill never means editing the agent."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from sqlalchemy import select

from ..db import SkillState, db

log = logging.getLogger("aria.registry")


@dataclass
class Manifest:
    name: str
    version: str
    server: str
    owner: str
    risk_tier: int
    scopes: list[str]
    input_schema: dict[str, Any]
    describe_for_model: str
    specialist: str = "conversation"
    idempotency: str = "natural"
    compensate: str | None = None
    latency_hint_ms: int = 100
    cost_hint: str = "low"
    confirm: str | None = None
    redact: list[str] = field(default_factory=list)
    returns: Any = None
    enabled_default: bool = True
    # Repeating an identical, already-successful call in one turn is redundant and is skipped by the turn loop.
    # None = default by tier (tier >= 1 deduplicated, tier 0 reads not).
    idempotent: bool | None = None
    validator: Draft202012Validator | None = None

    @property
    def reversible(self) -> bool:
        return self.risk_tier <= 1 or bool(self.compensate)

    def model_schema(self) -> dict[str, Any]:
        """OpenAI-compatible function schema — what the model sees (only for tools in scope this turn)."""
        return {"type": "function", "function": {"name": self.name.replace(".", "__"),
                                                 "description": f"{self.describe_for_model} (risk tier {self.risk_tier})",
                                                 "parameters": self.input_schema}}


class Registry:
    def __init__(self) -> None:
        self.skills: dict[str, Manifest] = {}

    def load(self, directory: Path) -> int:
        self.skills.clear()
        for f in sorted(directory.glob("*.yaml")):
            raw = yaml.safe_load(f.read_text(encoding="utf-8"))
            fields = {k: v for k, v in raw.items() if k in Manifest.__dataclass_fields__}
            m = Manifest(**fields)
            Draft202012Validator.check_schema(m.input_schema)
            m.validator = Draft202012Validator(m.input_schema)
            self.skills[m.name] = m
        with db() as s:
            known = {r.name for r in s.execute(select(SkillState)).scalars()}
            for m in self.skills.values():
                if m.name not in known:
                    s.add(SkillState(name=m.name, enabled=m.enabled_default))
        log.info("registry loaded %d skills", len(self.skills))
        return len(self.skills)

    def get(self, name: str) -> Manifest | None:
        return self.skills.get(name) or self.skills.get(name.replace("__", "."))

    def state(self, name: str) -> SkillState | None:
        with db() as s:
            return s.get(SkillState, name)

    def enabled(self) -> list[Manifest]:
        with db() as s:
            on = {r.name for r in s.execute(select(SkillState).where(SkillState.enabled.is_(True))).scalars()}
        return [m for m in self.skills.values() if m.name in on]

    def for_specialist(self, *specialists: str) -> list[Manifest]:
        return [m for m in self.skills.values() if m.specialist in specialists]

    def to_dict(self, m: Manifest) -> dict[str, Any]:
        st = self.state(m.name)
        return {"name": m.name, "version": m.version, "server": m.server, "owner": m.owner,
                "riskTier": m.risk_tier, "scopes": m.scopes, "description": m.describe_for_model,
                "enabled": st.enabled if st else m.enabled_default,
                "alwaysConfirm": st.always_confirm if st else False, "latencyHintMs": m.latency_hint_ms,
                "compensate": m.compensate, "idempotency": m.idempotency, "idempotent": m.idempotent,
                "specialist": m.specialist,
                "usage": {"calls": st.calls if st else 0, "failures": st.failures if st else 0},
                "inputSchema": m.input_schema, "reversible": m.reversible}


registry = Registry()
