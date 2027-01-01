"""File journal: every change ARIA makes to the user's files, and how to take it back ("undo that").

Each mutation done by the local file tools (write, move, rename, copy, new folder, trash) appends one row here with
enough detail to reverse it: the before/after paths, a size+mtime fingerprint of the result, and — for an overwrite
or append — a snapshot of the previous content (files up to 500 KB, kept under data/file_snapshots for 7 days).

Undo is careful rather than clever:
- it only reverses ops marked reversible (a Recycle Bin send is restored from the Recycle Bin, not here);
- before touching anything it checks the target still looks exactly as ARIA left it (same size and mtime); if the
  user changed it since, it returns ``needs_confirmation`` and only proceeds when called again with ``force=True``;
- it never overwrites a different file: a move back onto a path that is taken again fails with a clear message;
- "removing" something ARIA created sends it to the Recycle Bin rather than deleting it.

Other packages may journal their own file changes with ``record()`` and ``snapshot()``.

The table lives on the shared ``aria.db.Base`` (``init_db()`` creates it when this module was imported first);
``ensure_schema()`` also creates it lazily so the journal works when imported after start-up."""
from __future__ import annotations

import logging
import os
import platform
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, String, select
from sqlalchemy.orm import Mapped, mapped_column

from ..config import SERVICE_ROOT
from ..db import Base, as_utc, db, engine, iso, new_id, utcnow

log = logging.getLogger("aria.files.journal")

SNAPSHOT_DIR = SERVICE_ROOT / "data" / "file_snapshots"
MAX_SNAPSHOT = 500 * 1024          # bytes; bigger files are written without a restorable snapshot
TS = DateTime(timezone=True)
OPS = ("create", "write", "move", "rename", "copy", "mkdir", "trash")


class FileJournal(Base):
    __tablename__ = "file_journal"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    op: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    reversible: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, index=True)
    undone_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


_schema_ready = False


def ensure_schema() -> None:
    global _schema_ready
    if not _schema_ready:
        FileJournal.__table__.create(engine, checkfirst=True)
        _schema_ready = True


# ------------------------------------------------------------------------------------------------ fingerprints
def fingerprint(path: str | Path) -> dict[str, Any] | None:
    """Size + mtime of a file (folders: existence only). None when the path is gone."""
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return None
    if p.is_dir():
        return {"dir": True}
    return {"size": st.st_size, "mtime": round(st.st_mtime, 3)}


def _changed(expected: dict[str, Any] | None, path: str | Path) -> bool:
    if not expected:
        return False
    now = fingerprint(path)
    if now is None:
        return True
    if expected.get("dir"):
        return not now.get("dir")
    return now.get("size") != expected.get("size") or abs((now.get("mtime") or 0) - (expected.get("mtime") or 0)) > 0.01


# ------------------------------------------------------------------------------------------------ public API
def record(user_id: str, session_id: str | None, op: str, payload: dict[str, Any], reversible: bool = True) -> str:
    """Append a journal entry; returns its id. Never raises for a journal failure (the file op already happened)."""
    jid = new_id("fj")
    try:
        ensure_schema()
        with db() as s:
            s.add(FileJournal(id=jid, user_id=user_id, session_id=session_id, op=op, payload=dict(payload),
                              reversible=bool(reversible)))
    except Exception:  # a broken journal must not break the file action it describes
        log.exception("could not journal %s", op)
    return jid


def snapshot(path: str | Path) -> str | None:
    """Copy a file's current content aside so it can be restored. Returns the blob path, or None when the path is
    not a regular file or is larger than MAX_SNAPSHOT."""
    p = Path(path)
    try:
        if not p.is_file() or p.stat().st_size > MAX_SNAPSHOT:
            return None
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        blob = SNAPSHOT_DIR / uuid.uuid4().hex
        shutil.copy2(p, blob)
        return str(blob)
    except OSError:
        log.warning("snapshot of %s failed", p, exc_info=True)
        return None


def entry_dict(r: FileJournal) -> dict[str, Any]:
    pl = r.payload or {}
    return {"id": r.id, "op": r.op, "reversible": r.reversible, "undone": r.undone_at is not None,
            "createdAt": iso(r.created_at), "undoneAt": iso(r.undone_at), "sessionId": r.session_id,
            "summary": describe(r.op, pl), "payload": {k: v for k, v in pl.items() if k not in ("snapshot", "after")}}


def describe(op: str, pl: dict[str, Any]) -> str:
    name = lambda k: Path(pl.get(k) or "").name  # noqa: E731
    if op == "write":
        return f"{'Created' if not pl.get('existed') else 'Changed'} {name('path')}"
    if op == "create":
        return f"Created {name('path')}"
    if op in ("move", "rename"):
        return f"{'Moved' if op == 'move' else 'Renamed'} {name('src')} → {name('dst') if op == 'rename' else pl.get('dst')}"
    if op == "copy":
        return f"Copied {name('src')} to {pl.get('dst')}"
    if op == "mkdir":
        return f"Created folder {name('path')}"
    if op == "trash":
        n = len(pl.get("paths") or [])
        return f"Sent {n} item{'s' if n != 1 else ''} to the Recycle Bin"
    return op


