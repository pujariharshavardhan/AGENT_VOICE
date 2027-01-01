"""v2.4 — compute.run: agents calculate and test code exactly, safely, without asking the user."""
from __future__ import annotations

import pytest

from aria.tools.servers.base import ToolError
from aria.tools.servers.compute import run


def test_exact_finance_and_statistics():
    assert run("P=5000; r=0.12/12; n=180\nround(P*((1+r)**n-1)/r, 2)")["result"] == "2497900.99"
    out = run("statistics.linear_regression([1,2,3,4,5,6,7,8],[120,135,150,148,170,190,185,210]).slope")
    assert float(out["result"]) == pytest.approx(12.1667, abs=1e-3)


def test_tests_code_with_asserts_and_reports_failures():
    ok = run("def rev(s):\n    return s[::-1]\nassert rev('abc') == 'cba'\nfor _ in range(3): pass\nprint('pass')")
    assert ok["ok"] and ok["stdout"].strip() == "pass"
    bad = run("def add(a, b):\n    return a - b\nassert add(2, 2) == 4, 'add is wrong'")
    assert not bad["ok"] and "add is wrong" in bad["error"]


@pytest.mark.parametrize("code", [
    "import os", "from os import system", "().__class__.__bases__", "x = __builtins__", "class A: pass",
    "'{0.__class__}'.format(1)", "[].__class__", "math.__dict__", "with open('x') as f: pass",
    "try:\n    pass\nexcept Exception:\n    pass", "def __init__(): pass", "global x",
])
def test_escapes_are_rejected_before_running(code):
    with pytest.raises(ToolError):
        run(code)


@pytest.mark.parametrize("code", ["open('x', 'w')", "eval('1')", "getattr(1, 'real')", "exec('x=1')", "input()"])
def test_dangerous_builtins_do_not_exist_inside(code):
    out = run(code)
    assert not out["ok"] and "NameError" in out["error"]


def test_runaway_loops_are_stopped():
    with pytest.raises(ToolError, match="longer than"):
        run("while True:\n    pass")


def test_cards_only_when_the_model_says_the_user_wants_to_see_them():
    from aria.orchestration.turn import visible_result
    entity = {"card": {"kind": "entity", "title": "Python"}, "spoken": "Python is…"}
    assert visible_result("knowledge.entity", entity, {"query": "python"})["card"] is None          # "details about"
    assert visible_result("knowledge.entity", entity, {"query": "python", "show_card": True})["card"]  # "show me"
    page = {"card": {"kind": "page", "quarantined": True}}
    assert visible_result("web.read", page, {"url": "https://x"})["card"]       # injected page: always visible
