"""Without a working AI key the built-in engine must not look things up on the web for jokes or writing, and must
never turn mis-heard speech into an image or a search."""
from __future__ import annotations

import pytest

from aria.cognition.providers.local import LocalEngine

E = LocalEngine.__new__(LocalEngine)


@pytest.mark.parametrize("text", ["tell me a joke", "Tell me a joke please", "say something funny", "make me laugh"])
def test_jokes_are_built_in(convo, text):
    r = convo.say(text)
    assert not r["tools"], r["tools"]
    assert r["reply"] in E.JOKES


@pytest.mark.parametrize("text", ["write a poem about rain", "write me a short story", "compose a letter to my manager",
                                  "write a birthday wish for my friend"])
def test_writing_needs_ai_not_wikipedia(convo, text):
    r = convo.say(text)
    assert not r["tools"], r["tools"]
    assert "AI" in r["reply"]


def test_junk_speech_never_becomes_an_image():
    assert not E._meaningful("image. So, our recording any, yeah, image")
    assert E._meaningful("a red car in the rain")
    web = E._web_intent("generate an image of yeah so", "generate an image of yeah so")
    assert web is None or web[0] != "image.generate"
    web = E._web_intent("generate an image of a red car in the rain", "generate an image of a red car in the rain")
    assert web and web[0] == "image.generate"


@pytest.mark.parametrize("text", ["what do you think about my plan?", "should I buy a new phone?", "how are you?"])
def test_opinions_are_not_web_lookups(convo, text):
    r = convo.say(text)
    assert "web.answer" not in r["tools"] and "knowledge.entity" not in r["tools"], r["tools"]


def _all_agent_ids():
    from pathlib import Path

    import yaml
    ids = []
    for f in sorted((Path(__file__).resolve().parent.parent / "aria" / "agents" / "catalog").glob("*.yaml")):
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        ids += [a["id"] for a in data.get("agents", [])]
    return ids


AGENT_IDS = _all_agent_ids()
LOOKUPS = {"web.answer", "web.search", "knowledge.entity", "documents.search", "news.search", "images.search"}


def test_catalog_has_all_agents():
    assert len(AGENT_IDS) >= 100


@pytest.mark.parametrize("agent", AGENT_IDS)
def test_every_agent_creates_instead_of_fetching(convo, agent):
    r = convo.say("write a short poem about rain", agent=agent)
    assert not (set(r["tools"]) & LOOKUPS), (agent, r["tools"])
    r = convo.say("give me a plan to learn guitar", agent=agent)
    assert not (set(r["tools"]) & LOOKUPS), (agent, r["tools"])


@pytest.mark.parametrize("agent", AGENT_IDS)
def test_every_agent_does_what_was_asked(convo, agent):
    r = convo.say("open microsoft word", agent=agent)
    assert r["tools"][:1] == ["apps.open"], (agent, r["tools"])


def test_contract_puts_create_first_after_specialist():
    from aria.cognition import contract
    assert "never fetched" in contract.CREATE_FIRST
    assert "## create, don't fetch" in open(contract.__file__, encoding="utf-8").read()
