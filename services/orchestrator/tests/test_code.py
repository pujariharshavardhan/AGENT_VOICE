"""v1.4 coding capability: canvas artifacts, the sandbox, the `artifact.save` / `code.run` tools and the REST surface."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import time
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from aria.code import artifacts, sandbox
from aria.code.events import emit_result_events
from aria.tools.servers import code as code_server  # noqa: F401  (registers handlers)
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

SKILLS = Path(__file__).resolve().parent.parent / "skills"
HAS_MPL = importlib.util.find_spec("matplotlib") is not None
HAS_NODE = sandbox.node_path() is not None
OWNER, OTHER = "u_harsha", "u_guest"
ARTIFACT_KEYS = {"id", "version", "kind", "title", "content"}


def ctx(user: str = OWNER, session: str | None = "s_code_test") -> ToolContext:
    return ToolContext(user_id=user, user_name="T", user_email="", groups=["all"], tz="Asia/Kolkata",
                       session_id=session, turn_id="t_code_test")


def call(tool: str, args: dict, c: ToolContext | None = None):
    return asyncio.run(HANDLERS[tool](args, c or ctx()))


# ------------------------------------------------------------------------------------------------ artifact store
def test_artifact_create_version_and_contract_shape():
    a = artifacts.create(user_id=OWNER, title="Fib", kind="code", language="py", content="print(1)",
                         session_id="s_store")
    assert set(a) == ARTIFACT_KEYS | {"language", "runnable"}
    assert a["version"] == 1 and a["language"] == "python" and a["runnable"] is True and a["id"].startswith("art_")
    b = artifacts.add_version(a["id"], OWNER, "print(2)", author="user")
    assert b["version"] == 2 and b["content"] == "print(2)"
    assert artifacts.get_latest(a["id"], OWNER)["content"] == "print(2)"
    assert [h["author"] for h in artifacts.history(a["id"], OWNER)] == ["aria", "user"]
    # identical re-save by the same author does not mint a version
    assert artifacts.add_version(a["id"], OWNER, "print(2)", author="user")["version"] == 2

    doc = artifacts.create(user_id=OWNER, title="Notes", kind="markdown", content="# hi", session_id="s_store")
    assert "language" not in doc and doc["runnable"] is False
    assert [x["id"] for x in artifacts.list_for_session("s_store", OWNER)] == [a["id"], doc["id"]]
    assert artifacts.list_for_session("s_store", OWNER)[0]["version"] == 2


def test_artifact_ownership_and_validation():
    a = artifacts.create(user_id=OWNER, title="Mine", kind="code", language="python", content="x=1", session_id="s_own")
    assert artifacts.get_latest(a["id"], OTHER) is None
    assert artifacts.add_version(a["id"], OTHER, "pwned", author="user") is None
    assert artifacts.list_for_session("s_own", OTHER) == []
    assert artifacts.get_latest(a["id"], OWNER)["content"] == "x=1"
    with pytest.raises(artifacts.ArtifactError):
        artifacts.create(user_id=OWNER, title="x", kind="binary", content="")
    with pytest.raises(artifacts.ArtifactError):
        artifacts.create(user_id=OWNER, title="x", kind="code", content="a" * (artifacts.MAX_CONTENT + 1))


def test_artifact_save_tool_creates_then_versions():
    r = call("artifact.save", {"title": "Hello", "kind": "code", "language": "python", "content": "print('hi')"})
    art = r.data["artifact"]
    assert art["version"] == 1 and art["runnable"] and r.data["spoken"] == "I've put the code in the canvas."
    r2 = call("artifact.save", {"title": "Hello v2", "kind": "code", "content": "print('hi!')", "artifact_id": art["id"]})
    assert r2.data["artifact"]["version"] == 2 and r2.data["artifact"]["title"] == "Hello v2"
    assert "version 2" in r2.data["spoken"]
    with pytest.raises(ToolError):   # another user's artifact is invisible
        call("artifact.save", {"title": "x", "kind": "code", "content": "1", "artifact_id": art["id"]}, ctx(OTHER))

    events: list[dict] = []

    async def emit(e):
        events.append(e)
    assert asyncio.run(emit_result_events(emit, "t1", r.data)) == 1
    assert events == [{"t": "artifact", "turnId": "t1", "artifact": art}]


# ------------------------------------------------------------------------------------------------ sandbox
def test_sandbox_runs_python_and_reports_exit_codes():
    r = sandbox.run_code("print(2+2)")
    assert r.stdout.strip() == "4" and r.exit_code == 0 and not r.timed_out and r.limits["network"] == "allowed"
    assert r.spoken() == "It ran fine. The output is 4."
    assert sandbox.run_code("import sys; sys.exit(3)").exit_code == 3
    bad = sandbox.run_code("raise ValueError('boom')")
    assert bad.exit_code == 1 and "ValueError: boom" in bad.stderr and "runpy" not in bad.stderr
    assert "boom" in bad.spoken()
    assert sandbox.run_code("import sys; print(sys.stdin.read() == '')").stdout.strip() == "True"   # stdin closed
    with pytest.raises(sandbox.SandboxError):
        sandbox.run_code("puts 1", "ruby")


def test_sandbox_timeout_kills_process_tree():
    code = ("import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', 'import time\\nwhile True: time.sleep(0.1)'])\n"
            "while True: pass\n")
    t0 = time.monotonic()
    r = sandbox.run_code(code, timeout_s=2)
    assert time.monotonic() - t0 < 10
    assert r.timed_out and r.exit_code == -1 and "time limit" in r.stderr and "ran out of time" in r.spoken()


def test_sandbox_scrubs_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-planted-secret")
    monkeypatch.setenv("ARIA_PLANTED", "aria-planted-value")
    r = sandbox.run_code("import os\nprint(sorted(os.environ.items()))")
    assert r.exit_code == 0
    assert "sk-planted-secret" not in r.stdout and "OPENAI_API_KEY" not in r.stdout
    assert "ARIA_" not in r.stdout and "aria-planted-value" not in r.stdout


def test_sandbox_caps_output():
    r = sandbox.run_code("print('x' * 300_000)\nimport sys\nsys.stderr.write('e' * 100_000)")
    assert r.truncated and r.exit_code == 0
    assert len(r.stdout.encode()) < sandbox.OUTPUT_CAP + 200 and "output truncated" in r.stdout
    assert len(r.stderr.encode()) < sandbox.OUTPUT_CAP + 200


@pytest.mark.skipif(not HAS_MPL, reason="matplotlib not installed")
def test_sandbox_collects_matplotlib_images(tmp_path):
    code = ("import matplotlib.pyplot as plt\n"
            "plt.plot([1, 2, 3], [1, 4, 9]); plt.title('squares'); plt.show()\n"
            "plt.figure(); plt.bar(['a', 'b'], [3, 5])\n")      # second figure left open → saved at exit
    r = sandbox.run_code(code, media_dir=tmp_path)
    assert r.exit_code == 0, r.stderr
    assert len(r.images) == 2 and all(u.startswith("/v1/media/") and u.endswith(".png") for u in r.images)
    for u in r.images:
        assert (tmp_path / u.rsplit("/", 1)[1]).read_bytes().startswith(b"\x89PNG")
    card = r.card("art_000000000000")
    assert card["kind"] == "code_run" and card["artifactId"] == "art_000000000000" and card["images"] == r.images


@pytest.mark.skipif(not HAS_NODE, reason="node not on PATH")
def test_sandbox_runs_javascript():
    r = sandbox.run_code("console.log(2 + 2); console.log(Object.keys(process.env).some(k => k.startsWith('ARIA_')))",
                         "javascript")
    assert r.stdout.split() == ["4", "false"] and r.exit_code == 0


def test_code_run_tool_card():
    r = call("code.run", {"code": "print('hello from sandbox')", "language": "python"})
    card = r.data["card"]
    assert set(card) == {"kind", "language", "stdout", "stderr", "exitCode", "ms", "images"}
    assert card["kind"] == "code_run" and card["stdout"].strip() == "hello from sandbox" and card["exitCode"] == 0
    assert r.data["sandbox"]["network"] == "allowed" and r.data["spoken"]
    a = artifacts.create(user_id=OWNER, title="Run me", kind="code", language="python", content="print(6*7)")
    r = call("code.run", {"artifact_id": a["id"]})
    assert r.data["card"]["stdout"].strip() == "42" and r.data["card"]["artifactId"] == a["id"]
    with pytest.raises(ToolError):
        call("code.run", {"artifact_id": a["id"]}, ctx(OTHER))
    with pytest.raises(ToolError):
        call("code.run", {"language": "python"})


# ------------------------------------------------------------------------------------------------ manifests
@pytest.mark.parametrize("name,tier,scope", [("artifact.save", 0, "code:write"), ("code.run", 2, "code:run")])
def test_manifests_validate(name, tier, scope):
    raw = yaml.safe_load((SKILLS / f"{name}.yaml").read_text(encoding="utf-8"))
    assert raw["name"] == name and raw["risk_tier"] == tier and raw["scopes"] == [scope]
    assert raw["input_schema"]["additionalProperties"] is False and raw["describe_for_model"]
    Draft202012Validator.check_schema(raw["input_schema"])
    v = Draft202012Validator(raw["input_schema"])
    good = ({"title": "t", "kind": "code", "content": "x"} if name == "artifact.save"
            else {"code": "print(1)", "language": "python"})
    assert not list(v.iter_errors(good))
    assert list(v.iter_errors({**good, "evil": 1}))
    assert name in HANDLERS


# ------------------------------------------------------------------------------------------------ REST
@pytest.fixture
def api(client):
    from aria.api import artifacts as artifacts_api
    from aria.main import app
    if not any(getattr(r, "path", "") == "/v1/artifacts/{artifact_id}" for r in app.routes):
        app.include_router(artifacts_api.router)
    return client


def test_rest_owner_scoping_and_edit(api):
    a = artifacts.create(user_id=OWNER, title="REST", kind="code", language="python", content="print(1)",
                         session_id="s_rest")
    me, guest = {"X-ARIA-User": OWNER}, {"X-ARIA-User": OTHER}
    got = api.get(f"/v1/artifacts/{a['id']}", headers=me)
    assert got.status_code == 200 and got.json() == a
    assert api.get(f"/v1/artifacts/{a['id']}", headers=guest).status_code == 404
    assert api.put(f"/v1/artifacts/{a['id']}", json={"content": "pwned"}, headers=guest).status_code == 404
    assert api.post(f"/v1/artifacts/{a['id']}/run", headers=guest).status_code == 404
    ed = api.put(f"/v1/artifacts/{a['id']}", json={"content": "print(2)"}, headers=me).json()
    assert ed["version"] == 2 and ed["content"] == "print(2)"
    assert artifacts.history(a["id"], OWNER)[-1]["author"] == "user"
    assert [x["id"] for x in api.get("/v1/sessions/s_rest/artifacts", headers=me).json()] == [a["id"]]
    assert api.get("/v1/sessions/s_rest/artifacts", headers=guest).json() == []
    doc = artifacts.create(user_id=OWNER, title="Doc", kind="markdown", content="# x")
    assert api.post(f"/v1/artifacts/{doc['id']}/run", headers=me).status_code == 409


def test_rest_run_goes_through_approval(api, monkeypatch):
    """Run → tier-2 confirmation → approve → the sandbox runs through gateway.execute_approved."""
    from aria.api.deps import current_user
    from aria.db import User
    from aria.main import app
    from aria.orchestration import policy

    monkeypatch.setattr(policy, "AGENT_SCOPES", [*policy.AGENT_SCOPES, "code:*"])
    app.dependency_overrides[current_user] = lambda: User(id=OWNER, name="T", email="", timezone="Asia/Kolkata",
                                                          groups=["all"], scopes=["code:run", "code:write"])
    try:
        a = artifacts.create(user_id=OWNER, title="Approve me", kind="code", language="python",
                             content="print(sum(range(10)))")
        r = api.post(f"/v1/artifacts/{a['id']}/run")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "awaiting_approval" and body["approvalId"]
        res = api.post(f"/v1/approvals/{body['approvalId']}", json={"decision": "approve"}).json()
        assert res["ok"] and "exit 0" in res["summary"]
    finally:
        app.dependency_overrides.pop(current_user, None)
