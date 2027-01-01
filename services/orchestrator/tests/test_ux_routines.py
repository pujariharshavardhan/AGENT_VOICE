"""Routines: CRUD (engine, REST and voice tools), the ticker with a frozen clock, delivery gates, the 'ask' path
through the normal turn entry, approvals inside routines, run-now and startup routines."""
from __future__ import annotations

import asyncio
import types
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from aria.api import routines_api
from aria.db import Approval, AuditRecord, Note, as_utc, db, new_id, utcnow
from aria.orchestration import routines
from aria.tools.servers import routines_tools  # noqa: F401  (registers handlers)
from aria.tools.servers.base import HANDLERS, ToolContext

# 2026-12-14 is a Monday. Users here are unknown to the seed → Asia/Kolkata (UTC+5:30), default preferences.
T0 = datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)          # 05:30 IST
EIGHT_IST = datetime(2026, 12, 14, 2, 30, tzinfo=timezone.utc)   # 08:00 IST


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _ready(client):          # the app (and its tables) are up; the routines table is created on first use
    routines.ensure_table()
    yield


@pytest.fixture
def spoken(monkeypatch):
    """Capture AYRA-initiated speech and quiet notifications instead of touching real sessions."""
    out: dict[str, list] = {"say": [], "notify": []}

    async def fake_say(user_id, text, session_id=None):
        out["say"].append((user_id, text))
        return "t_fake"

    async def fake_notify(user_id, routine_id, text, channel):
        out["notify"].append((user_id, text, channel))

    from aria.orchestration import common
    monkeypatch.setattr(common, "say", fake_say)
    monkeypatch.setattr(routines, "_emit_proactive", fake_notify)
    monkeypatch.setattr(routines, "_busy", lambda uid: None)
    live = types.SimpleNamespace(id="s_live", queues={1}, current_task=None)
    monkeypatch.setattr(routines, "_live_session", lambda uid: live)      # a client is connected and listening
    return out


def _uid() -> str:
    return new_id("u_rt")


def ctx_for(uid: str) -> ToolContext:
    return ToolContext(user_id=uid, user_name="Test", user_email="", groups=["all"], tz="Asia/Kolkata")


# ------------------------------------------------------------------------------------------------ parsing
def test_schedule_phrases_and_next_run():
    t = routines.parse_schedule_text("every weekday at 8")
    assert t == {"type": "schedule", "rule": {"type": "weekly", "time": "08:00", "days": [0, 1, 2, 3, 4]}}
    assert routines.describe_trigger(t) == "Weekdays at 8 a.m."
    assert routines.parse_schedule_text("mondays and thursdays at 6:30 pm")["rule"] == {
        "type": "weekly", "time": "18:30", "days": [0, 3]}
    assert routines.parse_schedule_text("every 2 hours")["rule"] == {"type": "every", "minutes": 120}
    # friendly aliases and RRULE strings land in the same shared format
    assert routines.normalise_rule({"freq": "weekdays", "at": "7:05"}) == {"type": "weekly", "time": "07:05",
                                                                          "days": [0, 1, 2, 3, 4]}
    assert routines.normalise_rule("FREQ=WEEKLY;BYDAY=MO,WE;BYHOUR=7;BYMINUTE=30") == {
        "type": "weekly", "time": "07:30", "days": [0, 2]}
    with pytest.raises(ValueError):
        routines.normalise_rule({"type": "once", "at": "2026-12-20T08:00"})        # routines repeat
    assert routines.parse_schedule_text("on startup") == {"type": "startup"}
    assert routines.parse_schedule_text("when I'm idle for 45 minutes")["minutes"] == 45
    with pytest.raises(ValueError):
        routines.parse_schedule_text("sometime maybe")
    # Friday 08:30 IST → the next weekday 08:00 is Monday
    fri = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
    nxt = routines._internal_next(t["rule"], fri, routines._user_zone("u_nobody"))
    assert nxt == datetime(2026, 12, 21, 2, 30, tzinfo=timezone.utc)


# ------------------------------------------------------------------------------------------------ CRUD
def test_shared_recurrence_and_builtin_fallback_agree(monkeypatch):
    import builtins
    rule = routines.normalise_rule("every weekday at 8")
    after = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
    shared = routines.next_occurrence(rule, after, "Asia/Kolkata")
    real_import = builtins.__import__

    def no_recurrence(name, globals=None, locals=None, fromlist=(), level=0):
        if fromlist and "recurrence" in fromlist:
            raise ImportError("simulated: recurrence unavailable")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", no_recurrence)
    fallback = routines.next_occurrence(rule, after, "Asia/Kolkata")
    assert shared == fallback == datetime(2026, 12, 21, 2, 30, tzinfo=timezone.utc)


