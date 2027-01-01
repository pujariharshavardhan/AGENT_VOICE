"""Code editing on this computer: change a file in place with exact hunks, and run a script file.

"In app.py, rename the function load to load_config", "fix the typo in README.md", "run scripts/build.py".

files.patch (risk tier 2, files:write)
- The model sends either a list of exact search/replace edits or a unified diff. Every hunk must match the current
  file exactly once: no match means the model is working from a stale or imagined version, more than one match
  means the edit is ambiguous. Both are refused with a message that says which hunk failed, so the model can re-read
  the file and try again instead of guessing.
- Guards before anything is written: an optional content hash (the version the model read), a shrink guard (a
  patch that removes more than 40% of the file needs ``allow_large_delete``), and a syntax check for Python, JSON,
  YAML and TOML. A file that was already broken may still be patched; a valid file is never made invalid.
- The previous content is snapshotted through the file journal, so "undo that" restores it. The write is atomic
  (temporary file + replace) and keeps the file's line endings, BOM and encoding.
- ``compute_diff(path, args)`` produces the same diff without writing, for the approval card.

code.run_file (risk tier 2, code:run)
- Runs an existing .py or .js file with its own folder as the working directory. It runs inside the same containment
  as the code sandbox (Job Object limits on Windows, rlimits on POSIX, a from-scratch environment with no secrets),
  but keeps the project importable: the script's folder and the project root are on PYTHONPATH / NODE_PATH, and
  a project virtual environment (.venv / venv) is used when there is one. Timeout and output caps apply."""
from __future__ import annotations

import ast
import asyncio
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import ToolContext, ToolError, ToolResult, tool
from .localfs import _TEXT_EXT, _blocked, _pretty, resolve

log = logging.getLogger("aria.tools.codeedit")

