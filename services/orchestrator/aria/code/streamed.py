"""Streamed artifacts: titled fenced blocks in a model's answer become saved, versioned canvas artifacts.

The model writes a website, app, long program or document *inline* — ```html title="Landing page" … ``` — so the
user watches it being written token by token (the client shows it live in the canvas). When the turn ends, each titled
block is saved here: a block whose title matches an artifact already in this chat becomes its next version ("make the
header blue" → v2), otherwise a new artifact is created. The client links the saved artifact to the block it watched
via streamKey "<turnId>:<n>"."""
from __future__ import annotations

import re
from typing import Any

from . import artifacts

FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)\s+title=["“]([^"”]{1,80})["”]\s*$')
HTML = {"html", "htm", "xhtml", "svg"}
DOCS = {"markdown", "md", "mdx", "text", "txt"}


def blocks(text: str) -> list[dict[str, Any]]:
    """Closed, titled top-level fenced blocks, in order: {index, title, lang, kind, content}."""
    out: list[dict[str, Any]] = []
    lines = (text or "").replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        m = FENCE.match(lines[i])
        if not m:
            # an ordinary fence: skip its body so a titled-looking line inside code is never mistaken for one
            plain = re.match(r"^ {0,3}(`{3,}|~{3,})", lines[i])
            if plain:
                marker = plain.group(1)
                i += 1
                while i < len(lines) and not (lines[i].strip().startswith(marker) and not lines[i].strip().strip("`~")):
                    i += 1
            i += 1
            continue
        marker, lang, title = m.group(1), (m.group(2) or "").lower(), m.group(3).strip()
        body: list[str] = []
        i += 1
        closed = False
        while i < len(lines):
            if lines[i].strip().startswith(marker) and not lines[i].strip().strip("`~"):
                closed = True
                break
            body.append(lines[i])
            i += 1
        i += 1
        if closed and "\n".join(body).strip():
            kind = "html" if lang in HTML else "markdown" if lang in DOCS else "code"
            out.append({"index": len(out), "title": title, "lang": lang, "kind": kind, "content": "\n".join(body)})
    return out


def save(text: str, *, user_id: str, session_id: str | None, turn_id: str) -> list[dict[str, Any]]:
    """Save every titled block of a finished answer. Returns [{"streamKey", "artifact"}] for the artifact events."""
    found = blocks(text)
    if not found:
        return []
    existing = {a["title"].strip().lower(): a for a in artifacts.list_for_session(session_id, user_id)} if session_id else {}
    saved = []
    for b in found:
        prev = existing.get(b["title"].lower())
        try:
            if prev and prev["kind"] == b["kind"]:
                art = artifacts.add_version(prev["id"], user_id, b["content"], language=b["lang"] or None)
            else:
                art = artifacts.create(user_id=user_id, title=b["title"], kind=b["kind"], content=b["content"],
                                       language=(b["lang"] or None) if b["kind"] == "code" else
                                       ("html" if b["kind"] == "html" else None),
                                       session_id=session_id, turn_id=turn_id)
        except artifacts.ArtifactError:
            continue
        if art:
            existing[b["title"].lower()] = art
            saved.append({"streamKey": f"{turn_id}:{b['index']}", "artifact": art})
    return saved
