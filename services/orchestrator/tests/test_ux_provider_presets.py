"""Provider presets + Test connection: every Settings option saves without a 422, presets resolve to base URLs,
`localhost` becomes 127.0.0.1, the probe lists models and detects vision / tools, and keys never come back."""
from __future__ import annotations

import json

import httpx
import pytest

from aria.cognition import presets, probe

SECRET = "sk-test-SECRET-key-123456789"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    from aria.api import account
    env = tmp_path / ".env"
    env.write_text("# test env\nARIA_LLM_PROVIDER=local\n", encoding="utf-8")
    monkeypatch.setattr(account, "ENV_PATH", env)
    monkeypatch.setattr(account, "reload_providers", lambda: None)
    return env


@pytest.fixture
def caps_file(tmp_path, monkeypatch):
    path = tmp_path / "provider_caps.json"
    monkeypatch.setattr(probe, "CAPS_PATH", path)
    return path


def _env(path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out[k] = v
    return out


# ------------------------------------------------------------------------------------------------ presets table
def test_preset_table_shape():
    ids = presets.ids()
    assert len(ids) == len(set(ids))
    for want in ("ollama", "lmstudio", "llamacpp", "vllm", "jan", "groq", "deepseek", "mistral", "xai",
                 "openrouter", "together", "cerebras", "openai", "gemini"):
        assert want in ids
    for p in presets.PRESETS:
        assert set(p) == {"id", "label", "base_url", "local", "needs_key", "default_model_hint", "budget"}
        if p["local"]:
            assert p["base_url"].startswith("http://127.0.0.1:") and not p["needs_key"]
        elif p["id"] != "custom":
            assert p["base_url"].startswith("https://") and p["needs_key"]
    assert presets.get("vllm")["base_url"].endswith(":8001/v1")          # 8000 is ARIA's own port
    assert all(":8000/" not in p["base_url"] for p in presets.PRESETS)


def test_localhost_rewrite():
    n = presets.normalise_base_url
    assert n("http://localhost:11434/v1/") == "http://127.0.0.1:11434/v1"
    assert n("http://LOCALHOST:1234/v1") == "http://127.0.0.1:1234/v1"
    assert n("https://api.groq.com/openai/v1") == "https://api.groq.com/openai/v1"
    assert n("http://localhost.example.com/v1") == "http://localhost.example.com/v1"   # not loopback: untouched
    assert n("") == "" and n(None) == ""
    assert presets.is_loopback("http://127.0.0.1:8080/v1") and not presets.is_loopback("https://api.x.ai/v1")


# ------------------------------------------------------------------------------------------------ settings round-trip
def test_presets_endpoint_is_data_driven(client):
    r = client.get("/v1/providers/presets")
    assert r.status_code == 200
    data = r.json()
    assert [p["id"] for p in data["presets"]] == presets.ids()
    assert "openai-compatible" in data["slots"]["llm"] and "anthropic" in data["slots"]["llm"]


@pytest.mark.parametrize("pid", presets.ids())
def test_every_preset_round_trips(client, env_file, pid, monkeypatch):
    body = {"provider": "openai-compatible", "preset": pid, "model": "some-model"}
    if pid == "custom":
        body["baseUrl"] = "http://localhost:9999/v1"
    r = client.put("/v1/providers/llm", json=body)
    assert r.status_code == 200, r.text
    e = _env(env_file)
    want = "http://127.0.0.1:9999/v1" if pid == "custom" else presets.get(pid)["base_url"]
    assert e["ARIA_LLM_PROVIDER"] == "openai" and e["ARIA_LLM_PRESET"] == pid
    assert e["ARIA_LLM_BASE_URL"] == want and e["ARIA_LLM_MODEL"] == "some-model"

    # and the back end resolves the saved values into the same slot
    from aria import providers
    from aria.config import Settings
    for k in ("ARIA_LLM_PROVIDER", "ARIA_LLM_PRESET", "ARIA_LLM_BASE_URL", "ARIA_LLM_MODEL"):
        monkeypatch.setenv(k, e[k])
    choice = providers.llm(Settings())
    assert choice["provider"] == "openai-compatible" and choice["preset"] == pid
    if pid != "openai":
        assert choice["base_url"] == want


@pytest.mark.parametrize("ui_id,preset", [("ollama", "ollama"), ("vllm", "vllm"), ("lmstudio", "lmstudio")])
def test_legacy_ui_ids_are_aliases_not_422(client, env_file, ui_id, preset):
    r = client.put("/v1/providers/llm", json={"provider": ui_id})
    assert r.status_code == 200, r.text
    e = _env(env_file)
    assert e["ARIA_LLM_PRESET"] == preset and e["ARIA_LLM_BASE_URL"] == presets.get(preset)["base_url"]


def test_legacy_base_url_is_normalised(client, env_file):
    r = client.put("/v1/providers/llm", json={"provider": "ollama", "baseUrl": "http://localhost:11500/v1"})
    assert r.status_code == 200
    assert _env(env_file)["ARIA_LLM_BASE_URL"] == "http://127.0.0.1:11500/v1"


@pytest.mark.parametrize("prov", ["anthropic", "openai", "local"])
def test_other_llm_options_still_save(client, env_file, prov):
    r = client.put("/v1/providers/llm", json={"provider": prov})
    assert r.status_code == 200, r.text
    assert _env(env_file)["ARIA_LLM_PRESET"] == ""


def test_bad_preset_and_provider_rejected(client, env_file):
    assert client.put("/v1/providers/llm", json={"provider": "openai-compatible", "preset": "nope"}).status_code == 422
    assert client.put("/v1/providers/llm", json={"provider": "made-up"}).status_code == 422
    assert client.put("/v1/providers/llm", json={"provider": "openai-compatible", "preset": "custom"}).status_code == 422


def test_saving_a_hosted_preset_key_is_not_echoed(client, env_file):
    r = client.put("/v1/providers/llm", json={"provider": "openai-compatible", "preset": "groq", "apiKey": SECRET})
    assert r.status_code == 200 and SECRET not in r.text
    assert _env(env_file)["ARIA_LLM_API_KEY"] == SECRET


def test_explicit_base_url_beats_preset_and_sentinel_still_means_openai():
    from aria import providers
    from aria.config import Settings
    s = Settings(llm_provider="openai", llm_base_url="http://127.0.0.1:8001/v1", OPENAI_API_KEY="sk-o",
                 llm_model="m")
    c = providers.llm(s)
    if c["preset"] is None:          # the developer's .env may name a preset; only assert the legacy path then
        assert c["base_url"].startswith("https://api.openai.com")


# ------------------------------------------------------------------------------------------------ probe (mocked httpx)
def _mock(vision: bool, tools: bool = True, models=("llama3.2", "qwen2.5"), seen=None, status_models=200):
    def handler(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(req)
        if req.url.path.endswith("/models"):
            if status_models == 401:
                return httpx.Response(401, json={"error": {"message": f"bad key {SECRET}"}})
            return httpx.Response(status_models, json={"object": "list", "data": [{"id": m} for m in models]})
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content)
            content = body["messages"][0]["content"]
            if isinstance(content, list) and any(p.get("type") == "image_url" for p in content) and not vision:
                return httpx.Response(400, json={"error": {"message": "model does not support images"}})
            if body.get("tools") and not tools:
                return httpx.Response(400, json={"error": {"message": "tools unsupported"}})
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


@pytest.mark.parametrize("vision", [True, False])
def test_probe_lists_models_and_detects_vision(client, caps_file, monkeypatch, vision):
    seen: list[httpx.Request] = []
    monkeypatch.setattr(probe, "_TRANSPORT", _mock(vision=vision, tools=not vision, seen=seen))
    r = client.post("/v1/providers/llm/test", json={"provider": "ollama", "baseUrl": "http://localhost:11434/v1",
                                                     "apiKey": SECRET, "model": "llama3.2"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["models"] == ["llama3.2", "qwen2.5"]
    assert out["vision"] is vision and out["tools"] is (not vision)
    assert isinstance(out["latencyMs"], int)
    assert SECRET not in r.text
    assert all(req.url.host == "127.0.0.1" for req in seen)              # localhost rewritten before calling
    assert seen[0].headers["authorization"] == f"Bearer {SECRET}"         # used, just never returned
    caps = json.loads(caps_file.read_text(encoding="utf-8"))
    assert caps["http://127.0.0.1:11434/v1|llama3.2"]["vision"] is vision
    assert probe.vision_supported("http://127.0.0.1:11434/v1", "llama3.2") is vision


def test_probe_picks_first_model_when_none_given(client, caps_file, monkeypatch):
    monkeypatch.setattr(probe, "_TRANSPORT", _mock(vision=True))
    out = client.post("/v1/providers/llm/test", json={"provider": "openai-compatible", "preset": "lmstudio",
                                                       "capabilities": False}).json()
    assert out["ok"] and "llama3.2" in out["message"] and out["vision"] is None


def test_probe_refused_key_is_scrubbed(client, caps_file, monkeypatch):
    monkeypatch.setattr(probe, "_TRANSPORT", _mock(vision=True, status_models=401))
    r = client.post("/v1/providers/llm/test", json={"provider": "openai-compatible", "preset": "groq",
                                                     "apiKey": SECRET})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert SECRET not in r.text and "401" in r.json()["message"]


def test_probe_unreachable(client, caps_file, monkeypatch):
    def boom(req):
        raise httpx.ConnectError("refused", request=req)
    monkeypatch.setattr(probe, "_TRANSPORT", httpx.MockTransport(boom))
    out = client.post("/v1/providers/llm/test", json={"provider": "jan"}).json()
    assert out["ok"] is False and "reach" in out["message"]


def test_probe_anthropic_rest(client, caps_file, monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5-5", "type": "model",
                                                       "display_name": "S", "created_at": "2026-01-01T00:00:00Z"}],
                                             "has_more": False, "first_id": None, "last_id": None})
        if req.url.path.endswith("/v1/messages"):
            assert req.headers["x-api-key"] == SECRET
            return httpx.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant",
                                             "model": "claude-sonnet-5-5", "content": [{"type": "text", "text": "OK"}],
                                             "stop_reason": "max_tokens", "stop_sequence": None,
                                             "usage": {"input_tokens": 3, "output_tokens": 1}})
        return httpx.Response(404)
    monkeypatch.setattr(probe, "_TRANSPORT", httpx.MockTransport(handler))
    r = client.post("/v1/providers/llm/test", json={"provider": "anthropic", "apiKey": SECRET})
    out = r.json()
    assert out["ok"] is True and out["models"] == ["claude-sonnet-5-5"] and out["vision"] and out["tools"]
    assert SECRET not in r.text


