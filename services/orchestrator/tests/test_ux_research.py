"""research_web pipeline: staged PLAN → INVESTIGATE → REVIEW → WRITE → VERIFY with a fake model and a fake web.
No network, no real LLM."""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from aria.orchestration import research as R

PAGES = {
    "https://a.example/solar": {
        "title": "Solar power basics",
        "text": "Solar panels convert sunlight into electricity. In 2023 solar supplied about 5.5% of global "
                "electricity. The “efficiency” of modern panels is often 20–22 percent.",
    },
    "https://b.example/wind": {
        "title": "Wind energy report",
        "text": "Wind turbines generated roughly 7.8% of the world's electricity in 2023. Offshore capacity grew fast.",
    },
}


def run(coro):
    return asyncio.run(coro)


class FakeWeb:
    def __init__(self) -> None:
        self.fetches: list[str] = []
        self.searches: list[str] = []

    async def search(self, q: str) -> list[dict[str, Any]]:
        self.searches.append(q)
        return [{"title": p["title"], "url": u, "snippet": p["text"][:60]} for u, p in PAGES.items()]

    async def fetch(self, url: str) -> dict[str, Any]:
        self.fetches.append(url)
        if url not in PAGES:
            raise RuntimeError("404")
        return {"url": url, **PAGES[url]}


class FakeLLM:
    """Routes on the system prompt: a scripted research run."""

    def __init__(self, *, gaps: list[str] | None = None, report: str | None = None, bad_quote: bool = False) -> None:
        self.gaps = gaps if gaps is not None else ["How do costs compare?"]
        self.report = report
        self.bad_quote = bad_quote
        self.calls: list[str] = []
        self.loops: dict[str, int] = {}
        self.seen_user: list[str] = []

    async def __call__(self, system: str, messages: list[dict[str, Any]]) -> str:
        for m in messages:
            if m["role"] == "user":
                self.seen_user.append(m["content"])
        if system.startswith("You plan"):
            self.calls.append("plan")
            return 'Sure!\n```json\n{"subquestions": ["How much power does solar supply?", "How much does wind supply?", "How much does solar supply?"]}\n```'
        if system.startswith("You review"):
            self.calls.append("review")
            return json.dumps({"gaps": self.gaps})
        if system.startswith("You write"):
            self.calls.append("write")
            return self.report or ("Renewables are growing [1]. Solar gave about 5.5% [2] and wind about 7.8% [7]. "
                                   "This sentence has no citation at all and should be flagged.\n\n"
                                   "## References\n1. junk")
        self.calls.append("investigate")
        key = messages[0]["content"]
        step = self.loops.get(key, 0)
        self.loops[key] = step + 1
        wind = "wind" in key.split("Sub-question:", 1)[-1].lower()
        url = "https://b.example/wind" if wind else "https://a.example/solar"
        quote = ("Wind turbines generated roughly 7.8% of the world's electricity in 2023." if wind else
                 "The \"efficiency\" of modern panels is often 20-22 percent.")
        if self.bad_quote and not wind:
            quote = "Solar panels are made of cheese and moonlight."
        script = [
            {"action": "search", "query": "x"},
            {"action": "read", "url": url},
            {"action": "record_finding", "source_url": url, "claim": "A claim.", "quote": quote},
            {"action": "done"},
        ]
        return json.dumps(script[min(step, len(script) - 1)])


def engine_kwargs(web: FakeWeb, llm, tmp_path, saved: list | None = None, events: list | None = None):
    async def persist(rs):
        if saved is not None:
            saved.append(json.loads(json.dumps(rs)))

    async def emit(ev):
        if events is not None:
            events.append(ev)

    return dict(llm=llm, search=web.search, fetch=web.fetch, persist=persist, emit=emit, pages_dir=tmp_path)


# ---------------------------------------------------------------------------------------------- quote verification

def test_quote_normalisation_unicode_and_whitespace():
    page = "The “efficiency” of modern panels is\n  often 20–22 percent."
    assert R.quote_in_text('the "efficiency" of modern panels is often 20-22 percent.', page)
    assert R.quote_in_text("Ｔhe “efficiency”", page)   # fullwidth T folds under NFKC
    assert not R.quote_in_text("efficiency of ancient panels", page)
    assert not R.quote_in_text("", page)
    assert R.normalize_text("‘a’ — b") == "'a' - b"


