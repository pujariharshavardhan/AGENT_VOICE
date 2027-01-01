"""Canvas artifact store (contract v1.4 `Artifact`).

An artifact is a named, owner-scoped piece of code or a document shown in the canvas. Every change — by AYRA
(`artifact.save`) or by the user (PUT /v1/artifacts/{id}) — appends an immutable row to `artifact_versions`;
the artifact's current state is its highest version. Nothing is overwritten, so edits are auditable and revertible.

The tables live on the shared `aria.db.Base`, so `init_db()` creates them as long as this module was imported
first. `ensure_schema()` additionally creates them lazily on first use, so the store also works when imported
after start-up (tests, scripts)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base, db, engine, new_id, utcnow

KINDS = ("code", "document", "html", "markdown")
AUTHORS = ("aria", "user")
RUNNABLE_LANGUAGES = ("python", "javascript")
MAX_CONTENT = 200_000          # characters; also enforced by the manifest / REST schema
TS = DateTime(timezone=True)


class ArtifactRow(Base):
    __tablename__ = "artifacts"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)          # owner
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    turn_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))                         # code|document|html|markdown
    title: Mapped[str] = mapped_column(String(300))
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    runnable: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, index=True)


class ArtifactVersion(Base):
    __tablename__ = "artifact_versions"
    __table_args__ = (UniqueConstraint("artifact_id", "version", name="uq_artifact_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    artifact_id: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(8), default="aria")       # aria|user
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


_schema_ready = False


def ensure_schema() -> None:
    global _schema_ready
    if not _schema_ready:
        Base.metadata.create_all(engine, tables=[ArtifactRow.__table__, ArtifactVersion.__table__])
        _schema_ready = True


class ArtifactError(ValueError):
    pass


def _norm_language(language: str | None) -> str | None:
    if not language:
        return None
    lang = language.strip().lower()
    return {"py": "python", "python3": "python", "js": "javascript", "node": "javascript",
            "ts": "typescript"}.get(lang, lang)


def _check(kind: str, content: str) -> None:
    if kind not in KINDS:
        raise ArtifactError(f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(content, str) or len(content) > MAX_CONTENT:
        raise ArtifactError(f"content must be text of at most {MAX_CONTENT} characters")


def _default_runnable(kind: str, language: str | None) -> bool:
    return kind == "code" and language in RUNNABLE_LANGUAGES


def _latest_version(s, artifact_id: str) -> ArtifactVersion | None:
    return s.execute(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id)
                     .order_by(ArtifactVersion.version.desc()).limit(1)).scalars().first()


def to_contract(a: ArtifactRow, v: ArtifactVersion) -> dict[str, Any]:
    """The exact contract shape: {id, version, kind, title, language?, content, runnable?}."""
    out: dict[str, Any] = {"id": a.id, "version": v.version, "kind": a.kind, "title": a.title}
    if a.language:
        out["language"] = a.language
    out["content"] = v.content
    out["runnable"] = bool(a.runnable)
    return out


def create(*, user_id: str, title: str, kind: str, content: str, language: str | None = None,
           runnable: bool | None = None, session_id: str | None = None, turn_id: str | None = None,
           author: str = "aria") -> dict[str, Any]:
    ensure_schema()
    _check(kind, content)
    language = _norm_language(language)
    runnable = _default_runnable(kind, language) if runnable is None else bool(runnable and kind == "code")
    a = ArtifactRow(id=new_id("art"), user_id=user_id, session_id=session_id, turn_id=turn_id, kind=kind,
                    title=(title or "Untitled").strip()[:300], language=language, runnable=runnable)
    v = ArtifactVersion(artifact_id=a.id, version=1, content=content, author=author)
    with db() as s:
        s.add(a)
        s.add(v)
    return to_contract(a, v)


def _owned(s, artifact_id: str, user_id: str) -> ArtifactRow | None:
    a = s.get(ArtifactRow, artifact_id)
    return a if a is not None and a.user_id == user_id else None


def get_latest(artifact_id: str, user_id: str) -> dict[str, Any] | None:
    """Owner-scoped: another user's artifact is indistinguishable from a missing one."""
    ensure_schema()
    with db() as s:
        a = _owned(s, artifact_id, user_id)
        if a is None:
            return None
        v = _latest_version(s, a.id)
        return to_contract(a, v) if v else None


def meta(artifact_id: str, user_id: str) -> dict[str, Any] | None:
    """Owner-scoped row metadata (session, turn, created) — not part of the wire contract."""
    ensure_schema()
    with db() as s:
        a = _owned(s, artifact_id, user_id)
        if a is None:
            return None
        return {"id": a.id, "userId": a.user_id, "sessionId": a.session_id, "turnId": a.turn_id,
                "kind": a.kind, "language": a.language, "runnable": a.runnable}


def add_version(artifact_id: str, user_id: str, content: str, *, author: str = "aria", title: str | None = None,
                language: str | None = None, runnable: bool | None = None) -> dict[str, Any] | None:
    ensure_schema()
    if author not in AUTHORS:
        raise ArtifactError("author must be aria or user")
    with db() as s:
        a = _owned(s, artifact_id, user_id)
        if a is None:
            return None
        _check(a.kind, content)
        if title:
            a.title = title.strip()[:300]
        if language:
            a.language = _norm_language(language)
        if runnable is not None:
            a.runnable = bool(runnable and a.kind == "code")
        elif language:
            a.runnable = _default_runnable(a.kind, a.language)
        last = _latest_version(s, a.id)
        nxt = (last.version if last else 0) + 1
        if last is not None and last.content == content and author == last.author and not (title or language):
            return to_contract(a, last)          # idempotent: identical re-save does not mint a version
        v = ArtifactVersion(artifact_id=a.id, version=nxt, content=content, author=author)
        s.add(v)
        s.flush()
        return to_contract(a, v)


def history(artifact_id: str, user_id: str) -> list[dict[str, Any]] | None:
    ensure_schema()
    with db() as s:
        if _owned(s, artifact_id, user_id) is None:
            return None
        rows = s.execute(select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id)
                         .order_by(ArtifactVersion.version)).scalars().all()
        return [{"version": r.version, "author": r.author, "createdAt": r.created_at.isoformat(),
                 "chars": len(r.content)} for r in rows]


def list_for_session(session_id: str, user_id: str) -> list[dict[str, Any]]:
    """Latest version of every artifact the user owns in a session, oldest first (canvas tab order)."""
    ensure_schema()
    with db() as s:
        rows = s.execute(select(ArtifactRow).where(ArtifactRow.session_id == session_id,
                                                   ArtifactRow.user_id == user_id)
                         .order_by(ArtifactRow.created_at)).scalars().all()
        if not rows:
            return []
        ids = [a.id for a in rows]
        top = dict(s.execute(select(ArtifactVersion.artifact_id, func.max(ArtifactVersion.version))
                             .where(ArtifactVersion.artifact_id.in_(ids))
                             .group_by(ArtifactVersion.artifact_id)).all())
        out = []
        for a in rows:
            v = s.execute(select(ArtifactVersion).where(ArtifactVersion.artifact_id == a.id,
                                                        ArtifactVersion.version == top.get(a.id, 0))).scalars().first()
            if v:
                out.append(to_contract(a, v))
        return out
