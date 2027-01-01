"""v2.1 — duplex voice intent endpoint: semantic (model-backed); without a model it says so (client falls back)."""
from __future__ import annotations


def test_intent_without_a_model_is_503_so_the_client_falls_back(client):
    r = client.post("/v1/voice/intent", json={"text": "bas karo yaar", "state": "speaking"})
    assert r.status_code == 503


def test_intent_validates_input(client):
    assert client.post("/v1/voice/intent", json={"text": "", "state": "speaking"}).status_code == 422
    assert client.post("/v1/voice/intent", json={"text": "hi", "state": "dancing"}).status_code == 422


def test_end_of_turn_without_a_model_is_503_so_the_client_keeps_its_timing_rule(client):
    r = client.post("/v1/voice/turn", json={"text": "could you please"})
    assert r.status_code == 503
    assert client.post("/v1/voice/turn", json={"text": ""}).status_code == 422


def test_front_model_bridge_is_spoken_first_and_never_carried_to_the_next_turn(convo, client):
    """Duplex front model → backend: the bridge the fast model chose is the turn's first spoken line (ack)."""
    r = client.post(f"/v1/sessions/{convo.sid}/text",
                    json={"text": "What's my first meeting tomorrow?", "modality": "voice", "bridge": "Let me check."})
    tid = r.json()["turnId"]
    evs = convo.wait_for(lambda e: e["t"] == "turn.end" and e.get("turnId") == tid)
    acks = [e["text"] for e in evs if e["t"] == "ack" and e.get("turnId") == tid]
    assert acks == ["Let me check."]
    # the next turn without a bridge gets none (it's consumed, not sticky)
    r2 = convo.say("thanks")
    assert "Let me check." not in [e["text"] for e in r2["of"]("ack")]


def test_bridge_is_ignored_for_typed_turns(convo, client):
    r = client.post(f"/v1/sessions/{convo.sid}/text", json={"text": "hello", "modality": "text", "bridge": "Sure."})
    tid = r.json()["turnId"]
    evs = convo.wait_for(lambda e: e["t"] == "turn.end" and e.get("turnId") == tid)
    assert not [e for e in evs if e["t"] == "ack" and e.get("text") == "Sure."]
