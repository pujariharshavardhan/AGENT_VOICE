"""file-ops-undo — move/copy/rename/new folder/trash inside safe roots, the file journal and "undo that", richer find."""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest

from aria.tools import file_journal
from aria.tools.servers import localfs
from aria.tools.servers.base import ToolContext, ToolError

USER = "u_harsha"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Desktop", "Documents", "Downloads", ".ssh", "AppData/Roaming"):
        (h / d).mkdir(parents=True)
    (h / "Downloads" / "report.pdf").write_bytes(b"%PDF-1.4 quarterly")
    (h / "Downloads" / "notes.txt").write_text("buy milk\ncall mom\n")
    (h / "Documents" / "project").mkdir()
    (h / "Documents" / "project" / "app.py").write_text("print('hi')\n")
    (h / "Documents" / ".env").write_text("SECRET=1")
    (h / ".ssh" / "id_rsa").write_text("KEY")
    monkeypatch.setattr(localfs, "home", lambda: h.resolve())
    monkeypatch.delenv("ARIA_WORKSPACE_ROOTS", raising=False)
    monkeypatch.setattr(file_journal, "SNAPSHOT_DIR", tmp_path / "snapshots")
    localfs.WORKSPACES.clear()
    return h.resolve()


@pytest.fixture
def recycled(monkeypatch):
    """The Windows shell call is mocked: 'recycling' removes the path and remembers it."""
    import shutil
    calls: list[list[str]] = []

    def fake(paths):
        calls.append(list(paths))
        for p in paths:
            (shutil.rmtree if Path(p).is_dir() else os.remove)(p)
    monkeypatch.setattr(file_journal.platform, "system", lambda: "Windows")
    monkeypatch.setattr(file_journal, "_shell_recycle", fake)
    return calls


_SESSION = {"n": 0}


@pytest.fixture
def session():
    _SESSION["n"] += 1
    return f"s_fileops_{_SESSION['n']}_{time.time_ns()}"


def ctx(session):
    return ToolContext(user_id=USER, user_name="H", user_email="h@x", groups=[], tz="Asia/Kolkata", session_id=session)


def run(fn, session, **args):
    return asyncio.run(fn(args, ctx(session)))


def undo(session, **args):
    return run(localfs.files_undo, session, **args)


# ------------------------------------------------------------------------------------------------ move / rename
def test_move_into_folder_and_undo(home, session):
    r = run(localfs.files_move, session, source="Downloads/report.pdf", destination="Documents")
    assert (home / "Documents" / "report.pdf").exists() and not (home / "Downloads" / "report.pdf").exists()
    assert r.data["card"]["undo"]["endpoint"].endswith(r.data["journalId"])
    u = undo(session)
    assert u.data["status"] == "undone"
    assert (home / "Downloads" / "report.pdf").exists() and not (home / "Documents" / "report.pdf").exists()


def test_move_conflict_never_overwrites_and_suggests_free_name(home, session):
    (home / "Documents" / "report.pdf").write_bytes(b"other")
    with pytest.raises(ToolError, match=r"report \(2\)\.pdf"):
        run(localfs.files_move, session, source="Downloads/report.pdf", destination="Documents")
    assert (home / "Documents" / "report.pdf").read_bytes() == b"other"
    assert (home / "Downloads" / "report.pdf").exists()


def test_move_folder_into_itself_and_main_folders_refused(home, session):
    with pytest.raises(ToolError):
        run(localfs.files_move, session, source="Documents/project", destination="Documents/project")
    with pytest.raises(ToolError):
        run(localfs.files_move, session, source="~", destination="Documents")
    with pytest.raises(ToolError, match="main folders"):
        run(localfs.files_move, session, source="Downloads", destination="Documents")
    with pytest.raises(ToolError, match="main folders"):
        run(localfs.files_rename, session, path="Desktop", new_name="Old desktop")


def test_rename_keeps_extension_refuses_conflict_and_undoes(home, session):
    r = run(localfs.files_rename, session, path="Downloads/report.pdf", new_name="final")
    assert r.data["path"].endswith("final.pdf") and (home / "Downloads" / "final.pdf").exists()
    with pytest.raises(ToolError, match=r"notes \(2\)\.txt"):
        run(localfs.files_rename, session, path="Downloads/final.pdf", new_name="notes.txt")
    with pytest.raises(ToolError):
        run(localfs.files_rename, session, path="Downloads/final.pdf", new_name="../escape.pdf")
    assert undo(session).data["status"] == "undone"
    assert (home / "Downloads" / "report.pdf").exists() and not (home / "Downloads" / "final.pdf").exists()


