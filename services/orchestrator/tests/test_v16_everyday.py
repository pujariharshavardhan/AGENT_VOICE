"""v1.6 — everyday answers: countdowns, chat recap, recommendations, how-to steps, translation safety, news."""
from __future__ import annotations

from datetime import datetime

from aria.cognition.providers import everyday
from aria.web import howto, sources
from aria.web.parsers import relevant_results


def test_countdown_to_occasions_and_dates():
    now = datetime(2026, 11, 30, 10, 0)
    assert everyday.countdown("how many days until christmas", now).startswith("25 days until Christmas")
    assert "15 August 2027" in everyday.countdown("when is independence day", now)
    assert everyday.countdown("days till 1 january", now).startswith("32 days")
    assert everyday.countdown("how many days until my exam", now) is None


def test_chat_recap_and_recommendations():
    out = everyday.summarize_chat([{"user": "what's the weather", "assistant": "x"}, {"user": "play music", "assistant": "y"}])
    assert "2 things" in out and "play music" in out
    assert everyday.SUMMARY.match("summarize our conversation")
    rec = everyday.recommend("recommend a good book")
    assert rec.startswith("Here are three books") and rec.count("•") == 3
    assert everyday.recommend("suggest a movie").startswith("Here are three movies")
    assert everyday.recommend("recommend a restaurant") is None


def test_howto_topic_and_step_parsing():
    assert howto.howto_topic("how to make tea") == "make tea"
    assert howto.howto_topic("How do I tie a tie?") == "tie a tie"
    assert howto.howto_topic("who is the president") is None
    page = ('<title>How to Make Tea: Steeping</title>'
            '<div class="step"><b class="whb">Boil the water.</b> Use fresh water. [2] X Research source'
            '<script>if (WH.video) x()</script></div>'
            '<div class="step"><b class="whb">Steep the tea</b> for three to five minutes.</div>')
    title, steps = howto.parse_steps(page)
    assert title == "How to Make Tea"
    assert steps[0].startswith("Boil the water.") and "WH" not in steps[0] and "[2]" not in steps[0]
    assert steps[1] == "Steep the tea for three to five minutes."


def test_short_queries_need_every_word_to_match():
    results = [{"title": "Make — automation platform", "snippet": "Build workflows", "url": "https://make.com"},
               {"title": "How to make tea", "snippet": "Boil water and steep tea", "url": "https://x.org/tea"}]
    assert [r["url"] for r in relevant_results(results, "make tea")] == ["https://x.org/tea"]


def test_translation_script_check():
    assert sources._script_ok("शुभ रात्रि", "hi")
    assert not sources._script_ok("gecen xeyre ezizim", "hi")      # MyMemory junk for "good night"
    assert sources._script_ok("Bonne nuit", "fr")
    assert sources.PHRASEBOOK["good night"]["hi"] == "शुभ रात्रि"


def test_news_filters_landing_pages():
    assert sources._NOT_HEADLINE.search("NDTV Live TV, Live English News Channel")
    assert not sources._NOT_HEADLINE.search("Parliament passes the delimitation bill")


def test_local_engine_routes_everyday_requests(convo):
    assert "until Christmas" in convo.say("how many days until christmas")["reply"]
    assert convo.say("recommend a good book")["reply"].startswith("Here are three books")
    r = convo.say("summarize our conversation")
    assert "recommend a good book" in r["reply"]
    r = convo.say("best places to visit in kerala")
    assert "web.answer" in r["tools"]
