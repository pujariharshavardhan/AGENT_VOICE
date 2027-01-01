"""Memory continuity: the model fact extractor (stubbed), categories, screens, review status, session summaries,
the one-shot 'last time' recap, manual add and import."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aria.api import memory_ext
from aria.db import Memory, Turn, db, new_id, utcnow
from aria.memory import store
from aria.memory.writer import (LlmExtractor, MemoryWriter, RuleExtractor, screen, summary_fallback, take_recap,
                                peek_recap)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _ready(client):            # the app (and its tables) are up
    yield


def _uid() -> str:
    return new_id("u_mc")


def stub_llm(items):
    calls: list[str] = []

    async def llm(prompt: str) -> str:
        calls.append(prompt)
        return "Here you go:\n```json\n" + json.dumps(items) + "\n```"
    llm.calls = calls          # type: ignore[attr-defined]
    return llm


PRIYA = [{"kind": "semantic", "category": "people", "content": "Sister Priya is visiting next week",
          "salience": 0.6, "relation": {"subject": "user", "relation": "sister", "object": "Priya"}},
         {"kind": "semantic", "category": "preferences", "content": "Prefers window seats on flights",
          "salience": 0.95}]


# ------------------------------------------------------------------------------------------- extractor
def test_llm_extractor_produces_categorised_facts():
    llm = stub_llm(PRIYA)
    facts = LlmExtractor(llm).extract("my sister Priya is visiting next week", [], "Asha")
    assert [f.attrs["category"] for f in facts] == ["people", "preferences"]
    priya = facts[0]
    assert priya.status == "review" and priya.relation is not None
    assert priya.relation[0] == ("Asha", "person") and priya.relation[1] == "sister"
    assert facts[1].status is None and facts[1].confidence >= 0.9       # high salience → store decides (kept)
    assert "my sister Priya" in llm.calls[0]


def test_extractor_tolerates_garbage_and_failures():
    assert LlmExtractor(lambda p: "no json here").extract("hello", [], "A") == []

    def boom(p):
        raise RuntimeError("down")
    assert LlmExtractor(boom).extract("hello", [], "A") == []
    assert run(LlmExtractor(stub_llm({"facts": PRIYA[:1]})).aextract(["x"], [], "A"))[0].content.startswith("Sister")


def test_rule_extractor_sets_category():
    facts = RuleExtractor().extract("I prefer tea over coffee", [], "Asha")
    assert facts and facts[0].attrs["category"] == "preferences"
    facts = RuleExtractor().extract("i report to Maya Rao", [], "Asha")
    assert facts[0].attrs["category"] == "people"


def test_screen_reasons():
    assert screen("my password is hunter2") is not None
    assert screen("card 4111 1111 1111 1111") is not None
    assert screen("on medication for migraines") is not None
    assert screen("on medication for migraines", allow_sensitive=True) is None
    assert screen("likes jazz") is None


def _writer(mode: str, llm) -> MemoryWriter:
    w = MemoryWriter()
    w.mode = mode
    w.llm_extractor = LlmExtractor(llm)
    return w


def test_writer_hybrid_window_screens_and_review():
    uid = _uid()
    items = PRIYA + [{"kind": "semantic", "category": "identity", "content": "Bank password is hunter2",
                      "salience": 0.99}]
    llm = stub_llm(items)
    w = _writer("hybrid", llm)
    job = lambda t: {"subject": uid, "turnId": None, "sessionId": "s_mc1", "userText": t, "userName": "Asha"}  # noqa
    assert run(w.process(job("hi there"))) == [] and not llm.calls          # window not full yet
    run(w.process(job("what's the weather")))
    out = run(w.process(job("my sister Priya is visiting next week")))
    assert len(llm.calls) == 1
    ops = {o["summary"]: o for o in out}
    assert ops["Prefers window seats on flights"]["status"] == "kept"
    priya = [m for m in store.list_memories(uid) if m.content.lower() == "sister priya is visiting next week"]
    assert len(priya) == 1                                   # rule + model candidates collapse into one memory
    assert priya[0].status == "review" and store.category_of(priya[0]) == "people"
    assert any(o["op"] == "skipped" and "Secrets" in o["summary"] for o in out)
    assert not any("hunter2" in m.content for m in store.list_memories(uid))
    people = store.list_memories(uid, category="people")
    assert [m.id for m in people] == [priya[0].id]
    # the same facts again are deduplicated, not re-written
    for t in ("a", "b", "c"):
        out2 = run(w.process(job(t)))
    assert all(o["op"] != "write" for o in out2)


def test_rule_mode_never_calls_model():
    llm = stub_llm(PRIYA)
    w = _writer("rule", llm)
    uid = _uid()
    for t in ("one", "two", "three", "four"):
        run(w.process({"subject": uid, "turnId": None, "sessionId": "s_r", "userText": t}))
    assert llm.calls == []


def test_flush_runs_partial_window():
    llm = stub_llm(PRIYA[:1])
    w = _writer("llm", llm)
    uid = _uid()
    run(w.process({"subject": uid, "turnId": None, "sessionId": "s_f", "userText": "my sister Priya visits"}))
    assert llm.calls == []
    out = run(w.flush_session("s_f", uid))
    assert llm.calls and any(o["op"] == "write" for o in out)


# ------------------------------------------------------------------------------------------- categories
def test_category_backfill_and_filter():
    uid = _uid()
    a = store.add_memory(subject=uid, kind="semantic", content="Likes cold brew", confidence=0.9, source_turn=None)
    b = store.add_memory(subject=uid, kind="semantic", content="Wants to visit Japan someday", confidence=0.9,
                         source_turn=None)
    c = store.add_memory(subject=uid, kind="episodic", content="Booked a cab to the airport", confidence=0.9,
                         source_turn=None)
    d = store.add_memory(subject=uid, kind="semantic", content="Building the ARIA voice project", confidence=0.9,
                         source_turn=None)
    assert store.memory_to_dict(a)["category"] == "preferences"
    assert store.memory_to_dict(b)["category"] == "wishes"
    assert store.memory_to_dict(c)["category"] == "notes"
    assert store.memory_to_dict(d)["category"] == "projects"
    assert [m.id for m in store.list_memories(uid, category="wishes")] == [b.id]
    assert store.list_memories(uid, category="nonsense") == []
    assert store.set_category(a.id, uid, "other") is not None
    assert [m.id for m in store.list_memories(uid, category="other")] == [a.id]
    assert store.set_category(a.id, "someone_else", "people") is None


# ------------------------------------------------------------------------------------------- summaries
def _session_with_turns(texts: list[str]) -> SimpleNamespace:
    uid, sid = _uid(), new_id("s")
    with db() as s:
        for i, t in enumerate(texts):
            s.add(Turn(id=new_id("t"), session_id=sid, user_id=uid, user_text=t, reply_text="ok",
                       created_at=utcnow() - timedelta(minutes=len(texts) - i)))
    return SimpleNamespace(id=sid, user_id=uid)


def test_summarise_fallback_joins_last_three_requests():
    sess = _session_with_turns(["check my calendar", "my otp is 123456", "draft a mail to Ravi",
                                "set a timer for tea", "what's the cricket score"])
    m = run(MemoryWriter().summarise_session(sess, use_default_llm=False))
    assert m is not None and m.kind == "episodic"
    assert m.attrs["type"] == "session_summary" and m.attrs["surfaced"] is False
    assert m.attrs["sessionId"] == sess.id
    assert m.content == summary_fallback(["draft a mail to Ravi", "set a timer for tea", "what's the cricket score"])
    assert "otp" not in m.content
    # same turns → same summary row, not a second one
    again = run(MemoryWriter().summarise_session(sess, use_default_llm=False))
    assert again.id == m.id


def test_summarise_with_model_and_empty_session():
    sess = _session_with_turns(["plan the offsite", "book the venue later"])
    m = run(MemoryWriter().summarise_session(sess, llm=lambda p: "Planned the offsite; venue booking still open."))
    assert m.content == "Planned the offsite; venue booking still open."
    empty = SimpleNamespace(id=new_id("s"), user_id=_uid())
    assert run(MemoryWriter().summarise_session(empty, use_default_llm=False)) is None


def test_take_recap_surfaces_once_and_skips_stale():
    sess = _session_with_turns(["look up flights to Goa"])
    run(MemoryWriter().summarise_session(sess, use_default_llm=False))
    assert peek_recap(sess.user_id)["sessionId"] == sess.id        # peeking does not consume
    first = take_recap(sess.user_id)
    assert first and "Goa" in first["summary"]
    assert take_recap(sess.user_id) is None
    assert peek_recap(sess.user_id) is None
    # older than three days → never surfaced
    uid = _uid()
    store.add_memory(subject=uid, kind="episodic", content="Old chat", confidence=0.9, source_turn=None,
                     attrs={"type": "session_summary", "sessionId": "s_old", "surfaced": False},
                     created_at=utcnow() - timedelta(days=4))
    assert take_recap(SimpleNamespace(id=uid)) is None


def test_session_manager_close_writes_summary(monkeypatch):
    from aria.session.manager import SessionManager
    mgr = SessionManager()
    sess = mgr.open(_uid(), "test")
    with db() as s:
        s.add(Turn(id=new_id("t"), session_id=sess.id, user_id=sess.user_id, user_text="remind me to call mom"))
    m = run(mgr.close(sess.id))
    assert m is not None and "call mom" in m.content
    assert sess.id not in mgr.sessions


# ------------------------------------------------------------------------------------------- REST
@pytest.fixture
def api():
    app = FastAPI()
    app.include_router(memory_ext.router)
    with TestClient(app) as c:
        yield c


def test_manual_add(api):
    h = {"X-ARIA-User": _uid()}
    r = api.post("/v1/memory", json={"content": "My favourite colour is teal", "category": "preferences"}, headers=h)
    assert r.status_code == 200, r.text
    m = r.json()["memory"]
    assert m["status"] == "kept" and m["confirmed"] and m["category"] == "preferences"
    dup = api.post("/v1/memory", json={"content": "my favourite colour is teal"}, headers=h).json()
    assert dup["duplicate"] is True
    assert api.post("/v1/memory", json={"content": "my api key is sk-123"}, headers=h).status_code == 422
    assert api.post("/v1/memory", json={"content": "x", "category": "bogus"}, headers=h).status_code == 422
    r = api.patch(f"/v1/memory/{m['id']}/category", json={"category": "identity"}, headers=h)
    assert r.json()["category"] == "identity"
    assert api.patch(f"/v1/memory/{m['id']}/category", json={"category": "people"},
                     headers={"X-ARIA-User": _uid()}).status_code == 404
    counts = api.get("/v1/memory/categories", headers=h).json()["counts"]
    assert counts["identity"] == 1


def test_import_dedup_cap_and_review(api):
    uid = _uid()
    h = {"X-ARIA-User": uid}
    export = {"memories": [{"content": "Likes jazz", "kind": "semantic", "attrs": {"category": "preferences"}},
                           {"content": "likes jazz", "kind": "semantic"},
                           {"content": "PIN is 4455 code", "kind": "semantic"},
                           {"content": "Wants to learn the guitar"}]}
    preview = api.post("/v1/memory/import?dryRun=true", json=export, headers=h).json()
    assert preview["imported"] == 2 and preview["duplicates"] == 1 and preview["rejected"] == 1
    assert store.list_memories(uid) == []
    res = api.post("/v1/memory/import", json=export, headers=h).json()
    assert res["imported"] == 2
    mems = store.list_memories(uid)
    assert {m.status for m in mems} == {"review"}
    assert {store.category_of(m) for m in mems} == {"preferences", "wishes"}
    again = api.post("/v1/memory/import", json=["Likes jazz", "Wants to learn the guitar"], headers=h).json()
    assert again["imported"] == 0 and again["duplicates"] == 2
    big = [f"Imported note number {i} about topic {i * 7919}" for i in range(520)]
    res = api.post("/v1/memory/import", json=big, headers={"X-ARIA-User": _uid()}).json()
    assert res["imported"] == memory_ext.IMPORT_CAP and res["capped"] + res["duplicates"] == 20


def test_recap_route(api):
    sess = _session_with_turns(["compare two laptops"])
    run(MemoryWriter().summarise_session(sess, use_default_llm=False))
    h = {"X-ARIA-User": sess.user_id}
    assert "laptops" in api.get("/v1/memory/recap", headers=h).json()["recap"]["summary"]
    assert api.get("/v1/memory/recap?take=true", headers=h).json()["recap"] is not None
    assert api.get("/v1/memory/recap", headers=h).json()["recap"] is None
    assert api.post("/v1/memory/recap/dismiss", headers=h).json() == {"dismissed": False}


def test_import_looks_at_a_bounded_number_of_rows(monkeypatch):
    monkeypatch.setattr(memory_ext, "IMPORT_MAX_ROWS", 10)
    user = SimpleNamespace(id=_uid(), sensitive_optin=[])
    res = memory_ext.import_memories(user, [f"Dry note {i} on subject {i * 31}" for i in range(25)], dry_run=True)
    assert res["total"] == 25 and res["imported"] + res["duplicates"] == 10 and res["capped"] == 15


def test_default_llm_is_time_bounded(monkeypatch):
    from aria.memory import writer as w
    from aria.orchestration import turn

    class Hang:
        async def stream(self, **kw):
            await asyncio.sleep(10)
            yield SimpleNamespace(text="never")

    async def ok():
        return True

    monkeypatch.setattr(turn.portfolio, "remote", Hang())
    monkeypatch.setattr(turn.portfolio, "remote_ok", ok)
    monkeypatch.setattr(w, "LLM_TIMEOUT_S", 0.05)
    with pytest.raises(asyncio.TimeoutError):
        run(w._default_llm("x"))
    assert run(LlmExtractor().aextract(["my sister Priya visits"], user_name="Tess")) == []
