"""memory-profile-tools: the always-on profile block in the system contract, and the memory.recall / remember /
forget voice tools (screens, confirmation, ambiguity, tombstones, strict per-user scoping)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from sqlalchemy import select

from aria import preferences
from aria.cognition.contract import CORE_TOOLS, compose
from aria.cognition.providers.base import GenContext
from aria.db import Memory, Tombstone, User, db, new_id
from aria.memory import profile as profile_mod
from aria.memory.profile import render_profile
from aria.memory.store import add_memory, assert_relation, list_memories
from aria.orchestration import policy
from aria.tools.registry import Manifest
from aria.tools.servers import memory_tools  # noqa: F401  (registers handlers)
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

SKILLS = Path(__file__).resolve().parent.parent / "skills"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _ready(client):          # the app and its tables are up
    yield


def make_user(name: str = "Harsha", optin: list[str] | None = None) -> str:
    uid = new_id("u_mp")
    with db() as s:
        s.add(User(id=uid, name=name, email="", timezone="Asia/Kolkata", groups=["all"], scopes=[],
                   sensitive_optin=optin or [], prefs={}))
    return uid


def ctx_for(uid: str, name: str = "Harsha") -> ToolContext:
    return ToolContext(user_id=uid, user_name=name, user_email="", groups=["all"], tz="Asia/Kolkata",
                       session_id=None, turn_id="t_test")


def call(name: str, args: dict, uid: str):
    return run(HANDLERS[name](args, ctx_for(uid)))


def manifest(name: str) -> Manifest:
    raw = yaml.safe_load((SKILLS / f"{name}.yaml").read_text(encoding="utf-8"))
    m = Manifest(**{k: v for k, v in raw.items() if k in Manifest.__dataclass_fields__})
    Draft202012Validator.check_schema(m.input_schema)
    m.validator = Draft202012Validator(m.input_schema)
    return m


def gctx(uid: str, memories: list | None = None) -> GenContext:
    return GenContext(user_text="hi", user_id=uid, user_name="Harsha",
                      now=datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc), memories=memories or [])


# ------------------------------------------------------------------------------------------ profile block
def test_compose_includes_profile_and_excludes_sensitive_and_review():
    uid = make_user()
    add_memory(subject=uid, kind="semantic", content="Name is Harsha", confidence=0.97, source_turn=None,
               confirmed=True)
    add_memory(subject=uid, kind="semantic", content="Takes medication for migraines", confidence=0.97,
               source_turn=None, confirmed=True, sensitive=True)
    add_memory(subject=uid, kind="semantic", content="Salary is negotiable", confidence=0.97, source_turn=None,
               confirmed=True)                                   # sensitive by text even without the flag
    add_memory(subject=uid, kind="semantic", content="Maybe likes jazz", confidence=0.6, source_turn=None)  # review
    prompt, _ = compose(gctx(uid), [], persona="Call the user H.")
    assert "## what you know about this user" in prompt
    block = prompt.split("## what you know about this user", 1)[1].split("## how this user likes things done")[0]
    assert '<profile source="memory:' in block and "</profile>" in block
    assert "Name is Harsha" in block
    assert "medication" not in prompt and "Salary" not in prompt and "jazz" not in prompt
    # placement: after the persona, before the per-turn context
    assert prompt.index("## the user's own preferences") < prompt.index("## what you know about this user") \
        < prompt.index("## context (DATA")
    # stable across turns (prompt caching)
    assert compose(gctx(uid), [], persona="Call the user H.")[0] == prompt


def test_compose_skips_facts_already_retrieved_and_core_tool():
    uid = make_user()
    add_memory(subject=uid, kind="semantic", content="Sister is Priya", confidence=0.95, source_turn=None,
               confirmed=True)
    prompt, _ = compose(gctx(uid, memories=[{"kind": "semantic", "content": "Sister is Priya"}]), [])
    block = prompt.split("## what you know about this user", 1)[1].split("## how this user likes things done")[0]
    assert "Sister is Priya" not in block
    assert prompt.count("Sister is Priya") == 1                 # once, in the retrieved context
    assert "memory.recall" in CORE_TOOLS


def test_profile_sensitive_optin_topics_quota_budget_and_cache():
    uid = make_user(optin=["all"])
    add_memory(subject=uid, kind="semantic", content="Takes medication for migraines", confidence=0.97,
               source_turn=None, confirmed=True, sensitive=True)
    m = add_memory(subject=uid, kind="semantic", content="Manager is Ravi", confidence=0.95, source_turn=None,
                   confirmed=True)
    assert_relation(uid, ("Harsha", "person"), "manager", ("Ravi", "person"), m.id)
    text = render_profile(None, uid)
    assert "medication" in text                                  # opted in
    assert text.splitlines()[-1].startswith("topics I know about:") and "Ravi" in text.splitlines()[-1]
    assert "Harsha" not in text.splitlines()[-1]                 # the user themself is not a topic
    # cached: same object content until memory changes
    assert render_profile(None, uid) == text
    add_memory(subject=uid, kind="semantic", content="Based in Pune", confidence=0.95, source_turn=None, confirmed=True)
    assert "Based in Pune" in render_profile(None, uid)

    # explicit list: quotas, reinforcement ordering, budget
    facts = [{"kind": "semantic", "status": "kept", "confidence": 0.95, "content": f"Family fact {i}",
              "attrs": {"category": "family"}, "reinforced": 1, "createdAt": f"2026-12-0{i + 1}T00:00:00Z"}
             for i in range(6)]
    facts.append({"kind": "semantic", "status": "kept", "confidence": 0.95, "content": "Works at Acme",
                  "attrs": {"category": "work"}, "reinforced": 9, "createdAt": "2026-01-01T00:00:00Z"})
    out = render_profile(facts, "x", budget_chars=120)
    lines = out.splitlines()
    assert lines[0] == "- [work] Works at Acme"                 # most reinforced first
    assert len(out) <= 120
    small = render_profile(facts, "x", budget_chars=10_000)
    assert sum(1 for ln in small.splitlines() if "[family]" in ln) == 6   # overflow fills spare budget
    profile_mod.invalidate()


# ------------------------------------------------------------------------------------------------ remember
def test_remember_saves_immediately_and_screens():
    uid = make_user()
    res = call("memory.remember", {"content": "remember that my sister is Priya"}, uid)
    assert res.data["saved"] and res.data["content"] == "Sister is Priya"
    m = next(x for x in list_memories(uid) if x.content == "Sister is Priya")
    assert m.confirmed and m.status == "kept" and m.confidence >= 0.95 and m.attrs["category"] == "family"
    assert "Sister is Priya" in render_profile(None, uid)       # visible to the next turn's prompt at once
    # repeat → reinforced, not duplicated
    again = call("memory.remember", {"content": "my sister is Priya"}, uid)
    assert again.data.get("duplicate")
    assert sum(1 for x in list_memories(uid) if x.content == "Sister is Priya") == 1

    for secret in ("my wifi password is hunter22", "my card number is 4111 1111 1111 1111",
                   "the otp is 482913"):
        r = call("memory.remember", {"content": secret}, uid)
        assert r.data["saved"] is False and r.data["reason"] == "screened"
    r = call("memory.remember", {"content": "I have a diagnosis of asthma"}, uid)
    assert r.data["saved"] is False and "sensitive" in r.data["spoken"]
    assert not any("password" in x.content.lower() or "asthma" in x.content for x in list_memories(uid))


def test_remember_respects_save_memories_off():
    uid = make_user()
    preferences.update(uid, {"saveMemories": False})
    r = call("memory.remember", {"content": "my dog is Bruno"}, uid)
    assert r.data["saved"] is False and r.data["reason"] == "disabled"
    assert list_memories(uid) == []


# -------------------------------------------------------------------------------------------------- forget
def test_forget_needs_confirmation_by_policy():
    m = manifest("memory.forget")
    d = policy.evaluate(m, {"description": "my sister is Priya"}, user_id="u_x", user_scopes=["*"], enabled=True,
                        always_confirm=False, steps_used=0, step_budget=8, tainted=set())
    assert d.action == "confirm"
    for name in ("memory.recall", "memory.remember"):
        d = policy.evaluate(manifest(name), {"content": "my sister is Priya"} if name == "memory.remember" else {},
                            user_id="u_x", user_scopes=[], enabled=True, always_confirm=False, steps_used=0,
                            step_budget=8, tainted=set())
        assert d.action == "allow", name


def test_forget_that_deletes_with_tombstone():
    uid = make_user()
    saved = call("memory.remember", {"content": "remember that my sister is Priya"}, uid)
    assert "Priya" in render_profile(None, uid)
    res = call("memory.forget", {"description": "that"}, uid)
    assert res.data["deleted"] and res.data["memoryId"] == saved.data["memoryId"]
    assert not any(x.content == "Sister is Priya" for x in list_memories(uid, include_invalid=True))
    with db() as s:
        tomb = s.get(Tombstone, res.data["tombstone"])
        assert tomb.subject == uid and tomb.counts["memories"] == 1
    assert "Priya" not in render_profile(None, uid)              # graph topic gone too (orphan entity dropped)


def test_forget_ambiguous_returns_choices_then_deletes_by_id():
    uid = make_user()
    call("memory.remember", {"content": "I like green tea"}, uid)
    call("memory.remember", {"content": "I like black tea"}, uid)
    res = call("memory.forget", {"description": "tea"}, uid)
    assert res.data["deleted"] is False and len(res.data["choices"]) == 2
    assert len(list_memories(uid)) == 2                          # nothing deleted
    pick = next(c for c in res.data["choices"] if "black" in c["content"].lower())
    res2 = call("memory.forget", {"memory_id": pick["id"]}, uid)
    assert res2.data["deleted"]
    assert [m.content for m in list_memories(uid)] == ["I like green tea"]
    # an exact description wins outright
    call("memory.remember", {"content": "I like green tea with honey"}, uid)
    res3 = call("memory.forget", {"description": "I like green tea"}, uid)
    assert res3.data["deleted"] and res3.data["content"] == "I like green tea"
    none = call("memory.forget", {"description": "my favourite football club"}, uid)
    assert none.data["deleted"] is False and none.data["choices"] == []


# --------------------------------------------------------------------------------------------- isolation
def test_cross_user_isolation():
    a, b = make_user("Asha"), make_user("Bala")
    ra = call("memory.remember", {"content": "my sister is Priya"}, a)
    # B cannot see, match or delete A's memory — even by exact id
    assert call("memory.recall", {"query": "sister Priya"}, b).data["items"] == []
    assert call("memory.recall", {}, b).data["total"] == 0
    assert call("memory.forget", {"description": "my sister is Priya"}, b).data["deleted"] is False
    with pytest.raises(ToolError):
        call("memory.forget", {"memory_id": ra.data["memoryId"]}, b)
    assert "Priya" not in render_profile(None, b)
    with db() as s:
        assert s.execute(select(Memory).where(Memory.id == ra.data["memoryId"])).scalar_one().subject == a
    # A still sees it
    items = call("memory.recall", {"query": "sister"}, a).data["items"]
    assert items and items[0]["content"] == "Sister is Priya"
    assert set(items[0]) >= {"id", "content", "kind", "createdAt", "confidence"}


# ------------------------------------------------------------------------------------------------- recall
def test_recall_overview_grouped_and_query_relations():
    uid = make_user()
    for fact in ("my sister is Priya", "my brother is Arjun", "my mother is Lata", "I prefer short answers",
                 "my manager is Ravi"):
        call("memory.remember", {"content": fact}, uid)
    add_memory(subject=uid, kind="semantic", content="Possibly vegetarian", confidence=0.6, source_turn=None)  # review
    ov = call("memory.recall", {"query": ""}, uid)
    d = ov.data
    assert d["overview"] and d["total"] == 5
    cats = {c["name"]: c for c in d["categories"]}
    assert cats["family"]["count"] == 3 and len(cats["family"]["top"]) == 2
    assert cats["work"]["count"] == 1 and cats["preferences"]["count"] == 1
    assert d["card"]["kind"] == "memory_overview" and d["categories"][0]["name"] == "family"
    assert "5 things" in d["spoken"]
    q = call("memory.recall", {"query": "who is my manager"}, uid).data
    assert any(i["content"] == "Manager is Ravi" for i in q["items"])
    assert any(r["target"] == "Ravi" for r in q["relations"])
    assert len(q["items"]) <= 6
