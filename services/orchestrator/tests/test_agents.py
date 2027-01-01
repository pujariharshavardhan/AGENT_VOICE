"""Multi-agent layer: catalogue integrity, supervisor routing, prompt helpers."""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from aria.agents import registry
from aria.agents.prompt import agent_block, tools_for
from aria.agents.registry import (INTERNAL_TOOLS, PLANNED_TOOLS, CatalogError, get, known_skill_names, list_agents,
                                  load_catalog, to_public)
from aria.agents.router import TOOL_OWNERS, Routing, llm_route, route, route_with_llm


# ------------------------------------------------------------------------------------------------ catalogue
def test_catalog_has_exactly_100_unique_agents_in_10_domains():
    agents = list_agents()
    assert len(agents) == 100
    assert len({a.id for a in agents}) == 100
    domains = {a.domain for a in agents}
    assert len(domains) == 10
    for d in domains:
        assert sum(a.domain == d for a in agents) >= 5


def test_every_tool_is_known():
    allowed = known_skill_names() | INTERNAL_TOOLS | PLANNED_TOOLS
    for a in list_agents():
        assert set(a.tools) <= allowed, (a.id, set(a.tools) - allowed)


def test_agent_fields_are_well_formed():
    for a in list_agents():
        assert re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", a.id)
        assert 2 <= len(a.examples) <= 3 and a.keywords
        sentences = len(re.findall(r"[.!?](?:\s|$)", a.instructions))
        assert 3 <= sentences <= 8, (a.id, sentences)
        assert a.model_tier in {"T1", "T2"}


def test_required_agents_present():
    for aid in ["general-assistant", "companion", "researcher", "fact-checker", "news-briefer", "coder",
                "code-reviewer", "debugger", "data-analyst", "sql-helper", "devops-helper", "image-artist",
                "logo-designer", "prompt-engineer", "writer", "editor", "email-drafter", "translator", "tutor-math",
                "tutor-languages", "interview-coach", "travel-planner", "chef", "fitness-coach", "finance-explainer",
                "browser-operator", "social-media-operator", "desktop-operator", "meeting-prep",
                "calendar-assistant", "image-analyst"]:
        assert get(aid) is not None, aid
    for owner in TOOL_OWNERS.values():
        assert get(owner) is not None, owner


def test_acting_agents_state_confirmation_and_secret_rules():
    for a in list_agents():
        acts = a.domain == "computer" or {"mail.send", "browser.task"} & set(a.tools)
        if acts:
            low = a.instructions.lower()
            assert "confirmation" in low, a.id
            if a.domain == "computer" or "browser.task" in a.tools:
                assert "secure secret prompt" in low, a.id


def test_to_public_shape_omits_instructions():
    pub = to_public(get("chef"))
    assert set(pub) == {"id", "name", "icon", "domain", "description", "examples", "tools"}
    assert pub["id"] == "chef" and isinstance(pub["tools"], list)


def test_validation_rejects_unknown_tools_and_wrong_count():
    with pytest.raises(CatalogError, match="unknown tools"):
        load_catalog(allowed_tools={"web.answer"})
    with pytest.raises(CatalogError, match="expected 99"):
        load_catalog(expected_count=99)


def test_validation_rejects_duplicates(tmp_path):
    body = (registry.CATALOG_DIR / "utilities.yaml").read_text(encoding="utf-8")
    (tmp_path / "a.yaml").write_text(body, encoding="utf-8")
    (tmp_path / "b.yaml").write_text(body, encoding="utf-8")
    with pytest.raises(CatalogError, match="duplicate agent id"):
        load_catalog(tmp_path, expected_count=None)


# ------------------------------------------------------------------------------------------------ routing
CASES = [
    # (utterance, local plan tool, acceptable agents)
    ("write a python function to merge two sorted lists", None, {"coder"}),
    ("fix this error: TypeError: 'NoneType' object is not subscriptable", "web.answer", {"debugger"}),
    ("Traceback (most recent call last):\n  File \"app.py\", line 3\nKeyError: 'id'", None, {"debugger"}),
    ("draw a logo for my cafe", "image.generate", {"logo-designer", "image-artist"}),
    ("draw a logo for my cafe", None, {"logo-designer", "image-artist"}),
    ("generate an image of a dragon over a city", "image.generate", {"image-artist"}),
    ("who won the 2024 election in the US", "web.answer", {"researcher", "news-briefer"}),
    ("open my instagram", "chrome.open", {"social-media-operator", "browser-operator"}),
    ("open my instagram", None, {"social-media-operator", "browser-operator"}),
    ("translate this to Hindi", None, {"translator"}),
    ("plan a 3 day trip to Goa", "web.answer", {"travel-planner"}),
    ("hi how are you", None, {"companion", "general-assistant"}),
    ("what can I cook with eggs and spinach", None, {"chef"}),
    ("what's the weather in Delhi", "weather.current", {"weather-reporter"}),
    ("set a timer for 10 minutes", "timers.set", {"timekeeper"}),
    ("remind me to call mom at 6pm", "reminders.set", {"task-manager"}),
    ("draft an email to my manager asking for Friday off", None, {"email-drafter"}),
    ("what's on my calendar today", "calendar.read", {"calendar-assistant"}),
    ("open notepad", "apps.open", {"desktop-operator"}),
    ("play some lofi beats", "media.youtube", {"music-curator"}),
    ("what is 15% of 2340", None, {"calculator"}),
    ("convert 5 miles to km", None, {"unit-converter"}),
    ("tell me a joke about programmers", None, {"comedian"}),
    ("explain quantum entanglement like I'm five", None, {"explainer"}),
    ("give me a 20 minute home workout", None, {"fitness-coach"}),
    ("help me make a monthly budget on a 60k salary", None, {"budget-planner"}),
    ("how is the stock market doing today", None, {"market-watcher"}),
    ("write a SQL query to find the top 5 customers by revenue", None, {"sql-helper"}),
    ("write a Dockerfile for a FastAPI app", None, {"devops-helper"}),
    ("quiz me on world capitals", None, {"trivia-host"}),
    ("teach me basic spanish greetings", None, {"tutor-languages"}),
    ("solve 2x + 5 = 17 step by step", None, {"tutor-math"}),
    ("do a mock interview for a data analyst role", None, {"interview-coach"}),
    ("is it true that we only use 10% of our brains", None, {"fact-checker"}),
    ("dim the lights to 30 percent", None, {"smart-home"}),
    ("proofread this paragraph", None, {"editor"}),
    ("write a blog post about remote work burnout", None, {"writer"}),
    ("summarize this article https://example.com/post", "web.read", {"summarizer"}),
    ("who is satya nadella", "knowledge.entity", {"encyclopedia", "researcher"}),
    ("what are the symptoms of dehydration", "knowledge.entity", {"health-info"}),
    ("I'm anxious, help me calm down", None, {"mindfulness-guide"}),
    ("fill out this job application form for me", None, {"form-filler"}),
    ("go to amazon.in and find the cheapest usb-c hub", "chrome.open", {"shopping-assistant", "browser-operator"}),
    ("what does our SLA say about uptime", "documents.search", {"document-searcher"}),
    ("create a ticket for the login bug", None, {"ticket-triager"}),
    ("analyze this CSV of sales and find trends", None, {"data-analyst"}),
    ("how do I undo my last git commit", None, {"regex-shell-helper"}),
    ("let me know when the iphone 17 is announced", "watchers.create", {"automation-builder"}),
    ("review this:\n```python\ndef f(x): return x*2\n```", None, {"code-reviewer"}),
    ("tell me a bedtime story about a brave little fox", None, {"storyteller"}),
]