def entries(user_id: str, *, today: bool = False, session_id: str | None = None, limit: int = 50) -> list[dict]:
    ensure_schema()
    with db() as s:
        q = select(FileJournal).where(FileJournal.user_id == user_id)
        if session_id:
            q = q.where(FileJournal.session_id == session_id)
        if today:
            q = q.where(FileJournal.created_at >= utcnow() - timedelta(hours=24))
        rows = s.execute(q.order_by(FileJournal.created_at.desc()).limit(limit)).scalars().all()
        return [entry_dict(r) for r in rows]


def _pick(s, entry_id: str | None, user_id: str, session_id: str | None) -> FileJournal | None:
    if entry_id:
        r = s.get(FileJournal, entry_id)
        return r if r and r.user_id == user_id else None
    base = select(FileJournal).where(FileJournal.user_id == user_id, FileJournal.reversible.is_(True),
                                     FileJournal.undone_at.is_(None))
    if session_id:
        r = s.execute(base.where(FileJournal.session_id == session_id)
                      .order_by(FileJournal.created_at.desc()).limit(1)).scalars().first()
        if r:
            return r
    # nothing in this chat: the user's latest change from the last day
    return s.execute(base.where(FileJournal.created_at >= utcnow() - timedelta(hours=24))
                     .order_by(FileJournal.created_at.desc()).limit(1)).scalars().first()


def latest_irreversible_after(user_id: str, session_id: str | None, after: datetime | None) -> dict | None:
    """The newest non-reversible entry (e.g. a Recycle Bin send) newer than ``after`` — so "undo that" can say
    where to restore it instead of silently undoing an older change."""
    ensure_schema()
    with db() as s:
        q = select(FileJournal).where(FileJournal.user_id == user_id, FileJournal.reversible.is_(False),
                                      FileJournal.undone_at.is_(None))
        if session_id:
            q = q.where(FileJournal.session_id == session_id)
        r = s.execute(q.order_by(FileJournal.created_at.desc()).limit(1)).scalars().first()
        if r and (after is None or as_utc(r.created_at) > as_utc(after)):
            return entry_dict(r)
    return None


class UndoError(Exception):
    pass


def undo(entry_id: str | None, user_id: str, session_id: str | None = None, *, force: bool = False) -> dict[str, Any]:
    """Reverse one journaled change. Returns a dict with ``status`` one of:
    ``undone`` · ``needs_confirmation`` (the target changed since; call again with force=True) · ``nothing`` ·
    ``not_reversible`` · ``already_undone`` · ``failed`` — plus ``id``, ``op`` and a speakable ``message``."""
    ensure_schema()
    with db() as s:
        r = _pick(s, entry_id, user_id, session_id)
        if r is None:
            if entry_id:
                return {"status": "nothing", "id": entry_id, "message": "I couldn't find that file change."}
            newer = latest_irreversible_after(user_id, session_id, None)
            if newer:
                return {"status": "not_reversible", "id": newer["id"], "op": newer["op"],
                        "message": "The last thing I did was send files to the Recycle Bin — you can restore them "
                                   "from there."}
            return {"status": "nothing", "message": "There's no recent file change of mine to undo."}
        rid, op, pl, created = r.id, r.op, dict(r.payload or {}), r.created_at
        if r.undone_at is not None:
            return {"status": "already_undone", "id": rid, "op": op, "message": "That change was already undone."}
        if not r.reversible:
            msg = ("Those went to the Recycle Bin — restore them from there." if op == "trash"
                   else "I can't undo that change automatically.")
            return {"status": "not_reversible", "id": rid, "op": op, "message": msg}
    if not entry_id:
        newer = latest_irreversible_after(user_id, session_id, created)
        if newer and not force:
            return {"status": "not_reversible", "id": newer["id"], "op": newer["op"],
                    "message": "The last thing I did was send files to the Recycle Bin — you can restore them from "
                               "there. Say 'undo anyway' to undo the change before it."}
    target = _target(op, pl)
    if target and _changed(pl.get("after"), target) and not force:
        return {"status": "needs_confirmation", "id": rid, "op": op, "path": str(target),
                "message": f"{Path(target).name} has changed since I {describe(op, pl).split(' ')[0].lower()} it. "
                           "Undoing now would lose those later changes — should I go ahead anyway?"}
    try:
        _check_safe(pl)
        message = _reverse(op, pl)
    except UndoError as e:
        return {"status": "failed", "id": rid, "op": op, "message": str(e)}
    except OSError as e:
        return {"status": "failed", "id": rid, "op": op, "message": f"Windows didn't let me undo that ({e.strerror or e})."}
    with db() as s:
        row = s.get(FileJournal, rid)
        if row:
            row.undone_at = utcnow()
    return {"status": "undone", "id": rid, "op": op, "message": message}


