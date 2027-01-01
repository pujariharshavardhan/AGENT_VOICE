"""proactive-brief-checkin: auto morning brief on the first connect of the day, optional brief sections (headlines,
'since we last spoke'), every idle check-in gate, and quiet hours by voice."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from aria import preferences
from aria.db import CalendarEvent, HomeState, Memory, Note, db, new_id, utcnow
from aria.orchestration import brief, checkin
from aria.orchestration.common import load_user
from aria.tools.servers import prefs_tools
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

TZ = ZoneInfo("Asia/Kolkata")
UID = "u_proactive_test"


@pytest.fixture(autouse=True)
def _user(client):
    """A dedicated user so other suites' preferences and notes never interfere."""
    from aria.db import User
    with db() as s:
        u = s.get(User, UID)
        if u is None:
            s.add(User(id=UID, name="Tess", email="", timezone="Asia/Kolkata", groups=["all"], scopes=["notes:write"]))
        else:
            u.prefs = {}
        for n in s.query(Note).filter(Note.owner == UID).all():
            s.delete(n)
        for m in s.query(Memory).filter(Memory.subject == UID).all():
            s.delete(m)
    checkin.reset()
    brief._headlines.clear()
    yield
    checkin.reset()
    brief._headlines.clear()


def run(coro):
    return asyncio.run(coro)


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=TZ)


# ======================================================================= preferences

def test_new_preference_defaults_and_validation():
    p = preferences.get(UID)
    assert p["autoBrief"] == "off" and p["checkinEnabled"] is False and p["checkinIdleMinutes"] == 15
    assert p["checkinCooldownMinutes"] == 60 and p["hostCpuAlertPct"] == 90 and p["batteryLowPct"] == 15
    assert p["briefLastSession"] is True and p["briefIncludeNews"] is False and p["clipboardActions"] is False
    p = preferences.update(UID, {"autoBrief": "sometimes", "checkinCooldownMinutes": 120, "quietHoursFrom": "25:00"})
    assert p["autoBrief"] == "off" and p["checkinCooldownMinutes"] == 120 and p["quietHoursFrom"] == ""
    p = preferences.update(UID, {"autoBrief": "first_connect_of_day", "quietHoursFrom": "23:00"})
    assert p["autoBrief"] == "first_connect_of_day" and p["quietHoursFrom"] == "23:00"


# ======================================================================= auto brief: first connect of the day

def test_brief_day_rolls_over_at_four_am():
    assert checkin.brief_day(at(3, 59)) == "2026-12-13"
    assert checkin.brief_day(at(4, 0)) == "2026-12-14"
    assert checkin.brief_day(at(23, 30)) == "2026-12-14"


def test_first_connect_of_day_claims_once_with_frozen_clock():
    user = load_user(UID)
    assert checkin.claim_auto_brief(user, at(8)) is False          # off by default
    preferences.update(UID, {"autoBrief": "first_connect_of_day"})
    assert checkin.claim_auto_brief(user, at(8)) is True            # first connect today
    assert preferences.get(UID)["lastAutoBriefDate"] == "2026-12-14"
    assert checkin.claim_auto_brief(user, at(9)) is False           # second connect: no
    assert checkin.claim_auto_brief(user, at(3, 30, day=15)) is False   # before 04:00 is still "yesterday"
    assert checkin.claim_auto_brief(user, at(4, 5, day=15)) is True     # next morning


def test_schedule_auto_brief_only_on_first_connect(monkeypatch):
    user = load_user(UID)
    preferences.update(UID, {"autoBrief": "first_connect_of_day", "lastAutoBriefDate": ""})
    calls = []

    async def fake_deliver(u, sid, **kw):
        calls.append(sid)
        return "spoken"

    monkeypatch.setattr(checkin, "deliver_auto_brief", fake_deliver)

    async def go():
        t1 = checkin.schedule_auto_brief(user, "s1")
        t2 = checkin.schedule_auto_brief(user, "s2")
        if t1:
            await t1
        return t1, t2

    t1, t2 = run(go())
    assert t1 is not None and t2 is None and calls == ["s1"]