def test_crud_engine_and_rest():
    uid = _uid()
    app = FastAPI()
    app.include_router(routines_api.router)
    h = {"X-ARIA-User": uid}
    with TestClient(app) as c:
        r = c.post("/v1/routines", json={"text": "Stretch and drink water", "kind": "say", "when": "every 2 hours"},
                   headers=h)
        assert r.status_code == 200, r.text
        rid = r.json()["id"]
        assert r.json()["schedule"] == "Every 2 hours" and r.json()["nextAt"]
        assert c.post("/v1/routines", json={"text": "x", "when": "whenever"}, headers=h).status_code == 422
        listed = c.get("/v1/routines", headers=h).json()
        assert [x["id"] for x in listed] == [rid]
        p = c.patch(f"/v1/routines/{rid}", json={"enabled": False}, headers=h).json()
        assert p["enabled"] is False and p["nextAt"] is None                       # paused
        p = c.patch(f"/v1/routines/{rid}", json={"enabled": True, "when": "daily at 7:15 am"}, headers=h).json()
        assert p["enabled"] and p["schedule"] == "Every day at 7:15 a.m."
        assert c.get("/v1/routines", headers={"X-ARIA-User": _uid()}).json() == []    # owner-scoped
        assert c.delete(f"/v1/routines/{rid}", headers={"X-ARIA-User": _uid()}).status_code == 404
        assert c.delete(f"/v1/routines/{rid}", headers=h).json() == {"ok": True}
        assert c.get("/v1/routines", headers=h).json() == []
        assert c.post(f"/v1/routines/{rid}/run", headers=h).status_code == 404


def test_system_routines_cannot_be_deleted():
    uid = _uid()
    r = routines.create(uid, text="Good morning", trigger="every day at 7", kind="say", system=True)
    with pytest.raises(PermissionError):
        routines.delete(uid, r["id"])
    _, after = routines.update(uid, r["id"], {"enabled": False})
    assert after["enabled"] is False


def test_voice_tools_create_list_pause_delete_and_undo():
    uid = _uid()
    ctx = ctx_for(uid)
    res = run(HANDLERS["routines.create"]({"text": "tell me the weather and my first meeting",
                                           "when": "every weekday at 8"}, ctx))
    r = res.data
    assert r["kind"] == "ask" and r["schedule"] == "Weekdays at 8 a.m." and res.compensation == {"routine": r["id"]}
    lst = run(HANDLERS["routines.list"]({}, ctx)).data
    assert len(lst["routines"]) == 1 and "Weekdays at 8 a.m." in lst["spoken"]
    up = run(HANDLERS["routines.update"]({"routine": "weather", "enabled": False}, ctx))
    assert up.data["enabled"] is False and "Paused" in up.data["spoken"]
    run(HANDLERS["routines.update"]({"routine": r["id"], **{k: v for k, v in up.compensation.items()
                                                             if k != "routine"}}, ctx))      # undo the pause
    assert routines.get(uid, r["id"])["enabled"] is True
    d = run(HANDLERS["routines.delete"]({"routine": "weather"}, ctx))
    assert routines.list_routines(uid) == []
    run(HANDLERS["routines.update"](d.compensation, ctx))                                 # undo the delete
    assert routines.get(uid, r["id"])["name"]


def test_manifests_load_with_expected_tiers():
    from pathlib import Path
    from aria.tools.registry import Registry
    reg = Registry()
    reg.load(Path(__file__).resolve().parent.parent / "skills")
    tiers = {n: reg.get(n).risk_tier for n in ("routines.create", "routines.list", "routines.update",
                                               "routines.delete", "routines.run_now")}
    assert tiers == {"routines.create": 1, "routines.list": 0, "routines.update": 1, "routines.delete": 1,
                     "routines.run_now": 1}
    assert reg.get("routines.delete").compensate == "routines.update"
    assert all(n in HANDLERS for n in tiers)


# ------------------------------------------------------------------------------------------------ ticker
def test_ticker_fires_say_routine_with_frozen_clock(spoken):
    uid = _uid()
    r = routines.create(uid, text="Time to stand up — it's {time}", trigger="every day at 8", kind="say", now=T0)
    assert as_utc(datetime.fromisoformat(r["nextAt"])) == EIGHT_IST
    assert run(routines.tick(now=EIGHT_IST - timedelta(minutes=1), wait=True)) == 0
    assert run(routines.tick(now=EIGHT_IST + timedelta(seconds=10), wait=True)) == 1
    assert spoken["say"] == [(uid, "Time to stand up — it's 8 a.m.")]
    after = routines.get(uid, r["id"])
    assert after["runCount"] == 1 and after["lastResult"].startswith("speak:")
    assert as_utc(datetime.fromisoformat(after["nextAt"])) == EIGHT_IST + timedelta(days=1)
    assert run(routines.tick(now=EIGHT_IST + timedelta(seconds=30), wait=True)) == 0      # at-most-once
    with db() as s:
        rec = s.execute(select(AuditRecord).where(AuditRecord.tool == "routines.fire")
                        .order_by(AuditRecord.seq.desc()).limit(1)).scalar_one()
    assert rec.rule_id == "routine" and rec.args["routine"] == r["id"] and rec.decision == "speak"


