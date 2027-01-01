"""Sandboxed code execution for the canvas "Run" button and the `code.run` tool.

What this sandbox DOES (all platforms):
- runs the code in a separate child process, never in the orchestrator's interpreter;
- a fresh temporary working directory per run, deleted afterwards;
- Python runs as `python -I -X utf8` (isolated mode: ignores PYTHON* env vars, no user site-packages, the script's
  directory is not put on sys.path);
- the environment is rebuilt from scratch, not filtered: only SYSTEMROOT/WINDIR (Windows needs them), a minimal
  PATH, TEMP/TMP/HOME pointing at the work dir, and a matplotlib backend. No API keys, no ARIA_* settings, no
  database URL, no tokens from the parent environment can reach the code;
- stdin is closed; wall-clock timeout (default 20 s) kills the WHOLE process tree;
- stdout/stderr are each capped at 64 KB (the rest is drained and discarded; a flood beyond 8 MB kills the run);
- PNG images written to the work dir (or matplotlib figures left open / passed to plt.show()) are collected,
  up to 4 × 5 MB, into data/media/<sha1>.png and returned as /v1/media/<sha1>.png URLs.

Windows: the child is created suspended, put in a Job Object, then resumed — so it cannot spawn anything outside
the job before limits apply. The job has KILL_ON_JOB_CLOSE (tree kill on timeout or if the orchestrator dies), a
job-wide committed-memory cap (default 512 MB for Python, 1 GB for Node), an active-process cap (16), UI
restrictions (no clipboard, desktop switching, ExitWindows, system parameters, global atoms, foreign USER
handles), below-normal priority and no crash dialogs. If any job call fails we fall back to `taskkill /T /F`.
POSIX: new session + killpg, RLIMIT_AS / RLIMIT_CPU / RLIMIT_FSIZE / RLIMIT_CORE via setrlimit.

What this sandbox DOES NOT do — honest limits:
- NETWORK IS NOT BLOCKED for Python (nor for Node older than the `--allow-net` permission, ~v25; on newer Node
  the permission model denies sockets and the result says `network: "blocked (node --permission)"`). Blocking egress on
  Windows needs a firewall rule per program, AppContainer, or a container/VM; none is set up here. Every
  Python result therefore reports `network: "allowed"`.
- FILESYSTEM IS NOT ISOLATED for Python: the process runs as the same OS user as the orchestrator and can read
  or write anything that user can (including the repo, the SQLite DB and `.env`). It simply starts in an empty
  temp dir with no secrets in its environment. (Node, when its permission model is available, is restricted to
  reading/writing its work dir and cannot spawn child processes or workers.)
- No syscall filtering (seccomp), no separate user account, no container. This is resource containment for code
  the user explicitly confirmed (tier 2), not a boundary against a determined attacker. For untrusted code in
  production, run this module's command line inside a container / gVisor / Firecracker / Windows Sandbox.
- Memory cap on Windows applies to committed memory of the job; on macOS RLIMIT_AS is largely ignored.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import SERVICE_ROOT

MEDIA_DIR = SERVICE_ROOT / "data" / "media"
DEFAULT_TIMEOUT_S = 20.0
OUTPUT_CAP = 64 * 1024
FLOOD_LIMIT = 8 * 1024 * 1024
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MEMORY_LIMIT = {"python": 512 * 1024 * 1024, "javascript": 1024 * 1024 * 1024}
MAX_PROCESSES = 16
LANGUAGES = ("python", "javascript")
IS_WINDOWS = os.name == "nt"


@dataclass
class RunResult:
    language: str
    stdout: str
    stderr: str
    exit_code: int
    ms: int
    images: list[str] = field(default_factory=list)
    timed_out: bool = False
    truncated: bool = False
    killed_reason: str | None = None
    limits: dict[str, Any] = field(default_factory=dict)

    def card(self, artifact_id: str | None = None) -> dict[str, Any]:
        c: dict[str, Any] = {"kind": "code_run", "language": self.language, "stdout": self.stdout,
                             "stderr": self.stderr, "exitCode": self.exit_code, "ms": self.ms,
                             "images": list(self.images)}
        if artifact_id:
            c["artifactId"] = artifact_id
        return c

    def spoken(self) -> str:
        if self.timed_out:
            return f"The code ran out of time after {self.limits.get('timeoutS', DEFAULT_TIMEOUT_S):g} seconds, so I stopped it."
        if self.killed_reason:
            return f"I stopped the code: {self.killed_reason}."
        pics = (f" and produced {len(self.images)} image{'s' if len(self.images) != 1 else ''}"
                if self.images else "")
        if self.exit_code == 0:
            first = next((ln.strip() for ln in self.stdout.splitlines() if ln.strip()), "")
            if first and len(first) <= 80 and len(self.stdout.strip().splitlines()) == 1 and not pics:
                return f"It ran fine. The output is {first}."
            return f"It ran fine{pics}. The output is in the canvas." if (self.stdout.strip() or pics) else \
                "It ran fine, with no output."
        last = next((ln.strip() for ln in reversed(self.stderr.splitlines()) if ln.strip()), "")
        return (f"It failed with exit code {self.exit_code}" + (f": {last[:140]}" if last else "") + ".")


class SandboxError(Exception):
    pass


# --------------------------------------------------------------------------------------------- prelude
_PY_RUNNER = r'''
import os, sys, runpy, traceback
_WORK = os.getcwd()
_saved = [0]

def _save_open_figures():
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return
    try:
        for num in list(plt.get_fignums()):
            _saved[0] += 1
            plt.figure(num).savefig(os.path.join(_WORK, "figure_%d.png" % _saved[0]), dpi=110, bbox_inches="tight")
            plt.close(num)
    except Exception as e:
        print("[sandbox] could not save figure: %r" % (e,), file=sys.stderr)

def _patch_pyplot():
    try:
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt
    except Exception:
        return
    def show(*a, **k):
        _save_open_figures()
    plt.show = show

if os.environ.get("ARIA_SANDBOX_MPL") == "1":
    _patch_pyplot()
os.environ.pop("ARIA_SANDBOX_MPL", None)

_src = sys.argv[1]
sys.argv = [os.path.basename(_src)]
sys.path.insert(0, _WORK)
_code = 0
try:
    runpy.run_path(_src, run_name="__main__")
except SystemExit as e:
    _code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    if e.code is not None and not isinstance(e.code, int):
        print(e.code, file=sys.stderr)
except BaseException:
    et, ev, tb = sys.exc_info()
    while tb is not None and tb.tb_frame.f_code.co_filename != _src:   # hide runner/runpy frames
        tb = tb.tb_next
    traceback.print_exception(et, ev, tb)
    _code = 1
finally:
    _save_open_figures()
    try:
        sys.stdout.flush(); sys.stderr.flush()
    except Exception:
        pass
os._exit(_code)
'''


# --------------------------------------------------------------------------------------------- Windows job
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    class _BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                                                    "OtherOperationCount", "ReadTransferCount",
                                                    "WriteTransferCount", "OtherTransferCount")]

    class _EXTENDED(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BASIC), ("IoInfo", _IO),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class _UI(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

    _JOB_EXTENDED_INFO, _JOB_UI_INFO = 9, 4
    _LIMIT_ACTIVE_PROCESS, _LIMIT_PRIORITY_CLASS = 0x8, 0x20
    _LIMIT_JOB_MEMORY, _LIMIT_DIE_ON_UNHANDLED_EXCEPTION, _LIMIT_KILL_ON_JOB_CLOSE = 0x200, 0x400, 0x2000
    _UILIMIT_ALL = 0xFF
    _BELOW_NORMAL = 0x4000
    _CREATE_SUSPENDED, _CREATE_NEW_PROCESS_GROUP, _CREATE_NO_WINDOW = 0x4, 0x200, 0x08000000

    class _Job:
        def __init__(self, memory_bytes: int) -> None:
            self.handle = _k32.CreateJobObjectW(None, None)
            if not self.handle:
                raise OSError(ctypes.get_last_error(), "CreateJobObject failed")
            info = _EXTENDED()
            info.BasicLimitInformation.LimitFlags = (_LIMIT_KILL_ON_JOB_CLOSE | _LIMIT_JOB_MEMORY
                                                     | _LIMIT_ACTIVE_PROCESS | _LIMIT_DIE_ON_UNHANDLED_EXCEPTION
                                                     | _LIMIT_PRIORITY_CLASS)
            info.BasicLimitInformation.ActiveProcessLimit = MAX_PROCESSES
            info.BasicLimitInformation.PriorityClass = _BELOW_NORMAL
            info.JobMemoryLimit = memory_bytes
            if not _k32.SetInformationJobObject(self.handle, _JOB_EXTENDED_INFO, ctypes.byref(info),
                                                ctypes.sizeof(info)):
                err = ctypes.get_last_error()
                self.close()
                raise OSError(err, "SetInformationJobObject failed")
            ui = _UI(_UILIMIT_ALL)
            _k32.SetInformationJobObject(self.handle, _JOB_UI_INFO, ctypes.byref(ui), ctypes.sizeof(ui))  # best effort

        def assign(self, proc: subprocess.Popen) -> None:
            if not _k32.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(proc._handle))):  # type: ignore[attr-defined]
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")

        def kill(self) -> None:
            if self.handle:
                _k32.TerminateJobObject(self.handle, 1)

        def close(self) -> None:
            if self.handle:
                _k32.CloseHandle(self.handle)   # KILL_ON_JOB_CLOSE: anything still alive in the job dies here
                self.handle = None

    def _resume(proc: subprocess.Popen) -> None:
        _ntdll.NtResumeProcess(wintypes.HANDLE(int(proc._handle)))  # type: ignore[attr-defined]


def _posix_limits(memory_bytes: int, timeout_s: float):  # pragma: no cover - POSIX only
    def apply() -> None:
        import resource
        for lim, val in ((resource.RLIMIT_AS, memory_bytes), (resource.RLIMIT_CPU, int(timeout_s) + 2),
                         (resource.RLIMIT_FSIZE, 64 * 1024 * 1024), (resource.RLIMIT_CORE, 0)):
            try:
                resource.setrlimit(lim, (val, val))
            except (ValueError, OSError):
                pass
    return apply


# --------------------------------------------------------------------------------------------- helpers
def _clean_env(work: Path, interpreter_dir: Path, language: str) -> dict[str, str]:
    """Built from scratch — an allow-list, never a copy of os.environ."""
    if IS_WINDOWS:
        sysroot = os.environ.get("SYSTEMROOT", r"C:\Windows")
        path = os.pathsep.join([str(interpreter_dir), os.path.join(sysroot, "System32"), sysroot])
        env = {"SYSTEMROOT": sysroot, "WINDIR": os.environ.get("WINDIR", sysroot), "PATH": path,
               "PATHEXT": ".COM;.EXE;.BAT;.CMD", "COMSPEC": os.path.join(sysroot, "System32", "cmd.exe"),
               "USERPROFILE": str(work), "APPDATA": str(work), "LOCALAPPDATA": str(work)}
        if os.environ.get("NUMBER_OF_PROCESSORS"):
            env["NUMBER_OF_PROCESSORS"] = os.environ["NUMBER_OF_PROCESSORS"]
    else:  # pragma: no cover
        env = {"PATH": os.pathsep.join([str(interpreter_dir), "/usr/bin", "/bin"]), "LANG": "C.UTF-8"}
    env.update({"HOME": str(work), "TEMP": str(work), "TMP": str(work), "TMPDIR": str(work),
                "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(work / ".mplconfig"), "PYTHONIOENCODING": "utf-8",
                "NO_COLOR": "1"})
    if language == "javascript":
        env["NODE_OPTIONS"] = ""
    return env


def node_path() -> str | None:
    return shutil.which("node")


_node_help_cache: dict[str, str] = {}


def _node_help(node: str) -> str:
    if node not in _node_help_cache:
        try:
            _node_help_cache[node] = subprocess.run([node, "--help"], capture_output=True, text=True, timeout=10,
                                                    stdin=subprocess.DEVNULL).stdout or ""
        except Exception:
            _node_help_cache[node] = ""
    return _node_help_cache[node]


def _node_supports_permission(node: str) -> bool:
    return "--permission" in _node_help(node)


def _node_permission_covers_net(node: str) -> bool:
    """Node ≥ 25 gates sockets behind --allow-net once --permission is on; older Node does not."""
    return "--allow-net" in _node_help(node)


class _Drain(threading.Thread):
    """Reads a pipe to EOF, keeping the first `cap` bytes; signals a flood beyond FLOOD_LIMIT."""

    def __init__(self, pipe, cap: int, on_flood) -> None:
        super().__init__(daemon=True)
        self.pipe, self.cap, self.on_flood = pipe, cap, on_flood
        self.buf = bytearray()
        self.total = 0

    def run(self) -> None:
        try:
            while True:
                chunk = self.pipe.read1(65536) if hasattr(self.pipe, "read1") else self.pipe.read(65536)
                if not chunk:
                    break
                self.total += len(chunk)
                if len(self.buf) < self.cap:
                    self.buf += chunk[: self.cap - len(self.buf)]
                if self.total > FLOOD_LIMIT:
                    self.on_flood()
                    # keep draining so the child never blocks on a full pipe before it dies
        except (OSError, ValueError):
            pass

    def text(self) -> tuple[str, bool]:
        s = bytes(self.buf).decode("utf-8", errors="replace")
        truncated = self.total > self.cap
        if truncated:
            s += f"\n… [output truncated: showing {self.cap // 1024} KB of {self.total // 1024} KB]"
        return s, truncated


def _collect_images(work: Path, media_dir: Path) -> tuple[list[str], list[str]]:
    urls, notes = [], []
    pngs = sorted((p for p in work.rglob("*.png") if p.is_file() and ".mplconfig" not in p.parts),
                  key=lambda p: (p.stat().st_mtime, p.name))
    for p in pngs:
        if len(urls) >= MAX_IMAGES:
            notes.append(f"[sandbox] only the first {MAX_IMAGES} images are shown")
            break
        size = p.stat().st_size
        if size > MAX_IMAGE_BYTES:
            notes.append(f"[sandbox] skipped {p.name}: larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
            continue
        data = p.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            notes.append(f"[sandbox] skipped {p.name}: not a PNG")
            continue
        digest = hashlib.sha1(data).hexdigest()
        media_dir.mkdir(parents=True, exist_ok=True)
        dest = media_dir / f"{digest}.png"
        if not dest.exists():
            dest.write_bytes(data)
        url = f"/v1/media/{digest}.png"
        if url not in urls:
            urls.append(url)
    return urls, notes


# --------------------------------------------------------------------------------------------- entry point
def run_code(code: str, language: str = "python", *, timeout_s: float = DEFAULT_TIMEOUT_S,
             output_cap: int = OUTPUT_CAP, memory_bytes: int | None = None,
             media_dir: Path | None = None) -> RunResult:
    """Blocking. Call through `asyncio.to_thread` from async code."""
    language = (language or "python").lower()
    if language in {"py", "python3"}:
        language = "python"
    if language in {"js", "node"}:
        language = "javascript"
    if language not in LANGUAGES:
        raise SandboxError(f"I can only run {' or '.join(LANGUAGES)} code, not {language}.")
    memory_bytes = memory_bytes or MEMORY_LIMIT[language]
    media_dir = media_dir or MEDIA_DIR
    limits = {"timeoutS": timeout_s, "outputCapBytes": output_cap, "memoryBytes": memory_bytes,
              "network": "allowed", "filesystem": "user-level (not isolated)", "maxProcesses": MAX_PROCESSES if IS_WINDOWS else None}

    root = Path(tempfile.mkdtemp(prefix="aria-sbx-"))
    work = root / "work"
    work.mkdir()
    (work / ".mplconfig").mkdir()
    try:
        if language == "python":
            interpreter = Path(sys.executable)
            runner = root / "runner.py"
            runner.write_text(_PY_RUNNER, encoding="utf-8")
            src = work / "main.py"
            src.write_text(code, encoding="utf-8")
            cmd = [str(interpreter), "-I", "-X", "utf8", "-B", str(runner), str(src)]
            env = _clean_env(work, interpreter.parent, language)
            if "matplotlib" in code or "pylab" in code:
                env["ARIA_SANDBOX_MPL"] = "1"     # the runner's own switch; popped before user code runs
        else:
            node = node_path()
            if not node:
                raise SandboxError("JavaScript needs Node.js, and `node` isn't on this machine's PATH.")
            src = work / "main.js"
            src.write_text(code, encoding="utf-8")
            heap_mb = max(64, memory_bytes // (1024 * 1024) // 2)
            cmd = [node, f"--max-old-space-size={heap_mb}"]
            if _node_supports_permission(node):
                cmd += ["--permission", f"--allow-fs-read={work}", f"--allow-fs-write={work}"]
                limits["filesystem"] = "work dir only (node --permission)"
                if _node_permission_covers_net(node):
                    limits["network"] = "blocked (node --permission)"
            cmd.append(str(src))
            env = _clean_env(work, Path(node).parent, language)
        return _execute(cmd, work, env, language, timeout_s, output_cap, memory_bytes, media_dir, limits)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _execute(cmd: list[str], work: Path, env: dict[str, str], language: str, timeout_s: float, output_cap: int,
             memory_bytes: int, media_dir: Path, limits: dict[str, Any]) -> RunResult:
    job = None
    kw: dict[str, Any] = {"cwd": str(work), "env": env, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                          "stderr": subprocess.PIPE, "close_fds": True}
    if IS_WINDOWS:
        kw["creationflags"] = _CREATE_SUSPENDED | _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    else:  # pragma: no cover
        kw["start_new_session"] = True
        kw["preexec_fn"] = _posix_limits(memory_bytes, timeout_s)

    t0 = time.perf_counter()
    try:
        proc = subprocess.Popen(cmd, **kw)
    except OSError as e:
        raise SandboxError(f"could not start the {language} sandbox: {e}") from e

    if IS_WINDOWS:
        try:
            job = _Job(memory_bytes)
            job.assign(proc)
        except OSError:
            if job:
                job.close()
            job = None
            limits["memoryBytes"] = None     # honest: no job → no memory cap, tree kill via taskkill
            limits["maxProcesses"] = None
        _resume(proc)

    killed: dict[str, str | None] = {"reason": None}

    def kill(reason: str) -> None:
        if killed["reason"] is None:
            killed["reason"] = reason
        _kill_tree(proc, job)

    out = _Drain(proc.stdout, output_cap, lambda: kill("it printed more than 8 MB of output"))
    err = _Drain(proc.stderr, output_cap, lambda: kill("it printed more than 8 MB of output"))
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
            job.kill()       # anything the code left running in the background dies with the run
            job.close()
    out.join(timeout=5)
    err.join(timeout=5)
    ms = int((time.perf_counter() - t0) * 1000)

    stdout, t1 = out.text()
    stderr, t2 = err.text()
    exit_code = proc.returncode if proc.returncode is not None else -1
    if timed_out:
        exit_code = -1
        stderr = (stderr.rstrip() + "\n" if stderr.strip() else "") + \
            f"[sandbox] killed: exceeded the {timeout_s:g} s time limit"
    elif killed["reason"]:
        exit_code = -1
        stderr = (stderr.rstrip() + "\n" if stderr.strip() else "") + f"[sandbox] killed: {killed['reason']}"
    elif IS_WINDOWS and exit_code != 0 and job is not None and _looks_like_oom(stderr, exit_code):
        stderr = stderr.rstrip() + f"\n[sandbox] the run hit the {memory_bytes // (1024 * 1024)} MB memory limit"

    images, notes = _collect_images(work, media_dir)
    if notes:
        stderr = (stderr.rstrip() + "\n" if stderr.strip() else "") + "\n".join(notes)
    return RunResult(language=language, stdout=stdout, stderr=stderr, exit_code=exit_code, ms=ms, images=images,
                     timed_out=timed_out, truncated=t1 or t2,
                     killed_reason=None if timed_out else killed["reason"], limits=limits)


def _looks_like_oom(stderr: str, code: int) -> bool:
    return "MemoryError" in stderr or "out of memory" in stderr.lower() or code in (0xC0000017, -1073741801)


def _kill_tree(proc: subprocess.Popen, job) -> None:
    if IS_WINDOWS:
        if job is not None:
            job.kill()
            return
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       stdin=subprocess.DEVNULL)
    else:  # pragma: no cover
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()


def sandbox_info() -> dict[str, Any]:
    """What the UI / docs can show about the execution environment."""
    node = node_path()
    return {"languages": [l for l in LANGUAGES if l != "javascript" or node], "timeoutS": DEFAULT_TIMEOUT_S,
            "outputCapBytes": OUTPUT_CAP, "network": "allowed", "filesystemIsolation": False,
            "memoryLimit": "job object (Windows) / RLIMIT_AS (POSIX)", "node": node}