def test_deliver_speaks_once_client_ready():
    user = load_user(UID)
    said = []

    async def build(u):
        return {"spoken": "Good morning, Tess. Your calendar is clear today.", "sections": []}

    async def speak(uid, text, sid):
        said.append((uid, text, sid))

    ready = iter([False, False, True])
    out = run(checkin.deliver_auto_brief(user, "s1", opened_at=0.0, grace=0, poll=0, build=build, speak=speak,
                                         ready=lambda: next(ready), clock=lambda: 0.0))
    assert out == "spoken" and said == [(UID, "Good morning, Tess. Your calendar is clear today.", "s1")]


def test_deliver_skips_when_user_speaks_first():
    user = load_user(UID)
    said = []

    async def build(u):
        return {"spoken": "brief"}

    async def speak(uid, text, sid):
        said.append(text)

    checkin.note_activity(UID, at=1000.0)                      # user spoke after the session opened at 999
    out = run(checkin.deliver_auto_brief(user, "s1", opened_at=999.0, grace=0, poll=0, build=build, speak=speak,
                                         ready=lambda: True))
    assert out == "user_spoke" and said == []


def test_deliver_gives_up_without_a_client():
    user = load_user(UID)

    async def build(u):
        raise AssertionError("must not build")

    out = run(checkin.deliver_auto_brief(user, "s1", opened_at=0.0, ready_timeout=1.0, poll=0.25, grace=0,
                                         build=build, ready=lambda: False))
    assert out == "no_client"


def test_session_open_schedules_brief_once(client, monkeypatch):
    preferences.update(UID, {"autoBrief": "first_connect_of_day", "lastAutoBriefDate": ""})
    seen = []

    async def fake_deliver(u, sid, **kw):
        seen.append(sid)
        return "spoken"

    monkeypatch.setattr(checkin, "deliver_auto_brief", fake_deliver)
    h = {"X-ARIA-User": UID}
    a = client.post("/v1/sessions", json={"surface": "test"}, headers=h).json()["sessionId"]
    b = client.post("/v1/sessions", json={"surface": "test"}, headers=h).json()["sessionId"]
    assert a != b
    assert preferences.get(UID)["lastAutoBriefDate"] != ""
    assert seen in ([a], [])          # delivery runs on the app loop; it was never scheduled for the second
    assert b not in seen


# ======================================================================= brief sections

def _summary(text: str, days_ago: int = 1) -> None:
    with db() as s:
        s.add(Memory(id=new_id("m"), subject=UID, kind="episodic", content=text, confidence=0.9,
                     attrs={"type": "session_summary"}, created_at=utcnow() - timedelta(days=days_ago)))


def test_brief_includes_last_session_summary():
    _summary("We planned the launch deck and you asked me to remind you about the budget.")
    b = brief.build(load_user(UID))
    titles = [s["title"] for s in b["sections"]]
    assert "Since we last spoke" in titles
    assert "launch deck" in b["spoken"]
    preferences.update(UID, {"briefLastSession": False})
    assert "Since we last spoke" not in [s["title"] for s in brief.build(load_user(UID))["sections"]]


def test_brief_ignores_ordinary_episodes():
    with db() as s:
        s.add(Memory(id=new_id("m"), subject=UID, kind="episodic", content="opened notepad", confidence=0.9,
                     attrs={"tool": "apps.open"}))
    assert "Since we last spoke" not in [s["title"] for s in brief.build(load_user(UID))["sections"]]


def test_brief_headlines_when_enabled():
    preferences.update(UID, {"briefIncludeNews": True, "briefNewsTopic": "cricket"})
    asked = []

    async def news(q):
        asked.append(q)
        return {"card": {"kind": "news", "items": [{"title": f"Story {i}", "source": "Wire", "url": f"https://x/{i}"}
                                                    for i in range(6)]}}

    b = run(brief.build_async(load_user(UID), news=news))
    sec = [s for s in b["sections"] if s["title"] == "Headlines"]
    assert asked == ["cricket"] and sec and len(sec[0]["lines"]) == 3
    assert "Story 0" in b["spoken"] and "Story 3" not in b["spoken"]


