"""Test harness: a fresh SQLite database per test session, the real app, and helpers to drive turns over the
session WebSocket exactly as a surface does."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

import shutil  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="aria-test-"))
_DB = _TMP / "aria.db"
_CORPUS = _TMP / "corpus"            # uploads in tests must never touch the repo's corpus
shutil.copytree(Path(__file__).resolve().parent.parent / "data" / "corpus", _CORPUS)
os.environ["ARIA_CORPUS_DIR"] = str(_CORPUS)
os.environ["ARIA_DATABASE_URL"] = f"sqlite:///{_DB.as_posix()}"
os.environ["ARIA_LLM_PROVIDER"] = "local"
os.environ["ARIA_ENV"] = "test"
os.environ["ARIA_HOST_ACTIONS"] = "off"
os.environ["ARIA_WEB_OFFLINE"] = "1"         # deterministic: no live web in the unit suite      # tests never open real browser windows or apps
# The developer's .env may hold a real speech gateway and LLM key; the suite never uses them (tests that need one set fakes).
for _k in ("ASR_API_KEY", "ASR_BASE_URL", "NEMOTRON_STT_API_KEY", "NEMOTRON_STT_URL", "TTS_API_KEY", "TTS_BASE_URL",
           "MAYA_TTS_API_KEY", "MAYA_TTS_URL", "KYUTAI_STT_URL", "KYUTAI_STT_GATEWAY_KEY",
           "ARIA_LLM_MODEL", "ARIA_LLM_FAST_MODEL", "ARIA_LLM_REASONING_EFFORT", "ARIA_LLM_PRESET",
           "ARIA_LLM_FALLBACK_MODEL", "YOUTUBE_API_KEY", "ARIA_YOUTUBE_API_KEY"):
    os.environ[_k] = ""
os.environ["ANTHROPIC_API_KEY"] = ""                            # the unit suite never calls (or bills) the real Claude API
os.environ["ARIA_LLM_API_KEY"] = "not-needed"                  # the config defaults
os.environ["ARIA_LLM_BASE_URL"] = "http://localhost:8001/v1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from aria.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


class Conversation:
    def __init__(self, client, user: str | None = None):
        self.c = client
        self.headers = {"X-ARIA-User": user} if user else {}
        s = client.post("/v1/sessions", json={"surface": "test"}, headers=self.headers).json()
        self.sid = s["sessionId"]
        self.ws_cm = client.websocket_connect(s["wsUrl"])
        self.ws = self.ws_cm.__enter__()

    def say(self, text: str, agent: str | None = None) -> dict:
        body = {"text": text, "modality": "voice", **({"agentId": agent} if agent else {})}
        r = self.c.post(f"/v1/sessions/{self.sid}/text", json=body, headers=self.headers)
        tid = r.json()["turnId"]
        evs = []
        for _ in range(500):
            e = self.ws.receive_json()
            evs.append(e)
            if e["t"] == "turn.end" and e.get("turnId") == tid:
                break
        reply = "".join(e["delta"] for e in evs if e["t"] == "llm.token" and e.get("turnId") == tid).strip()
        return {"turnId": tid, "reply": reply, "events": evs,
                "types": [e["t"] for e in evs],
                "tools": [e["tool"] for e in evs if e["t"] == "tool.start"],
                "of": lambda t: [e for e in evs if e["t"] == t]}

    def wait_for(self, pred, limit: int = 500) -> list[dict]:
        evs = []
        for _ in range(limit):
            e = self.ws.receive_json()
            evs.append(e)
            if pred(e):
                return evs
        raise AssertionError("event not seen")

    def close(self):
        self.ws_cm.__exit__(None, None, None)


@pytest.fixture
def convo(client):
    c = Conversation(client)
    yield c
    c.close()


@pytest.fixture
def guest(client):
    c = Conversation(client, user="u_guest")
    yield c
    c.close()
