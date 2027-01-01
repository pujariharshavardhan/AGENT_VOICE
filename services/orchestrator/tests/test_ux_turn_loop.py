"""turn-loop-hardening: dedup of repeated successful tool calls, a tool-round cap that ends in a no-tools summary,
honest wording of unverified outcomes, and guarded hooks (image attachments, failover notice, check-in activity,
session recap). Every host effect is a mocked handler — nothing here opens a real app."""
from __future__ import annotations

import base64
import json
from collections import defaultdict, deque
from types import SimpleNamespace

import pytest

from aria.cognition.providers.base import GenChunk, ProposedCall
from aria.orchestration import policy, turn
from aria.tools.registry import Manifest
from aria.tools.servers.base import HANDLERS, ToolResult

PNG_1PX = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAwS2OUAAAAABJRU5ErkJggg==")


class ScriptedLLM:
    """A fake remote model. `plan(round_index, messages, tools)` returns (text, calls) for each request."""
    name = "scripted-llm"

    def __init__(self, plan):
        self.plan = plan
        self.requests: list[dict] = []

    async def health(self):
        return True

    async def stream(self, *, model, messages, tools, ctx):
        self.requests.append({"messages": [dict(m) for m in messages], "tools": list(tools)})
        text, calls = self.plan(len(self.requests) - 1, messages, tools)
        if text:
            yield GenChunk(text=text)
        yield GenChunk(calls=calls, done=True, tokens_in=10, tokens_out=5)


@pytest.fixture
def llm(monkeypatch):
    def install(plan):
        fake = ScriptedLLM(plan)
        monkeypatch.setattr(turn.portfolio, "remote", fake)
        monkeypatch.setattr(turn.portfolio, "kind", "openai")
        monkeypatch.setattr(turn.portfolio, "remote_model", "scripted-model")
        monkeypatch.setattr(turn.portfolio, "_health", (0.0, False))
        monkeypatch.setattr(turn, "LOCAL_FAST_PATH", set())        # every turn goes to the scripted model
        monkeypatch.setattr(policy.rate, "calls", defaultdict(deque))
        return fake
    return install


@pytest.fixture
def fake_open(monkeypatch):
    """apps.open with a mocked handler: records launches, returns what the test configures."""
    state = {"calls": [], "result": None}

    async def handler(args, ctx):
        state["calls"].append(dict(args))
        if state["result"] is not None:
            return state["result"](args)
        return ToolResult(summary=f"opened {args['app']}", data={"opened": True, "app": args["app"]})

    monkeypatch.setitem(HANDLERS, "apps.open", handler)
    return state


def _tool_msgs(messages):
    return [m for m in messages if m.get("role") == "tool"]


# ------------------------------------------------------------------------------------------------ dedup

def test_repeated_open_runs_once_and_turn_answers(convo, llm, fake_open):
    def plan(i, messages, tools):
        if i < 4:   # the model keeps asking to open WhatsApp
            return "", [ProposedCall(f"c{i}", "apps.open", {"app": "WhatsApp"})]
        return "WhatsApp is open.", []

    fake = llm(plan)
    r = convo.say("open WhatsApp")
    assert len(fake_open["calls"]) == 1, fake_open["calls"]
    assert "WhatsApp is open." in r["reply"]
    end = r["of"]("turn.end")[-1]
    assert end["ok"] is True
    # the repeats were answered from the earlier result with a "reply now" note
    tool_payloads = [m["content"] for m in _tool_msgs(fake.requests[-1]["messages"])]
    assert any("already_done" in p and "reply to the user now" in p for p in tool_payloads)
    # only the real launch is a visible tool card
    assert r["tools"].count("apps.open") == 1


def test_dedup_respects_arguments(convo, llm, fake_open):
    def plan(i, messages, tools):
        if i == 0:
            return "", [ProposedCall("a", "apps.open", {"app": "WhatsApp"})]
        if i == 1:
            return "", [ProposedCall("b", "apps.open", {"app": "Notepad"})]
        return "Both are open.", []

    llm(plan)
    convo.say("open WhatsApp and Notepad")
    assert [c["app"] for c in fake_open["calls"]] == ["WhatsApp", "Notepad"]