def test_missed_run_is_skipped_not_replayed(spoken):
    uid = _uid()
    r = routines.create(uid, text="hello", trigger="every day at 8", kind="say", now=T0)
    assert run(routines.tick(now=EIGHT_IST + timedelta(hours=2), wait=True)) == 0
    after = routines.get(uid, r["id"])
    assert after["lastResult"].startswith("missed") and not spoken["say"]
    assert as_utc(datetime.fromisoformat(after["nextAt"])) == EIGHT_IST + timedelta(days=1)


def test_quiet_routine_is_held_in_quiet_hours(monkeypatch, spoken):
    from aria import preferences
    prefs = {**preferences.DEFAULTS, "quietHoursFrom": "22:00", "quietHoursTo": "07:00"}
    monkeypatch.setattr(routines, "_prefs", lambda uid: prefs)
    uid = _uid()
    late = datetime(2026, 12, 14, 17, 30, tzinfo=timezone.utc)      # 23:00 IST
    quiet = routines.create(uid, text="Quiet line", trigger="every day at 11 pm", kind="say", quiet=True, now=T0)
    loud = routines.create(uid, text="Loud line", trigger="every day at 11 pm", kind="say", quiet=False, now=T0)
    assert run(routines.tick(now=late, wait=True)) == 2
    assert [t for _, t in spoken["say"]] == ["Loud line"]               # quiet hours only bind quiet routines
    assert "quiet hours" in routines.get(uid, quiet["id"])["lastResult"]
    assert routines.get(uid, loud["id"])["lastResult"].startswith("speak:")
    with db() as s:
        held = s.execute(select(Note).where(Note.owner == uid, Note.kind == "brief")).scalars().all()
    assert [n.text for n in held] == ["Quiet line"]


def test_meeting_downgrades_and_daily_cap_holds(monkeypatch, spoken):
    from aria import preferences
    monkeypatch.setattr(routines, "_prefs", lambda uid: {**preferences.DEFAULTS, "proactiveDailyCap": 1})
    monkeypatch.setattr(routines, "_busy", lambda uid: "in “Standup”")
    uid = _uid()
    r = {"id": "rt_x", "deliver": "speak", "quiet": False}
    assert routines.gate(r, uid, EIGHT_IST) == ("notify", "downgraded: in “Standup”")
    with db() as s:
        s.add(Note(id=new_id("n"), owner=uid, text="earlier", kind="proactive", created_at=EIGHT_IST))
    assert routines.gate(r, uid, EIGHT_IST + timedelta(minutes=5))[0] == "brief"


# ------------------------------------------------------------------------------------------------ ask
class FakeSession:
    def __init__(self, uid):
        self.id, self.user_id, self.queues, self.current_task = new_id("s"), uid, {object()}, None


def test_ask_routine_runs_through_the_turn_entry(monkeypatch, spoken):
    from aria.orchestration import turn
    uid = _uid()
    sess = FakeSession(uid)
    monkeypatch.setattr(routines, "_live_session", lambda u: sess if u == uid else None)
    calls = []

    async def fake_submit(s, text, modality="text", end_of_speech_at=None, attachments=None, agent_id=None):
        calls.append((s, text, modality, agent_id))
        return new_id("t")

    monkeypatch.setattr(turn.engine, "submit", fake_submit)
    r = routines.create(uid, text="tell me the weather and my first meeting", trigger="every weekday at 8",
                        kind="ask", name="Morning check", now=T0)
    assert run(routines.tick(now=EIGHT_IST + timedelta(seconds=5), wait=True)) == 1
    assert len(calls) == 1
    s, text, modality, agent = calls[0]
    assert s is sess and "tell me the weather and my first meeting" in text and "Morning check" in text
    assert "brief" in text.lower() and "Monday" in text
    assert routines.get(uid, r["id"])["lastResult"].startswith("asked")