def _target(op: str, pl: dict[str, Any]) -> str | None:
    if op in ("move", "rename", "copy"):
        return pl.get("dst")
    if op in ("write", "create", "mkdir"):
        return pl.get("path")
    return None


def _check_safe(pl: dict[str, Any]) -> None:
    """Every path an undo touches must still pass the file tools' allowed-root and deny rules."""
    from .servers import localfs  # lazy: localfs imports this module
    for k in ("path", "src", "dst"):
        if pl.get(k):
            try:
                localfs.resolve(pl[k], None, must_exist=False)
            except Exception as e:
                raise UndoError(f"I can't touch {Path(pl[k]).name} any more: {e}") from e


def _reverse(op: str, pl: dict[str, Any]) -> str:
    if op in ("move", "rename"):
        src, dst = Path(pl["src"]), Path(pl["dst"])
        if not dst.exists():
            raise UndoError(f"{dst.name} isn't there any more, so I can't move it back.")
        if src.exists():
            raise UndoError(f"Something called {src.name} is back in the old place, so I didn't overwrite it.")
        if not src.parent.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
        return f"Done — {src.name} is back where it was." if op == "move" else f"Done — it's called {src.name} again."
    if op == "copy":
        dst = Path(pl["dst"])
        if not dst.exists():
            return f"The copy {dst.name} was already gone."
        recycle([str(dst)])
        return f"Done — I sent the copy {dst.name} to the Recycle Bin."
    if op == "mkdir":
        for d in pl.get("created") or [pl["path"]]:          # deepest first
            dp = Path(d)
            if dp.exists():
                if any(dp.iterdir()):
                    raise UndoError(f"The folder {dp.name} isn't empty any more, so I left it.")
                dp.rmdir()
        return f"Done — I removed the folder {Path(pl['path']).name}."
    if op in ("write", "create"):
        p = Path(pl["path"])
        if pl.get("existed"):
            blob = pl.get("snapshot")
            if not blob or not Path(blob).is_file():
                raise UndoError(f"I don't have the earlier version of {p.name} any more.")
            shutil.copyfile(blob, p)
            return f"Done — {p.name} is back to how it was."
        if not p.exists():
            return f"{p.name} was already gone."
        recycle([str(p)])
        return f"Done — I sent {p.name} to the Recycle Bin."
    raise UndoError("I can't undo that kind of change.")


def prune(days: int = 7) -> int:
    """Drop journal entries (and their snapshots) older than ``days``. Returns how many rows went."""
    ensure_schema()
    cutoff = utcnow() - timedelta(days=days)
    n = 0
    keep: set[str] = set()
    with db() as s:
        for r in s.execute(select(FileJournal)).scalars().all():
            blob = (r.payload or {}).get("snapshot")
            if as_utc(r.created_at) < cutoff:
                if blob:
                    try:
                        Path(blob).unlink(missing_ok=True)
                    except OSError:
                        pass
                s.delete(r)
                n += 1
            elif blob:
                keep.add(Path(blob).name)
    # orphaned blobs (journal write failed after the snapshot) older than the window
    if SNAPSHOT_DIR.is_dir():
        for f in SNAPSHOT_DIR.iterdir():
            try:
                if f.is_file() and f.name not in keep and f.stat().st_mtime < cutoff.timestamp():
                    f.unlink()
            except OSError:
                pass
    return n


# ------------------------------------------------------------------------------------------------ Recycle Bin
class RecycleError(Exception):
    pass


def recycle(paths: list[str]) -> None:
    """Send paths to the Windows Recycle Bin (never a permanent delete). Raises RecycleError when unavailable."""
    if not paths:
        return
    if platform.system() != "Windows":
        raise RecycleError("the Recycle Bin is only available on Windows, so I didn't delete anything")
    _shell_recycle([os.path.abspath(p) for p in paths])


def _shell_recycle(paths: list[str]) -> None:
    import ctypes
    from ctypes import wintypes

    FO_DELETE = 0x0003
    FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 0x0004, 0x0010, 0x0040, 0x0400

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", ctypes.c_void_p),
                    ("pTo", ctypes.c_void_p), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]

    # pFrom is a list of NUL-separated paths ending in a double NUL
    buf = ctypes.create_unicode_buffer("\0".join(paths) + "\0\0")
    op = SHFILEOPSTRUCTW(hwnd=None, wFunc=FO_DELETE, pFrom=ctypes.cast(buf, ctypes.c_void_p).value, pTo=None,
                         fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI)
    try:
        fn = ctypes.windll.shell32.SHFileOperationW
    except (AttributeError, OSError) as e:
        raise RecycleError("the Windows shell isn't available") from e
    fn.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    fn.restype = ctypes.c_int
    rc = fn(ctypes.byref(op))
    if rc != 0:
        raise RecycleError(f"Windows couldn't move that to the Recycle Bin (code {rc:#x})")
    if op.fAnyOperationsAborted:
        raise RecycleError("Windows cancelled the move to the Recycle Bin")