def test_dedup_eligibility_by_tier_and_manifest(monkeypatch):
    def man(name, tier, idem=None):
        return Manifest(name=name, version="1", server="local://x", owner="t", risk_tier=tier, scopes=[],
                        input_schema={"type": "object"}, describe_for_model="x", idempotent=idem)

    table = {"r.read": man("r.read", 0), "r.read_idem": man("r.read_idem", 0, True),
             "w.write": man("w.write", 1), "w.repeatable": man("w.repeatable", 1, False)}
    monkeypatch.setattr(turn.registry, "get", lambda n: table.get(n))
    assert turn.dedup_eligible("r.read") is False
    assert turn.dedup_eligible("r.read_idem") is True
    assert turn.dedup_eligible("w.write") is True
    assert turn.dedup_eligible("w.repeatable") is False
    assert turn.dedup_eligible("tasks.start") is True
    assert turn.dedup_eligible("nope.unknown") is False
    assert turn.call_signature("a.b", {"y": 1, "x": 2}) == turn.call_signature("a.b", {"x": 2, "y": 1})


def test_registry_reads_idempotent_from_yaml():
    assert "idempotent" in Manifest.__dataclass_fields__
    assert Manifest.__dataclass_fields__["idempotent"].default is None


# ------------------------------------------------------------------------------------------------ round cap

def test_round_cap_ends_with_no_tools_summary(convo, llm, fake_open, monkeypatch):
    monkeypatch.setattr(turn, "MAX_TOOL_ROUNDS", 2)
    apps = ["Notepad", "Paint", "Calculator", "Camera", "Photos"]

    def plan(i, messages, tools):
        if not tools:
            return "I opened Notepad and Paint; the rest is still to do.", []
        return "", [ProposedCall(f"c{i}", "apps.open", {"app": apps[i]})]

    fake = llm(plan)
    r = convo.say("open all my apps one by one")
    assert len(fake_open["calls"]) == 2
    last = fake.requests[-1]
    assert last["tools"] == []
    assert any(m.get("role") == "system" and m.get("content") == turn.SUMMARY_NOTE for m in last["messages"])
    # a tools-free request must not carry tool_use/tool_result protocol (Anthropic rejects that with a 400)
    assert not any(m.get("role") == "tool" or m.get("tool_calls") for m in last["messages"])
    assert any("[called tools: apps.open]" in str(m.get("content")) for m in last["messages"])
    assert "still to do" in r["reply"]
    assert not any("step_budget" in json.dumps(e) for e in r["events"])
    assert r["of"]("turn.end")[-1]["ok"] is True


def test_round_cap_speaks_fallback_when_summary_is_empty(convo, llm, fake_open, monkeypatch):
    monkeypatch.setattr(turn, "MAX_TOOL_ROUNDS", 1)

    def plan(i, messages, tools):
        if not tools:
            return "", []
        return "", [ProposedCall(f"c{i}", "apps.open", {"app": f"App{i}"})]

    llm(plan)
    r = convo.say("keep opening things")
    assert "carry on" in r["reply"]


# ------------------------------------------------------------------------------------------------ verified outcomes

def test_unverified_outcome_reaches_model_and_event(convo, llm, fake_open):
    fake_open["result"] = lambda a: ToolResult(summary=f"launched {a['app']}", data={"opened": True},
                                               verified="unknown")

    def plan(i, messages, tools):
        if i == 0:
            return "", [ProposedCall("c0", "apps.open", {"app": "WhatsApp"})]
        return "I've asked WhatsApp to start, but I can't confirm it opened yet.", []

    fake = llm(plan)
    r = convo.say("open WhatsApp")
    payload = _tool_msgs(fake.requests[1]["messages"])[0]["content"]
    assert '"verified": "unknown"' in payload
    assert "could NOT be confirmed" in payload
    ends = [e for e in r["of"]("tool.end") if e.get("verified")]
    assert ends and ends[-1]["verified"] == "unknown"


def test_verified_and_choices_from_data_are_honoured(convo, llm, fake_open):
    choices = [{"label": "WhatsApp Desktop"}, {"label": "WhatsApp Beta"}]
    fake_open["result"] = lambda a: ToolResult(summary="2 matches", data={"choices": choices, "verified": "no"})

    def plan(i, messages, tools):
        if i == 0:
            return "", [ProposedCall("c0", "apps.open", {"app": "WhatsApp"})]
        return "Which one — Desktop or Beta?", []

    fake = llm(plan)
    r = convo.say("open whatsapp")
    payload = _tool_msgs(fake.requests[1]["messages"])[0]["content"]
    assert "WhatsApp Beta" in payload and "ask the user which one" in payload
    assert '"verified": "no"' in payload
    end = [e for e in r["of"]("tool.end") if e.get("choices")][-1]
    assert [c["label"] for c in end["choices"]] == ["WhatsApp Desktop", "WhatsApp Beta"]