# ------------------------------------------------------------------------------------------------ deny rules
def test_deny_list_and_outside_roots_are_refused(home, tmp_path, session):
    outside = tmp_path / "outside"
    outside.mkdir()
    cases = [
        (localfs.files_move, dict(source="Documents/.env", destination="Desktop")),
        (localfs.files_move, dict(source="Downloads/notes.txt", destination="~/.ssh")),
        (localfs.files_move, dict(source="Downloads/notes.txt", destination=str(outside))),
        (localfs.files_copy, dict(source="~/.ssh/id_rsa", destination="Desktop")),
        (localfs.files_copy, dict(source="Downloads/notes.txt", destination="C:/Windows")),
        (localfs.files_rename, dict(path="Downloads/notes.txt", new_name=".env")),
        (localfs.folders_create, dict(path="~/AppData/Roaming/evil")),
        (localfs.folders_create, dict(path=str(outside / "x"))),
        (localfs.files_trash, dict(path="Documents/.env")),
        (localfs.files_trash, dict(path="Documents")),
    ]
    for fn, args in cases:
        with pytest.raises(ToolError):
            run(fn, session, **args)
    assert (home / "Documents" / ".env").exists() and not any(outside.iterdir())


# ------------------------------------------------------------------------------------------------ copy / mkdir
def test_copy_file_folder_conflict_and_undo(home, session, recycled):
    r = run(localfs.files_copy, session, source="Downloads/notes.txt", destination="Downloads")
    assert Path(r.data["path"]).name == "notes (2).txt"                # copy into the same folder
    (home / "Documents" / "project" / ".env").write_text("X=1")
    r = run(localfs.files_copy, session, source="Documents/project", destination="Desktop")
    copied = home / "Desktop" / "project"
    assert (copied / "app.py").exists() and not (copied / ".env").exists()   # secrets are not duplicated
    with pytest.raises(ToolError, match=r"project \(2\)"):
        run(localfs.files_copy, session, source="Documents/project", destination="Desktop")
    assert undo(session).data["status"] == "undone"
    assert not copied.exists() and recycled[-1] == [str(copied)]


def test_copy_folder_caps(home, session, monkeypatch):
    monkeypatch.setattr(localfs, "COPY_MAX_FILES", 2)
    for i in range(4):
        (home / "Documents" / "project" / f"f{i}.txt").write_text("x")
    with pytest.raises(ToolError, match="too big"):
        run(localfs.files_copy, session, source="Documents/project", destination="Desktop")
    assert not (home / "Desktop" / "project").exists()


def test_folder_create_conflict_and_undo(home, session):
    run(localfs.folders_create, session, path="Documents/Taxes/2026")
    assert (home / "Documents" / "Taxes" / "2026").is_dir()
    with pytest.raises(ToolError, match=r"2026 \(2\)"):
        run(localfs.folders_create, session, path="Documents/Taxes/2026")
    assert undo(session).data["status"] == "undone"
    assert not (home / "Documents" / "Taxes").exists()                 # both new levels removed


def test_folder_undo_refuses_when_not_empty(home, session):
    run(localfs.folders_create, session, path="Documents/Inbox")
    (home / "Documents" / "Inbox" / "keep.txt").write_text("mine")
    with pytest.raises(ToolError, match="isn't empty"):
        undo(session, force=True)
    assert (home / "Documents" / "Inbox" / "keep.txt").exists()


# ------------------------------------------------------------------------------------------------ write + undo
def test_overwrite_snapshot_is_restored_by_undo(home, session):
    p = home / "Downloads" / "notes.txt"
    r = run(localfs.files_write, session, path="Downloads/notes.txt", content="replaced\n", mode="overwrite")
    assert p.read_text() == "replaced\n" and r.data["card"]["undo"]
    u = undo(session)
    assert u.data["status"] == "undone"
    assert p.read_text() == "buy milk\ncall mom\n"


def test_append_and_create_are_undoable(home, session, recycled):
    p = home / "Downloads" / "notes.txt"
    run(localfs.files_write, session, path="Downloads/notes.txt", content="pay rent\n", mode="append")
    undo(session)
    assert p.read_text() == "buy milk\ncall mom\n"
    run(localfs.files_write, session, path="Desktop/todo.md", content="- ship\n")
    assert undo(session).data["status"] == "undone"
    assert not (home / "Desktop" / "todo.md").exists() and recycled


def test_big_overwrite_is_journaled_as_irreversible(home, session, monkeypatch):
    monkeypatch.setattr(file_journal, "MAX_SNAPSHOT", 4)
    r = run(localfs.files_write, session, path="Downloads/notes.txt", content="new", mode="overwrite")
    assert "undo" not in r.data["card"]
    assert undo(session, journal_id=r.data["journalId"]).data["status"] == "not_reversible"
    assert (home / "Downloads" / "notes.txt").read_text() == "new"