MAX_PATCH_FILE = 1_000_000          # bytes; larger files are not patched in place
MAX_EDITS = 50
SHRINK_LIMIT = 0.40                 # refuse to remove more than this share of the file without allow_large_delete
DIFF_CONTEXT = 3
MAX_DIFF_CHARS = 40_000
RUN_EXT = {".py": "python", ".pyw": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript"}
RUN_DEFAULT_TIMEOUT = 30.0
RUN_MAX_TIMEOUT = 120.0
MAX_SCRIPT_ARGS = 20
_PROJECT_MARKERS = ("pyproject.toml", "package.json", "setup.py", "setup.cfg", "Cargo.toml", ".git")


class PatchError(ToolError):
    """A patch that cannot be applied as asked (no match, ambiguous, guard tripped, syntax)."""


# ============================================================================================ text handling
@dataclass
class _Doc:
    text: str            # content with \n line endings, no BOM
    newline: str         # "\r\n" or "\n" (dominant style of the original)
    bom: bool
    raw: bytes

    def encode(self, text: str) -> bytes:
        body = text.replace("\n", self.newline) if self.newline != "\n" else text
        return (b"\xef\xbb\xbf" if self.bom else b"") + body.encode("utf-8")


def _load(p: Path) -> _Doc:
    if not p.is_file():
        raise PatchError(f"{p.name} isn't a file")
    if p.suffix and p.suffix.lower() not in _TEXT_EXT:
        raise PatchError(f"I only patch text and code files, not {p.suffix}")
    size = p.stat().st_size
    if size > MAX_PATCH_FILE:
        raise PatchError(f"{p.name} is too large to patch in place ({size // 1024} KB)")
    raw = p.read_bytes()
    if b"\x00" in raw[:8192]:
        raise PatchError(f"{p.name} looks like a binary file")
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw[3 if bom else 0:].decode("utf-8")
    except UnicodeDecodeError as e:
        raise PatchError(f"{p.name} isn't UTF-8 text, so I won't patch it in place") from e
    crlf = text.count("\r\n")
    newline = "\r\n" if crlf and crlf >= text.count("\n") - crlf else "\n"
    return _Doc(text=text.replace("\r\n", "\n"), newline=newline, bom=bom, raw=raw)


def _norm(s: Any) -> str:
    if not isinstance(s, str):
        raise PatchError("each edit needs text for find and replace")
    return s.replace("\r\n", "\n")


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _occurrences(text: str, needle: str) -> list[int]:
    out, start = [], 0
    while True:
        i = text.find(needle, start)
        if i < 0:
            return out
        out.append(i)
        start = i + 1


def _preview(s: str, n: int = 60) -> str:
    first = s.strip().splitlines()[0] if s.strip() else s
    return first[:n] + ("…" if len(first) > n else "")


# ============================================================================================ hunks
def apply_edits(text: str, edits: list[dict[str, Any]]) -> str:
    """Apply exact search/replace edits in order. Each ``find`` must occur exactly once in the text as it stands
    after the previous edits."""
    if not isinstance(edits, list) or not edits:
        raise PatchError("there are no edits to apply")
    if len(edits) > MAX_EDITS:
        raise PatchError(f"that's too many edits at once (the limit is {MAX_EDITS})")
    for n, e in enumerate(edits, 1):
        if not isinstance(e, dict):
            raise PatchError(f"edit {n} isn't a find/replace pair")
        find, repl = _norm(e.get("find")), _norm(e.get("replace", ""))
        if not find:
            raise PatchError(f"edit {n} has an empty find text")
        hits = _occurrences(text, find)
        if not hits:
            raise PatchError(f"edit {n} doesn't match the file (looking for “{_preview(find)}”) — re-read the file "
                             "and use its exact current text")
        if len(hits) > 1:
            lines = ", ".join(str(_line_of(text, i)) for i in hits[:5])
            raise PatchError(f"edit {n} matches {len(hits)} places (lines {lines}) — include more surrounding lines "
                             "so it matches only one")
        i = hits[0]
        text = text[:i] + repl + text[i + len(find):]
    return text


_HUNK_HEAD = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _parse_unified(diff: str) -> list[tuple[int | None, str, str]]:
    """A unified diff → [(old_start_line, old_block, new_block)]. Only one file per diff."""
    lines = _norm(diff).split("\n")
    hunks: list[tuple[int | None, list[str], list[str]]] = []
    files = 0
    cur: tuple[int | None, list[str], list[str]] | None = None
    for ln in lines:
        if ln.startswith("--- "):
            files += 1
            cur = None
            continue
        if ln.startswith("+++ ") or ln.startswith("diff ") or ln.startswith("index "):
            continue
        m = _HUNK_HEAD.match(ln)
        if m:
            cur = (int(m.group(1)), [], [])
            hunks.append(cur)
            continue
        if ln.startswith("@@"):
            cur = (None, [], [])
            hunks.append(cur)
            continue
        if cur is None:
            continue
        if ln.startswith("\\"):            # "\ No newline at end of file"
            continue
        tag, body = (ln[:1], ln[1:]) if ln else (" ", "")
        if tag == " ":
            cur[1].append(body)
            cur[2].append(body)
        elif tag == "-":
            cur[1].append(body)
        elif tag == "+":
            cur[2].append(body)
    if files > 1:
        raise PatchError("that diff touches more than one file — send one patch per file")
    out = []
    for start, old, new in hunks:
        # a trailing blank context line is usually the split's artefact of the final newline
        while old and new and old[-1] == "" and new[-1] == "":
            old.pop()
            new.pop()
        if not old and not new:
            continue
        out.append((start, "\n".join(old), "\n".join(new)))
    if not out:
        raise PatchError("that diff has no hunks I can apply")
    return out


def apply_unified(text: str, diff: str) -> str:
    """Apply a unified diff. Each hunk's old side (context + removed lines) must match whole lines exactly once;
    when it matches more than once, the hunk header's line number may pick the one that starts on that line."""
    offset = 0
    for n, (start, old, new) in enumerate(_parse_unified(diff), 1):
        if not old:
            # a pure insertion needs an anchor: only "insert into an empty file" or at a given line
            if start is None:
                raise PatchError(f"hunk {n} adds lines without any context, so I can't tell where they go")
            lines = text.split("\n") if text else []
            at = max(0, min(len(lines), start + offset))
            ins = new.split("\n")
            lines[at:at] = ins
            text = "\n".join(lines)
            offset += len(ins)
            continue
        # match on line boundaries
        hay = "\n" + text + "\n"
        needle = "\n" + old + "\n"
        hits = [i for i in _occurrences(hay, needle)]
        if not hits:
            raise PatchError(f"hunk {n} doesn't match the file (it expects “{_preview(old)}”) — re-read the file and "
                             "diff against its current text")
        if len(hits) > 1:
            want = (start + offset) if start else None
            # hay has an extra leading "\n", so text line = newlines in hay before the block start (index i + 1)
            chosen = [i for i in hits if want and _line_of(hay, i + 1) - 1 == want]
            if len(chosen) != 1:
                lines = ", ".join(str(_line_of(hay, i + 1) - 1) for i in hits[:5])
                raise PatchError(f"hunk {n} matches {len(hits)} places (lines {lines}) — add more context lines")
            hits = chosen
        i = hits[0]
        hay = hay[:i] + "\n" + new + "\n" + hay[i + len(needle):]
        text = hay[1:-1]
        offset += new.count("\n") - old.count("\n")
    return text


# ============================================================================================ guards
def syntax_error(path: Path, text: str) -> str | None:
    """A short description of why ``text`` is not valid for this file type, or None."""
    ext = path.suffix.lower()
    try:
        if ext in (".py", ".pyw"):
            ast.parse(text, filename=path.name)
        elif ext == ".json":
            if text.strip():
                json.loads(text)
        elif ext in (".yaml", ".yml"):
            try:
                import yaml
            except ImportError:      # pragma: no cover - PyYAML ships with the app
                return None
            list(yaml.safe_load_all(text))
        elif ext == ".toml":
            import tomllib
            tomllib.loads(text)
    except SyntaxError as e:
        return f"line {e.lineno}: {e.msg}"
    except json.JSONDecodeError as e:
        return f"line {e.lineno}: {e.msg}"
    except Exception as e:  # yaml.YAMLError, tomllib.TOMLDecodeError
        msg = str(e).strip().splitlines()
        return " ".join(m.strip() for m in msg[:3])[:200] or type(e).__name__
    return None


def content_hash(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _diff(path: Path, before: str, after: str) -> tuple[str, int, int, bool]:
    lines = list(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                      fromfile=f"a/{path.name}", tofile=f"b/{path.name}", n=DIFF_CONTEXT))
    added = sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---"))
    text = "".join(ln if ln.endswith("\n") else ln + "\n\\ No newline at end of file\n" for ln in lines)
    truncated = len(text) > MAX_DIFF_CHARS
    if truncated:
        text = text[:MAX_DIFF_CHARS].rsplit("\n", 1)[0] + "\n… [diff truncated]\n"
    return text, added, removed, truncated


@dataclass
class Plan:
    path: Path
    doc: _Doc
    new_text: str
    diff: str
    added: int
    removed: int
    truncated: bool
    warning: str | None = None


def plan_patch(path: Path, args: dict[str, Any]) -> Plan:
    """Everything files.patch decides, without writing. Raises PatchError when the patch must be refused."""
    doc = _load(path)
    expected = (args.get("expected_hash") or "").strip().lower()
    if expected:
        actual = content_hash(doc.raw)
        if len(expected) < 8 or not actual.startswith(expected):
            raise PatchError(f"{path.name} has changed since it was read — read it again before patching")
    edits, udiff = args.get("edits"), args.get("unified_diff")
    if edits and udiff:
        raise PatchError("send either edits or unified_diff, not both")
    if edits:
        new = apply_edits(doc.text, edits)
    elif isinstance(udiff, str) and udiff.strip():
        new = apply_unified(doc.text, udiff)
    else:
        raise PatchError("what should I change? Send edits (find/replace) or a unified diff")
    if new == doc.text:
        raise PatchError("that patch doesn't change anything")
    old_len, new_len = len(doc.text), len(new)
    if old_len and (old_len - new_len) / old_len > SHRINK_LIMIT and not args.get("allow_large_delete"):
        pct = round(100 * (old_len - new_len) / old_len)
        raise PatchError(f"that patch would remove {pct}% of {path.name}. I only do a deletion that large when "
                         "you ask for it explicitly (allow_large_delete)")
    warning = None
    err = syntax_error(path, new)
    if err:
        before = syntax_error(path, doc.text)
        if before is None:
            raise PatchError(f"that change would break {path.name} ({err}), so I didn't write it")
        warning = f"{path.name} still has a syntax problem ({err})"
    diff, added, removed, truncated = _diff(path, doc.text, new)
    return Plan(path, doc, new, diff, added, removed, truncated, warning)


def compute_diff(path: str, args: dict[str, Any], ctx: ToolContext | None = None) -> dict[str, Any]:
    """The diff a files.patch call would produce, for an approval card. Never raises: a patch that would be refused
    comes back with ``ok: False`` and the reason in ``error``."""
    try:
        p = resolve(path, ctx)
        plan = plan_patch(p, args or {})
    except ToolError as e:
        return {"ok": False, "path": str(path), "file": Path(str(path)).name, "error": str(e), "diff": "",
                "added": 0, "removed": 0}
    except Exception as e:  # never break an approval because a preview failed
        log.warning("diff preview failed for %s", path, exc_info=True)
        return {"ok": False, "path": str(path), "file": Path(str(path)).name, "error": f"preview failed: {e}",
                "diff": "", "added": 0, "removed": 0}
    out = {"ok": True, "path": str(plan.path), "file": plan.path.name, "display": _pretty(plan.path),
           "diff": plan.diff, "added": plan.added, "removed": plan.removed, "truncated": plan.truncated}
    if plan.warning:
        out["warning"] = plan.warning
    return out


def _write_atomic(p: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".aria-tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            shutil.copymode(p, tmp)
        except OSError:
            pass
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _journal(ctx: ToolContext, p: Path) -> tuple[Any, str | None]:
    """Snapshot before writing. Returns (journal module or None, snapshot blob path or None)."""
    try:
        from .. import file_journal  # lazy: the journal pulls in the database layer
    except Exception:  # pragma: no cover - journal unavailable
        log.warning("file journal unavailable; patching %s without undo", p)
        return None, None
    try:
        return file_journal, file_journal.snapshot(p)
    except Exception:
        log.warning("snapshot of %s failed", p, exc_info=True)
        return file_journal, None


@tool("files.patch")
async def files_patch(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx)
    if p.is_dir():
        raise ToolError(f"{p.name} is a folder")
    plan = plan_patch(p, args)
    fj, blob = _journal(ctx, p)
    _write_atomic(p, plan.doc.encode(plan.new_text))
    jid = None
    if fj is not None:
        try:
            jid = fj.record(ctx.user_id, ctx.session_id, "write",
                            {"path": str(p), "mode": "patch", "existed": True, "snapshot": blob,
                             "after": fj.fingerprint(p), "added": plan.added, "removed": plan.removed},
                            reversible=blob is not None)
        except Exception:
            log.warning("could not journal patch of %s", p, exc_info=True)
    counts = f"+{plan.added} / -{plan.removed} lines"
    spoken = f"Updated {p.name}: {plan.added} line{'s' if plan.added != 1 else ''} added, " \
             f"{plan.removed} removed."
    if plan.warning:
        spoken += f" Note: {plan.warning}."
    card: dict[str, Any] = {"kind": "action", "title": f"Edited {p.name}", "detail": f"{_pretty(p)} · {counts}",
                            "icon": "file", "diff": plan.diff}
    if jid and blob:
        card["journalId"] = jid
        card["undo"] = {"journalId": jid, "endpoint": f"/v1/files/undo/{jid}"}
    return ToolResult(summary=f"patched {_pretty(p)} ({counts})", episode=f"Edited file {_pretty(p)} ({counts})",
                      data={"path": str(p), "diff": plan.diff, "added": plan.added, "removed": plan.removed,
                            "truncated": plan.truncated, "hash": content_hash(plan.doc.encode(plan.new_text)),
                            "journalId": jid, "warning": plan.warning, "card": card, "spoken": spoken})


# ============================================================================================ run a file
def _project_root(folder: Path) -> Path:
    cur = folder
    for _ in range(6):
        if any((cur / m).exists() for m in _PROJECT_MARKERS):
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return folder


def _venv_python(folder: Path, root: Path) -> Path | None:
    cands = [folder] + [d for d in folder.parents if d == root or d.is_relative_to(root)]
    for d in cands:
        for name in (".venv", "venv", "env"):
            for exe in (d / name / "Scripts" / "python.exe", d / name / "bin" / "python"):
                if exe.is_file():
                    return exe
        if d == root:
            break
    return None


def _command(script: Path, language: str, root: Path, script_args: list[str]) -> tuple[list[str], Path]:
    if language == "python":
        interp = _venv_python(script.parent, root) or Path(sys.executable)
        # -s: no user site-packages; -B: no .pyc litter; the script's folder stays on sys.path (unlike -I)
        return [str(interp), "-s", "-B", "-X", "utf8", str(script), *script_args], interp.parent
    from ...code import sandbox
    node = sandbox.node_path()
    if not node:
        raise ToolError("running JavaScript needs Node.js, and `node` isn't on this computer's PATH")
    return [node, str(script), *script_args], Path(node).parent


@dataclass
class FileRun:
    path: str
    language: str
    stdout: str
    stderr: str
    exit_code: int
    ms: int
    timed_out: bool
    truncated: bool
    limits: dict[str, Any]

    def spoken(self) -> str:
        name = Path(self.path).name
        if self.timed_out:
            return f"{name} ran past {self.limits.get('timeoutS', 0):g} seconds, so I stopped it."
        if self.exit_code == 0:
            out = [ln.strip() for ln in self.stdout.splitlines() if ln.strip()]
            if len(out) == 1 and len(out[0]) <= 80:
                return f"{name} ran fine. It printed {out[0]}."
            return f"{name} ran fine" + (", the output is on screen." if out else ", with no output.")
        last = next((ln.strip() for ln in reversed(self.stderr.splitlines()) if ln.strip()), "")
        return f"{name} failed with exit code {self.exit_code}" + (f": {last[:140]}" if last else "") + "."


def run_file(path: Path, *, timeout_s: float = RUN_DEFAULT_TIMEOUT, script_args: list[str] | None = None) -> FileRun:
    """Blocking: run a script in its own folder under the sandbox's resource limits."""
    from ...code import sandbox

    language = RUN_EXT.get(path.suffix.lower())
    if not language:
        raise ToolError(f"I can run Python or JavaScript files, not {path.suffix or 'that file'}")
    folder = path.parent
    root = _project_root(folder)
    cmd, interp_dir = _command(path, language, root, [str(a) for a in (script_args or [])][:MAX_SCRIPT_ARGS])
    memory = sandbox.MEMORY_LIMIT[language]
    limits: dict[str, Any] = {"timeoutS": timeout_s, "outputCapBytes": sandbox.OUTPUT_CAP, "memoryBytes": memory,
                              "network": "allowed", "cwd": str(folder),
                              "maxProcesses": sandbox.MAX_PROCESSES if sandbox.IS_WINDOWS else None}
    scratch = Path(tempfile.mkdtemp(prefix="aria-run-"))
    try:
        env = sandbox._clean_env(scratch, interp_dir, language)
        paths = os.pathsep.join(dict.fromkeys([str(folder), str(root)]))
        if language == "python":
            env["PYTHONPATH"] = paths
            venv = interp_dir.parent
            if (venv / "pyvenv.cfg").is_file():
                env["VIRTUAL_ENV"] = str(venv)
        else:
            env["NODE_PATH"] = os.pathsep.join([str(root / "node_modules"), str(folder / "node_modules")])
        return _execute(cmd, folder, env, language, timeout_s, memory, limits, str(path))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _execute(cmd: list[str], cwd: Path, env: dict[str, str], language: str, timeout_s: float, memory: int,
             limits: dict[str, Any], path: str) -> FileRun:
    from ...code import sandbox

    kw: dict[str, Any] = {"cwd": str(cwd), "env": env, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                          "stderr": subprocess.PIPE, "close_fds": True}
    if sandbox.IS_WINDOWS:
        kw["creationflags"] = (sandbox._CREATE_SUSPENDED | sandbox._CREATE_NEW_PROCESS_GROUP
                               | sandbox._CREATE_NO_WINDOW)
    else:  # pragma: no cover
        kw["start_new_session"] = True
        kw["preexec_fn"] = sandbox._posix_limits(memory, timeout_s)
    t0 = time.perf_counter()
    try:
        proc = subprocess.Popen(cmd, **kw)
    except OSError as e:
        raise ToolError(f"I couldn't start {Path(path).name}: {e}") from e
    job = None
    if sandbox.IS_WINDOWS:
        try:
            job = sandbox._Job(memory)
            job.assign(proc)
        except OSError:
            if job:
                job.close()
            job = None
            limits["memoryBytes"] = None
            limits["maxProcesses"] = None
        sandbox._resume(proc)

    reason: dict[str, str | None] = {"why": None}

    def kill(why: str) -> None:
        reason["why"] = reason["why"] or why
        sandbox._kill_tree(proc, job)

    out = sandbox._Drain(proc.stdout, sandbox.OUTPUT_CAP, lambda: kill("it printed more than 8 MB"))
    err = sandbox._Drain(proc.stderr, sandbox.OUTPUT_CAP, lambda: kill("it printed more than 8 MB"))
    out.start()
    err.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill("timeout")
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            pass
    finally:
        if job:
            job.kill()
            job.close()
    out.join(timeout=5)
    err.join(timeout=5)
    stdout, t1 = out.text()
    stderr, t2 = err.text()
    code = proc.returncode if proc.returncode is not None else -1
    if timed_out:
        code = -1
        stderr = (stderr.rstrip() + "\n" if stderr.strip() else "") + f"[run] stopped after {timeout_s:g} s"
    elif reason["why"]:
        code = -1
        stderr = (stderr.rstrip() + "\n" if stderr.strip() else "") + f"[run] stopped: {reason['why']}"
    return FileRun(path=path, language=language, stdout=stdout, stderr=stderr, exit_code=code,
                   ms=int((time.perf_counter() - t0) * 1000), timed_out=timed_out, truncated=t1 or t2, limits=limits)


@tool("code.run_file")
async def code_run_file(args, ctx: ToolContext) -> ToolResult:
    p = resolve(args["path"], ctx)
    if not p.is_file():
        raise ToolError(f"{p.name} isn't a file")
    why = _blocked(p.parent)
    if why:
        raise ToolError(why)
    try:
        timeout = float(args.get("timeout_s") or RUN_DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = RUN_DEFAULT_TIMEOUT
    timeout = max(1.0, min(RUN_MAX_TIMEOUT, timeout))
    script_args = args.get("args") or []
    if not isinstance(script_args, list):
        raise ToolError("args must be a list of strings")
    r = await asyncio.to_thread(run_file, p, timeout_s=timeout, script_args=script_args)
    card = {"kind": "code_run", "language": r.language, "stdout": r.stdout, "stderr": r.stderr,
            "exitCode": r.exit_code, "ms": r.ms, "images": [], "file": _pretty(p)}
    ok = r.exit_code == 0 and not r.timed_out
    return ToolResult(summary=f"ran {_pretty(p)} — " + ("ok" if ok else f"exit {r.exit_code}"),
                      episode=f"Ran {_pretty(p)} ({'ok' if ok else 'failed'})",
                      data={"path": str(p), "cwd": str(p.parent), "stdout": r.stdout, "stderr": r.stderr,
                            "exitCode": r.exit_code, "timedOut": r.timed_out, "ms": r.ms, "truncated": r.truncated,
                            "limits": r.limits, "card": card, "spoken": r.spoken(),
                            "tainted": ["file:" + str(p)]})