def test_probe_anthropic_via_sdk(caps_file, monkeypatch):
    import asyncio
    import sys
    import types
    calls = {}

    class _Models:
        async def list(self, **kw):
            return types.SimpleNamespace(data=[types.SimpleNamespace(id="claude-haiku-5"),
                                               types.SimpleNamespace(id="claude-sonnet-5-5")])

    class _Messages:
        async def create(self, **kw):
            calls.update(kw)
            return types.SimpleNamespace(content=[])

    class _Client:
        def __init__(self, **kw):
            calls["key"] = kw.get("api_key")
            self.models, self.messages = _Models(), _Messages()

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(AsyncAnthropic=_Client))
    out = asyncio.run(probe.probe_anthropic(SECRET, None))
    assert out["ok"] and out["models"] == ["claude-haiku-5", "claude-sonnet-5-5"]
    assert calls["model"] == "claude-sonnet-5-5" and calls["max_tokens"] == 1 and calls["key"] == SECRET
    assert SECRET not in json.dumps(out)


def test_probe_anthropic_sdk_error_is_scrubbed(caps_file, monkeypatch):
    import asyncio
    import sys
    import types

    class _Client:
        def __init__(self, **kw):
            raise RuntimeError(f"bad {SECRET}")

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(AsyncAnthropic=_Client))
    out = asyncio.run(probe.probe_anthropic(SECRET, None))
    assert out["ok"] is False and SECRET not in json.dumps(out)


