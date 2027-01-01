"""Settings back end: account, preferences with real effects, export, usage, API-key slots, memory privacy."""
from __future__ import annotations

import time


def test_account_roundtrip(client):
    r = client.patch("/v1/me", json={"name": "Harsha", "timezone": "Asia/Kolkata", "email": "h@example.com"})
    assert r.status_code == 200 and r.json()["email"] == "h@example.com"
    assert client.patch("/v1/me", json={"timezone": "Mars/Olympus"}).status_code == 422


def test_preferences_validate_and_persist(client):
    p = client.patch("/v1/me/preferences", json={"nickname": "Boss", "style": "detailed", "proactiveDailyCap": 99,
                                                 "unknownKey": 1, "assistantName": "Jarvis"}).json()
    assert p["nickname"] == "Boss" and p["style"] == "detailed" and p["proactiveDailyCap"] == 50
    assert "unknownKey" not in p and p["assistantName"] == "Jarvis"
    client.patch("/v1/me/preferences", json={"nickname": "", "assistantName": "AYRA", "style": "balanced"})


def test_privacy_toggle_blocks_web_tools(convo, client):
    client.patch("/v1/me/preferences", json={"allowWeb": False})
    try:
        r = convo.say("What's the weather in Paris?")
        end = [e for e in r["events"] if e["t"] == "tool.end"][0]
        assert end["ok"] is False and "Privacy" in end["summary"]
    finally:
        client.patch("/v1/me/preferences", json={"allowWeb": True})


def test_memory_never_stores_secrets(convo, client):
    convo.say("Remember that my wifi password is hunter22")
    convo.say("Remember that my card number is 4111 1111 1111 1111")
    time.sleep(0.3)
    contents = " ".join(m["content"].lower() for m in client.get("/v1/memory").json()["items"])
    assert "hunter22" not in contents and "4111" not in contents


def test_save_memories_toggle(convo, client):
    client.patch("/v1/me/preferences", json={"saveMemories": False})
    try:
        convo.say("Remember that my favourite colour is teal")
        time.sleep(0.3)
        assert not any("teal" in m["content"].lower() for m in client.get("/v1/memory").json()["items"])
    finally:
        client.patch("/v1/me/preferences", json={"saveMemories": True})


def test_export_and_usage(convo, client):
    convo.say("What time is it?")
    ex = client.get("/v1/me/export").json()
    assert {"account", "preferences", "memories", "conversations", "actions"} <= set(ex)
    u = client.get("/v1/usage", params={"days": 7}).json()
    assert u["turns"] >= 1 and "providers" in u and isinstance(u["topTools"], list)


def test_api_key_slot_writes_env_and_never_echoes(client, tmp_path, monkeypatch):
    from aria.api import account
    from aria.config import get_settings
    env = tmp_path / ".env"
    env.write_text("# keys\nDEEPGRAM_API_KEY=\n", encoding="utf-8")
    monkeypatch.setattr(account, "ENV_PATH", env)
    monkeypatch.setattr(account, "reload_providers", lambda: None)
    r = client.put("/v1/providers/stt", json={"provider": "deepgram", "apiKey": "dg_secret_value_1234", "model": "nova-3"})
    assert r.status_code == 200, r.text
    assert "dg_secret_value_1234" not in r.text
    text = env.read_text(encoding="utf-8")
    assert "DEEPGRAM_API_KEY=dg_secret_value_1234" in text and "ARIA_STT_PROVIDER=deepgram" in text
    bad = client.put("/v1/providers/stt", json={"provider": "deepgram", "apiKey": "abc\nARIA_HOST_ACTIONS=on"})
    assert bad.status_code == 422                                        # no .env line injection
    assert client.put("/v1/providers/stt", json={"provider": "elevenlabs"}).status_code == 422
    get_settings.cache_clear()


def test_key_hint_only(client, monkeypatch):
    from aria import providers
    from aria.config import get_settings
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el_abcdefgh9876")
    get_settings.cache_clear()
    try:
        tts = providers.summary()["tts"]
        assert tts["keyHint"] == "••••9876" and "el_abcdefgh" not in str(tts)
    finally:
        monkeypatch.delenv("ELEVENLABS_API_KEY")
        get_settings.cache_clear()
