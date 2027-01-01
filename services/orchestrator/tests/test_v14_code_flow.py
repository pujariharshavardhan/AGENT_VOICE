"""v1.4 end-to-end: "run this code" → policy gate asks → user approves → sandbox runs → code_run card arrives;
an LLM placing code into the canvas emits an `artifact` event."""
from __future__ import annotations


def test_run_code_end_to_end_with_confirmation(convo, client):
    r = convo.say("Run this:\n```python\nprint(6 * 7)\n```")
    assert "code.run" in r["tools"]
    ap = r["of"]("approval")
    assert ap and ap[0]["riskTier"] == 2 and "sandbox" in ap[0]["effect"]
    client.post(f"/v1/approvals/{ap[0]['approvalId']}", json={"decision": "approve"})
    evs = convo.wait_for(lambda e: e["t"] == "card" and e["card"]["kind"] == "code_run")
    card = evs[-1]["card"]
    assert card["stdout"].strip() == "42" and card["exitCode"] == 0


def test_code_writing_without_model_is_honest(convo):
    r = convo.say("Write a python function to merge two sorted lists")
    assert "AI key" in r["reply"] and not r["tools"]


def test_logo_request_is_not_mistaken_for_code(convo):
    r = convo.say("Create a logo for my coffee app called Byte")
    assert "image.generate" in r["tools"]


def test_llm_artifact_reaches_the_canvas(monkeypatch, convo):
    from aria.cognition.providers.base import GenChunk, ProposedCall
    from aria.orchestration import turn

    class Coder:
        name = "coder-llm"

        async def health(self):
            return True

        async def stream(self, *, model, messages, tools, ctx):
            if ctx.observations:
                yield GenChunk(text="It's in the canvas — run it whenever you like.", done=True)
                return
            yield GenChunk(calls=[ProposedCall("c1", "artifact.save", {
                "title": "merge.py", "kind": "code", "language": "python", "runnable": True,
                "content": "def merge(a, b):\n    return sorted(a + b)\nprint(merge([1, 3], [2]))\n"})], done=True)

    monkeypatch.setattr(turn.portfolio, "remote", Coder())
    monkeypatch.setattr(turn.portfolio, "kind", "openai")
    monkeypatch.setattr(turn.portfolio, "remote_model", "coder-model")
    monkeypatch.setattr(turn.portfolio, "_health", (0.0, False))
    r = convo.say("Write a python function to merge two sorted lists")
    art = r["of"]("artifact")
    assert art and art[0]["artifact"]["title"] == "merge.py" and art[0]["artifact"]["runnable"] is True
    assert art[0]["turnId"] == r["turnId"]
