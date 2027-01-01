"""Topic sources: background news monitoring for standing "keep an eye on X" interests (§5.6 watchers).

A watcher whose trigger is ``{"event": "news.topic", "topic": "Tesla", "every_minutes": 360}`` is polled here at
most once per ``every_minutes`` (default 360, floor 60). Each pass runs the ordinary news search from ``aria.web``,
normalises every headline (lower-case, punctuation removed, whitespace collapsed) and fingerprints it. Headlines
whose fingerprint is not in the watcher's remembered set are published as ``domain.news.topic`` events, which the
watcher service then routes through the usual interruption gates (relevance, timing, quiet hours, daily budget,
channel). Nothing here speaks or notifies directly.

The very first successful pass for a watcher only *seeds* the remembered set: the user asked to hear about what is
new from now on, not to be read today's backlog.

Headlines are fetched, untrusted text. They are clipped, stripped of control characters and only ever quoted back
to the user; nothing in a headline is interpreted as an instruction or used to choose an action."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import Boolean, JSON, String, select
from sqlalchemy.orm import Mapped, mapped_column

from ..db import TS, Base, Watcher, as_utc, db, engine, utcnow
from ..events.bus import bus

log = logging.getLogger("aria.topic_sources")

EVENT = "news.topic"
DEFAULT_EVERY_MIN = 360
MIN_EVERY_MIN = 60
SEEN_CAP = 20                 # fingerprints remembered per watcher
MAX_ALERTS_PER_PASS = 5       # a burst of new stories still yields a bounded number of events
_TITLE_MAX = 240

Fetch = Callable[[str], Awaitable[list[dict[str, Any]]]]


class WatcherState(Base):
    """Per-watcher memory of what has already been seen. One row per news.topic watcher."""
    __tablename__ = "watcher_state"
    watcher_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    seen_hashes: Mapped[list] = mapped_column(JSON, default=list)      # newest first, at most SEEN_CAP
    last_checked: Mapped[datetime | None] = mapped_column(TS, nullable=True)
    seeded: Mapped[bool] = mapped_column(Boolean, default=False)
    last_title: Mapped[str] = mapped_column(String(300), default="")
    last_source: Mapped[str] = mapped_column(String(120), default="")
    last_url: Mapped[str] = mapped_column(String(1000), default="")
    last_seen_at: Mapped[datetime | None] = mapped_column(TS, nullable=True)


def ensure_table() -> None:
    """Create the state table if the app's init_db ran before this module was imported (idempotent)."""
    try:
        WatcherState.__table__.create(engine, checkfirst=True)
    except Exception:  # pragma: no cover - a racing create on first boot is harmless
        log.debug("watcher_state create skipped", exc_info=True)


# ------------------------------------------------------------------------------------------------ text helpers

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_WS = re.compile(r"\s+")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def normalise_title(title: str) -> str:
    """Compare headlines by their words only: 'Tesla’s Q3 — record!' and 'teslas q3 record' are the same story."""
    t = unicodedata.normalize("NFKC", title or "").lower()
    t = _PUNCT.sub("", t).replace("_", " ")
    return _WS.sub(" ", t).strip()


def title_hash(title: str) -> str:
    return hashlib.sha256(normalise_title(title).encode("utf-8")).hexdigest()[:20]


def safe_text(value: Any, limit: int = _TITLE_MAX) -> str:
    """Fetched text is data: one line, no control characters, bounded length."""
    s = _WS.sub(" ", _CTRL.sub(" ", str(value or ""))).strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def every_minutes(trigger: dict[str, Any] | None) -> int:
    try:
        n = int((trigger or {}).get("every_minutes") or DEFAULT_EVERY_MIN)
    except (TypeError, ValueError):
        n = DEFAULT_EVERY_MIN
    return max(MIN_EVERY_MIN, n)


def topic_of(trigger: dict[str, Any] | None) -> str:
    t = trigger or {}
    match = t.get("match") if isinstance(t.get("match"), dict) else {}
    return safe_text(t.get("topic") or match.get("topic") or "", 120)


# ------------------------------------------------------------------------------------------------ fetching

def _web_offline() -> bool:
    return os.environ.get("ARIA_WEB_OFFLINE", "").lower() in {"1", "true", "on"}


async def fetch_headlines(topic: str) -> list[dict[str, Any]]:
    """The app's own news search (Google News RSS via aria.web). Empty when offline or on any fetch error."""
    if _web_offline() or not topic:
        return []
    from .. import web
    try:
        res = await web.news(topic)
    except web.WebError as e:
        log.info("news watch for %r: %s", topic, e)
        return []
    items = ((res or {}).get("card") or {}).get("items") or []
    return [it for it in items if isinstance(it, dict)]