def test_brief_degrades_when_news_fails_or_hangs():
    preferences.update(UID, {"briefIncludeNews": True})

    async def broken(q):
        raise RuntimeError("network down")

    async def slow(q):
        await asyncio.sleep(5)
        return {"card": {"items": [{"title": "late"}]}}

    user = load_user(UID)
    b = run(brief.build_async(user, news=broken))
    assert "Headlines" not in [s["title"] for s in b["sections"]] and b["spoken"].startswith("Good")
    b = run(brief.build_async(user, news=slow, budget=0.05))
    assert "Headlines" not in [s["title"] for s in b["sections"]]


def test_brief_skips_news_when_disabled():
    async def news(q):
        raise AssertionError("not asked")

    b = run(brief.build_async(load_user(UID), news=news))
    assert "Headlines" not in [s["title"] for s in b["sections"]]


def test_brief_survives_broken_last_session_lookup(monkeypatch):
    def boom(uid):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(brief, "last_session_summary", boom)
    b = brief.build(load_user(UID))
    assert b["spoken"] and "Since we last spoke" not in [s["title"] for s in b["sections"]]


# ======================================================================= check-in gates

ON = {"checkinEnabled": True, "proactiveEnabled": True, "checkinIdleMinutes": 15, "checkinCooldownMinutes": 60,
      "proactiveDailyCap": 3, "quietHoursFrom": "", "quietHoursTo": ""}
OK = dict(connected=True, visible=True, busy=False, fired_today=0)


def _gate(prefs=None, now=at(14), now_ts=10_000.0, **kw):
    return checkin.evaluate(UID, {**ON, **(prefs or {})}, now, now_ts=now_ts, **{**OK, **kw})


def _idle(minutes: float, now_ts: float = 10_000.0):
    checkin.note_activity(UID, at=now_ts - minutes * 60)


def test_gate_passes_when_everything_lines_up():
    _idle(20)
    assert _gate().ok


@pytest.mark.parametrize("prefs,kw,reason", [
    ({"checkinEnabled": False}, {}, "disabled"),
    ({"proactiveEnabled": False}, {}, "proactive_off"),
    ({}, {"connected": False}, "no_client"),
    ({}, {"visible": False}, "hidden"),
    ({}, {"busy": True}, "busy"),
    ({"quietHoursFrom": "13:00", "quietHoursTo": "15:00"}, {}, "quiet_hours"),
    ({"quietHoursFrom": "23:00", "quietHoursTo": "07:00"}, {"now": at(2)}, "quiet_hours"),
    ({}, {"fired_today": 3}, "daily_cap"),
])
def test_each_gate_blocks(prefs, kw, reason):
    _idle(20)
    g = _gate(prefs, **kw)
    assert not g.ok and g.reason == reason


def test_idle_threshold_and_cooldown():
    _idle(10)
    assert _gate().reason == "idle"
    checkin.reset(UID)
    assert _gate().reason == "idle"                  # never seen: the idle clock starts now
    checkin.reset(UID)
    _idle(20)
    checkin._last_checkin[UID] = 10_000.0 - 30 * 60  # spoke 30 min ago, cooldown 60
    assert _gate().reason == "cooldown"
    checkin._last_checkin[UID] = 10_000.0 - 61 * 60
    assert _gate().ok


def test_meeting_and_focus_detection(monkeypatch):
    user_busy = checkin._in_meeting_or_focus(UID)
    assert user_busy is False
    with db() as s:
        s.add(CalendarEvent(id=new_id("e"), owner=UID, title="Standup", starts_at=utcnow() - timedelta(minutes=5),
                            ends_at=utcnow() + timedelta(minutes=10)))
    try:
        assert checkin._in_meeting_or_focus(UID) is True
    finally:
        with db() as s:
            for e in s.query(CalendarEvent).filter(CalendarEvent.owner == UID).all():
                s.delete(e)
    with db() as s:
        scene = s.get(HomeState, "scene")
        old = dict(scene.value) if scene else None
        if scene:
            scene.value = {"scene": "focus"}
        else:
            s.add(HomeState(key="scene", value={"scene": "focus"}))
    try:
        assert checkin._in_meeting_or_focus(UID) is True
    finally:
        with db() as s:
            s.get(HomeState, "scene").value = old or {"scene": "off"}