def test_record_finding_pass_fail_and_fetch_on_demand(tmp_path):
    web = FakeWeb()
    eng = R.ResearchEngine(goal="g", rstate={}, llm=FakeLLM(), search=web.search, fetch=web.fetch,
                           emit=_noop, persist=_noop, cache=R.PageCache(tmp_path), budget=R.Budget())
    sq = {"q": "q", "status": "running", "findings": []}
    # never read before → fetched by record_finding itself
    ok = run(eng.record_finding(sq, "https://b.example/wind", "wind share",
                                "Wind turbines generated roughly 7.8%   of the world’s electricity"))
    assert ok["verified"] is True and web.fetches == ["https://b.example/wind"]
    bad = run(eng.record_finding(sq, "https://b.example/wind", "made up", "Wind is powered by unicorns entirely."))
    assert bad["verified"] is False and "warning" in bad
    assert web.fetches == ["https://b.example/wind"]           # cached: no second fetch
    assert eng.st["sources"]["1"]["url"] == "https://b.example/wind" and eng.st["sources"]["1"]["text_hash"]
    # unreachable page: kept, but unverified
    miss = run(eng.record_finding(sq, "https://nowhere.example/x", "c", "some quote that cannot be checked"))
    assert miss["verified"] is False
    assert [f["verified"] for f in sq["findings"]] == [True, False, False]
    # page text is cached on disk for resume
    assert any(p.suffix == ".txt" for p in tmp_path.iterdir())


async def _noop(*_a, **_k):
    return None


# ---------------------------------------------------------------------------------------------- citations

def test_renumber_citations_removes_invalid_and_orders_by_first_use():
    md = "Alpha [3]. Beta [1, 9] and [3][3]. Gamma [9]. Delta [2;1]."
    out, mapping = R.renumber_citations(md, {1, 2, 3})
    assert mapping == {3: 1, 1: 2, 2: 3}
    assert out == "Alpha [1]. Beta [2] and [1]. Gamma. Delta [2][3]."


def test_strip_model_sources_and_uncited():
    md = "Intro sentence that is long enough [1].\n\n## References\n1. x"
    assert R.strip_model_sources(md) == "Intro sentence that is long enough [1]."
    flagged = R.uncited_sentences("# Heading here\n\nCited sentence is right here [1]. Uncited sentence is right "
                                  "here without marker.\n\n```\ncode line without a citation at all\n```")
    assert flagged == ["Uncited sentence is right here without marker."]


def test_extract_json_tolerates_prose():
    assert R.extract_json('ok {"a": [1, {"b": "}"}]} trailing') == {"a": [1, {"b": "}"}]}
    with pytest.raises(ValueError):
        R.extract_json("no json here")


# ---------------------------------------------------------------------------------------------- full pipeline

def test_full_pipeline_plan_to_verify(tmp_path):
    web, llm, events, saved = FakeWeb(), FakeLLM(), [], []
    res = run(R.run_research({"id": "task_t1", "goal": "Compare solar and wind share", "state": {}},
                             **engine_kwargs(web, llm, tmp_path, saved, events)))
    assert llm.calls[0] == "plan" and "review" in llm.calls and llm.calls[-1] == "write"
    assert {"summary", "report_md", "sources", "findings_count", "unverified_count", "confidence"} <= set(res)
    # plan deduplicated ("How much power does solar supply?" ≠ the third one, so 3 distinct) + 1 gap
    stages = [e["stage"] for e in events]
    for s in ("plan", "investigate", "review", "write", "verify", "done"):
        assert s in stages
    assert saved[-1]["stage"] == "done"
    rs = saved[-1]
    assert len(rs["subqs"]) == 4 and rs["subqs"][-1].get("gap") is True
    assert all(sq["status"] == "done" for sq in rs["subqs"])
    # citations: [7] is invalid and removed; model's own reference list is dropped and ours appended
    md = res["report_md"]
    assert "[7]" not in md and "junk" not in md and "## Sources" in md
    assert res["sources"][0]["n"] == 1 and res["sources"][0]["url"].startswith("https://")
    assert res["findings_count"] >= 2 and res["unverified_count"] == 0
    assert any("no citation" in s for s in res["uncited_sentences"])
    assert 0 < res["confidence"] <= 1
    assert res["summary"].startswith("Renewables are growing")
    # untrusted text reached the model only inside wrapped blocks
    assert any('<web_page source="https://a.example/solar">' in u for u in llm.seen_user)


def test_unverified_quotes_are_counted(tmp_path):
    web, llm = FakeWeb(), FakeLLM(bad_quote=True, gaps=[])
    res = run(R.run_research("Solar and wind", **engine_kwargs(web, llm, tmp_path)))
    assert res["unverified_count"] >= 1
    solar = next(s for s in res["sources"] if "solar" in s["url"])
    assert solar["unverified"] >= 1 and solar["verified"] == 0
    assert "unverified" in res["report_md"]


