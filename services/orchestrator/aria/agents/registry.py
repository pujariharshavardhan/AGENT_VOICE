"""Agent catalogue (multi-agent layer). One hundred specialist agents, defined as data in ``catalog/*.yaml`` (one
file per domain) and validated here. Agents are personas + tool scopes, not code: the supervisor
(``router.route``) picks one per turn, ``prompt.agent_block`` renders its role into the system contract and
``prompt.tools_for`` narrows the tool set.

Validation is strict so a typo in a YAML file fails at start-up (and in the test suite), never mid-conversation:
unique kebab-case ids, exactly ``EXPECTED_COUNT`` agents, every tool known."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

CATALOG_DIR = Path(__file__).resolve().parent / "catalog"
SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"
EXPECTED_COUNT = 100
DEFAULT_AGENT = "general-assistant"

# Orchestrator-internal tools (see cognition/contract.py INTERNAL_TOOLS) — not skill manifests.
INTERNAL_TOOLS: frozenset[str] = frozenset({"tasks.start", "watchers.create", "brief.get"})
# Tools being added by other workstreams; agents may reference them before their manifests land.
PLANNED_TOOLS: frozenset[str] = frozenset({"code.run", "browser.task"})

_KEBAB = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_ICON = re.compile(r"^[A-Z][A-Za-z0-9]*$")      # lucide-react export name, e.g. "ChefHat"


class Agent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str = Field(min_length=2, max_length=40)
    icon: str
    domain: str
    description: str = Field(min_length=10, max_length=200)
    instructions: str = Field(min_length=150)
    tools: tuple[str, ...] = ()
    keywords: tuple[str, ...] = Field(min_length=1)
    examples: tuple[str, ...] = Field(min_length=2, max_length=3)
    model_tier: Literal["T1", "T2"] = "T1"
    voice_style: str = Field(min_length=3, max_length=80)

    @field_validator("id")
    @classmethod
    def _kebab(cls, v: str) -> str:
        if not _KEBAB.match(v):
            raise ValueError(f"agent id must be kebab-case: {v!r}")
        return v

    @field_validator("icon")
    @classmethod
    def _icon(cls, v: str) -> str:
        if not _ICON.match(v):
            raise ValueError(f"icon must be a lucide-react component name: {v!r}")
        return v

    @field_validator("keywords")
    @classmethod
    def _keywords(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(k.strip().lower() for k in v if k and k.strip())

    @field_validator("tools")
    @classmethod
    def _unique_tools(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate tool in agent tools")
        return v


class CatalogError(ValueError):
    pass


def known_skill_names(skills_dir: Path = SKILLS_DIR) -> set[str]:
    """Tool names declared by the skill manifests (``skills/*.yaml``)."""
    names: set[str] = set()
    for f in sorted(skills_dir.glob("*.yaml")):
        raw = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        if raw.get("name"):
            names.add(str(raw["name"]))
    return names


def default_allowed_tools() -> set[str]:
    return known_skill_names() | set(INTERNAL_TOOLS) | set(PLANNED_TOOLS)


class AgentCatalog:
    def __init__(self, agents: list[Agent], domains: dict[str, str]) -> None:
        self.agents: dict[str, Agent] = {a.id: a for a in agents}
        self.order: list[str] = [a.id for a in agents]
        self.domains = domains                      # domain id -> human label

    def list(self) -> list[Agent]:
        return [self.agents[i] for i in self.order]

    def get(self, agent_id: str) -> Agent | None:
        return self.agents.get(agent_id)

    def __len__(self) -> int:
        return len(self.agents)


def load_catalog(directory: Path = CATALOG_DIR, *, allowed_tools: Iterable[str] | None = None,
                 expected_count: int | None = EXPECTED_COUNT) -> AgentCatalog:
    allowed = set(allowed_tools) if allowed_tools is not None else default_allowed_tools()
    agents: list[Agent] = []
    domains: dict[str, str] = {}
    seen: dict[str, str] = {}
    errors: list[str] = []
    for f in sorted(directory.glob("*.yaml")):
        raw: dict[str, Any] = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        domain = raw.get("domain")
        if not domain:
            raise CatalogError(f"{f.name}: missing top-level 'domain'")
        domains[domain] = raw.get("label") or domain
        for entry in raw.get("agents") or []:
            entry = {"domain": domain, **entry}
            try:
                agent = Agent(**entry)
            except Exception as e:   # pydantic ValidationError, with file context
                raise CatalogError(f"{f.name}: agent {entry.get('id')!r}: {e}") from e
            if agent.domain != domain:
                errors.append(f"{f.name}: {agent.id} declares domain {agent.domain!r} in {domain!r} file")
            if agent.id in seen:
                errors.append(f"duplicate agent id {agent.id!r} in {f.name} and {seen[agent.id]}")
            seen[agent.id] = f.name
            unknown = [t for t in agent.tools if t not in allowed]
            if unknown:
                errors.append(f"{f.name}: {agent.id} references unknown tools {unknown}")
            agents.append(agent)
    if expected_count is not None and len(agents) != expected_count:
        errors.append(f"expected {expected_count} agents, found {len(agents)}")
    if agents and DEFAULT_AGENT not in seen:
        errors.append(f"default agent {DEFAULT_AGENT!r} missing")
    if errors:
        raise CatalogError("; ".join(errors))
    return AgentCatalog(agents, domains)


@lru_cache(maxsize=1)
def catalog() -> AgentCatalog:
    """The process-wide catalogue (loaded once)."""
    return load_catalog()


def list_agents() -> list[Agent]:
    return catalog().list()


def get(agent_id: str) -> Agent | None:
    return catalog().get(agent_id)


def default_agent() -> Agent:
    a = get(DEFAULT_AGENT)
    assert a is not None
    return a


def to_public(agent: Agent) -> dict[str, Any]:
    """Shape for ``GET /v1/agents`` (contracts/session-events.ts). Instructions stay server-side."""
    return {"id": agent.id, "name": agent.name, "icon": agent.icon, "domain": agent.domain,
            "description": agent.description, "examples": list(agent.examples), "tools": list(agent.tools)}


def referenced_planned_tools() -> set[str]:
    """Planned (not-yet-registered) tool names the catalogue currently references."""
    skills = known_skill_names()
    return {t for a in list_agents() for t in a.tools if t not in skills and t not in INTERNAL_TOOLS}
