"""Topic watchers: background news monitoring with change detection, and the watcher voice tools.
The news search is always mocked — the unit suite never touches the live web."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from aria.db import Note, User, Watcher, db, init_db, new_id, utcnow
from aria.orchestration import topic_sources, watchers
from aria.orchestration.topic_sources import WatcherState
from aria.tools.servers import watchers_tools
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

init_db()
topic_sources.ensure_table()


def run(coro):
    return asyncio.run(coro)


def make_user(prefs: dict | None = None) -> str:
    uid = new_id("u_tw")
    with db() as s:
        s.add(User(id=uid, name="Watcher Tester", groups=["all"], scopes=["notes:write"], prefs=prefs or {}))
    return uid


def ctx(uid: str) -> ToolContext:
    return ToolContext(user_id=uid, user_name="Watcher Tester", user_email="", groups=["all"], tz="Asia/Kolkata")


class FakeNews:
    def __init__(self, titles: list[str]):
        self.titles = list(titles)
        self.calls = 0

    async def __call__(self, topic: str):
        self.calls += 1
        return [{"title": t, "source": "Example Wire", "url": f"https://news.example/{i}"}
                for i, t in enumerate(self.titles)]


@pytest.fixture
def published(monkeypatch):
    sent: list[tuple[str, dict]] = []

    async def fake_publish(topic, payload):
        sent.append((topic, payload))

    monkeypatch.setattr(topic_sources.bus, "publish", fake_publish)
    return sent


def news_watcher(uid: str, topic: str = "Tesla", every: int | None = None) -> Watcher:
    args = {"topic": topic, **({"every_minutes": every} if every else {})}
    w, created = watchers_tools.create_watcher(uid, args)
    assert created
    return w


# ------------------------------------------------------------------------------------------------ change detection

def test_first_poll_is_silent_then_only_new_headlines_alert(published):
    uid = make_user()
    w = news_watcher(uid)
    feed = FakeNews(["Tesla unveils a new battery plant", "Tesla shares climb 4%"])
    t0 = utcnow()

    r1 = run(topic_sources.check_watcher(w, now=t0, fetch=feed))
    assert r1["status"] == "seeded" and r1["published"] == 0 and published == []
    with db() as s:
        st = s.get(WatcherState, w.id)
        assert st.seeded and len(st.seen_hashes) == 2 and st.last_checked is not None

    # a genuinely new headline (plus the same old ones, re-punctuated / re-cased) six hours later
    feed.titles = ["TESLA shares climb 4 %!", "Tesla recalls 12,000 Model Y units", "tesla unveils a new battery plant"]
    r2 = run(topic_sources.check_watcher(w, now=t0 + timedelta(hours=6), fetch=feed))
    assert r2 == {"status": "checked", "published": 1}
    topic, payload = published[0]
    assert topic == "domain.news.topic"
    assert payload["userId"] == uid and payload["topic"] == "Tesla"
    assert payload["title"] == "Tesla recalls 12,000 Model Y units"
    assert payload["source"] == "Example Wire" and payload["url"].startswith("https://news.example/")

    # the same feed again: nothing new, nothing published
    r3 = run(topic_sources.check_watcher(w, now=t0 + timedelta(hours=12), fetch=feed))
    assert r3["published"] == 0 and len(published) == 1


def test_every_minutes_throttle_with_floor(published):
    uid = make_user()
    w = news_watcher(uid, "Nvidia", every=90)
    feed = FakeNews(["Nvidia earnings beat estimates"])
    t0 = utcnow()
    run(topic_sources.check_watcher(w, now=t0, fetch=feed))
    assert run(topic_sources.check_watcher(w, now=t0 + timedelta(minutes=30), fetch=feed))["status"] == "throttled"
    assert feed.calls == 1
    assert run(topic_sources.check_watcher(w, now=t0 + timedelta(minutes=91), fetch=feed))["status"] == "checked"
    assert feed.calls == 2

    assert topic_sources.every_minutes({}) == 360               # default
    assert topic_sources.every_minutes({"every_minutes": 5}) == 60   # floor
    assert topic_sources.every_minutes({"every_minutes": "junk"}) == 360


def test_poll_once_only_touches_enabled_news_watchers(published):
    uid = make_user()
    w = news_watcher(uid, "Isro")
    other = watchers.create(uid, "tickets", {"event": "ticket.created", "match": {}})
    feed = FakeNews(["ISRO launches a new satellite"])
    run(topic_sources.poll_once(fetch=feed))
    with db() as s:
        assert s.get(WatcherState, w.id) is not None
        assert s.get(WatcherState, other.id) is None


def test_fetch_failure_does_not_seed(published):
    uid = make_user()
    w = news_watcher(uid, "SpaceX")

    async def broken(topic):
        raise RuntimeError("network down")

    t0 = utcnow()
    assert run(topic_sources.check_watcher(w, now=t0, fetch=broken))["status"] == "empty"
    feed = FakeNews(["SpaceX catches a booster"])
    # after the interval, the first *successful* fetch seeds silently
    assert run(topic_sources.check_watcher(w, now=t0 + timedelta(hours=7), fetch=feed))["status"] == "seeded"
    assert published == []


def test_offline_fetch_is_empty():
    assert run(topic_sources.fetch_headlines("Tesla")) == []     # ARIA_WEB_OFFLINE=1 in the suite


def test_normalisation_and_untrusted_text():
    assert topic_sources.normalise_title("  Tesla’s Q3 — RECORD!  ") == topic_sources.normalise_title("teslas q3 record")
    assert topic_sources.title_hash("A, b.") == topic_sources.title_hash("a b")
    dirty = "Headline\x00 with\ncontrol\tchars " + "x" * 400
    clean = topic_sources.safe_text(dirty)
    assert "\x00" not in clean and "\n" not in clean and len(clean) <= 240


# ------------------------------------------------------------------------------------------------ describe + gates

def test_describe_news_and_system_events():
    msg = watchers.describe("news.topic", {"topic": "Tesla", "title": "Tesla recalls cars", "source": "Wire"})
    assert "Tesla recalls cars" in msg and "Wire" in msg and "Tesla" in msg
    p = watchers.describe("system.pressure", {"resource": "cpu", "percent": 96,
                                              "topProcess": {"name": "chrome.exe", "percent": 41}})
    assert "96%" in p and "chrome.exe" in p
    assert "Code.exe" in watchers.describe("system.pressure", {"resource": "memory", "percent": 91,
                                                                "topProcess": "Code.exe"})
    b = watchers.describe("system.battery_low", {"percent": 9, "plugged": False})
    assert "9%" in b and "plug" in b.lower()
    d = watchers.describe("system.disk_low", {"drive": "C:", "freeGb": 3.2})
    assert "C:" in d and "3.2 GB" in d
    assert "biggest" not in watchers.describe("system.battery_low", {"percent": 9})


def test_system_wildcard_matches_family_only():
    assert watchers.matches({"event": "system.*"}, "system.battery_low", {})
    assert watchers.matches({"event": "system.*"}, "system.pressure", {})
    assert not watchers.matches({"event": "system.*"}, "news.topic", {})
    assert watchers.matches({"event": "news.topic", "match": {"topic": "Tesla"}}, "news.topic", {"topic": "tesla"})
    assert not watchers.matches({"event": "news.topic", "match": {"topic": "Tesla"}}, "news.topic", {"topic": "Apple"})


def test_system_watcher_seeded_once_and_disabled():
    uid = make_user()
    w = watchers.seed_system_watcher(uid)
    assert w is not None and w.enabled is False and w.trigger["event"] == "system.*" and w.channel == "brief"
    assert watchers.seed_system_watcher(uid) is None
    with db() as s:
        rows = s.execute(select(Watcher).where(Watcher.subject == uid)).scalars().all()
    assert sum(1 for r in rows if r.trigger.get("event", "").startswith("system.")) == 1


def test_news_alert_flows_through_watcher_gates():
    # quiet hours all day: even a 'notify' watcher is held for the brief
    uid = make_user({"quietHoursFrom": "00:00", "quietHoursTo": "00:00"})
    w, _ = watchers_tools.create_watcher(uid, {"topic": "Tesla", "channel": "notify"})
    other, _ = watchers_tools.create_watcher(uid, {"topic": "Apple"})
    run(watchers.on_domain_event("domain.news.topic", {"userId": uid, "topic": "Tesla",
                                                       "title": "Tesla opens a factory", "source": "Wire", "url": ""}))
    with db() as s:
        notes = s.execute(select(Note).where(Note.owner == uid)).scalars().all()
        assert [n.kind for n in notes] == ["brief"] and "Tesla opens a factory" in notes[0].text
        assert s.get(Watcher, w.id).fired_count == 1
        assert s.get(Watcher, other.id).fired_count == 0          # the Apple watcher is not relevant


# ------------------------------------------------------------------------------------------------ tool CRUD

def test_tool_crud_create_list_delete():
    uid = make_user()
    c = ctx(uid)
    r = run(HANDLERS["watchers.create"]({"topic": "the latest Tesla news"}, c))
    assert r.data["created"] and r.data["topic"] == "Tesla" and r.data["channel"] == "brief"
    assert r.data["event"] == "news.topic" and r.compensation == {"watcher_id": r.data["watcherId"]}
    assert "haven't seen" in r.data["spoken"]
    with db() as s:
        trig = s.get(Watcher, r.data["watcherId"]).trigger
    assert trig["event"] == "news.topic" and trig["match"] == {"topic": "Tesla"}

    again = run(HANDLERS["watchers.create"]({"topic": "tesla"}, c))
    assert not again.data["created"] and again.data["watcherId"] == r.data["watcherId"]

    ev = run(HANDLERS["watchers.create"]({"event": "system.battery_low", "channel": "speak"}, c))
    assert ev.data["event"] == "system.battery_low" and ev.data["channel"] == "speak"
    with pytest.raises(ToolError):
        run(HANDLERS["watchers.create"]({}, c))
    with pytest.raises(ToolError):
        run(HANDLERS["watchers.create"]({"event": "Not An Event!"}, c))
    legacy = run(HANDLERS["watchers.create"]({"description": "anything", "trigger": {"event": "any", "match": {}}}, c))
    assert legacy.data["created"]

    lst = run(HANDLERS["watchers.list"]({}, c))
    rows = lst.data["watchers"]
    assert {x["topic"] for x in rows if x["topic"]} == {"Tesla"}
    assert "news about Tesla" in lst.data["spoken"]

    gone = run(HANDLERS["watchers.delete"]({"topic": "Tesla"}, c))
    assert gone.data["ok"] and "Tesla" in gone.data["spoken"]
    with db() as s:
        assert s.get(Watcher, r.data["watcherId"]) is None
    with pytest.raises(ToolError):
        run(HANDLERS["watchers.delete"]({"topic": "Tesla"}, c))
    with pytest.raises(ToolError):
        run(HANDLERS["watchers.delete"]({}, c))


def test_tools_are_scoped_to_the_owner():
    a, b = make_user(), make_user()
    r = run(HANDLERS["watchers.create"]({"topic": "Infosys"}, ctx(a)))
    with pytest.raises(ToolError):
        run(HANDLERS["watchers.delete"]({"watcher_id": r.data["watcherId"]}, ctx(b)))
    assert run(HANDLERS["watchers.list"]({}, ctx(b))).data["watchers"] == []


def test_watcher_dict_exposes_last_headline(published):
    uid = make_user()
    w = news_watcher(uid, "Zerodha")
    run(topic_sources.check_watcher(w, now=utcnow(), fetch=FakeNews(["Zerodha launches a new app"])))
    with db() as s:
        d = watchers.watcher_dict(s.get(Watcher, w.id))
    assert d["topic"] == "Zerodha" and d["lastHeadline"]["title"] == "Zerodha launches a new app"


def test_manifests_exist_with_expected_tiers():
    import yaml
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "skills"
    tiers = {n: yaml.safe_load((root / f"{n}.yaml").read_text(encoding="utf-8"))["risk_tier"]
             for n in ("watchers.create", "watchers.list", "watchers.delete")}
    assert tiers == {"watchers.create": 1, "watchers.list": 0, "watchers.delete": 1}


def test_story_still_in_feed_is_not_evicted_by_churn(published):
    """A long-running top story must not drop out of the seen set (and re-alert) while it is still in the feed."""
    uid = make_user()
    w = news_watcher(uid, "Nvidia")
    t0 = utcnow()
    run(topic_sources.check_watcher(w, now=t0, fetch=FakeNews(["Nvidia evergreen top story"])))
    for i in range(1, 30):    # 29 passes, each with two passing stories next to the evergreen one
        feed = FakeNews(["Nvidia evergreen top story", f"Nvidia passing story {i}a", f"Nvidia passing story {i}b"])
        run(topic_sources.check_watcher(w, now=t0 + timedelta(hours=6 * i), fetch=feed))
    titles = [p["title"] for _, p in published]
    assert "Nvidia evergreen top story" not in titles
    assert len(titles) == 29 * 2


def test_create_rejects_unreadable_interval_and_clamps():
    uid = make_user()
    with pytest.raises(ToolError):
        watchers_tools.create_watcher(uid, {"topic": "SpaceX", "every_minutes": "soon"})
    w, _ = watchers_tools.create_watcher(uid, {"topic": "SpaceX", "every_minutes": 5})
    assert w.trigger["every_minutes"] == 60