def test_quiet_hours_window_math():
    assert checkin.in_quiet_hours("23:00", "07:00", at(23, 30))
    assert checkin.in_quiet_hours("23:00", "07:00", at(6, 59))
    assert not checkin.in_quiet_hours("23:00", "07:00", at(7))
    assert not checkin.in_quiet_hours("", "07:00", at(2))
    assert not checkin.in_quiet_hours("9pm", "07:00", at(22))


def test_maybe_checkin_speaks_one_line_and_rotates_focus():
    preferences.update(UID, {"checkinEnabled": True, "proactiveEnabled": True})
    user = load_user(UID)
    prompts, said = [], []

    async def llm(system, prompt):
        prompts.append(prompt)
        return '"Quick stretch before your next thing?" Also here is a second sentence.'

    async def speak(uid, text, sid):
        said.append(text)

    _idle(30)
    line = run(checkin.maybe_checkin(user, llm=llm, speak=speak, now_local=at(14), now_ts=10_000.0,
                                     connected=True, visible=True, busy=False))
    assert line == "Quick stretch before your next thing?" and said == [line]
    assert "afternoon" in prompts[0]
    # cooldown now applies
    assert run(checkin.maybe_checkin(user, llm=llm, speak=speak, now_local=at(14), now_ts=10_060.0,
                                     connected=True, visible=True, busy=False)) is None
    # after the cooldown the focus has rotated
    run(checkin.maybe_checkin(user, llm=llm, speak=speak, now_local=at(16), now_ts=10_000.0 + 2 * 3600,
                              connected=True, visible=True, busy=False))
    assert len(prompts) == 2 and prompts[0].splitlines()[-1] != prompts[1].splitlines()[-1]
    with db() as s:                                   # counted against the daily budget
        assert s.query(Note).filter(Note.owner == UID, Note.kind == "proactive").count() == 2


def test_silent_model_means_silence():
    preferences.update(UID, {"checkinEnabled": True})
    said = []

    async def llm(system, prompt):
        return "   "

    async def speak(uid, text, sid):
        said.append(text)

    _idle(30)
    assert run(checkin.maybe_checkin(load_user(UID), llm=llm, speak=speak, now_local=at(14), now_ts=10_000.0,
                                     connected=True, visible=True, busy=False)) is None
    assert said == []


def test_checkin_never_fires_in_quiet_hours_or_disabled():
    said = []

    async def llm(system, prompt):
        return "Hello there."

    async def speak(uid, text, sid):
        said.append(text)

    _idle(30)
    preferences.update(UID, {"checkinEnabled": False})
    run(checkin.maybe_checkin(load_user(UID), llm=llm, speak=speak, now_local=at(14), now_ts=10_000.0,
                              connected=True, visible=True, busy=False))
    preferences.update(UID, {"checkinEnabled": True, "quietHoursFrom": "13:00", "quietHoursTo": "15:00"})
    run(checkin.maybe_checkin(load_user(UID), llm=llm, speak=speak, now_local=at(14), now_ts=10_000.0,
                              connected=True, visible=True, busy=False))
    preferences.update(UID, {"quietHoursFrom": "", "quietHoursTo": ""})
    run(checkin.maybe_checkin(load_user(UID), llm=llm, speak=speak, now_local=at(14), now_ts=10_000.0,
                              connected=True, visible=True, busy=True))
    assert said == []


def test_clean_line():
    assert checkin.clean_line("<think>hmm</think> Time for water! More text.") == "Time for water!"
    assert checkin.clean_line("nothing") == ""
    assert checkin.clean_line(None) == ""


# ======================================================================= prefs.quiet_hours tool

def _ctx() -> ToolContext:
    return ToolContext(user_id=UID, user_name="Tess", user_email="", groups=["all"], tz="Asia/Kolkata")


