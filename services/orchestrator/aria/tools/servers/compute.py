"""compute.run — a safe, instant calculator in restricted Python, so agents compute and verify instead of guessing.

Why it exists: models are excellent at setting up a calculation and unreliable at carrying it out in their head
(compound interest, statistics, unit maths), and "make sure the code is correct" needs the code actually run.
code.run can do anything (files, network) so it rightly needs the user's approval; this tool can do almost nothing
outside pure computation, so it doesn't:

  · the program is parsed and checked against an allow-list of syntax BEFORE anything runs: no import, no global/
    nonlocal, no with/try/class/async, no names or attributes starting with "_", attributes only from a short list of
    safe methods (str/list/dict/set) and the math / statistics / cmath / fractions / decimal / itertools modules
  · it runs in a separate, isolated Python process (-I, no site, empty environment) with no builtins except a safe
    set (no open, eval, exec, getattr, __import__, input, …), killed after 5 s; output is capped.
"""
from __future__ import annotations

import ast
import asyncio
import json
import subprocess
import sys
from typing import Any

from .base import ToolContext, ToolError, ToolResult, tool

TIMEOUT_S = 5.0
MAX_CODE = 8000
MAX_OUT = 6000

MODULES = {"math", "statistics", "cmath", "fractions", "decimal", "itertools", "functools", "random"}
SAFE_ATTRS = {
    # str
    "lower", "upper", "strip", "lstrip", "rstrip", "split", "rsplit", "join", "replace", "startswith", "endswith",
    "find", "rfind", "count", "index", "isalnum", "isalpha", "isdigit", "isnumeric", "isspace", "islower", "isupper",
    "title", "capitalize", "zfill", "center", "ljust", "rjust", "splitlines", "casefold", "partition",
    # (no str.format: "{0.__class__}".format(x) would read attributes the syntax check never sees — use f-strings)
    # list / dict / set
    "append", "extend", "insert", "pop", "remove", "sort", "reverse", "copy", "clear", "keys", "values", "items", "get",
    "setdefault", "update", "add", "discard", "union", "intersection", "difference", "issubset", "issuperset",
    # numbers
    "real", "imag", "conjugate", "bit_length", "is_integer", "as_integer_ratio", "numerator", "denominator",
    "quantize", "sqrt", "exp", "ln", "log10",
    # statistics results (LinearRegression, NormalDist)
    "slope", "intercept", "mean", "median", "mode", "stdev", "variance", "pdf", "cdf", "inv_cdf", "zscore",
}
SAFE_BUILTINS = ["abs", "all", "any", "bin", "bool", "chr", "dict", "divmod", "enumerate", "filter", "float",
                 "format", "frozenset", "hex", "int", "isinstance", "len", "list", "map", "max", "min", "oct", "ord",
                 "pow", "print", "range", "reversed", "round", "set", "sorted", "str", "sum", "tuple", "zip",
                 "complex", "ValueError", "ZeroDivisionError", "TypeError", "IndexError", "KeyError", "True", "False",
                 "None"]

ALLOWED = (
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Name, ast.Load, ast.Store, ast.Del,
    ast.Constant, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call, ast.keyword, ast.Attribute,
    ast.Subscript, ast.Slice, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.ListComp, ast.SetComp, ast.DictComp,
    ast.GeneratorExp, ast.comprehension, ast.For, ast.While, ast.If, ast.Break, ast.Continue, ast.Pass,
    ast.FunctionDef, ast.Return, ast.Lambda, ast.arguments, ast.arg, ast.Assert, ast.JoinedStr, ast.FormattedValue,
    ast.Starred, ast.Delete,
    ast.operator, ast.unaryop, ast.boolop, ast.cmpop, ast.expr_context,
)