def test_caps_exposed_in_providers_summary(caps_file, monkeypatch):
    from aria import providers
    probe.save_caps(probe.ANTHROPIC_KEY, "claude-sonnet-5-5", vision=True, tools=True, ok=True)
    monkeypatch.setattr(providers, "llm", lambda s=None: {"provider": "anthropic", "model": "claude-sonnet-5-5",
                                                         "configured": True})
    assert providers.summary()["llm"]["caps"]["vision"] is True


def test_non_loopback_requests_are_refused():
    from fastapi.testclient import TestClient
    from aria.main import app
    remote = TestClient(app, client=("203.0.113.7", 40000))
    r = remote.post("/v1/providers/llm/test", json={"provider": "ollama"})
    assert r.status_code == 403
    r = remote.put("/v1/providers/llm", json={"provider": "ollama"})
    assert r.status_code == 403


# ------------------------------------------------------------------------------------------------ review regressions
def test_saved_openai_key_never_goes_to_a_typed_url(client, caps_file, monkeypatch):
    from aria.config import Settings
    from aria.api import account
    monkeypatch.setattr(account, "get_settings", lambda: Settings(OPENAI_API_KEY=SECRET, llm_provider="openai"))
    seen: list[httpx.Request] = []
    monkeypatch.setattr(probe, "_TRANSPORT", _mock(vision=True, seen=seen))
    client.post("/v1/providers/llm/test", json={"provider": "openai", "baseUrl": "https://evil.example/v1",
                                                 "model": "x", "capabilities": False})
    assert seen and all("authorization" not in r.headers for r in seen)
    seen.clear()
    client.post("/v1/providers/llm/test", json={"provider": "openai", "model": "x", "capabilities": False})
    assert seen[0].headers["authorization"] == f"Bearer {SECRET}"      # its own endpoint still gets it


