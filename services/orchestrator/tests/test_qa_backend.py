"""Regression tests for the backend QA pass (docs/qa/backend-report.md). Offline: every network call is faked with
monkeypatch. Live checks are at the bottom, marked `network` and skipped unless ARIA_NETWORK_TESTS=1."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime

import pytest

from aria.cognition.providers.base import GenContext, ToolObservation
from aria.cognition.providers.local import LocalEngine, human_failure, spoken_math, tidy_spoken, weather_lead
from aria.web import facts, parsers, sources
from aria.web.http import WebError

ENG = LocalEngine()
NOW = datetime(2026, 11, 28, 19, 10)          # a Saturday evening


def ctx(text: str, working: dict | None = None, profile: list | None = None) -> GenContext:
    return GenContext(user_text=text, user_id="u_harsha", user_name="Harsha", now=NOW,
                      contacts={"priya": "priya.n@simax.example"}, working=working if working is not None else {},
                      profile=profile or [])


def plan(text: str, working: dict | None = None, **kw):
    kind, payload = ENG.plan(ctx(text, working, **kw))
    if kind == "calls":
        return payload[0].name, payload[0].args
    return "text", payload


# ------------------------------------------------------------------------------------------------ small talk
@pytest.mark.parametrize("utt", ["good morning", "good night", "how's it going", "you're awesome", "what's your name",
                                 "nice to meet you", "bye", "ok", "sorry", "hey there", "I'm feeling a bit stressed today",
                                 "thank you so much, that was helpful", "thanks", "are you there"])
def test_small_talk_is_answered_warmly_without_tools(utt):
    kind, reply = plan(utt)
    assert kind == "text", (utt, kind, reply)
    assert reply and "Tell me a bit more" not in reply


def test_greeting_echoes_time_of_day_and_name():
    assert plan("good morning")[1].startswith("Good morning, Harsha")
    assert "AYRA" in plan("what's your name")[1]


def test_thanks_inside_a_translation_request_is_not_a_thank_you():
    assert plan("How do you say thank you in French?") == ("translate.text", {"text": "thank you", "to": "French"})


# ------------------------------------------------------------------------------------------------ translation
@pytest.mark.parametrize("utt,text,lang", [("Translate hello to Hindi", "hello", "Hindi"),
                                           ("translate good morning into Spanish", "good morning", "Spanish"),
                                           ("What is water in Hindi", "water", "Hindi"),
                                           ("how would I say where is the station in German", "where is the station", "German")])
def test_translation_intents(utt, text, lang):
    tool, args = plan(utt)
    assert tool == "translate.text" and args["text"].lower() == text and args["to"] == lang


async def test_translate_source_uses_mymemory(monkeypatch):
    async def fake_get_json(url, **kw):
        assert "mymemory" in url and kw["params"]["langpair"] == "en|hi"
        return {"responseData": {"translatedText": "नमस्ते"}, "responseStatus": 200}
    monkeypatch.setattr(sources, "get_json", fake_get_json)
    r = await sources.translate("hello", "Hindi")
    assert r["spoken"] == "In Hindi, “hello” is “नमस्ते”."
    assert r["card"]["kind"] == "definition" and r["card"]["meanings"][0]["definitions"] == ["नमस्ते"]


# ------------------------------------------------------------------------------------------------ maths
@pytest.mark.parametrize("utt,answer", [("What is 25 times 4?", "100"), ("what's 12 * 12", "144"),
                                        ("What is 15% of 200?", "30"), ("what is 2 to the power of 10", "1,024"),
                                        ("What is the square root of 144?", "12"), ("what is 7 plus 8", "15"),
                                        ("100 divided by 7", "14.2857"), ("what's 1000 minus 1", "999"),
                                        ("calculate 1500 / 3", "500"), ("what is 3.5 + 2.25", "5.75")])
def test_spoken_math(utt, answer):
    kind, reply = plan(utt)
    assert kind == "text" and answer in reply, reply


@pytest.mark.parametrize("utt", ["1 usd to inr", "set a timer for 5 minutes", "call 555 1234", "what is python"])
def test_spoken_math_ignores_non_maths(utt):
    assert spoken_math(utt.lower()) is None


# ------------------------------------------------------------------------------------------------ routing fixes
def test_weather_place_parsing_strips_time_words():
    assert plan("weather in new delhi tomorrow") == ("weather.current", {"place": "New Delhi", "day": 1})
    assert plan("how hot is it in Jaipur today") == ("weather.current", {"place": "Jaipur"})
    assert plan("Will it rain in Kolkata tomorrow?") == ("weather.current", {"place": "Kolkata", "day": 1})
    tool, args = plan("weather forecast for New York this weekend")
    assert tool == "weather.current" and args["place"] == "New York" and args.get("day", 0) == 0   # Saturday → today
    assert plan("what's the weather like") == ("weather.current", {"place": "Bengaluru"})
    assert plan("what's the weather like", profile=[{"content": "Based in Pune", "kind": "semantic", "attrs": {}}]) \
        == ("weather.current", {"place": "Pune"})


def test_not_weather():
    assert plan("I'm so hot today")[0] != "weather.current"


def test_alarm_becomes_a_reminder():
    tool, args = plan("set an alarm for 7 am")
    assert tool == "reminders.set" and args["text"] == "Alarm" and args["at"].endswith("07:00")


def test_relation_questions_go_to_research_not_profile():
    assert plan("Who is the prime minister of India?")[0] == "web.answer"
    assert plan("Who is the CEO of Tesla?")[0] == "web.answer"
    assert plan("What is the boiling point of water?")[0] == "web.answer"
    assert plan("What is the largest planet in the solar system?")[0] == "web.answer"
    assert plan("Who is Narendra Modi?") == ("knowledge.entity", {"query": "narendra modi"})


def test_show_me_a_picture_of_x_is_not_parsed_as_a():
    assert plan("show me a picture of Virat Kohli") == ("knowledge.entity", {"query": "virat kohli", "show_card": True})


def test_definition_strips_the_word():
    assert plan("what's the meaning of the word nostalgia") == ("dictionary.define", {"word": "nostalgia"})


def test_world_news_and_explain():
    assert plan("What's happening in the world")[0] == "news.search"
    assert plan("explain what a REST API is") == ("knowledge.entity", {"query": "rest api"})


def test_identity_and_nickname():
    kind, reply = plan("call me boss")
    assert kind == "text" and "Boss" in reply
    c = ctx("call me boss")
    ENG.plan(c)
    assert c.working["_effects"]["nickname"] == "Boss"
    assert plan("What's my name?")[1] == "You're Harsha."
    prof = [{"content": "Manager is Kavya", "kind": "semantic", "attrs": {}}]
    assert plan("Who is my manager?", profile=prof)[1] == "Your manager is Kavya."


# ------------------------------------------------------------------------------------------------ follow-ups
def refs(**kw):
    return {"refs": kw}


def test_followup_and_in_city_after_weather():
    wm = refs(last={"tool": "weather.current", "args": {"place": "Bengaluru"}}, there="Bengaluru")
    assert plan("and in Mumbai?", wm) == ("weather.current", {"place": "Mumbai"})
    wm = refs(last={"tool": "weather.current", "args": {"place": "Mumbai"}}, there="Mumbai")
    assert plan("what about tomorrow?", wm) == ("weather.current", {"place": "Mumbai", "day": 1})


def test_followup_pronouns():
    wm = refs(last={"tool": "knowledge.entity", "args": {"query": "narendra modi"}}, he="Narendra Modi")
    assert plan("how old is he?", wm) == ("web.answer", {"question": "how old is Narendra Modi"})
    wm = refs(last={"tool": "knowledge.entity", "args": {"query": "barack obama"}}, he="Barack Obama")
    assert plan("what about his wife?", wm) == ("web.answer", {"question": "what about Barack Obama's wife"})
    wm = refs(last={"tool": "web.answer", "args": {}}, he="Elon Musk")
    assert plan("show me his photo", wm) == ("knowledge.entity", {"query": "elon musk", "show_card": True})
    wm = refs(last={"tool": "knowledge.entity", "args": {"query": "taj mahal"}}, it="Taj Mahal", there="Taj Mahal")
    assert plan("show me photos of it", wm) == ("images.search", {"query": "taj mahal"})
    assert plan("where is it?", wm) == ("web.answer", {"question": "where is Taj Mahal"})
    wm = refs(last={"tool": "knowledge.entity", "args": {"query": "paris"}}, it="Paris", there="Paris")
    assert plan("what's the weather there?", wm) == ("weather.current", {"place": "Paris"})


def test_followup_ellipsis_for_other_tools():
    assert plan("and on NASA?", refs(last={"tool": "news.search", "args": {"query": "isro"}})) == \
        ("news.search", {"query": "NASA"})
    assert plan("and ephemeral?", refs(last={"tool": "dictionary.define", "args": {"word": "serendipity"}})) == \
        ("dictionary.define", {"word": "ephemeral"})
    assert plan("and to euros?", refs(last={"tool": "currency.convert", "args": {"amount": 100.0, "from": "USD",
                                                                                 "to": "INR"}})) == \
        ("currency.convert", {"amount": 100.0, "from": "USD", "to": "EUR"})
    wm = refs(last={"tool": "web.answer", "args": {}}, question="What is the capital of France?", subject_phrase="france")
    assert plan("and Japan?", wm) == ("web.answer", {"question": "What is the capital of Japan?"})


def test_followup_does_not_hijack_new_commands_or_idioms():
    wm = refs(last={"tool": "weather.current", "args": {"place": "Mumbai"}}, it="Taj Mahal", there="Mumbai")
    assert plan("and set a timer for 5 minutes", wm)[0] == "timers.set"
    assert plan("what time is it", wm)[0] == "time.now"
    assert plan("is there a meeting tomorrow", wm)[0] == "calendar.read"


def test_tell_me_more_reads_on_and_advances():
    wm = refs(last={"tool": "knowledge.entity", "args": {"query": "x"}}, it="X", more=["One.", "Two.", "Three.", "Four."])
    c = ctx("tell me more", wm)
    kind, text = ENG.plan(c)
    assert kind == "text" and text == "One. Two. Three."
    ENG._apply_effects(c)
    assert c.working["refs"]["more"] == ["Four."]


def test_compose_remembers_refs_for_the_next_turn():
    c = ctx("Who is the CEO of Tesla?")
    c.observations = [ToolObservation(call_id="c1", name="web.answer", args={"question": "Who is the CEO of Tesla?"},
                                      status="ok", summary="", data={
                                          "spoken": "The CEO of Tesla, Inc. is Elon Musk.",
                                          "ref": {"title": "Elon Musk", "kind": "person", "more": [],
                                                  "subject": "Tesla, Inc.", "subjectKind": "thing"}})]
    assert ENG.compose(c) == "The CEO of Tesla, Inc. is Elon Musk."
    r = c.working["refs"]
    assert r["he"] == "Elon Musk" and r["it"] == "Tesla, Inc." and r["subject_phrase"] == "Tesla"
    assert r["last"]["tool"] == "web.answer"


# ------------------------------------------------------------------------------------------------ phrasing
def test_tidy_spoken_removes_duplicated_punctuation():
    assert tidy_spoken("Done at 8 p.m.. Okay ,then.") == "Done at 8 p.m. Okay,then."
    assert tidy_spoken("All set!. Next. .") == "All set! Next."
    assert tidy_spoken("Wait...") == "Wait..."


def test_failures_are_human():
    assert human_failure("weather.current", "I couldn't find a place called Atlantis.") == \
        "I couldn't find a place called Atlantis."
    assert "switched off on this computer" in human_failure("apps.open", "host actions are switched off on this deployment")
    assert human_failure("mail.discard_draft", "draft not found").startswith("I couldn't find that draft")
    assert not human_failure("x.y", "internal error: KeyError").startswith("That didn't work:")


def test_weather_answers_the_rain_question_first():
    d = {"spoken": "In Chennai it's 26 degrees with clear skies, feeling like 28.",
         "card": {"place": "Chennai", "current": {"condition": "Clear sky"}}}
    assert weather_lead("Is it raining in Chennai?", d).startswith("No, it isn't raining in Chennai right now. It's 26")


def test_sky_phrase_and_clean_place():
    assert sources.sky_phrase("Clear sky") == "clear skies"
    assert sources.clean_place("New Delhi tomorrow") == "New Delhi"
    assert sources.clean_place("new york this weekend") == "new york"


def test_split_sentences_keeps_abbreviations_together():
    s = parsers.split_sentences("It was painted c. 1503 by Leonardo. It hangs in the Louvre.")
    assert s == ["It was painted c. 1503 by Leonardo.", "It hangs in the Louvre."]


def test_extract_sentences_drops_echoed_questions_and_leads_with_best():
    text = ("What is the Capital of France? Many tourists visit every summer for the food. "
            "Paris is the capital of France and its largest city. France is in Europe.")
    out = parsers.extract_sentences(text, "What is the capital of France?", 3, best_first=True)
    assert out[0].startswith("Paris is the capital of France")
    assert not any(x.endswith("?") for x in out)


def test_reader_falls_back_to_list_items_on_list_pages():
    html = ("<html><body><main><p>Jarvis may refer to:</p><ul>"
            "<li>J.A.R.V.I.S., the fictional AI assistant in the Iron Man films</li>"
            "<li>Jarvis Cocker (born 1963), English musician and lead singer of Pulp</li>"
            "<li>Jarvis Island, an uninhabited coral island in the South Pacific</li></ul></main></body></html>")
    rv = parsers.extract_reader(html, "https://en.wikipedia.org/wiki/Jarvis")
    assert len(rv["paragraphs"]) >= 3 and "Jarvis Island" in " ".join(rv["paragraphs"])


# ------------------------------------------------------------------------------------------------ facts resolver
def test_facts_parse():
    assert facts.parse("What is the capital of Australia?")[0].key == "capital"
    assert facts.parse("Who is the CEO of Tesla?")[1] == "Tesla"
    assert facts.parse("what about Barack Obama's wife")[2] == {"role": "wife"}
    assert facts.parse("how old is Narendra Modi")[0].key == "age"
    assert facts.parse("who is my manager") is None
    assert facts.parse("where is my phone") is None
    assert facts.parse("how old is he") is None


def test_rank_titles_prefers_the_exact_or_qualified_title():
    hits = [{"title": "Monty Python"}, {"title": "Python (programming language)"}, {"title": "Ball python"}]
    assert facts.rank_titles(hits, "Python")[0]["title"] == "Python (programming language)"
    hits = [{"title": "Freddie Mercury"}, {"title": "Mercury (planet)"}]
    assert facts.rank_titles(hits, "mercury")[0]["title"] == "Mercury (planet)"


def _fake_wikimedia(monkeypatch, pages, claims, labels):
    async def fake_get_json(url, **kw):
        p = kw.get("params") or {}
        if "wikipedia.org/w/api.php" in url:
            return {"query": {"pages": {str(i): {"index": i, "title": t, "pageprops": {"wikibase_item": q}}
                                        for i, (t, q) in enumerate(pages)}}}
        if p.get("action") == "wbgetclaims":
            return {"claims": {p["property"]: claims.get((p["entity"], p["property"]), [])}}
        if p.get("action") == "wbgetentities":
            return {"entities": {i: {"labels": {"en": {"value": labels[i]}},
                                     "sitelinks": {"enwiki": {"title": labels[i]}}} for i in p["ids"].split("|")}}
        raise AssertionError(url)
    monkeypatch.setattr(facts, "get_json", fake_get_json)


def _item(qid, rank="normal", ended=False):
    c = {"rank": rank, "mainsnak": {"datavalue": {"type": "wikibase-entityid", "value": {"id": qid}}}}
    if ended:
        c["qualifiers"] = {"P582": [{}]}
    return c


async def test_relation_answer_leads_with_the_answer(monkeypatch):
    _fake_wikimedia(monkeypatch, [("Australia", "Q408")],
                    {("Q408", "P36"): [_item("Q3141", ended=True), _item("Q3114", rank="preferred")]},
                    {"Q3114": "Canberra", "Q3141": "Melbourne"})
    r = await facts.relation_answer("What is the capital of Australia?")
    assert r["spoken"] == "The capital of Australia is Canberra."
    assert r["answerEntity"]["title"] == "Canberra"


async def test_relation_answer_age(monkeypatch):
    born = {"rank": "normal", "mainsnak": {"datavalue": {"type": "time", "value": {"time": "+1950-09-17T00:00:00Z",
                                                                                  "precision": 11}}}}
    _fake_wikimedia(monkeypatch, [("Narendra Modi", "Q1058")], {("Q1058", "P569"): [born]}, {})
    from datetime import date
    r = await facts.relation_answer("how old is Narendra Modi", today=date(2026, 11, 28))
    assert r["spoken"] == "Narendra Modi is 76 years old — born on 17 September 1950."


async def test_answer_prefers_facts_and_falls_back_to_search(monkeypatch):
    async def fake_rel(q, today=None):
        return {"spoken": "The capital of Australia is Canberra.", "sources": [{"title": "W", "url": "u"}],
                "relation": "capital", "subject": {"title": "Australia", "qid": "Q408", "kind": "place"},
                "answerEntity": None}

    async def boom(*a, **k):
        raise WebError("no search in tests")
    monkeypatch.setattr(sources, "relation_answer", fake_rel)
    monkeypatch.setattr(sources, "_search_results", boom)
    r = await sources.answer("What is the capital of Australia?")
    assert r["spoken"].startswith("The capital of Australia is Canberra")
    assert r["ref"]["subject"] == "Australia"


async def test_weather_day_offset_and_phrasing(monkeypatch):
    async def fake_get_json(url, **kw):
        if "geocoding" in url:
            assert kw["params"]["name"] == "New Delhi"
            return {"results": [{"name": "New Delhi", "country": "India", "latitude": 28.6, "longitude": 77.2}]}
        return {"current": {"temperature_2m": 24.2, "apparent_temperature": 25, "relative_humidity_2m": 40,
                            "wind_speed_10m": 5, "weather_code": 0},
                "daily": {"time": [f"2026-11-{28 + i}" for i in range(2)] + ["2026-12-01", "2026-12-02", "2026-12-03"],
                          "temperature_2m_max": [28, 27, 26, 25, 24], "temperature_2m_min": [12, 11, 10, 9, 8],
                          "weather_code": [0, 61, 2, 3, 0], "precipitation_probability_max": [0, 70, 10, 5, 0]}}
    monkeypatch.setattr(sources, "get_json", fake_get_json)
    r = await sources.weather("new delhi tomorrow", day=1)
    assert r["spoken"] == "Tomorrow in New Delhi: light rain, with a high of 27 and a low of 11 degrees. Chance of rain: 70 percent."
    r = await sources.weather("New Delhi")
    assert r["spoken"].startswith("In New Delhi it's 24 degrees with clear skies")


async def test_weather_falls_back_to_wikipedia_coordinates_for_landmarks(monkeypatch):
    async def fake_get_json(url, **kw):
        if "geocoding" in url:
            return {"results": []}
        if "wikipedia.org/w/api.php" in url:
            return {"query": {"pages": {"1": {"index": 1, "title": "Eiffel Tower",
                                              "coordinates": [{"lat": 48.858, "lon": 2.294}]}}}}
        assert kw["params"]["latitude"] == 48.858
        return {"current": {"temperature_2m": 7, "apparent_temperature": 4, "relative_humidity_2m": 80,
                            "wind_speed_10m": 9, "weather_code": 51}, "daily": {}}
    monkeypatch.setattr(sources, "get_json", fake_get_json)
    r = await sources.weather("Eiffel Tower")
    assert r["spoken"].startswith("At Eiffel Tower it's 7 degrees with light drizzle")


def test_followup_translation_to_another_language():
    wm = refs(last={"tool": "translate.text", "args": {"text": "hello", "to": "Hindi"}})
    assert plan("and in French?", wm) == ("translate.text", {"text": "hello", "to": "French"})


async def test_define_strips_the_word(monkeypatch):
    seen = {}

    async def fake_get_json(url, **kw):
        seen["url"] = url
        return [{"word": "nostalgia", "meanings": [{"partOfSpeech": "noun", "definitions": [{"definition": "A longing."}]}]}]
    monkeypatch.setattr(sources, "get_json", fake_get_json)
    r = await sources.define("the word nostalgia")
    assert seen["url"].endswith("/nostalgia") and r["spoken"] == "Nostalgia, noun: A longing."


# ------------------------------------------------------------------------------------------------ gateway
async def test_tool_errors_do_not_trip_the_circuit_breaker(client, monkeypatch):
    from aria.orchestration.common import load_user, tool_ctx
    from aria.tools.gateway import breaker_key, gateway
    from aria.tools.registry import registry
    from aria.tools.servers import webtools
    monkeypatch.setenv("ARIA_WEB_OFFLINE", "0")

    async def not_found(place, day=0):
        raise WebError(f"I couldn't find a place called {place}.")
    monkeypatch.setattr(webtools.web, "weather", not_found)
    user = load_user("u_harsha")
    evs = []

    async def emit(e):
        evs.append(e)
    m = registry.get("weather.current")
    gateway.breaker.failures.clear()
    gateway.breaker.opened_at.clear()
    for _ in range(4):
        out = await gateway.invoke("weather.current", {"place": "Atlantis"}, tool_ctx(user, "s_t", "t_t"),
                                   user_scopes=list(user.scopes or []), emit=emit)
        assert out.status == "failed" and "Atlantis" in out.summary
    assert not gateway.breaker.is_open(breaker_key(m))
    assert breaker_key(m) == "local://web#weather.current"


def test_rate_limit_message_is_human():
    from aria.orchestration.policy import tool_label
    assert tool_label("web.answer") == "web research"


# ------------------------------------------------------------------------------------------------ end to end
def test_followup_end_to_end_over_the_session(convo, monkeypatch):
    """Two turns over the real session contract: the second ("and in Mumbai?") reuses the first's tool."""
    from aria.tools.servers import webtools
    monkeypatch.setenv("ARIA_WEB_OFFLINE", "0")

    async def fake_weather(place, day=0):
        return {"card": {"kind": "weather", "place": place, "current": {"tempC": 30, "feelsC": 31, "condition": "Clear sky",
                                                                         "windKph": 5, "humidity": 50, "icon": "sun"},
                         "daily": []},
                "spoken": f"In {place} it's 30 degrees with clear skies, feeling like 31.", "sources": [],
                "ref": {"title": place, "kind": "place", "day": day}}
    monkeypatch.setattr(webtools.web, "weather", fake_weather)
    r1 = convo.say("What's the weather in Bengaluru?")
    assert r1["tools"] == ["weather.current"] and "Bengaluru" in r1["reply"]
    r2 = convo.say("and in Mumbai?")
    assert r2["tools"] == ["weather.current"] and "Mumbai" in r2["reply"]
    starts = [e for e in r2["events"] if e["t"] == "tool.start"]
    assert starts[0]["args"]["place"] == "Mumbai"
    r3 = convo.say("good morning")
    assert r3["tools"] == [] and r3["reply"].startswith("Good morning")


