"""code-edit — in-place patching with exact hunks (match / missing / ambiguous), the shrink guard, syntax checks,
the approval diff preview, workspace rules (reading, redaction, cached brief) and running a script file in its own
folder under the sandbox limits. Files live in a temporary fake home; nothing outside it is touched."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from aria.code import guide
from aria.tools.servers import codeedit, localfs
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / "Documents" / "proj").mkdir(parents=True)
    monkeypatch.setattr(localfs, "home", lambda: h.resolve())
    monkeypatch.delenv("ARIA_WORKSPACE_ROOTS", raising=False)
    localfs.WORKSPACES.clear()
    return h


def ctx():
    return ToolContext(user_id="u_code", user_name="H", user_email="h@x", groups=[], tz="Asia/Kolkata",
                       session_id="s_code")


def run(name, **args):
    return asyncio.run(HANDLERS[name](args, ctx()))


PY = "def greet(name):\n    return 'hi ' + name\n\n\ndef add(a, b):\n    return a + b\n\n\nprint(greet('x'))\n"


def _file(home, name="app.py", text=PY):
    p = home / "Documents" / "proj" / name
    p.write_text(text, encoding="utf-8", newline="")
    return p


# ------------------------------------------------------------------------------------------------ hunks
def test_tools_registered():
    assert "files.patch" in HANDLERS and "code.run_file" in HANDLERS


def test_exact_hunk_applies_and_reports_diff(home):
    p = _file(home)
    r = run("files.patch", path="Documents/proj/app.py",
            edits=[{"find": "return 'hi ' + name", "replace": "return f'hello {name}'"}])
    assert "return f'hello {name}'" in p.read_text()
    assert r.data["added"] == 1 and r.data["removed"] == 1
    assert "-    return 'hi ' + name" in r.data["diff"] and "+    return f'hello {name}'" in r.data["diff"]
    assert r.data["journalId"]                                   # snapshotted for "undo that"


def test_missing_hunk_is_refused_and_file_untouched(home):
    p = _file(home)
    with pytest.raises(ToolError, match="doesn't match"):
        run("files.patch", path="Documents/proj/app.py", edits=[{"find": "return a * b", "replace": "x"}])
    assert p.read_text() == PY


def test_ambiguous_hunk_is_refused(home):
    p = _file(home, text="x = 1\ny = 2\nx = 1\n")
    with pytest.raises(ToolError, match="matches 2 places"):
        run("files.patch", path="Documents/proj/app.py", edits=[{"find": "x = 1", "replace": "x = 3"}])
    assert p.read_text() == "x = 1\ny = 2\nx = 1\n"


def test_edits_apply_in_order_and_keep_crlf(home):
    p = home / "Documents" / "proj" / "notes.txt"
    p.write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    run("files.patch", path="Documents/proj/notes.txt",
        edits=[{"find": "beta", "replace": "BETA"}, {"find": "BETA\ngamma", "replace": "BETA\nGAMMA"}])
    assert p.read_bytes() == b"alpha\r\nBETA\r\nGAMMA\r\n"


def test_unified_diff_applies(home):
    p = _file(home)
    diff = ("--- a/app.py\n+++ b/app.py\n@@ -5,2 +5,2 @@\n def add(a, b):\n-    return a + b\n+    return a + b + 0\n")
    r = run("files.patch", path="Documents/proj/app.py", unified_diff=diff)
    assert "return a + b + 0" in p.read_text() and r.data["added"] == 1


def test_expected_hash_guards_stale_reads(home):
    p = _file(home)
    good = codeedit.content_hash(p.read_bytes())
    with pytest.raises(ToolError, match="changed since"):
        run("files.patch", path="Documents/proj/app.py", expected_hash="deadbeef00",
            edits=[{"find": "a + b", "replace": "b + a"}])
    run("files.patch", path="Documents/proj/app.py", expected_hash=good[:12],
        edits=[{"find": "a + b", "replace": "b + a"}])
    assert "b + a" in p.read_text()


# ------------------------------------------------------------------------------------------------ guards
def test_shrink_guard_blocks_large_deletion_unless_allowed(home):
    body = "".join(f"line {i}\n" for i in range(100))
    p = _file(home, "big.txt", body)
    cut = "".join(f"line {i}\n" for i in range(10, 100))
    with pytest.raises(ToolError, match=r"remove \d+%"):
        run("files.patch", path="Documents/proj/big.txt", edits=[{"find": cut, "replace": ""}])
    assert p.read_text() == body
    run("files.patch", path="Documents/proj/big.txt", edits=[{"find": cut, "replace": ""}], allow_large_delete=True)
    assert p.read_text() == "".join(f"line {i}\n" for i in range(10))


@pytest.mark.parametrize("name,text,find,repl", [
    ("app.py", PY, "def add(a, b):", "def add(a, b)"),
    ("cfg.json", '{"a": 1, "b": 2}\n', '"b": 2', '"b": 2,'),
    ("cfg.yaml", "a: 1\nb: [1, 2]\n", "b: [1, 2]", "b: [1, 2"),
    ("cfg.toml", 'a = 1\nb = "x"\n', 'b = "x"', 'b = "x'),
])
def test_syntax_error_blocks_the_write(home, name, text, find, repl):
    p = _file(home, name, text)
    with pytest.raises(ToolError, match="would break"):
        run("files.patch", path=f"Documents/proj/{name}", edits=[{"find": find, "replace": repl}])
    assert p.read_text() == text


def test_already_broken_file_can_still_be_patched(home):
    p = _file(home, "half.py", "def f(:\n    pass\nx = 1\n")
    r = run("files.patch", path="Documents/proj/half.py", edits=[{"find": "x = 1", "replace": "x = 2"}])
    assert "x = 2" in p.read_text() and r.data["warning"]


def test_secret_and_outside_paths_refused(home, tmp_path):
    (home / "Documents" / "proj" / ".env").write_text("K=1")
    with pytest.raises(ToolError):
        run("files.patch", path="Documents/proj/.env", edits=[{"find": "K=1", "replace": "K=2"}])
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n")
    with pytest.raises(ToolError):
        run("files.patch", path=str(outside), edits=[{"find": "x = 1", "replace": "x = 2"}])


# ------------------------------------------------------------------------------------------------ compute_diff
def test_compute_diff_previews_without_writing(home):
    p = _file(home)
    d = codeedit.compute_diff("Documents/proj/app.py", {"edits": [{"find": "a + b", "replace": "a - b"}]})
    assert d["ok"] and d["added"] == 1 and d["removed"] == 1 and d["file"] == "app.py"
    assert d["diff"].startswith("--- a/app.py\n+++ b/app.py\n@@")
    assert p.read_text() == PY
    bad = codeedit.compute_diff("Documents/proj/app.py", {"edits": [{"find": "nope", "replace": "x"}]})
    assert bad["ok"] is False and "doesn't match" in bad["error"] and bad["diff"] == ""


# ------------------------------------------------------------------------------------------------ workspace rules
def test_workspace_rules_reads_and_redacts(tmp_path):
    proj = tmp_path / "repo"
    (proj / ".github").mkdir(parents=True)
    (proj / "AGENTS.md").write_text("# Rules\nUse ruff.\nOPENAI_API_KEY=sk-abcdefghijklmnopqrstuvwx1234\n"
                                    "password: hunter2hunter2\nKey placeholder: API_KEY=<your-key>\n")
    (proj / "CLAUDE.md").write_text("Run pytest -q before committing.\nTOKEN=ghp_" + "a" * 36 + "\n")
    (proj / ".github" / "CONTRIBUTING.md").write_text("Small PRs please.\n")
    (proj / "pyproject.toml").write_text('[project]\nname = "demo"\nrequires-python = ">=3.11"\n'
                                         'dependencies = ["fastapi>=0.1", "sqlalchemy"]\n'
                                         '[tool.pytest.ini_options]\naddopts = "-q"\n')
    (proj / "package.json").write_text('{"name": "web", "devDependencies": {"typescript": "5", "vite": "8"},'
                                       ' "scripts": {"test": "vitest run", "build": "vite build"}}')

    def boom(_prompt):
        raise AssertionError("no brief needed when rules files exist")

    r = asyncio.run(guide.workspace_rules(proj, llm=boom, cache_dir=tmp_path / "briefs"))
    names = [f["name"] for f in r["files"]]
    assert names == ["AGENTS.md", "CLAUDE.md", ".github/CONTRIBUTING.md"]
    assert "Use ruff." in r["rules"] and "Run pytest" in r["rules"] and "Small PRs" in r["rules"]
    for secret in ("sk-abcdefghijklmnopqrstuvwx1234", "hunter2hunter2", "ghp_" + "a" * 36):
        assert secret not in r["text"]
    assert "API_KEY=<your-key>" in r["rules"]                  # placeholders survive
    assert r["redactions"] >= 3 and r["brief"] is None
    stack = " ".join(r["stack"])
    assert "Python project “demo”" in stack and "fastapi" in stack and "TypeScript" in stack
    assert "test → vitest run" in stack


def test_workspace_rules_cap(tmp_path):
    proj = tmp_path / "big"
    proj.mkdir()
    (proj / "AGENTS.md").write_text("rule\n" * 10_000)
    (proj / "CLAUDE.md").write_text("more\n" * 10_000)
    r = asyncio.run(guide.workspace_rules(proj, cache_dir=tmp_path / "b"))
    assert len(r["rules"]) <= guide.MAX_RULES_CHARS
    assert r["files"][0]["truncated"]


def test_brief_generated_once_and_cached(tmp_path):
    proj = tmp_path / "norules"
    (proj / "src").mkdir(parents=True)
    (proj / "package.json").write_text('{"name": "x", "dependencies": {"react": "19"}}')
    calls = []

    async def fake_llm(prompt):
        calls.append(prompt)
        return "<think>hidden</think>\n" + "\n".join(f"fact {i} key=sk-{'z' * 20}" for i in range(15))

    cache = tmp_path / "briefs"
    r1 = asyncio.run(guide.workspace_rules(proj, llm=fake_llm, cache_dir=cache))
    assert r1["briefSource"] == "generated" and len(r1["brief"].splitlines()) == 10
    assert "hidden" not in r1["brief"] and "sk-zzzz" not in r1["brief"]
    assert "react" in calls[0]
    r2 = asyncio.run(guide.workspace_rules(proj, llm=fake_llm, cache_dir=cache))
    assert r2["briefSource"] == "cache" and r2["brief"] == r1["brief"] and len(calls) == 1
    assert list(cache.glob("*.md"))
    (proj / "README.md").write_text("changed")                  # fingerprint changes -> regenerated
    asyncio.run(guide.workspace_rules(proj, llm=fake_llm, cache_dir=cache))
    assert len(calls) == 2


def test_brief_falls_back_without_llm(tmp_path):
    proj = tmp_path / "plain"
    (proj / "tests").mkdir(parents=True)

    def broken(_):
        raise RuntimeError("offline")

    r = asyncio.run(guide.workspace_rules(proj, llm=broken, cache_dir=tmp_path / "c"))
    assert r["briefSource"] == "fallback" and "plain" in r["brief"]
    assert not list((tmp_path / "c").glob("*.md")) if (tmp_path / "c").exists() else True


def test_workspace_api_route(home):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from aria.api import workspace_api

    proj = home / "Documents" / "proj"
    (proj / "AGENTS.md").write_text("Be nice. secret=abcdefgh12345\n")
    app = FastAPI()
    app.include_router(workspace_api.router)
    app.dependency_overrides[workspace_api.current_user] = lambda: object()
    c = TestClient(app)
    r = c.get("/v1/workspace/brief", params={"path": "Documents/proj", "generate": "false"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["files"][0]["name"] == "AGENTS.md" and "abcdefgh12345" not in body["rules"]
    assert c.get("/v1/workspace/brief", params={"path": "C:/Windows"}).status_code in (403, 404)
    assert c.get("/v1/workspace/brief").status_code == 422


# ------------------------------------------------------------------------------------------------ run_file
def test_run_file_runs_in_its_own_folder(home):
    proj = home / "Documents" / "proj"
    (proj / "helper.py").write_text("VALUE = 41\n")
    (proj / "data.txt").write_text("from-data-file")
    (proj / "main.py").write_text("import os, sys\nimport helper\nprint(os.getcwd())\n"
                                  "print(open('data.txt').read())\nprint(helper.VALUE + 1, sys.argv[1:])\n"
                                  "print('KEY' if os.environ.get('ANTHROPIC_API_KEY') else 'nokey')\n")
    r = run("code.run_file", path="Documents/proj/main.py", args=["--x"], timeout_s=30)
    out = r.data["stdout"].splitlines()
    assert r.data["exitCode"] == 0, r.data["stderr"]
    assert Path(out[0]).resolve() == proj.resolve()
    assert out[1] == "from-data-file" and out[2] == "42 ['--x']" and out[3] == "nokey"
    assert r.data["card"]["kind"] == "code_run" and "ran fine" in r.data["spoken"]


def test_run_file_timeout(home):
    (home / "Documents" / "proj" / "slow.py").write_text("import time\nprint('start', flush=True)\ntime.sleep(30)\n")
    r = run("code.run_file", path="Documents/proj/slow.py", timeout_s=1)
    assert r.data["timedOut"] and r.data["exitCode"] == -1
    assert "start" in r.data["stdout"] and r.data["ms"] < 15_000


def test_run_file_failure_and_bad_type(home):
    (home / "Documents" / "proj" / "bad.py").write_text("raise ValueError('nope')\n")
    r = run("code.run_file", path="Documents/proj/bad.py")
    assert r.data["exitCode"] != 0 and "ValueError" in r.data["stderr"] and "failed" in r.data["spoken"]
    (home / "Documents" / "proj" / "x.txt").write_text("hi")
    with pytest.raises(ToolError, match="Python or JavaScript"):
        run("code.run_file", path="Documents/proj/x.txt")


def test_run_file_prefers_project_venv(home):
    proj = home / "Documents" / "proj"
    (proj / "pyproject.toml").write_text('[project]\nname="p"\n')
    sub = proj / "scripts"
    sub.mkdir()
    exe_dir = proj / ".venv" / ("Scripts" if sys.platform == "win32" else "bin")
    exe_dir.mkdir(parents=True)
    exe = exe_dir / ("python.exe" if sys.platform == "win32" else "python")
    exe.write_bytes(b"")
    assert codeedit._venv_python(sub, codeedit._project_root(sub)) == exe
    assert codeedit._project_root(sub) == proj


def test_unified_diff_header_line_picks_between_duplicates():
    from aria.tools.servers.codeedit import apply_unified
    text = "x\ny\nfoo\nbar\nz\nfoo\nbar\n"
    assert apply_unified(text, "@@ -6,2 +6,2 @@\n foo\n-bar\n+BAZ\n") == "x\ny\nfoo\nbar\nz\nfoo\nBAZ\n"
    assert apply_unified(text, "@@ -3,2 +3,2 @@\n foo\n-bar\n+BAZ\n") == "x\ny\nfoo\nBAZ\nz\nfoo\nbar\n"
