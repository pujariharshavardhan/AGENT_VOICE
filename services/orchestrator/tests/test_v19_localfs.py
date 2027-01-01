"""v1.9 — this computer's files: open/list/find/read/write + working folder, inside safe roots only."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from aria.tools.servers import localfs
from aria.tools.servers.base import ToolContext, ToolError


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Desktop", "Documents", "Downloads", ".ssh", "AppData/Roaming"):
        (h / d).mkdir(parents=True)
    (h / "Downloads" / "resume_2026.pdf").write_bytes(b"%PDF-1.4")
    (h / "Downloads" / "notes.txt").write_text("buy milk\ncall mom\n")
    (h / "Documents" / "project").mkdir()
    (h / "Documents" / "project" / "app.py").write_text("print('hi')\n")
    (h / "Documents" / ".env").write_text("SECRET=1")
    (h / ".ssh" / "id_rsa").write_text("KEY")
    monkeypatch.setattr(localfs, "home", lambda: h.resolve())
    monkeypatch.delenv("ARIA_WORKSPACE_ROOTS", raising=False)
    localfs.WORKSPACES.clear()
    return h


def ctx(session="s1"):
    return ToolContext(user_id="u", user_name="H", user_email="h@x", groups=[], tz="Asia/Kolkata", session_id=session)


def run(fn, **args):
    return asyncio.run(fn(args, ctx()))


def test_known_folder_names_resolve(home):
    assert localfs.resolve("downloads") == (home / "Downloads").resolve()
    assert localfs.resolve("my documents") == (home / "Documents").resolve()
    assert localfs.resolve("Downloads/notes.txt") == (home / "Downloads" / "notes.txt").resolve()


def test_system_secret_and_outside_paths_are_refused(home, tmp_path):
    for bad in ("C:/Windows/System32", str(tmp_path), "../../etc", "~/.ssh/id_rsa", "Documents/.env", "~/AppData/Roaming"):
        with pytest.raises(ToolError):
            localfs.resolve(bad)


def test_list_hides_secrets_and_find_matches_names(home):
    r = run(localfs.files_list, path="Documents", include_hidden=True)
    assert [i["name"] for i in r.data["items"]] == ["project"]          # .env never listed
    r = run(localfs.files_find, query="resume")
    assert [i["name"] for i in r.data["items"]] == ["resume_2026.pdf"]
    r = run(localfs.files_find, query="*.py", path="Documents")
    assert r.data["items"][0]["name"] == "app.py"


def test_read_text_but_not_binary_or_secrets(home):
    assert "call mom" in run(localfs.files_read, path="Downloads/notes.txt").data["content"]
    with pytest.raises(ToolError):
        run(localfs.files_read, path="Downloads/resume_2026.pdf")
    with pytest.raises(ToolError):
        run(localfs.files_read, path="Documents/.env")


def test_write_creates_but_never_silently_overwrites(home):
    run(localfs.files_write, path="Desktop/todo.md", content="- ship it\n")
    assert (home / "Desktop" / "todo.md").read_text() == "- ship it\n"
    with pytest.raises(ToolError):
        run(localfs.files_write, path="Desktop/todo.md", content="oops")      # exists: needs mode=overwrite
    run(localfs.files_write, path="Desktop/todo.md", content="- test it\n", mode="append")
    assert (home / "Desktop" / "todo.md").read_text() == "- ship it\n- test it\n"
    with pytest.raises(ToolError):
        run(localfs.files_write, path="Desktop/evil.exe", content="MZ")


def test_working_folder_makes_relative_paths_land_there(home):
    run(localfs.workspace_set, path="Documents/project")
    assert "print" in run(localfs.files_read, path="app.py").data["content"]
    run(localfs.files_write, path="README.md", content="# Project\n")
    assert (home / "Documents" / "project" / "README.md").exists()


def test_write_tool_needs_confirmation_and_reads_do_not(client):
    from aria.tools.registry import registry
    assert registry.get("files.write").risk_tier == 2
    assert all(registry.get(n).risk_tier == 0 for n in ("files.list", "files.find", "files.read", "workspace.set"))
    assert registry.get("folders.open").risk_tier == 1


def test_every_enabled_tool_is_actually_permitted_for_the_owner(client):
    """The gap that made file requests fail end to end: a tool whose scope nobody holds is dead on arrival."""
    from aria.orchestration.policy import scope_granted
    from aria.seed import SCOPES_FULL
    from aria.tools.registry import registry
    dead = [(m.name, s) for m in registry.enabled() for s in m.scopes if not scope_granted(s, SCOPES_FULL)]
    assert not dead, dead
