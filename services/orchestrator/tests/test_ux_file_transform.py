"""file-transform — conversions beside the source (never overwrite), organize plan → apply → undo, safe archives."""
from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
import time
import zipfile
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from aria.tools.servers import filetx, localfs
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

SKILLS = Path(__file__).resolve().parents[1] / "skills"
OLD = time.time() - 3 * 86400


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Desktop", "Documents", "Downloads"):
        (h / d).mkdir(parents=True)
    monkeypatch.setattr(localfs, "home", lambda: h.resolve())
    monkeypatch.delenv("ARIA_WORKSPACE_ROOTS", raising=False)
    monkeypatch.setattr(filetx, "JOURNAL_DIR", tmp_path / "data")
    localfs.WORKSPACES.clear()
    filetx.PLANS.clear()
    return h.resolve()


def ctx(user="u"):
    return ToolContext(user_id=user, user_name="H", user_email="h@x", groups=[], tz="Asia/Kolkata", session_id="s1")


def call(name, user="u", **args):
    return asyncio.run(HANDLERS[name](args, ctx(user)))


def aged(p: Path, ts: float = OLD) -> Path:
    os.utime(p, (ts, ts))
    return p


# ------------------------------------------------------------------------------------------------ manifests
def test_manifests_are_valid_and_match_handlers():
    tiers = {"files.convert": 1, "folders.organize_plan": 0, "folders.organize_apply": 2,
             "folders.undo_organize": 2, "files.archive_list": 0, "files.archive": 1}
    for name, tier in tiers.items():
        raw = yaml.safe_load((SKILLS / f"{name}.yaml").read_text(encoding="utf-8"))
        assert raw["name"] == name and raw["risk_tier"] == tier
        Draft202012Validator.check_schema(raw["input_schema"])
        assert name in HANDLERS


# ------------------------------------------------------------------------------------------------ images
def _photo(path: Path, size=(400, 200)):
    from PIL import Image
    img = Image.new("RGB", size, (200, 30, 30))
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"              # Make
    exif[0x0131] = "GPS-ish software tag"
    img.save(path, format="JPEG", exif=exif.tobytes(), quality=95)
    return path


def test_image_resize_and_convert_write_new_files_and_strip_exif(home):
    from PIL import Image
    src = _photo(home / "Desktop" / "photo.jpg")
    original = src.read_bytes()
    r = call("files.convert", path="Desktop/photo.jpg", op="image.resize", params={"width": 100})
    out = Path(r.data["output"])
    assert out.name == "photo-resize.jpg" and out.parent == src.parent
    with Image.open(out) as im:
        assert im.size == (100, 50)
        assert not dict(im.getexif())
    assert r.data["before_bytes"] == len(original) and r.data["after_bytes"] == out.stat().st_size
    assert src.read_bytes() == original                             # source untouched

    r2 = call("files.convert", path="Desktop/photo.jpg", op="image.resize", params={"scale": 0.5})
    assert Path(r2.data["output"]).name == "photo-resize-2.jpg"      # never overwrites
    assert out.exists()

    r3 = call("files.convert", path="Desktop/photo.jpg", op="image.convert", params={"to": "png"})
    png = Path(r3.data["output"])
    assert png.name == "photo-convert.png"
    with Image.open(png) as im:
        assert im.format == "PNG" and im.size == (400, 200)

    r4 = call("files.convert", path="Desktop/photo.jpg", op="image.compress", params={"quality": 30})
    assert r4.data["after_bytes"] < r4.data["before_bytes"]

    with pytest.raises(ToolError):
        call("files.convert", path="Desktop/photo.jpg", op="shell.run")
    with pytest.raises(ToolError):
        call("files.convert", path="Desktop/photo.jpg", op="image.convert", params={"to": "exe"})


# ------------------------------------------------------------------------------------------------ tables
CSV = "name,city,age\nAsha,Pune,31\nRavi,Delhi,9\nMeera,Pune,120\nZoe,Mumbai,45\n"


