"""v1.4: chat attachments (vision + private documents) and conversation management."""
from __future__ import annotations

import base64

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def test_upload_image_sniffs_bytes_not_name(client):
    r = client.post("/v1/uploads", files={"file": ("photo.txt", PNG, "text/plain")})
    assert r.status_code == 200 and r.json()["kind"] == "image" and r.json()["url"].startswith("/v1/media/")
    bad = client.post("/v1/uploads", files={"file": ("x.exe", b"MZ\x90\x00", "application/octet-stream")})
    assert bad.status_code == 422


def test_private_document_only_visible_to_owner(client, convo, guest):
    doc = b"# Project Falcon\nThe Falcon launch code name budget is 42 lakh rupees for phase one.\n"
    up = client.post("/v1/uploads", files={"file": ("falcon_notes.md", doc, "text/markdown")}).json()
    assert up["kind"] == "document"
    mine = convo.say("What is the Falcon budget for phase one?")
    assert "42 lakh" in mine["reply"]
    theirs = guest.say("What is the Falcon budget for phase one?")
    assert "42 lakh" not in theirs["reply"]


def test_image_attachment_without_vision_model_is_honest(client, convo):
    up = client.post("/v1/uploads", files={"file": ("p.png", PNG, "image/png")}).json()
    tid = client.post(f"/v1/sessions/{convo.sid}/text", json={"text": "What is in this picture?",
                                                             "attachments": [up["id"]]}).json()["turnId"]
    evs = convo.wait_for(lambda e: e["t"] == "turn.end" and e.get("turnId") == tid)
    start = next(e for e in evs if e["t"] == "turn.start" and e.get("turnId") == tid)
    assert start["attachments"][0]["kind"] == "image"
    reply = "".join(e["delta"] for e in evs if e["t"] == "llm.token" and e.get("turnId") == tid)
    assert "vision" in reply.lower()


def test_attachments_are_owner_checked(client, guest):
    up = client.post("/v1/uploads", files={"file": ("p.png", PNG, "image/png")}).json()
    from aria.api.uploads import resolve_attachments
    assert resolve_attachments("u_guest", [up["id"]]) == []
    assert resolve_attachments("u_harsha", [up["id"]])[0]["id"] == up["id"]


def test_vision_content_reaches_the_model(monkeypatch, client, convo):
    from aria.cognition.providers.base import GenChunk
    from aria.orchestration import turn
    seen = {}

    class Vision:
        name = "vision-llm"

        async def health(self):
            return True

        async def stream(self, *, model, messages, tools, ctx):
            seen["content"] = messages[-1]["content"]
            yield GenChunk(text="A single pixel.", done=True)

    monkeypatch.setattr(turn.portfolio, "remote", Vision())
    monkeypatch.setattr(turn.portfolio, "kind", "openai")
    monkeypatch.setattr(turn.portfolio, "remote_model", "vision-model")
    monkeypatch.setattr(turn.portfolio, "_health", (0.0, False))
    up = client.post("/v1/uploads", files={"file": ("p.png", PNG, "image/png")}).json()
    tid = client.post(f"/v1/sessions/{convo.sid}/text", json={"text": "Describe it", "attachments": [up["id"]]}).json()["turnId"]
    convo.wait_for(lambda e: e["t"] == "turn.end" and e.get("turnId") == tid)
    parts = seen["content"]
    assert isinstance(parts, list) and parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_claude_converts_images():
    import os
    os.environ.setdefault("ANTHROPIC_API_KEY", "test-not-used")
    from aria.cognition.providers.claude import ClaudeProvider
    _, msgs = ClaudeProvider()._messages([{"role": "user", "content": [
        {"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}])
    assert msgs[0]["content"][1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}


def test_rename_and_delete_conversation(client, convo):
    convo.say("What time is it?")
    assert client.patch(f"/v1/sessions/{convo.sid}", json={"title": "Time check"}).json()["ok"]
    row = next(s for s in client.get("/v1/sessions").json() if s["id"] == convo.sid)
    assert row["title"] == "Time check"
    assert client.delete(f"/v1/sessions/{convo.sid}").json()["ok"]
    assert all(s["id"] != convo.sid for s in client.get("/v1/sessions").json())
    assert client.delete("/v1/sessions/s_doesnotexist").status_code == 404