def test_outcome_verification_unit():
    assert turn.outcome_verification(ToolResult("x"), {}) == ("yes", None)
    assert turn.outcome_verification(ToolResult("x", verified="unknown"), {}) == ("unknown", None)
    assert turn.outcome_verification(None, {"verified": False})[0] == "no"
    assert turn.outcome_verification(SimpleNamespace(verified="no", choices=None), {"verified": "unknown"})[0] == "no"
    v, ch = turn.outcome_verification(ToolResult("x", choices=["a", {"label": "b"}]), {})
    assert ch == [{"label": "a"}, {"label": "b"}]
    assert turn.verification_rule("yes", None) is None
    assert "ask the user" in turn.verification_rule("yes", [{"label": "a"}])


# ------------------------------------------------------------------------------------------------ hooks

def test_image_attachment_builds_untrusted_image_block(tmp_path):
    p = tmp_path / "shot.png"
    p.write_bytes(PNG_1PX)
    block = turn.image_block({"kind": "image", "path": str(p)}, "screen.look")
    assert block[0]["type"] == "text" and "untrusted" in block[0]["text"].lower()
    assert block[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert turn.image_block({"kind": "image", "path": str(tmp_path / "missing.png")}, "x") is None
    assert turn.image_block({"kind": "file", "path": str(p)}, "x") is None
    txt = tmp_path / "notes.txt"
    txt.write_text("hi")
    assert turn.image_block({"kind": "image", "path": str(txt)}, "x") is None


def test_image_attachment_is_shown_to_model_next_round(convo, llm, fake_open, tmp_path):
    p = tmp_path / "frame.png"
    p.write_bytes(PNG_1PX)
    fake_open["result"] = lambda a: ToolResult(summary="captured", data={"attachment": {"kind": "image",
                                                                                         "path": str(p)}})

    def plan(i, messages, tools):
        if i == 0:
            return "", [ProposedCall("c0", "apps.open", {"app": "Camera"})]
        return "I can see it.", []

    fake = llm(plan)
    convo.say("open the camera and look")
    imgs = [m for m in fake.requests[1]["messages"] if m.get("role") == "user" and isinstance(m.get("content"), list)
            and any(part.get("type") == "image_url" for part in m["content"])]
    assert imgs, "image block missing from the next round"


def test_failover_notice_is_emitted(convo, llm):
    def plan(i, messages, tools):
        return "Hello there.", []

    fake = llm(plan)
    fake.last_failover = {"from": "claude", "to": "backup-model"}
    r = convo.say("hello")
    errs = [e for e in r["of"]("error") if e.get("code") == "inference_failover"]
    assert len(errs) == 1 and errs[0]["recoverable"] is True and "backup-model" in errs[0]["message"]


def test_hooks_are_noops_when_modules_are_absent(convo, llm, monkeypatch):
    monkeypatch.setattr(turn, "_optional", lambda module, attr: None)
    assert turn.TurnEngine._recap_block(SimpleNamespace(id="u"), "s") == ""

    def plan(i, messages, tools):
        return "Still working.", []

    llm(plan)
    r = convo.say("hi there")
    assert "Still working." in r["reply"]
    assert r["of"]("turn.end")[-1]["ok"] is True
    assert not any(e.get("code") == "inference_failover" for e in r["of"]("error"))


def test_recap_and_activity_hooks_are_called(convo, llm, monkeypatch):
    seen = {"activity": [], "recap": 0}

    def fake_optional(module, attr):
        if attr == "note_activity":
            return lambda uid: seen["activity"].append(uid)
        if attr == "take_recap":
            def take(user, exclude_session=None):
                seen["recap"] += 1
                return {"summary": "We planned the Goa trip budget."}
            return take
        return None

    monkeypatch.setattr(turn, "_optional", fake_optional)

    def plan(i, messages, tools):
        return "Welcome back.", []

    fake = llm(plan)
    convo.say("good morning")                # first turn of this session → recap injected
    convo.say("what's next")                 # later turn → not injected again
    assert seen["activity"] and seen["recap"] == 1
    first_sys = fake.requests[0]["messages"][0]["content"]
    assert "Goa trip budget" in first_sys
    assert "Goa trip budget" not in fake.requests[1]["messages"][0]["content"]


def test_recap_hook_tolerates_broken_module(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(turn, "_optional", lambda m, a: boom)
    assert turn.TurnEngine._recap_block(SimpleNamespace(id="u"), "s") == ""
