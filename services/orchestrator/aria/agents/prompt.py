"""Render an agent into the system contract and scope its tools for the turn."""
from __future__ import annotations

from typing import Iterable

from .registry import DEFAULT_AGENT, Agent

# Lookup tools every non-acting agent keeps, so any specialist can still check a fact.
LOOKUP_TOOLS: tuple[str, ...] = ("web.answer", "web.search", "knowledge.entity", "compute.run")
# The general assistant additionally keeps the open-world core (mirrors cognition.contract.CORE_TOOLS).
GENERAL_CORE: tuple[str, ...] = ("web.answer", "web.search", "knowledge.entity", "compute.run", "image.generate", "weather.current",
                                 "news.search", "chrome.open", "media.youtube", "time.now", "documents.search",
                                 "calendar.read")
_NO_LOOKUP_DOMAINS = frozenset({"computer"})     # operators stay narrowly scoped


def agent_block(agent: Agent) -> str:
    """The ``## specialist`` block for the system contract. Byte-stable per agent (prefix-cache friendly)."""
    return (f"## specialist: {agent.name} ({agent.id})\n{agent.instructions.strip()}\n"
            f"Spoken style: {agent.voice_style}.")


def _canon(name: str) -> str:
    return name.replace("__", ".")


def tools_for(agent: Agent, enabled_tool_names: Iterable[str]) -> list[str]:
    """Agent tools ∩ enabled, in the agent's order, plus lookup tools (and the full core for the general agent)."""
    enabled = {_canon(n) for n in enabled_tool_names}
    out: list[str] = []
    extra: tuple[str, ...] = ()
    if agent.id == DEFAULT_AGENT:
        extra = GENERAL_CORE
    elif agent.domain not in _NO_LOOKUP_DOMAINS:
        extra = LOOKUP_TOOLS
    for t in (*agent.tools, *extra):
        if t in enabled and t not in out:
            out.append(t)
    return out