def test_changed_since_needs_confirmation_then_force(home, session):
    p = home / "Downloads" / "notes.txt"
    run(localfs.files_write, session, path="Downloads/notes.txt", content="v2\n", mode="overwrite")
    p.write_text("v3 edited by the user afterwards\n")
    u = undo(session)
    assert u.data["status"] == "needs_confirmation"
    assert p.read_text().startswith("v3")                              # untouched until confirmed
    # the tier-1 tool never overrides the user's later edits, even when asked to
    assert undo(session, force=True).data["status"] == "needs_confirmation"
    assert p.read_text().startswith("v3")
    assert undo(session).data.get("next") == "files.undo_force"
    assert run(localfs.files_undo_force, session).data["status"] == "undone"
    assert p.read_text() == "buy milk\ncall mom\n"


def test_undo_twice_walks_back_and_then_says_nothing(home, session):
    run(localfs.files_rename, session, path="Downloads/notes.txt", new_name="a")
    run(localfs.files_rename, session, path="Downloads/a.txt", new_name="b")
    undo(session)
    assert (home / "Downloads" / "a.txt").exists()
    undo(session)
    assert (home / "Downloads" / "notes.txt").exists()
    other = session + "_fresh"
    # nothing left in this chat, and nothing else of this user in the last day that is still undoable here
    res = file_journal.undo(None, "u_nobody", other)
    assert res["status"] == "nothing"


def test_move_back_never_overwrites(home, session):
    run(localfs.files_move, session, source="Downloads/notes.txt", destination="Desktop")
    (home / "Downloads" / "notes.txt").write_text("new file with the old name")
    with pytest.raises(ToolError, match="didn't overwrite"):
        undo(session)
    assert (home / "Downloads" / "notes.txt").read_text() == "new file with the old name"


# ------------------------------------------------------------------------------------------------ trash
def test_trash_uses_recycle_bin_with_preview(home, session, recycled):
    sizes = sum((home / "Downloads" / n).stat().st_size for n in ("notes.txt", "report.pdf"))
    r = run(localfs.files_trash, session, paths=["Downloads/notes.txt", "Downloads/report.pdf"])
    assert sorted(Path(p).name for p in recycled[0]) == ["notes.txt", "report.pdf"]
    pv = r.data["preview"]
    assert pv["count"] == 2 and pv["totalBytes"] == sizes
    assert not (home / "Downloads" / "notes.txt").exists()
    u = undo(session)                                                   # trash is restored from the Recycle Bin
    assert u.data["status"] == "not_reversible" and "Recycle Bin" in u.data["message"]


def test_trash_escalates_folders_and_bulk_to_tier3_tool(home, session, recycled):
    with pytest.raises(ToolError, match="trash_bulk"):
        run(localfs.files_trash, session, path="Documents/project")
    for i in range(11):
        (home / "Desktop" / f"shot{i}.png").write_bytes(b"x" * 10)
    many = [f"Desktop/shot{i}.png" for i in range(11)]
    with pytest.raises(ToolError, match="trash_bulk"):
        asyncio.run(localfs.files_trash({"paths": many}, ctx(session)))
    assert not recycled
    r = run(localfs.files_trash_bulk, session, paths=many)
    assert r.data["preview"]["count"] == 11 and len(r.data["preview"]["items"]) == 11
    r = run(localfs.files_trash_bulk, session, path="Documents/project")
    assert not (home / "Documents" / "project").exists()
    pv = localfs.trash_preview([home / "Downloads" / "notes.txt"] * 25)
    assert len(pv["items"]) == 20 and pv["more"] == 5


def test_trash_degrades_without_windows(home, session, monkeypatch):
    monkeypatch.setattr(file_journal.platform, "system", lambda: "Linux")
    with pytest.raises(ToolError, match="Recycle Bin"):
        run(localfs.files_trash, session, path="Downloads/notes.txt")
    assert (home / "Downloads" / "notes.txt").exists()