def test_review_adds_at_most_two_gaps(tmp_path):
    web = FakeWeb()
    llm = FakeLLM(gaps=["Gap one?", "Gap two?", "Gap three?", "Gap four?"])
    saved: list = []
    run(R.run_research("Solar", **engine_kwargs(web, llm, tmp_path, saved)))
    rs = saved[-1]
    assert sum(1 for s in rs["subqs"] if s.get("gap")) == 2
    assert llm.calls.count("review") == 1


def test_resume_skips_completed_stages(tmp_path):
    web, llm = FakeWeb(), FakeLLM(gaps=[])
    # a run interrupted after INVESTIGATE: one sub-question done (with a finding), one still pending
    state = {"research": {
        "stage": "investigate",
        "subqs": [{"q": "How much does wind supply?", "status": "done",
                   "findings": [{"claim": "Wind ~7.8%", "quote": "x", "source": 1,
                                 "url": "https://b.example/wind", "verified": True}]},
                  {"q": "How much does solar supply?", "status": "pending", "findings": []}],
        "sources": {"1": {"url": "https://b.example/wind", "title": "Wind energy report", "text_hash": "h"}},
    }}
    saved: list = []
    res = run(R.run_research({"id": "task_r", "goal": "Energy", "state": state},
                             **engine_kwargs(web, llm, tmp_path, saved)))
    assert "plan" not in llm.calls
    # the done sub-question's loop never re-ran: every investigate call was for the solar one
    assert all("wind" not in k.lower() for k in llm.loops)
    assert res["findings_count"] == 2
    # a finished run returns its stored result without calling the model again
    llm2 = FakeLLM()
    again = run(R.run_research({"id": "task_r", "goal": "Energy", "state": {"research": saved[-1]}},
                               **engine_kwargs(web, llm2, tmp_path)))
    assert again == res and llm2.calls == []


def test_without_model_falls_back_to_extractive(tmp_path):
    web = FakeWeb()

    async def no_llm(system, messages):
        raise R.LLMUnavailable("local engine")

    res = run(R.run_research("solar electricity share", **engine_kwargs(web, no_llm, tmp_path)))
    assert res["findings_count"] >= 1 and res["unverified_count"] == 0
    assert "## Sources" in res["report_md"] and "[1]" in res["report_md"]


def test_db_persistence_round_trip(tmp_path):
    """Default persistence writes Task.state['research'] without touching other state keys."""
    from aria.db import Task, db, init_db, new_id
    init_db()                                          # idempotent create_all
    tid = new_id("task")
    with db() as s:
        s.add(Task(id=tid, user_id="u_test", session_id=None, title="R", goal="Solar", kind="research_web",
                   specialist="research", status="running", plan=[], state={"params": {"depth": "quick"}}, step=0))
    web, llm = FakeWeb(), FakeLLM(gaps=[])
    with db() as s:
        row = s.get(Task, tid)
    res = run(R.run_research(row, llm=llm, search=web.search, fetch=web.fetch, emit=_noop, pages_dir=tmp_path))
    with db() as s:
        st = s.get(Task, tid).state
    assert st["params"] == {"depth": "quick"}
    assert st["research"]["stage"] == "done" and st["research"]["result"]["report_md"] == res["report_md"]
    assert len(st["research"]["subqs"]) == 3          # quick budget caps the plan at 3


def test_budget_for_depth():
    assert R.Budget.for_depth("quick").max_subqs == 3
    assert R.Budget.for_depth("deep").steps_per_subq > R.Budget().steps_per_subq
    assert R.Budget().max_gaps == 2


def test_record_finding_rejects_non_http_sources(tmp_path):
    """A page-injected 'javascript:' / 'file:' source must never become a numbered (clickable) source."""
    web = FakeWeb()
    eng = R.ResearchEngine(goal="g", rstate={}, llm=FakeLLM(), search=web.search, fetch=web.fetch,
                           emit=_noop, persist=_noop, cache=R.PageCache(tmp_path), budget=R.Budget())
    sq = {"q": "q", "status": "running", "findings": []}
    for bad in ("javascript:alert(1)", "file:///C:/Users/x/.ssh/id_rsa", "data:text/html,hi"):
        res = run(eng.record_finding(sq, bad, "claim", "some quote of enough length"))
        assert res["ok"] is False
    assert sq["findings"] == [] and eng.st["sources"] == {} and web.fetches == []