def check(code: str) -> None:
    """Raise ToolError if the program uses anything outside the allow-list. Runs before any execution."""
    if len(code) > MAX_CODE:
        raise ToolError(f"program too long (max {MAX_CODE} characters)")
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as e:
        raise ToolError(f"syntax error on line {e.lineno}: {e.msg}") from e
    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED):
            raise ToolError(f"not allowed in compute.run: {type(node).__name__} (pure computation only — no imports, "
                            "files, classes or exceptions handling)")
        if isinstance(node, ast.Name) and node.id.startswith("_") and node.id != "_":   # "_" = throwaway, fine
            raise ToolError("names starting with '_' are not allowed")
        if isinstance(node, (ast.FunctionDef, ast.arg)) and (getattr(node, "name", None) or getattr(node, "arg", "")).startswith("_")                 and (getattr(node, "name", None) or getattr(node, "arg", "")) != "_":
            raise ToolError("names starting with '_' are not allowed")
        if isinstance(node, ast.FunctionDef) and node.decorator_list:
            raise ToolError("decorators are not allowed")
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                raise ToolError("private attributes are not allowed")
            if not (isinstance(node.value, ast.Name) and node.value.id in MODULES) and node.attr not in SAFE_ATTRS:
                raise ToolError(f"attribute .{node.attr} is not allowed")
        if isinstance(node, ast.Constant) and isinstance(node.value, (bytes,)):
            raise ToolError("bytes literals are not allowed")


# The child process: no site, isolated, empty environment; a fresh namespace with only safe builtins + modules.
CHILD = r'''
import sys, json, io, math, statistics, cmath, fractions, decimal, itertools, functools, random, builtins
src = sys.stdin.read()
names = json.loads(sys.argv[1])
safe = {n: getattr(builtins, n) for n in names if hasattr(builtins, n)}
out = io.StringIO()
def _print(*a, sep=" ", end="\n"):
    out.write(sep.join(str(x) for x in a) + end)
    if out.tell() > 20000:
        raise RuntimeError("too much output")
safe["print"] = _print
g = {"__builtins__": safe, "math": math, "statistics": statistics, "cmath": cmath, "fractions": fractions,
     "decimal": decimal, "itertools": itertools, "functools": functools, "random": random}
import ast
tree = ast.parse(src)
last = None
if tree.body and isinstance(tree.body[-1], ast.Expr):
    last = ast.Expression(tree.body.pop().value)
try:
    exec(compile(tree, "<compute>", "exec"), g)
    value = eval(compile(last, "<compute>", "eval"), g) if last is not None else None
    vars_ = {k: repr(v)[:300] for k, v in g.items()
             if not k.startswith("__") and k not in ("math", "statistics", "cmath", "fractions", "decimal",
                                                     "itertools", "functools", "random") and not callable(v)}
    print(json.dumps({"ok": True, "result": None if value is None else repr(value)[:4000],
                      "stdout": out.getvalue()[:6000], "variables": dict(list(vars_.items())[:30])}))
except Exception as e:
    print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"[:600], "stdout": out.getvalue()[:3000]}))
'''


def run(code: str) -> dict[str, Any]:
    check(code)
    try:
        p = subprocess.run([sys.executable, "-I", "-S", "-c", CHILD, json.dumps(SAFE_BUILTINS)], input=code,
                           capture_output=True, text=True, timeout=TIMEOUT_S, env={},
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise ToolError(f"took longer than {TIMEOUT_S:.0f} s — simplify the computation") from e
    line = (p.stdout or "").strip().splitlines()[-1:] or [""]
    try:
        return json.loads(line[0])
    except json.JSONDecodeError as e:
        raise ToolError(f"computation failed: {(p.stderr or p.stdout or '').strip()[-300:]}") from e


@tool("compute.run")
async def compute_run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    res = await asyncio.to_thread(run, str(args.get("code", "")))
    if not res.get("ok"):
        return ToolResult(summary=f"error · {res.get('error', '')[:80]}", data=res)
    shown = res.get("result") or res.get("stdout", "").strip()[:80] or "done"
    return ToolResult(summary=f"computed · {shown[:80]}", data=res)
