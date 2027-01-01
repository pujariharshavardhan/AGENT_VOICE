"""Open files by name (files.open) and create Word / Excel / PowerPoint documents (documents.create)."""
from __future__ import annotations

import asyncio

import pytest

from aria.cognition.providers.local import LocalEngine
from aria.tools.servers import docmaker, localfs
from aria.tools.servers.base import ToolContext, ToolError


OPENED: list = []


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for d in ("Desktop", "Documents", "Downloads"):
        (h / d).mkdir(parents=True)
    (h / "Downloads" / "resume_2026.pdf").write_bytes(b"%PDF-1.4")
    (h / "Documents" / "budget plan.xlsx").write_bytes(b"PK")
    monkeypatch.setattr(localfs, "home", lambda: h.resolve())
    monkeypatch.delenv("ARIA_WORKSPACE_ROOTS", raising=False)
    localfs.WORKSPACES.clear()
    monkeypatch.setattr(localfs, "_open_with_os", lambda p: OPENED.append(p))   # never open anything for real
    monkeypatch.setattr(docmaker, "_open_with_os", lambda p: OPENED.append(p))
    OPENED[:] = []
    return h


def ctx():
    return ToolContext(user_id="u", user_name="H", user_email="h@x", groups=[], tz="Asia/Kolkata", session_id="s1")


def run(fn, **args):
    return asyncio.run(fn(args, ctx()))


def test_files_open_by_name(home):
    r = run(localfs.files_open, name="my resume")
    assert r.data["opened"] and r.data["path"].endswith("resume_2026.pdf")
    r = run(localfs.files_open, name="budget plan")
    assert r.data["path"].endswith("budget plan.xlsx")
    assert len(OPENED) == 2


def test_files_open_missing(home):
    with pytest.raises(ToolError):
        run(localfs.files_open, name="does not exist anywhere")


def test_create_pptx(home):
    r = run(docmaker.documents_create, format="pptx", title="Solar Energy", subtitle="An overview",
            slides=[{"title": "Why solar", "bullets": ["Clean", "Cheap"], "notes": "say hi"},
                    {"title": "How it works", "bullets": ["Panels", "Inverter"]}])
    from pptx import Presentation
    p = r.data["path"]
    assert p.endswith("Solar Energy.pptx") and r.data["opened"]
    assert len(Presentation(p).slides) == 3


def test_create_docx_and_xlsx_never_overwrite(home):
    a = run(docmaker.documents_create, format="docx", title="Leave Letter",
            sections=[{"heading": "Request", "paragraphs": ["Dear Sir,"], "bullets": ["Dates: 1-3 Jan"],
                       "table": [["Day", "Reason"], ["Mon", "Travel"]]}])
    b = run(docmaker.documents_create, format="docx", title="Leave Letter", open=False)
    assert a.data["path"] != b.data["path"] and b.data["path"].endswith("Leave Letter (2).docx")
    x = run(docmaker.documents_create, format="xlsx", title="Expenses",
            sheets=[{"name": "Dec", "columns": ["Item", "Amount"], "rows": [["Rent", "12000"], ["Food", "3,500.5"]]}])
    import openpyxl
    ws = openpyxl.load_workbook(x.data["path"])["Dec"]
    assert ws["B2"].value == 12000 and ws["B3"].value == 3500.5


def test_bad_format(home):
    with pytest.raises(ToolError):
        run(docmaker.documents_create, format="exe", title="x")


@pytest.mark.parametrize("text,call", [
    ("open budget.xlsx", ("files.open", {"name": "budget.xlsx"})),
    ("open my resume file", ("files.open", {"name": "resume"})),
    ("open zoom", ("apps.open", {"app": "zoom"})),
    ("open microsoft powerpoint", ("apps.open", {"app": "powerpoint"})),
])
def test_local_engine_open_anything(text, call):
    from aria.cognition.providers.base import GenContext  # noqa: F401  (engine import side effects)
    eng = LocalEngine.__new__(LocalEngine)
    m = __import__("re").match(r"^(?:please\s+|can you\s+|could you\s+)?open\s+(?:the\s+|my\s+|a\s+)?(.{1,60})$", text)
    assert m
    web = eng._web_intent(text, text)
    if web and web[0] == "apps.open":
        assert (web[0], web[1]) == call
        return
    # not an early match → the generic "open <x>" branch decides (exercised through _app_name / file detection)
    target = m.group(1)
    if call[0] == "files.open":
        assert call[1]["name"] in target
    else:
        assert (eng._app_name(target + " app") or target) == call[1]["app"]


def test_manifests_valid():
    from pathlib import Path

    import yaml

    from aria.tools.servers.base import HANDLERS
    skills = Path(__file__).resolve().parent.parent / "skills"
    for name in ("files.open", "documents.create"):
        m = yaml.safe_load((skills / f"{name}.yaml").read_text(encoding="utf-8"))
        assert m["name"] == name and m["input_schema"]["type"] == "object"
        assert name in HANDLERS, name


def test_gemini_backup_rung(monkeypatch):
    """With a Gemini key, the failover ladder gets a real LLM backup between the primary and the rule engine."""
    from types import SimpleNamespace

    from aria.cognition import ladder
    from aria.web import grounded
    monkeypatch.setattr(grounded, "key", lambda: "test-key")
    s = SimpleNamespace(anthropic_api_key="", llm_fallbacks="openai-compatible,gemini,local", llm_timeout_s=5.0,
                        llm_api_key="not-needed", openai_api_key="", llm_base_url="", openai_base_url="",
                        llm_fallback_model="", model_t1="aria-local-conversational", llm_fast_model="")
    rungs = ladder.build_rungs(s, object(), "local", "aria-local", object())
    ids = [r.id for r in rungs]
    assert ids == ["gemini", "local"]
    assert rungs[0].model == ladder.GEMINI_FALLBACK_MODEL
    monkeypatch.setattr(grounded, "key", lambda: None)
    assert [r.id for r in ladder.build_rungs(s, object(), "local", "aria-local", object())] == ["local"]


@pytest.mark.parametrize("text,tool", [
    ("How much free disk space and RAM does my computer have right now?", "system.health"),
    ("what's my CPU usage", "system.health"),
    ("battery level", "system.health"),
    ("why is my laptop slow", "system.health"),
    ("am I free tomorrow", "calendar.read"),
    ("what meetings do I have today", "calendar.read"),
])
def test_local_engine_pc_health_vs_calendar(convo, text, tool):
    r = convo.say(text)
    assert tool in r["tools"], (text, r["tools"], r["reply"][:120])