# ------------------------------------------------------------------------------------------------ find
def test_find_filters(home, session):
    d = home / "Documents"
    (d / "holiday.jpg").write_bytes(b"\xff\xd8" + b"0" * 100)
    (d / "clip.mp4").write_bytes(b"0" * 5000)
    (d / "backup.zip").write_bytes(b"PK" + b"0" * 10)
    (d / "budget.xlsx").write_bytes(b"PK")
    (d / "letter.txt").write_text("Dear landlord, the rent for March is paid.")
    (d / "old_report.txt").write_text("rent rent")
    old = time.time() - 40 * 86400
    os.utime(d / "old_report.txt", (old, old))
    names = lambda r: [i["name"] for i in r.data["items"]]  # noqa: E731
    assert names(run(localfs.files_find, session, kind="image", path="Documents")) == ["holiday.jpg"]
    assert names(run(localfs.files_find, session, kind="archive", path="Documents")) == ["backup.zip"]
    assert names(run(localfs.files_find, session, ext="xlsx", path="Documents")) == ["budget.xlsx"]
    assert set(names(run(localfs.files_find, session, ext="zip, .mp4", path="Documents"))) == {"backup.zip", "clip.mp4"}
    assert names(run(localfs.files_find, session, min_size="4 KB", path="Documents")) == ["clip.mp4"]
    got = names(run(localfs.files_find, session, contains="RENT", path="Documents"))
    assert set(got) == {"letter.txt", "old_report.txt"}
    got = names(run(localfs.files_find, session, contains="rent", modified_within="30d", path="Documents"))
    assert got == ["letter.txt"]
    assert "old_report.txt" not in names(run(localfs.files_find, session, query="report", modified_within="today"))
    with pytest.raises(ToolError):
        run(localfs.files_find, session, path="Documents")             # no filter at all
    with pytest.raises(ToolError):
        run(localfs.files_find, session, kind="spreadsheet")


def test_find_ranks_name_hits_then_recency_then_depth(home, session):
    deep = home / "Documents" / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "invoice.pdf").write_bytes(b"x")
    (home / "Downloads" / "invoice.pdf").write_bytes(b"x")
    (home / "Downloads" / "old invoice copy.pdf").write_bytes(b"x")
    t = time.time() - 3600
    os.utime(deep / "invoice.pdf", (t, t))
    os.utime(home / "Downloads" / "invoice.pdf", (t, t))
    items = run(localfs.files_find, session, query="invoice").data["items"]
    assert items[0]["path"] == str(home / "Downloads" / "invoice.pdf")   # exact name, same age, shallower
    assert items[1]["path"] == str(deep / "invoice.pdf")
    assert items[2]["name"] == "old invoice copy.pdf"


def test_find_content_scan_budget(home, session, monkeypatch):
    monkeypatch.setattr(localfs, "GREP_MAX_FILES", 3)
    for i in range(6):
        (home / "Documents" / f"n{i}.txt").write_text("needle")
    r = run(localfs.files_find, session, contains="needle", path="Documents")
    assert r.data["scanned"] == 3 and len(r.data["items"]) == 3


def test_parse_size():
    assert localfs.parse_size("10 MB") == 10 * 1024 * 1024
    assert localfs.parse_size("500kb") == 500 * 1024
    assert localfs.parse_size(42) == 42
    with pytest.raises(ToolError):
        localfs.parse_size("huge")


# ------------------------------------------------------------------------------------------------ journal + REST
def test_snapshot_cap_and_prune(home, tmp_path, monkeypatch):
    small = home / "Downloads" / "notes.txt"
    blob = file_journal.snapshot(small)
    assert blob and Path(blob).read_text() == small.read_text()
    big = home / "Downloads" / "big.txt"
    big.write_bytes(b"x" * (file_journal.MAX_SNAPSHOT + 1))
    assert file_journal.snapshot(big) is None
    jid = file_journal.record(USER, "s_prune", "write", {"path": str(small), "existed": True, "snapshot": blob})
    from aria.db import db
    from datetime import timedelta
    with db() as s:
        s.get(file_journal.FileJournal, jid).created_at = file_journal.utcnow() - timedelta(days=9)
    assert file_journal.prune(days=7) >= 1
    assert not Path(blob).exists()
    with db() as s:
        assert s.get(file_journal.FileJournal, jid) is None


def test_rest_journal_and_undo(home, session, client):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from aria.api import files_api
    app = FastAPI()
    app.include_router(files_api.router)
    c = TestClient(app)
    r = run(localfs.files_rename, session, path="Downloads/notes.txt", new_name="groceries")
    jid = r.data["journalId"]
    items = c.get("/v1/files/journal", params={"today": 1}).json()["items"]
    assert any(i["id"] == jid and i["op"] == "rename" and "snapshot" not in i["payload"] for i in items)
    res = c.post(f"/v1/files/undo/{jid}").json()
    assert res["status"] == "undone" and (home / "Downloads" / "notes.txt").exists()
    assert c.post(f"/v1/files/undo/{jid}").status_code == 409
    assert c.post("/v1/files/undo/fj_missing").status_code == 404


def test_manifests_and_tiers(client):
    from aria.tools.registry import registry
    from aria.tools.servers.base import HANDLERS
    tiers = {"files.move": 2, "files.rename": 2, "files.copy": 1, "folders.create": 1, "files.trash": 2,
             "files.trash_bulk": 3, "files.undo": 1, "files.undo_force": 2, "files.find": 0}
    for name, tier in tiers.items():
        m = registry.get(name)
        assert m is not None and m.risk_tier == tier, name
        assert name in HANDLERS
    assert "files.trash" in registry.get("files.delete").describe_for_model
