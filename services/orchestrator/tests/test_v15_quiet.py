"""v1.4.1 — answers stay in the chat: no unrequested page/web cards, clarify unclear "open …", "new chat" is a UI
action, code requests in any language are recognised."""
from __future__ import annotations


def test_unclear_open_asks_instead_of_searching(convo):
    r = convo.say("Open the chart")
    assert not r["tools"] and "What should I open" in r["reply"]


def test_new_chat_is_a_ui_action(convo):
    r = convo.say("open a new chat")
    assert any(e["t"] == "ui" and e["action"] == "new_chat" for e in r["events"])
    assert "web.answer" not in r["tools"]


def test_rust_code_request_is_recognised(convo):
    r = convo.say("write hello world in rust")
    assert not r["tools"] and "AI key" in r["reply"]


def test_research_answer_shows_no_page_cards(monkeypatch, convo):
    from aria.tools.servers import webtools

    async def answer(question):
        return {"cards": [{"kind": "page", "title": "Canberra", "url": "https://en.wikipedia.org/wiki/Canberra",
                           "site": "en.wikipedia.org", "summary": "s", "paragraphs": []},
                          {"kind": "web", "query": question, "results": []}],
                "spoken": "The capital of Australia is Canberra.",
                "sources": [{"title": "Canberra", "url": "https://en.wikipedia.org/wiki/Canberra"}]}

    monkeypatch.setenv("ARIA_WEB_OFFLINE", "0")
    monkeypatch.setattr(webtools.web, "answer", answer)
    r = convo.say("Why is the sky blue?")
    assert "web.answer" in r["tools"] and not r["of"]("card")          # quiet: no page/web cards
    assert r["of"]("citation")                                          # small source chips instead


def test_explicit_photo_request_still_shows_profile(monkeypatch, convo):
    from aria.tools.servers import webtools

    async def entity(query):
        return {"card": {"kind": "entity", "title": "X", "description": "d", "image": "i", "facts": [],
                         "source": {"title": "W", "url": "https://w"}}, "spoken": "X is a person.", "sources": []}

    monkeypatch.setenv("ARIA_WEB_OFFLINE", "0")
    monkeypatch.setattr(webtools.web, "entity", entity)
    assert convo.say("Who is Narendra Modi? Show his photo")["of"]("card")
    assert not convo.say("Explain quantum computing simply")["of"]("card")


def test_statement_is_not_searched(convo):
    r = convo.say("my laptop fan sounds weird today")
    assert "web.answer" not in r["tools"] and "web.search" not in r["tools"]


def test_chosen_image_agent_generates_instead_of_searching(convo):
    r = convo.say("a red fox in snowy mountains at sunrise", agent="image-artist")
    assert r["tools"] == ["image.generate"]


def test_chosen_news_agent_uses_news(convo):
    r = convo.say("cricket", agent="news-briefer")
    assert r["tools"] and r["tools"][0] == "news.search"
