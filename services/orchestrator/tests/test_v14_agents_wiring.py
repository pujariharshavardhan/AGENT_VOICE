"""v1.4 wiring: the supervisor names the specialist on every turn; the catalogue is served; browser tasks are gated."""
from __future__ import annotations


def test_agents_catalogue_endpoint(client):
    agents = client.get("/v1/agents").json()
    assert len(agents) == 100 and {"id", "name", "icon", "domain", "description", "examples", "tools"} <= set(agents[0])
    assert "instructions" not in agents[0]


def test_every_turn_names_its_specialist(convo):
    r = convo.say("Generate an image of a red fox in snow")
    ev = r["of"]("agent")
    assert ev and ev[0]["agentId"] in {"image-artist", "logo-designer"} and ev[0]["turnId"] == r["turnId"]


def test_mention_picks_the_agent_and_is_stripped(convo):
    r = convo.say("@chef what can I cook with eggs and spinach")
    ev = r["of"]("agent")[0]
    assert ev["agentId"] == "chef"
    start = next(e for e in r["events"] if e["t"] == "turn.start")
    assert start["text"].startswith("@chef")          # the user's words are shown as typed


def test_explicit_agent_id_wins(client, convo):
    tid = client.post(f"/v1/sessions/{convo.sid}/text",
                      json={"text": "hello there", "agentId": "translator"}).json()["turnId"]
    evs = convo.wait_for(lambda e: e["t"] == "turn.end" and e.get("turnId") == tid)
    assert next(e for e in evs if e["t"] == "agent")["agentId"] == "translator"


def test_browser_task_requires_confirmation(convo):
    r = convo.say("Open my Instagram and log in")
    assert "browser.task" in r["tools"]
    ap = r["of"]("approval")
    assert ap and ap[0]["riskTier"] == 2 and ap[0]["effect"].startswith("Use the browser to")