def test_tier2_actions_inside_routines_still_need_approval(monkeypatch, spoken):
    """The turn path raises the approval; the routine reports it and never approves it on the user's behalf."""
    from aria.orchestration import turn
    uid = _uid()
    sess = FakeSession(uid)
    monkeypatch.setattr(routines, "_live_session", lambda u: sess)
    aid = new_id("ap")

    async def fake_submit(s, text, modality="text", end_of_speech_at=None, attachments=None, agent_id=None):
        tid = new_id("t")
        with db() as dbs:
            dbs.add(Approval(id=aid, session_id=s.id, turn_id=tid, user_id=uid, call_id=new_id("c"),
                             tool="mail.send", args={}, risk_tier=2, effect="Send an email to the team",
                             expires_at=utcnow() + timedelta(minutes=5)))
        return tid

    monkeypatch.setattr(turn.engine, "submit", fake_submit)
    r = routines.create(uid, text="email the team the status", trigger="every day at 8", kind="ask", now=T0)
    result = run(routines.run_now(r["id"], uid))
    assert "waiting for approval" in result["result"]
    with db() as s:
        assert s.get(Approval, aid).status == "pending"
    assert any("approval" in t for _, t, _c in spoken["notify"])


# ------------------------------------------------------------------------------------------------ run now / startup
def test_run_now_keeps_the_schedule(spoken):
    uid = _uid()
    r = routines.create(uid, text="Hydrate!", trigger="every day at 8", kind="say", now=T0)
    out = run(routines.run_now(r["id"], uid))
    assert out["ok"] and spoken["say"] == [(uid, "Hydrate!")]
    after = routines.get(uid, r["id"])
    assert after["runCount"] == 1 and after["nextAt"] == r["nextAt"]
    with pytest.raises(LookupError):
        run(routines.run_now(r["id"], _uid()))


def test_task_routine_starts_a_background_task(monkeypatch, spoken):
    from aria.orchestration import tasks
    started = {}

    async def fake_start(**kw):
        started.update(kw)

        class T:
            id = "task_fake"
        return T()

    monkeypatch.setattr(tasks.runner, "start", fake_start)
    uid = _uid()
    r = routines.create(uid, text="research local EV prices", trigger="every monday at 9", kind="task", now=T0)
    out = run(routines.run_now(r["id"], uid))
    assert out["result"] == "started task task_fake" and started["goal"] == "research local EV prices"
    assert started["user_id"] == uid and started["params"]["routine"] == r["id"]


def test_fire_startup_runs_once_per_window(spoken):
    uid = _uid()
    routines.create(uid, text="Welcome back", trigger={"type": "startup"}, kind="say")
    routines.create(uid, text="not a startup one", trigger="every day at 8", kind="say")
    assert run(routines.fire_startup(uid, delay_s=0, wait=True)) == 1
    assert spoken["say"] == [(uid, "Welcome back")]
    assert run(routines.fire_startup(uid, delay_s=0, wait=True)) == 0      # a reload doesn't repeat it


# ------------------------------------------------------------------------------------------- review fixes
def test_say_routine_with_nobody_connected_goes_to_the_brief(monkeypatch, spoken):
    monkeypatch.setattr(routines, "_live_session", lambda uid: None)
    uid = _uid()
    r = routines.create(uid, text="Stretch now", trigger="every day at 8", kind="say", now=T0)
    assert run(routines.tick(now=EIGHT_IST + timedelta(seconds=10), wait=True)) >= 1   # other tests' rows may be due
    assert all(u != uid for u, _ in spoken["say"])                        # not spoken into an empty room
    assert routines.get(uid, r["id"])["lastResult"].startswith("brief:")
    with db() as s:
        kinds = [n.kind for n in s.execute(select(Note).where(Note.owner == uid)).scalars().all()]
    assert kinds == ["brief"]                                             # and it doesn't eat the daily budget


def test_idle_routine_does_not_rearm_from_its_own_turn(monkeypatch, spoken):
    from aria.db import Turn
    uid = _uid()
    r = routines.create(uid, text="anything new?", trigger={"type": "idle", "minutes": 30, "cooldown": 60})
    user_at = utcnow() - timedelta(hours=3)
    with db() as s:
        s.add(Turn(id=new_id("t"), session_id="s_live", user_id=uid, user_text="hello", created_at=user_at))
        row = s.get(routines.Routine, r["id"])
        row.last_run_at = user_at + timedelta(minutes=40)                  # it already ran after that turn
        # ...and the routine's own 'ask' turn landed just after it ran
        s.add(Turn(id=new_id("t"), session_id="s_live", user_id=uid,
                   user_text=routines.ask_prompt("x", "anything new?", utcnow()),
                   created_at=user_at + timedelta(minutes=41)))
    assert routines._last_activity(uid) == as_utc(user_at)
    with db() as s:
        row = s.get(routines.Routine, r["id"])
        assert routines._idle_due(row, utcnow()) is False                 # no fresh user activity → no re-fire


def test_run_now_keeps_a_notify_routine_quiet(spoken):
    uid = _uid()
    r = routines.create(uid, text="Quiet ping", trigger="every day at 8", kind="say", deliver="notify", now=T0)
    out = run(routines.run_now(r["id"], uid))
    assert out["ok"] and spoken["say"] == [] and [t for _, t, _ in spoken["notify"]] == ["Quiet ping"]