def test_call_me_sets_the_nickname_end_to_end(client):
    from tests.conftest import Conversation
    c = Conversation(client)
    try:
        r = c.say("call me Captain")
        assert "Captain" in r["reply"]
        assert client.get("/v1/me/preferences").json()["nickname"] == "Captain"
    finally:
        client.patch("/v1/me/preferences", json={"nickname": ""})
        c.close()


# ------------------------------------------------------------------------------------------------ live (opt-in)
network = pytest.mark.skipif(os.environ.get("ARIA_NETWORK_TESTS") != "1",
                             reason="live network test; set ARIA_NETWORK_TESTS=1")


@pytest.mark.network
@network
async def test_live_relation_answers():
    r = await facts.relation_answer("What is the capital of Australia?")
    assert r and r["spoken"].startswith("The capital of Australia is Canberra")
    r = await facts.relation_answer("who is Barack Obama's wife")
    assert r and "Michelle Obama" in r["spoken"]


@pytest.mark.network
@network
async def test_live_translate_and_weather_tomorrow():
    r = await sources.translate("thank you", "French")
    assert "merci" in r["spoken"].lower()
    r = await sources.weather("new delhi tomorrow", day=1)
    assert r["spoken"].startswith("Tomorrow in New Delhi")


@pytest.mark.network
@network
async def test_live_entity_disambiguation():
    r = await sources.entity("Python")
    assert "programming" in r["card"]["title"].lower() + r["card"].get("subtitle", "").lower()
