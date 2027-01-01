# Backend QA report — orchestrator, no-LLM path

Date: 2026-11-28 · Scope: `services/orchestrator` (FastAPI, Python 3.12) · Provider under test: the built-in local
engine (`ARIA_LLM_PROVIDER=local`, no LLM key, since `.env` has none) with **live web on** and host actions off.
`aria/orchestration/turn.py` was not changed.

## How it was tested

| What | How | Result |
|---|---|---|
| All 37 skills | invoked directly through the real `ToolGateway` (policy gate, approvals, audit) with realistic args | every skill returns `ok`, `awaiting_approval` (tier ≥ 2, as designed) or a clear policy result. One real failure (`web.read` on a list page), fixed |
| All REST endpoints in `contracts/session-events.ts` | TestClient: every GET, and POST/PATCH/DELETE with valid and invalid bodies | all return the documented shapes. Unknown ids give 404 with a readable `detail`, bad bodies give 422, and `memory/forget` for another subject gives 403 |
| Utterance corpus | `scripts/qa/run_corpus.py` drives `scripts/qa/corpus.py` over the real session WebSocket, one session per chain; records agent, tools, args, reply, cards, latency; auto-judges tool / content / punctuation / error-tone | 184 turns in 20 areas, plus 14 extra follow-up turns added after the fixes |
| Unit + eval | `pytest` and `eval/run_eval.py` | 289 passed / 13 skipped (network); all release gates PASS, open-world routing 62/62 |

Raw per-turn records: `docs/qa/corpus-results-before.jsonl`, `docs/qa/corpus-results-after.jsonl`.

### Corpus and pass rates (same 184 turns, same judge)

| Area (agent domain) | Turns | Before | After |
|---|---|---|---|
| Small talk (conversation) | 20 | 13 | 20 |
| General knowledge (knowledge) | 28 | 18 | 25 |
| How-to (learning) | 6 | 5 | 5 |
| Maths (utilities) | 10 | 3 | 10 |
| Translation (utilities) | 4 | 0 | 4 |
| Definitions (learning) | 5 | 4 | 5 |
| Weather, Indian and world cities (utilities) | 12 | 5 | 12 |
| News (knowledge) | 7 | 0 | 7 |
| People, places and things with photos (knowledge) | 10 | 0 | 10 |
| Code requests and run-code (coding) | 6 | 5 | 6 |
| Browser, apps and media (computer) | 12 | 1 | 12 |
| Image generation (creative) | 4 | 0 | 4 |
| Timers, alarms and reminders (productivity) | 10 | 9 | 10 |
| Calendar and brief (productivity) | 5 | 5 | 5 |
| Email, approvals and bookings (productivity) | 7 | 5 (7*) | 7 |
| Memory (conversation) | 8 | 6 | 8 |
| Personalisation and room (wellbeing/computer) | 4 | 3 | 4 |
| Multi-turn follow-ups | 23 | 0 | 23 |
| Currency (finance) | 3 | 0 | 3 |
| **Total** | **184** | **82 (44.6%)** | **180 (97.8%)** |