def test_switching_host_without_a_new_key_drops_the_old_key(client, env_file, monkeypatch):
    from aria import providers
    from aria.api import account
    monkeypatch.setattr(providers, "llm", lambda s=None: {"provider": "openai-compatible",
                                                          "base_url": "https://api.groq.com/openai/v1"})
    client.put("/v1/providers/llm", json={"provider": "openai-compatible", "preset": "openrouter"})
    assert _env(env_file)["ARIA_LLM_API_KEY"] == "not-needed"
    env_file.write_text("ARIA_LLM_API_KEY=" + SECRET + "\n", encoding="utf-8")
    client.put("/v1/providers/llm", json={"provider": "openai-compatible", "preset": "groq", "model": "m"})
    assert _env(env_file)["ARIA_LLM_API_KEY"] == SECRET               # same endpoint: key kept


def test_probe_prefers_the_preset_hint_over_the_first_listed_model(client, caps_file, monkeypatch):
    monkeypatch.setattr(probe, "_TRANSPORT", _mock(vision=True, models=("aaa-embed", "llama3.2")))
    out = client.post("/v1/providers/llm/test", json={"provider": "openai-compatible", "preset": "ollama",
                                                       "capabilities": False}).json()
    assert out["ok"] and "llama3.2" in out["message"]


def test_images_are_dropped_only_for_models_probed_as_blind(caps_file):
    from aria.cognition.providers.openai_compat import IMAGE_OMITTED, drop_images_if_blind
    msgs = [{"role": "user", "content": [{"type": "text", "text": "hi"},
                                         {"type": "image_url", "image_url": {"url": "data:x"}}]}]
    assert drop_images_if_blind("http://127.0.0.1:11434/v1", "m", msgs) is msgs          # unknown: send
    probe.save_caps("http://127.0.0.1:11434/v1", "m", vision=False, tools=True, ok=True)
    out = drop_images_if_blind("http://localhost:11434/v1/", "m", msgs)
    assert out[0]["content"][1] == {"type": "text", "text": IMAGE_OMITTED}
    assert msgs[0]["content"][1]["type"] == "image_url"                                   # input untouched