# ------------------------------------------------------------------------------------------------ polling

def _due(state: WatcherState | None, trigger: dict[str, Any], now: datetime) -> bool:
    if state is None or state.last_checked is None:
        return True
    return now - as_utc(state.last_checked) >= timedelta(minutes=every_minutes(trigger))


async def check_watcher(w: Watcher, now: datetime | None = None, fetch: Fetch | None = None) -> dict[str, Any]:
    """One pass for one watcher. Returns {status, published} where status is
    throttled | no-topic | empty | seeded | checked."""
    now = now or utcnow()
    trigger = w.trigger or {}
    topic = topic_of(trigger)
    with db() as s:
        state = s.get(WatcherState, w.id)
        if not _due(state, trigger, now):
            return {"status": "throttled", "published": 0}
        if state is None:
            state = WatcherState(watcher_id=w.id, seen_hashes=[], seeded=False)
            s.add(state)
        state.last_checked = now
        seen = list(state.seen_hashes or [])
        seeded = bool(state.seeded)
    if not topic:
        return {"status": "no-topic", "published": 0}

    try:
        items = await (fetch or fetch_headlines)(topic)
    except Exception:
        log.exception("news watch fetch failed for %s", w.id)
        items = []
    if not items:
        return {"status": "empty", "published": 0}

    fresh: list[tuple[str, dict[str, Any]]] = []
    batch: dict[str, None] = {}          # every story in the feed right now, in feed order
    for it in items:
        title = safe_text(it.get("title"))
        if not normalise_title(title):
            continue
        h = title_hash(title)
        if h in batch:
            continue
        batch[h] = None
        if h not in seen:
            fresh.append((h, {"title": title, "source": safe_text(it.get("source"), 120),
                              "url": safe_text(it.get("url") or it.get("link"), 1000)}))

    # first look (not yet seeded): remember everything currently in the feed and alert on nothing
    to_publish = fresh[:MAX_ALERTS_PER_PASS] if seeded else []
    # newest first; stories still in the feed are kept ahead of older memories so a long-running top story is
    # never evicted by stories that came and went (which would make it alert again as "new")
    merged = list(dict.fromkeys([h for h, _ in fresh] + list(batch) + seen))
    with db() as s:
        state = s.get(WatcherState, w.id)
        state.seen_hashes = merged[:SEEN_CAP]
        state.seeded = True
        if fresh:
            newest = fresh[0][1]
            state.last_title, state.last_source, state.last_url = newest["title"], newest["source"], newest["url"]
            state.last_seen_at = now

    for _, item in to_publish:
        await bus.publish(f"domain.{EVENT}", {"userId": w.subject, "topic": topic, "title": item["title"],
                                              "source": item["source"], "url": item["url"], "watcherId": w.id})
    return {"status": "checked" if seeded else "seeded", "published": len(to_publish)}


def topic_watchers() -> list[Watcher]:
    with db() as s:
        rows = s.execute(select(Watcher).where(Watcher.enabled.is_(True))).scalars().all()
    return [w for w in rows if (w.trigger or {}).get("event") == EVENT]


async def poll_once(now: datetime | None = None, fetch: Fetch | None = None) -> int:
    """Check every due news.topic watcher once. Returns how many events were published."""
    total = 0
    for w in topic_watchers():
        try:
            total += (await check_watcher(w, now=now, fetch=fetch))["published"]
        except Exception:
            log.exception("news watch pass failed for %s", w.id)
    return total


def last_seen(watcher_id: str) -> dict[str, Any] | None:
    """The most recent headline remembered for a watcher, for the UI badge (None if none / table missing)."""
    try:
        with db() as s:
            st = s.get(WatcherState, watcher_id)
            if not st or not st.last_title:
                return None
            return {"title": st.last_title, "source": st.last_source, "url": st.last_url,
                    "at": as_utc(st.last_seen_at).isoformat() if st.last_seen_at else None,
                    "checkedAt": as_utc(st.last_checked).isoformat() if st.last_checked else None}
    except Exception:
        return None


def forget(watcher_id: str) -> None:
    try:
        with db() as s:
            st = s.get(WatcherState, watcher_id)
            if st:
                s.delete(st)
    except Exception:
        log.debug("watcher_state cleanup skipped", exc_info=True)


async def run(interval_s: float = 60.0) -> None:
    """Background loop (started from the app lifespan). The per-watcher throttle lives in check_watcher, so the
    loop itself can tick often and cheaply."""
    ensure_table()
    while True:
        try:
            await poll_once()
        except Exception:
            log.exception("topic source tick failed")
        await asyncio.sleep(interval_s)