def test_quiet_hours_tool_registered_with_manifest():
    from pathlib import Path

    from aria.tools.registry import Registry
    assert "prefs.quiet_hours" in HANDLERS
    r = Registry()
    r.load(Path(__file__).resolve().parent.parent / "skills")
    m = r.get("prefs.quiet_hours")
    assert m and m.risk_tier == 1
    assert not list(m.validator.iter_errors({"from": "23:00"}))
    assert list(m.validator.iter_errors({"to": "07:00"}))           # 'from' is required


def test_dont_bother_me_after_11pm():
    r = run(HANDLERS["prefs.quiet_hours"]({"from": "23:00"}, _ctx()))
    p = preferences.get(UID)
    assert (p["quietHoursFrom"], p["quietHoursTo"]) == ("23:00", "07:00")
    assert "11 p.m." in r.data["spoken"] and r.compensation == {"from": "off", "to": ""}


def test_quiet_hours_tool_accepts_spoken_times_and_off():
    run(HANDLERS["prefs.quiet_hours"]({"from": "10pm", "to": "6:30 am"}, _ctx()))
    p = preferences.get(UID)
    assert (p["quietHoursFrom"], p["quietHoursTo"]) == ("22:00", "06:30")
    run(HANDLERS["prefs.quiet_hours"]({"from": "off"}, _ctx()))
    p = preferences.get(UID)
    assert (p["quietHoursFrom"], p["quietHoursTo"]) == ("", "")


@pytest.mark.parametrize("args", [{"from": "25:00"}, {"from": "banana"}, {"from": "13pm"}, {"from": ""},
                                  {"from": "23:00", "to": "23:00"}, {"from": "7:61"}])
def test_quiet_hours_tool_rejects_bad_times(args):
    with pytest.raises(ToolError):
        run(HANDLERS["prefs.quiet_hours"](args, _ctx()))


def test_normalize_hhmm():
    assert prefs_tools.normalize_hhmm("7") == "07:00"
    assert prefs_tools.normalize_hhmm("12am") == "00:00"
    assert prefs_tools.normalize_hhmm("12 p.m.") == "12:00"
    assert prefs_tools.normalize_hhmm("midnight") == "00:00"


# ======================================================================= review fixes

def test_unheard_auto_brief_releases_the_days_claim(monkeypatch):
    """No client ever attached: the claim is released so the next connect today still gets the brief."""
    user = load_user(UID)
    preferences.update(UID, {"autoBrief": "first_connect_of_day", "lastAutoBriefDate": "2000-01-01"})

    async def no_client(u, sid, **kw):
        return "no_client"

    monkeypatch.setattr(checkin, "deliver_auto_brief", no_client)

    async def go():
        t = checkin.schedule_auto_brief(user, "s1")
        assert t is not None
        return await t

    assert run(go()) == "no_client"
    assert preferences.get(UID)["lastAutoBriefDate"] == "2000-01-01"
    assert checkin.claim_auto_brief(user) is True                # the next connect today can still claim it


def test_checkin_waits_while_a_reply_is_running():
    from aria.session.manager import LiveSession, sessions
    _idle(20)
    sess = LiveSession(id="s_busy_checkin", user_id=UID, surface="web", state="speaking")
    sessions.sessions[sess.id] = sess
    try:
        g = _gate()
        assert not g.ok and g.reason == "busy"
        sess.state = "listening"                       # can linger after an abandoned utterance: not a turn
        assert _gate().ok
    finally:
        sessions.sessions.pop(sess.id, None)


def test_daily_cap_counts_from_local_midnight():
    # 00:30 IST is 19:00 UTC the day before: a line spoken at 23:00 IST yesterday must not count today
    with db() as s:
        s.add(Note(id=new_id("n"), owner=UID, text="old", kind="proactive",
                   created_at=at(23, 0, day=13).astimezone(ZoneInfo("UTC"))))
        s.add(Note(id=new_id("n"), owner=UID, text="new", kind="proactive",
                   created_at=at(0, 10, day=14).astimezone(ZoneInfo("UTC"))))
    assert checkin._interruptions_today(UID, at(0, 30, day=14)) == 1
