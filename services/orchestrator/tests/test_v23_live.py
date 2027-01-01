"""v2.3 — full-duplex live voice: availability, what the voice may read aloud, and a clean refusal without a key."""
from __future__ import annotations

from aria.api import live


def test_live_status_reports_unavailable_without_a_gemini_key(client):
    r = client.get("/v1/live/status")
    assert r.status_code == 200 and r.json()["available"] is False


def test_spoken_version_never_reads_code_links_or_markdown():
    reply = ("Here's a **compact** version:\n\n```python\ndef is_prime(n):\n    return n > 1\n```\n"
             "See [the docs](https://docs.python.org) and `math.isqrt`.\n## Notes\n- fast")
    out = live._speakable(reply)
    assert "def is_prime" not in out and "https://" not in out and "**" not in out and "##" not in out
    assert "on the screen" in out and "the docs" in out and "math.isqrt" in out


def test_live_socket_refuses_unknown_sessions(client):
    import pytest
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/v1/live/s_nope") as ws:
            ws.receive_text()