@pytest.mark.parametrize("text,plan_tool,expected", CASES, ids=[f"{i:02d}" for i in range(len(CASES))])
def test_routing_table(text, plan_tool, expected):
    r = route(text, explicit_agent=None, local_plan_tool=plan_tool, has_attachments={})
    assert r.agent_id in expected, (text, r)
    assert 0.0 < r.confidence <= 1.0 and r.reason


def test_mention_routes_and_is_stripped():
    r = route("@chef what can I cook with eggs")
    assert r.agent_id == "chef" and r.reason == "mention"
    assert r.text == "what can I cook with eggs"
    r = route("hey @Translator say good night in French")       # by display name, mid-sentence
    assert r.agent_id == "translator" and "@" not in r.text
    r = route("email me at bob@example.com")                     # not a mention
    assert r.reason != "mention"


def test_explicit_agent_wins():
    r = route("write a python function to merge two sorted lists", explicit_agent="chef")
    assert r == Routing("chef", "explicit", 1.0, None)
    assert route("@coder hi", explicit_agent="companion").agent_id == "companion"
    assert route("hello there", explicit_agent="no-such-agent").agent_id != "no-such-agent"


def test_attachments_and_default():
    assert route("what is this?", has_attachments={"images": 1}).agent_id == "image-analyst"
    assert route("make it look like a watercolour painting", has_attachments={"image": 1}).agent_id != "image-analyst"
    assert route("", has_attachments={}).agent_id == "general-assistant"
    assert route("hmm okay").agent_id == "general-assistant"


def test_routing_is_deterministic_and_fast():
    texts = [c[0] for c in CASES]
    first = [route(t) for t in texts]
    assert first == [route(t) for t in texts]
    t0 = time.perf_counter()
    for i in range(1000):
        route(texts[i % len(texts)], local_plan_tool=CASES[i % len(CASES)][1])
    assert time.perf_counter() - t0 < 1.0


def test_llm_route_hook_is_injectable_and_guarded():
    async def picks_chef(prompt: str) -> str:
        assert "chef:" in prompt or "Agents:" in prompt
        return "chef"

    async def garbage(prompt: str) -> str:
        return "I think the best one is definitely-not-real"

    async def boom(prompt: str) -> str:
        raise RuntimeError("provider down")

    r = asyncio.run(llm_route("something about food maybe", picks_chef))
    assert r.agent_id == "chef" and r.reason == "llm router"
    fb = route("hmm okay")
    assert asyncio.run(llm_route("hmm okay", garbage)) == fb
    assert asyncio.run(llm_route("hmm okay", boom)) == fb
    # high-confidence keyword routes never consult the model
    called = []

    async def spy(prompt: str) -> str:
        called.append(prompt)
        return "chef"

    r = asyncio.run(route_with_llm("translate this to Hindi", ask=spy))
    assert r.agent_id == "translator" and not called


# ------------------------------------------------------------------------------------------------ prompt
def test_agent_block_and_tools_for():
    chef = get("chef")
    block = agent_block(chef)
    assert block.startswith("## specialist: Chef (chef)") and chef.instructions.strip() in block
    enabled = ["timers.set", "web.answer", "knowledge.entity", "mail.send", "image.generate"]
    tools = tools_for(chef, enabled)
    assert tools[0] == "timers.set" and "web.answer" in tools and "knowledge.entity" in tools
    assert "mail.send" not in tools and "image.generate" not in tools
    ga = tools_for(get("general-assistant"), ["image__generate", "weather.current", "mail.send"])
    assert ga == ["image.generate", "weather.current"]
    # operators stay narrowly scoped (no implicit lookup tools)
    assert "web.answer" not in tools_for(get("desktop-operator"), ["web.answer", "apps.open"])
