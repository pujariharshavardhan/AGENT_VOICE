"""Multi-agent layer: a data-defined catalogue of 100 specialists, a deterministic supervisor and prompt helpers."""
from .prompt import agent_block, tools_for
from .registry import (DEFAULT_AGENT, Agent, CatalogError, default_agent, get, list_agents, load_catalog,
                       to_public)
from .router import Routing, llm_route, route, route_with_llm

__all__ = ["Agent", "CatalogError", "DEFAULT_AGENT", "Routing", "agent_block", "default_agent", "get",
           "list_agents", "llm_route", "load_catalog", "route", "route_with_llm", "to_public", "tools_for"]