def test_csv_to_json_to_csv_round_trip(home):
    src = home / "Documents" / "people.csv"
    src.write_text(CSV, encoding="utf-8")
    r = call("files.convert", path="Documents/people.csv", op="table.convert", params={"to": "json"})
    js = Path(r.data["output"])
    assert js.name == "people-convert.json"
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data[0] == {"name": "Asha", "city": "Pune", "age": "31"} and len(data) == 4
    r2 = call("files.convert", path=str(js), op="json.to_csv")
    back = Path(r2.data["output"])
    assert back.name == "people-convert-to-csv.csv"
    assert back.read_text(encoding="utf-8").replace("\r\n", "\n") == CSV
    r3 = call("files.convert", path=str(js), op="table.convert", params={"to": "csv"})
    assert Path(r3.data["output"]).read_text(encoding="utf-8").replace("\r\n", "\n") == CSV
    with pytest.raises(ToolError):
        call("files.convert", path="Documents/people.csv", op="table.convert", params={"to": "csv"})


def test_filter_and_sort_operators(home):
    (home / "Documents" / "people.csv").write_text(CSV, encoding="utf-8")

    def rows(r):
        import csv as _csv
        with open(r.data["output"], encoding="utf-8", newline="") as f:
            return list(_csv.DictReader(f))

    eq = call("files.convert", path="Documents/people.csv", op="table.filter",
              params={"column": "City", "operator": "eq", "value": "pune"})
    assert [r["name"] for r in rows(eq)] == ["Asha", "Meera"] and eq.data["rows_out"] == 2
    has = call("files.convert", path="Documents/people.csv", op="table.filter",
               params={"column": "name", "operator": "contains", "value": "e"})
    assert [r["name"] for r in rows(has)] == ["Meera", "Zoe"]
    gt = call("files.convert", path="Documents/people.csv", op="table.filter",
              params={"column": "age", "operator": "gt", "value": 30})
    assert [r["name"] for r in rows(gt)] == ["Asha", "Meera", "Zoe"]       # numeric, not "9" > "30"
    lt = call("files.convert", path="Documents/people.csv", op="table.filter",
              params={"column": "age", "operator": "lt", "value": "40"})
    assert [r["name"] for r in rows(lt)] == ["Asha", "Ravi"]

    asc = call("files.convert", path="Documents/people.csv", op="table.sort", params={"by": "age"})
    assert [r["age"] for r in rows(asc)] == ["9", "31", "45", "120"] and asc.data["numeric"]
    desc = call("files.convert", path="Documents/people.csv", op="table.sort", params={"by": "name", "descending": True})
    assert [r["name"] for r in rows(desc)] == ["Zoe", "Ravi", "Meera", "Asha"]
    with pytest.raises(ToolError):
        call("files.convert", path="Documents/people.csv", op="table.sort", params={"by": "salary"})


def test_json_format_and_pdf_to_text(home):
    j = home / "Documents" / "cfg.json"
    j.write_text('{"b":1,"a":[1,2]}', encoding="utf-8")
    r = call("files.convert", path="Documents/cfg.json", op="json.format", params={"indent": 2, "sort_keys": True})
    assert Path(r.data["output"]).read_text(encoding="utf-8").startswith('{\n  "a"')
    assert j.read_text(encoding="utf-8") == '{"b":1,"a":[1,2]}'
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "Hello from page one")
    pdf = home / "Documents" / "memo.pdf"
    doc.save(str(pdf))
    doc.close()
    r = call("files.convert", path="Documents/memo.pdf", op="pdf.to_text")
    assert "Hello from page one" in Path(r.data["output"]).read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------ organize
def _desktop(home: Path) -> Path:
    d = home / "Desktop"
    for name in ("a.jpg", "b.png", "report.pdf", "notes.docx", "data.csv", "setup.exe", "song.mp3", "misc.xyz"):
        (d / name).write_bytes(b"x" * 10)
        aged(d / name)
    (d / "Chrome.lnk").write_bytes(b"L")
    aged(d / "Chrome.lnk")
    (d / ".hidden.txt").write_text("h")
    aged(d / ".hidden.txt")
    (d / "fresh.txt").write_text("just saved")                 # modified now → skipped
    (d / "Projects").mkdir()                                   # folders are never moved
    (d / "Projects" / "keep.txt").write_text("k")
    return d