\* The 2 email misses before were a limitation of the first harness: it missed approval follow-ups, which are
spoken on a separate turn id. Adjusted baseline: **84/184 (45.7%)**. 60 of the baseline failures came from a single bug,
the circuit-breaker cascade (B1). The extra follow-up chains added later (capital of France → "and Japan?", "and in
French?", "tell me more", "how tall is it?" → "what's the weather there?", a new command mid-chain) pass 14/14 on
review. The auto-judge marks 13/14 because one expectation was too loose.

**The 4 that still fail** all need real synthesis. The search engines serve bot-degraded results, and the answer is
not in any snippet or page that was read:

- "how far is the moon"
- "largest planet"
- "tallest building"
- "screenshot on Windows" (the answer is reasonable but misses Print Screen)

**Latency.** A search-backed answer took 9–14 s before and takes 1–4 s now; DuckDuckGo had been stalling 8.5 s on
every search. Across all web turns after the fixes, p50 is 1.4 s and p90 is 3.4 s.

## Bugs found and fixed

Most visible first. Every fix has a regression test in `services/orchestrator/tests/test_qa_backend.py`. The offline
tests fake the network with monkeypatch; the live ones are `@pytest.mark.network`.

| # | Bug (what a user heard) | Fix | Files |
|---|---|---|---|
| B1 | After three ordinary "not found" results, **every web tool was disabled for 30 s**: "I can't do that — local://web is unavailable right now." The breaker counted a `ToolError` (a correct answer) as a server failure and keyed every in-process tool under one server | The breaker now trips only on timeouts and crashes. It is keyed per tool for `local://` servers, so a YouTube outage no longer takes weather down. The message is spoken in plain language | `aria/tools/gateway.py` (`breaker_key`, `infra_fault`), `aria/orchestration/policy.py` (`tool_label`, rate-limit text) |
| B2 | Every web search **stalled 8.5 s** on DuckDuckGo before falling back to Bing | DDG gets a 2.5 s timeout and a 10 min back-off after a challenge or timeout | `aria/web/sources.py` `_search_results` |
| B3 | Extractive answers didn't lead with the answer. "Capital of Australia" opened with the ACT; "Who founded Microsoft" read a dictionary entry for *founded*; "Who painted the Mona Lisa" started "1498), and…" | New **Wikidata relation resolver**: answer-first, one sentence, races the web search. It covers capital, PM, president, CEO, founder, author, inventor, painter, director, population, height, birth date and place, age, spouse, parents, children, location, currency, language and founding date. Extractive path: best sentence first; supporting sentences must score ≥ 60% of the best; drops echoed questions, mid-sentence fragments, "Learn about…" meta-sentences, date-stamped snippets and pronoun-led leads; doesn't split on "c."/"Dr."/"Mt."; boosts numeric and "X is the largest…" sentences | `aria/web/facts.py` (new), `aria/web/sources.py` (`answer`, `_fact_result`, `_answer_from_search`), `aria/web/parsers.py` (`split_sentences`, `extract_sentences`) |
| B4 | Entity lookups picked the wrong page: "What is Python?" → Monty Python | `rank_titles` ranks the exact title first, then "<query> (qualifier)", and skips disambiguation pages | `aria/web/facts.py`, `aria/web/sources.py` `entity` |
| B5 | Follow-ups lost context: "and in Mumbai?", "what about tomorrow?", "tell me more", "how old is he?", "what about his wife?", "show me photos of it", "where is it?", "what's the weather there?", "and to euros?", "and on NASA?" all fell back to a generic web search | Working-memory refs: last tool and args, he / it / there, unread "more" sentences, last relation question and subject. Ellipsis re-runs the last tool with the new slot; conservative pronoun rewriting avoids idioms ("what time is it", "is it raining"); a new command mid-chain is left alone. Tools return a `ref` the local engine stores | `aria/cognition/providers/local.py` (`_followup`, `_coref`, `_remember`, `_apply_effects`), `aria/tools/servers/webtools.py` |
| B6 | Weather place parsing: "weather in new delhi tomorrow" → "I couldn't find a place called New Delhi Tomorrow"; "what's the weather like" → "What'S The" | Place cleaning strips time words; `day` offset supports tomorrow, weekdays and the weekend; default is the home city (memory "Based in X", else Bengaluru); landmarks fall back to Wikipedia coordinates ("At the Eiffel Tower…"). Phrasing: "24 degrees with clear skies"; "Is it raining in Chennai?" → "No, it isn't raining…"; "1 degree" | `local.py` `_weather_intent`, `weather_lead`; `sources.py` `weather`, `clean_place`, `_landmark_location`; `skills/weather.current.yaml` (+`day`) |
| B7 | Small talk was researched on the web: "good morning" → GIF sites; "what's your name" → the anime *Your Name*; "I'm feeling stressed" → a Beach Boys album; "nice to meet you" → a K-drama | `_small_talk` handles greetings (time-aware), thanks, farewells, compliments, identity, acknowledgements, apologies, presence checks, jokes and feelings, with short empathetic replies | `local.py` |
| B8 | "How do you say thank you in French?" → "Any time." (matched as thanks) | Translation is detected before small talk. New **`translate.text`** skill (MyMemory, keyless) with a card; the Translator agent owns it | `skills/translate.text.yaml` (new), `sources.py` `translate`, `webtools.py`, `agents/router.py`, `catalog/utilities.yaml`, `cognition/contract.py` |
| B9 | Maths in words went to web search: "What is 25 times 4?" → Times Square; "7 plus 8" → iPhone 8 Plus | `spoken_math`: times / plus / minus / divided by, powers, % of, square and cube roots, squared and cubed. Exact, instant, safe (AST evaluation only) | `local.py` |
| B10 | Router: the calculator keyword "what is" captured most what-is questions; "speed of light" → Smart Home (an operator agent with **no lookup tools**, so a connected LLM couldn't research it); "REST API" → Sleep Coach; a single description word ("world") → Timekeeper | Removed the generic calculator keywords. Research-planned turns never route to no-lookup (computer) agents and need ≥ 3.0 keyword evidence to leave the general assistant. Added "rest api" to Coder | `aria/agents/router.py`, `catalog/utilities.yaml`, `catalog/coding.yaml` |
| B11 | "show me a picture of Virat Kohli" → "I can't do that — arguments rejected: 'a' is too short" | Articles are not subjects; "picture of X" is stripped | `local.py` `_web_intent` |
| B12 | Relational "Who is the prime minister of India?" returned the *office's* Wikipedia page, not Modi | Relation questions (and superlatives, "X of Y") route to `web.answer` → Wikidata | `local.py` |
| B13 | "what's the meaning of the word nostalgia" → "That didn't work: I couldn't find a definition for the word nostalgia." | "the word / term" is stripped in the intent and in `define` | `local.py`, `sources.py` |
| B14 | "set an alarm for 7 am" → web search | Alarms become `reminders.set` ("Alarm set for 7 a.m. tomorrow.") | `local.py` |
| B15 | Non-human errors: "That didn't work: …", "internal error: KeyError", "web.answer rate limit reached", "timed out after 30s", "local://host is unavailable" | `human_failure` and blocked-message rewrites; gateway timeout and crash messages name the service in plain words | `local.py`, `gateway.py`, `policy.py` |
| B16 | `web.read` on a list-shaped page (Wikipedia disambiguation) → "couldn't find any readable text" | The reader falls back to substantive list items in the main content | `aria/web/parsers.py` `extract_reader` |
| B17 | The YouTube fallback **spoke a URL** aloud | Spoken text never carries URLs | `webtools.py` |
| B18 | Phrasing: "From memory: Manager is Kavya."; "Off mode is on."; "Done — I'll remind you Sunday at 6 p.m." (it was Saturday) | "Your manager is Kavya."; "Lights off."; "Done — I'll remind you to call mom tomorrow at 6 p.m."; "What's my name?"; "my name is / call me X" sets the nickname preference | `local.py` |
| B19 | Duplicated punctuation ("p.m..", "done,.", "end. .") | `tidy_spoken` final pass, keeping a real ellipsis | `local.py` |
| B20 | "Task exception was never retrieved" log noise from abandoned page reads; slow pages held up answers | Page reads have a 4 s budget, slow sites are skipped, and failures are retrieved | `sources.py` |

`eval/golden/open_world.jsonl` gained **37 routing cases** (ow-26 … ow-62) from this corpus: weather parsing and day,
relation questions, disambiguated entities, translation, definitions, world news, alarms, maths and small talk
(`TEXT`).

## Remaining limitations (honest)

- **Without an LLM key, open questions are only as good as extraction.** The no-LLM path answers well when the fact is
  in Wikidata or sits in one sentence of a snippet or page. It can't combine facts. "Largest planet", "tallest
  building", "how far is the moon" and most how-tos ("tie a tie") stay weak, because the search engines give automated
  clients degraded results: DuckDuckGo returns a 202 challenge and Bing returns no answer box. An LLM key in
  `services/orchestrator/.env` fixes this class; the LLM path is unchanged apart from better routing and tool scoping
  (B10).
- **Writing or explaining code, describing images and long-form writing need an LLM.** The local engine says so
  plainly and points to Settings. Running pasted code works (with confirmation).
- **Coreference is heuristic.** There is one person slot (no gender), so after "Barack Obama's wife is Michelle Obama",
  "he" means Michelle. "It" and "there" are only resolved in question shapes. With an LLM connected, the model uses the
  message history instead.
- **Wikidata answers can be dated or plural.** India's population is the latest Wikidata figure (2020). "Who invented
  the telephone" lists the three credited inventors.
- **Translation is spoken with the English Piper voice**, so non-Latin output (e.g. Hindi) will be mispronounced. The
  card shows the script. MyMemory is rate-limited for anonymous use.
- **Some agent labels are approximate** (e.g. Navigator for "how far is the moon from earth"). This doesn't change
  the no-LLM answer. With an LLM, those agents still keep lookup tools.
- **Some lowercase queries are echoed** in spoken lines ("Here are 12 pictures of taj mahal"). The intent regexes
  capture from the lowercased utterance; the golden set pins lowercase args.
- **The live server on :8000 still runs the old code** (`/readyz` reports 37 skills). A restart picks up these changes
  and the new `translate.text` skill (38).

## Re-running

```
cd services/orchestrator
PYTHONIOENCODING=utf-8 .venv/Scripts/python -m pytest -q -p no:cacheprovider          # offline suite
ARIA_NETWORK_TESTS=1 .venv/Scripts/python -m pytest -q -m network tests/test_qa_backend.py   # live checks
PYTHONIOENCODING=utf-8 .venv/Scripts/python scripts/qa/run_corpus.py out.jsonl [area,...]   # live corpus (~6 min)
cd ../.. && PYTHONIOENCODING=utf-8 services/orchestrator/.venv/Scripts/python eval/run_eval.py
```