def test_organize_plan_apply_undo(home):
    d = _desktop(home)
    before = sorted(p.name for p in d.iterdir())
    plan = call("folders.organize_plan", path="desktop", mode="by_type")
    assert plan.data["dry_run"] and plan.data["total"] == 8
    targets = {t["folder"]: t for t in plan.data["targets"]}
    assert targets["Images"]["count"] == 2 and set(targets["Images"]["samples"]) == {"a.jpg", "b.png"}
    assert {"PDFs", "Documents", "Spreadsheets", "Installers", "Audio", "Other"} <= set(targets)
    assert plan.data["skipped"] == {"shortcut": 1, "hidden": 1, "recent": 1}
    assert sorted(p.name for p in d.iterdir()) == before                   # dry run moved nothing

    with pytest.raises(ToolError):
        call("folders.organize_apply", user="someone-else", plan_id=plan.data["plan_id"])

    applied = call("folders.organize_apply", plan_id=plan.data["plan_id"])
    assert applied.data["moved"] == 8 and applied.compensation == {"batch_id": applied.data["batch_id"]}
    assert (d / "Images" / "a.jpg").exists() and (d / "Installers" / "setup.exe").exists()
    assert (d / "Chrome.lnk").exists() and (d / "fresh.txt").exists() and (d / ".hidden.txt").exists()
    assert (d / "Projects" / "keep.txt").exists()
    with pytest.raises(ToolError):                                          # a plan applies once
        call("folders.organize_apply", plan_id=plan.data["plan_id"])
    journal = json.loads(filetx._journal_file().read_text(encoding="utf-8"))
    assert [e["kind"] for e in journal] == ["organize"] and len(journal[0]["moves"]) == 8

    undone = call("folders.undo_organize")
    assert undone.data["restored"] == 8
    assert sorted(p.name for p in d.iterdir()) == before                   # created folders removed too
    with pytest.raises(ToolError):
        call("folders.undo_organize")


def test_organize_by_month_and_sweep_skip_working_folder(home):
    d = home / "Desktop"
    jan = time.mktime((2026, 1, 15, 12, 0, 0, 0, 0, -1))
    (d / "old.txt").write_text("o")
    aged(d / "old.txt", jan)
    plan = call("folders.organize_plan", path="desktop", mode="by_month")
    assert [t["folder"] for t in plan.data["targets"]] == ["2026-01"]
    with pytest.raises(ToolError):
        call("folders.organize_plan", path="desktop", mode="sweep", folder="../escape")
    sweep = call("folders.organize_plan", path="desktop", mode="sweep", folder="Old stuff")
    assert sweep.data["targets"][0] == {"folder": "Old stuff", "count": 1, "samples": ["old.txt"]}
    # the ARIA working folder is never swept
    localfs.WORKSPACES["s1"] = d
    with pytest.raises(ToolError, match="working in"):
        call("folders.organize_plan", path="desktop", mode="by_type")
    assert (d / "old.txt").exists()


def test_organize_never_overwrites_existing_target(home):
    d = home / "Desktop"
    (d / "Images").mkdir()
    (d / "Images" / "a.jpg").write_bytes(b"existing")
    (d / "a.jpg").write_bytes(b"new")
    aged(d / "a.jpg")
    plan = call("folders.organize_plan", path="desktop")
    call("folders.organize_apply", plan_id=plan.data["plan_id"])
    assert (d / "Images" / "a.jpg").read_bytes() == b"existing"
    assert (d / "Images" / "a-2.jpg").read_bytes() == b"new"
    call("folders.undo_organize")
    assert (d / "a.jpg").read_bytes() == b"new" and (d / "Images").is_dir()   # pre-existing folder kept


# ------------------------------------------------------------------------------------------------ archives
def _zip(path: Path, members: dict[str, bytes]):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for n, b in members.items():
            z.writestr(n, b)
    return path


def test_archive_list_extract_and_create(home):
    _zip(home / "Downloads" / "bundle.zip", {"readme.txt": b"hi", "sub/data.csv": b"a,b\n1,2\n"})
    lst = call("files.archive_list", path="Downloads/bundle.zip")
    assert lst.data["count"] == 2 and {i["name"] for i in lst.data["items"]} == {"readme.txt", "sub/data.csv"}
    r = call("files.archive", action="extract", path="Downloads/bundle.zip")
    dest = Path(r.data["output"])
    assert dest == home / "Downloads" / "bundle" and (dest / "sub" / "data.csv").read_bytes() == b"a,b\n1,2\n"
    r2 = call("files.archive", action="extract", path="Downloads/bundle.zip")
    assert Path(r2.data["output"]).name == "bundle-2"                          # never overwrites

    r3 = call("files.archive", action="create", path=str(dest))
    out = Path(r3.data["output"])
    assert out.name == "bundle-2.zip" and out.parent == dest.parent             # bundle.zip already exists
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["bundle/readme.txt", "bundle/sub/data.csv"]

    tgz = home / "Downloads" / "logs.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        info = tarfile.TarInfo("logs/app.log")
        payload = b"line\n"
        info.size = len(payload)
        t.addfile(info, io.BytesIO(payload))
    r4 = call("files.archive", action="extract", path="Downloads/logs.tar.gz")
    assert (Path(r4.data["output"]) / "logs" / "app.log").read_bytes() == b"line\n"


@pytest.mark.parametrize("evil", ["../evil.txt", "a/../../evil.txt", "/abs/evil.txt", "C:/evil.txt", "..\\evil.txt",
                                  ".. /evil.txt", "CON", "nul.txt", "trailing.txt."])
def test_zip_slip_is_rejected_before_anything_is_written(home, evil):
    _zip(home / "Downloads" / "evil.zip", {"ok.txt": b"fine", evil: b"pwned"})
    with pytest.raises(ToolError):
        call("files.archive", action="extract", path="Downloads/evil.zip")
    assert not (home / "Downloads" / "evil").exists()
    assert not (home / "evil.txt").exists() and not (home / "Downloads" / "evil.txt").exists()


def test_tar_links_and_traversal_rejected(home):
    tp = home / "Downloads" / "links.tar"
    with tarfile.open(tp, "w") as t:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "../../outside"
        t.addfile(info)
    with pytest.raises(ToolError):
        call("files.archive", action="extract", path="Downloads/links.tar")
    assert not (home / "Downloads" / "links").exists()


def test_bomb_caps(home, monkeypatch):
    _zip(home / "Downloads" / "many.zip", {f"f{i}.txt": b"x" for i in range(12)})
    monkeypatch.setattr(filetx, "MAX_ARCHIVE_MEMBERS", 10)
    with pytest.raises(ToolError, match="entries"):
        call("files.archive", action="extract", path="Downloads/many.zip")
    monkeypatch.setattr(filetx, "MAX_ARCHIVE_MEMBERS", 5000)

    _zip(home / "Downloads" / "big.zip", {"zeros.bin": b"\0" * 300_000})
    monkeypatch.setattr(filetx, "MAX_ARCHIVE_TOTAL", 100_000)
    with pytest.raises(ToolError, match="too big"):
        call("files.archive", action="extract", path="Downloads/big.zip")
    assert not (home / "Downloads" / "big").exists()
    monkeypatch.setattr(filetx, "MAX_ARCHIVE_TOTAL", 2 * 1024 ** 3)

    _zip(home / "Downloads" / "bomb.zip", {"zeros.bin": b"\0" * 5_000_000})       # ~1000:1 ratio
    with pytest.raises(ToolError, match="zip bomb"):
        call("files.archive", action="extract", path="Downloads/bomb.zip")


def test_paths_outside_roots_and_secrets_refused(home, tmp_path):
    outside = tmp_path / "elsewhere.csv"
    outside.write_text(CSV)
    with pytest.raises(ToolError):
        call("files.convert", path=str(outside), op="table.sort", params={"by": "age"})
    (home / "Documents" / ".env").write_text("A=1")
    with pytest.raises(ToolError):
        call("files.convert", path="Documents/.env", op="json.format")


def test_extract_needs_a_path_and_zip_of_a_root_stays_inside_it(home):
    with pytest.raises(ToolError):
        call("files.archive", action="extract")
    (home / "notes.txt").write_text("x", encoding="utf-8")
    r = call("files.archive", action="create", path=str(home))       # home's parent is outside the allowed roots
    assert Path(r.data["output"]).parent == home


def test_created_outputs_reach_the_shared_undo_journal(home):
    from aria.tools import file_journal
    (home / "Documents" / "cfg.json").write_text('{"b":1}', encoding="utf-8")
    r = call("files.convert", path="Documents/cfg.json", op="json.format", params={"indent": 2})
    rows = file_journal.entries("u", limit=5)
    assert any(e["op"] == "create" and e["payload"]["path"] == r.data["output"] for e in rows)
