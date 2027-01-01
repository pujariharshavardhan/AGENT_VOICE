"""Recurring reminders, grace/hold delivery, snooze 'last', fuzzy cancel and the reminders REST routes."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from jsonschema import Draft202012Validator

from aria.db import Note, as_utc, db, init_db, new_id, utcnow
from aria.orchestration import note_series, scheduler
from aria.orchestration.recurrence import describe_rule, next_occurrence, validate_rule
from aria.tools.servers import reminder_tools, workplace
from aria.tools.servers.base import ToolContext, ToolError

NY = "America/New_York"
IST = "Asia/Kolkata"
SKILLS = Path(__file__).resolve().parent.parent / "skills"


def at(y, mo, d, h=0, mi=0, tz=NY) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(tz))


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def _db():
    init_db()
    note_series.ensure_tables()


@pytest.fixture
def ctx():
    return ToolContext(user_id=new_id("u_rr"), user_name="Tester", user_email="", groups=["all"], tz=IST)


@pytest.fixture
def emitted(monkeypatch):
    out: list[tuple[str, dict]] = []

    def fake_emitter(user_id, turn_id=None):
        async def emit(ev):
            out.append((user_id, ev))
        return emit
    monkeypatch.setattr(scheduler, "user_emitter", fake_emitter)
    monkeypatch.setattr(scheduler, "_in_meeting_or_focus", lambda uid: None)
    return out


def online(monkeypatch, users: set[str]):
    monkeypatch.setattr(scheduler, "has_live_connection", lambda uid: uid in users)


def add_note(owner, text, due, kind="reminder") -> str:
    nid = new_id("n")
    with db() as s:
        s.add(Note(id=nid, owner=owner, text=text, kind=kind, due_at=as_utc(due)))
    return nid


def get(nid) -> Note:
    with db() as s:
        return s.get(Note, nid)


# ------------------------------------------------------------------ recurrence (pure)

def test_monthly_clamps_to_month_end():
    rule = {"type": "monthly", "day": 31, "time": "09:00"}
    assert next_occurrence(rule, at(2027, 2, 1), NY) == at(2027, 2, 28, 9)
    assert next_occurrence(rule, at(2028, 2, 1), NY) == at(2028, 2, 29, 9)          # leap year
    assert next_occurrence(rule, at(2027, 4, 30, 10), NY) == at(2027, 5, 31, 9)
    assert next_occurrence({"type": "monthly", "day": 30, "time": "09:00"}, at(2027, 2, 10), NY) == at(2027, 2, 28, 9)


def test_monthly_minus_one_is_last_day():
    rule = {"type": "monthly", "day": -1, "time": "18:00"}
    assert next_occurrence(rule, at(2027, 4, 2), NY) == at(2027, 4, 30, 18)
    assert next_occurrence(rule, at(2027, 4, 30, 18), NY) == at(2027, 5, 31, 18)    # strictly after
    assert next_occurrence(rule, at(2027, 12, 31, 19), NY) == at(2028, 1, 31, 18)   # year rollover
    assert describe_rule(rule) == "every month on the last day at 6 pm"
    assert describe_rule({"type": "monthly", "day": 1, "time": "09:00"}) == "every month on the 1st at 9 am"


def test_dst_spring_forward_and_fall_back():
    daily = {"type": "daily", "time": "09:00"}
    nxt = next_occurrence(daily, at(2027, 3, 13, 10), NY)          # US DST starts 14 Mar 2027
    assert nxt == at(2027, 3, 14, 9)
    assert nxt.astimezone(timezone.utc).hour == 13                  # 9am EDT, not 9am EST
    gap = next_occurrence({"type": "daily", "time": "02:30"}, at(2027, 3, 14, 0), NY)
    assert (gap.hour, gap.minute) == (3, 30) and gap.date().day == 14   # non-existent 2:30 moves forward
    amb = next_occurrence({"type": "daily", "time": "01:30"}, at(2027, 11, 7, 0), NY)   # DST ends 7 Nov 2027
    assert amb.astimezone(timezone.utc) == datetime(2027, 11, 7, 5, 30, tzinfo=timezone.utc)  # first 1:30 only
    again = next_occurrence({"type": "daily", "time": "01:30"}, amb, NY)
    assert again.date().day == 8                                    # the repeated 1:30 hour does not fire twice
    # an interval keeps exact spacing across the fall-back hour
    every = {"type": "every", "minutes": 60, "window": ["00:00", "04:00"]}
    t1 = next_occurrence(every, at(2027, 11, 7, 0, 30), NY)
    t2 = next_occurrence(every, t1, NY)
    assert t2.astimezone(timezone.utc) - t1.astimezone(timezone.utc) == timedelta(hours=1)
    assert (t2.hour, t2.fold) == (1, 1)                              # the repeated 1 am, once


def test_interval_window_crossing_midnight():
    rule = {"type": "every", "minutes": 60, "window": ["22:00", "02:00"]}
    assert next_occurrence(rule, at(2027, 6, 1, 23, 30), NY) == at(2027, 6, 2, 0, 0)
    assert next_occurrence(rule, at(2027, 6, 2, 1, 30), NY) == at(2027, 6, 2, 2, 0)   # end is inclusive
    assert next_occurrence(rule, at(2027, 6, 2, 2, 10), NY) == at(2027, 6, 2, 22, 0)
    assert next_occurrence(rule, at(2027, 6, 2, 12, 0), NY) == at(2027, 6, 2, 22, 0)
    # days filter applies to the day the window starts on (Fri 4 Jun 2027 → next start Mon 7 Jun)
    wk = {"type": "every", "minutes": 30, "window": ["22:00", "01:00"], "days": [0, 1, 2, 3]}
    assert next_occurrence(wk, at(2027, 6, 5, 0, 10), NY) == at(2027, 6, 7, 22, 0)
    assert describe_rule({"type": "every", "minutes": 30, "window": ["09:00", "17:00"], "days": [0, 1, 2, 3, 4]}) \
        == "every 30 minutes between 9 am and 5 pm on weekdays"


def test_weekday_sets():
    rule = {"type": "weekly", "time": "08:30", "days": [0, 1, 2, 3, 4]}
    fri = at(2027, 6, 4, 9)                                          # Friday after the 8:30 slot
    assert fri.weekday() == 4
    assert next_occurrence(rule, fri, NY) == at(2027, 6, 7, 8, 30)    # Monday
    assert next_occurrence(rule, at(2027, 6, 7, 8, 0), NY) == at(2027, 6, 7, 8, 30)
    assert describe_rule(rule) == "weekdays at 8:30 am"
    assert describe_rule({"type": "weekly", "time": "10:00", "days": [5, 6]}) == "weekends at 10 am"
    assert describe_rule({"type": "weekly", "time": "18:00", "days": [0, 3]}) == "Mondays and Thursdays at 6 pm"
    assert next_occurrence({"type": "once"}, fri, NY) is None
    with pytest.raises(ValueError):
        validate_rule({"type": "weekly", "time": "25:00", "days": [0]})


# ------------------------------------------------------------------ manifests

def test_manifests_validate_repeat_rules():
    for name in ("reminders.set", "reminders.list", "reminders.cancel", "reminders.snooze", "reminders.update"):
        raw = yaml.safe_load((SKILLS / f"{name}.yaml").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(raw["input_schema"])
        assert not {"oneOf", "anyOf", "allOf"} & set(raw["input_schema"]), "no top-level combinators (Claude API)"
    schema = yaml.safe_load((SKILLS / "reminders.set.yaml").read_text(encoding="utf-8"))["input_schema"]
    v = Draft202012Validator(schema)
    ok = {"text": "stand up", "at": "2027-06-07T08:30", "repeat": {"type": "weekly", "time": "08:30", "days": [0, 1, 2, 3, 4]}}
    assert not list(v.iter_errors(ok))
    assert not list(v.iter_errors({**ok, "repeat": {"type": "monthly", "day": -1, "time": "09:00"}}))
    assert list(v.iter_errors({**ok, "repeat": {"type": "monthly", "day": 0, "time": "09:00"}}))
    assert list(v.iter_errors({**ok, "repeat": {"type": "daily", "time": "08:30", "extra": 1}}))


# ------------------------------------------------------------------ series + scheduler

def test_weekday_series_reschedules_after_firing(ctx, emitted, monkeypatch):
    online(monkeypatch, {ctx.user_id})
    first_at = (ctx.now() + timedelta(days=1)).replace(hour=8, minute=30, second=0, microsecond=0)
    r = run(workplace.reminders_set({"text": "stand up", "at": first_at.replace(tzinfo=None).isoformat(),
                                     "repeat": {"type": "weekly", "time": "08:30", "days": [0, 1, 2, 3, 4]}}, ctx))
    assert r.data["repeat"] == "weekdays at 8:30 am" and r.data["series_id"]
    first = get(r.data["note_id"])
    assert as_utc(first.due_at).astimezone(ctx.zone).weekday() < 5
    # make it due now and fire
    with db() as s:
        s.get(Note, first.id).due_at = utcnow() - timedelta(seconds=5)
    run(scheduler.fire_due())
    assert get(first.id).fired_at is not None
    assert any(u == ctx.user_id and ev["watcherId"] == first.id for u, ev in emitted)
    pending = [n for n in reminder_tools._pending(ctx.user_id)]
    assert len(pending) == 1 and pending[0].id != first.id
    nxt = as_utc(pending[0].due_at).astimezone(ctx.zone)
    assert (nxt.hour, nxt.minute) == (8, 30) and nxt.weekday() < 5 and nxt > ctx.now()
    assert note_series.series_info([pending[0].id])[pending[0].id]["seriesId"] == r.data["series_id"]


def test_grace_window_records_missed(ctx, emitted, monkeypatch):
    online(monkeypatch, {ctx.user_id})
    old_rem = add_note(ctx.user_id, "pay rent", utcnow() - timedelta(hours=3))
    old_timer = add_note(ctx.user_id, "tea timer", utcnow() - timedelta(minutes=15), kind="timer")
    fresh_timer = add_note(ctx.user_id, "pasta timer", utcnow() - timedelta(minutes=5), kind="timer")
    late_rem = add_note(ctx.user_id, "water plants", utcnow() - timedelta(minutes=90))
    run(scheduler.fire_due())
    spoken = {ev["watcherId"] for u, ev in emitted if u == ctx.user_id}
    assert old_rem not in spoken and old_timer not in spoken
    assert fresh_timer in spoken and late_rem in spoken
    assert get(old_rem).fired_at is not None                    # marked so it never fires later
    missed = {m["noteId"] for m in note_series.missed_since(ctx.user_id, utcnow() - timedelta(minutes=1))}
    assert missed == {old_rem, old_timer}
    lst = run(reminder_tools.reminders_list({}, ctx))
    assert {m["noteId"] for m in lst.data["missed"]} == {old_rem, old_timer}


def test_offline_reminder_is_held_then_delivered(ctx, emitted, monkeypatch):
    online(monkeypatch, set())
    nid = add_note(ctx.user_id, "call the bank", utcnow() - timedelta(minutes=1))
    run(scheduler.fire_due())
    assert get(nid).fired_at is None and not [e for u, e in emitted if u == ctx.user_id]
    online(monkeypatch, {ctx.user_id})
    run(scheduler.fire_due())
    assert get(nid).fired_at is not None
    assert [e["watcherId"] for u, e in emitted if u == ctx.user_id] == [nid]


def test_snooze_last(ctx, emitted, monkeypatch):
    online(monkeypatch, {ctx.user_id})
    with pytest.raises(ToolError):
        run(reminder_tools.reminders_snooze({}, ctx))
    nid = add_note(ctx.user_id, "stretch", utcnow() - timedelta(seconds=2))
    run(scheduler.fire_due())
    assert note_series.last_fired(ctx.user_id) == nid
    r = run(reminder_tools.reminders_snooze({"note_id": "last"}, ctx))
    assert r.data["snoozed_from"] == nid and r.data["minutes"] == 10
    new = get(r.data["note_id"])
    assert new.fired_at is None and new.text == "stretch"
    delta = as_utc(new.due_at) - utcnow()
    assert timedelta(minutes=9) < delta <= timedelta(minutes=10)
    # after a restart the in-memory pointer is gone; the database fallback still finds it
    note_series.reset_for_tests()
    assert note_series.last_fired(ctx.user_id) == nid


def test_fuzzy_cancel(ctx):
    tomorrow = ctx.now() + timedelta(days=1)
    five = tomorrow.replace(hour=17, minute=0, second=0, microsecond=0)
    nine = tomorrow.replace(hour=9, minute=0, second=0, microsecond=0)
    mom = add_note(ctx.user_id, "call mom", five)
    gym = add_note(ctx.user_id, "leave for the gym", five)
    dentist = add_note(ctx.user_id, "dentist appointment", nine)
    r = run(reminder_tools.reminders_cancel({"match": "my 5pm reminder"}, ctx))
    assert r.data["ambiguous"] and {c["note_id"] for c in r.data["choices"]} == {mom, gym}
    assert not get(mom).deleted and not get(gym).deleted
    r = run(reminder_tools.reminders_cancel({"match": "the 5 pm one to call mom"}, ctx))
    assert r.data["note_id"] == mom and get(mom).deleted and not get(gym).deleted
    r = run(reminder_tools.reminders_cancel({"match": "dentist"}, ctx))
    assert r.data["note_id"] == dentist and get(dentist).deleted
    with pytest.raises(ToolError):
        run(reminder_tools.reminders_cancel({"match": "my 3pm reminder"}, ctx))


def test_cancel_occurrence_vs_series_and_update(ctx):
    sid, nid = note_series.create_series(ctx.user_id, {"type": "daily", "time": "07:00"}, "vitamins", "reminder",
                                         (ctx.now() + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0))
    r = run(reminder_tools.reminders_cancel({"note_id": nid}, ctx))
    assert r.data["series"] is False and r.data["next_note_id"]
    nxt = r.data["next_note_id"]
    assert as_utc(get(nxt).due_at) > as_utc(get(nid).due_at)
    u = run(reminder_tools.reminders_update({"match": "vitamins", "text": "vitamins and water"}, ctx))
    assert u.data["note_id"] == nxt and get(nxt).text == "vitamins and water"
    r = run(reminder_tools.reminders_cancel({"match": "vitamins", "series": True}, ctx))
    assert r.data["series"] is True and get(nxt).deleted
    assert reminder_tools._pending(ctx.user_id) == []


def test_parse_time_hint():
    assert reminder_tools.parse_time_hint("my 5pm reminder") == (17, None)
    assert reminder_tools.parse_time_hint("the 5:30 p.m. one") == (17, 30)
    assert reminder_tools.parse_time_hint("at 9") == (21, None) or reminder_tools.parse_time_hint("at 9") == (9, None)
    assert reminder_tools.parse_time_hint("17:45") == (17, 45)
    assert reminder_tools.parse_time_hint("cancel 2 reminders") is None


# ------------------------------------------------------------------ REST

@pytest.fixture
def api():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from aria.api import reminders_api
    app = FastAPI()
    app.include_router(reminders_api.router)
    return TestClient(app)


def test_rest_snooze_and_series_delete(api):
    user = new_id("u_rest")
    h = {"X-ARIA-User": user}
    nid = add_note(user, "take out bins", utcnow() + timedelta(hours=1))
    r = api.post(f"/v1/notes/{nid}/snooze", json={"minutes": 15}, headers=h)
    assert r.status_code == 200 and r.json()["noteId"] == nid
    assert as_utc(get(nid).due_at) - utcnow() < timedelta(minutes=16)
    assert api.post("/v1/notes/nope/snooze", headers=h).status_code == 404
    sid, first = note_series.create_series(user, {"type": "daily", "time": "08:00"}, "meds", "reminder",
                                           utcnow() + timedelta(hours=2))
    items = api.get("/v1/reminders", headers=h).json()["items"]
    chip = next(i for i in items if i["id"] == first)
    assert chip["repeat"] == "every day at 8 am" and chip["seriesId"] == sid
    one = api.delete(f"/v1/notes/{first}", headers=h).json()        # this one: the series continues
    assert one["series"] is False and one["nextNoteId"]
    allr = api.delete(f"/v1/notes/{one['nextNoteId']}?series=true", headers=h).json()
    assert allr["series"] is True
    left = [i for i in api.get("/v1/reminders", headers=h).json()["items"] if i.get("seriesId") == sid]
    assert left == []
    assert api.delete("/v1/notes/missing", headers=h).status_code == 404


# ------------------------------------------------------------------ review regressions
def test_cancel_of_fired_occurrence_does_not_duplicate_series(ctx, emitted, monkeypatch):
    online(monkeypatch, {ctx.user_id})
    sid, nid = note_series.create_series(ctx.user_id, {"type": "daily", "time": "07:00"}, "pills", "reminder",
                                         utcnow() - timedelta(seconds=5))
    run(scheduler.fire_due())                       # fires and schedules the next occurrence
    assert len(reminder_tools._pending(ctx.user_id)) == 1
    run(reminder_tools.reminders_cancel({"note_id": nid}, ctx))
    assert len(reminder_tools._pending(ctx.user_id)) == 1      # no second upcoming copy


def test_snooze_of_pending_reminder_has_no_destructive_undo(ctx):
    nid = add_note(ctx.user_id, "stretch", utcnow() + timedelta(minutes=30))
    r = run(reminder_tools.reminders_snooze({"note_id": nid, "minutes": 5}, ctx))
    assert r.data["note_id"] == nid and r.compensation is None


def test_undo_of_repeating_set_stops_the_series(ctx):
    r = run(workplace.reminders_set({"text": "water plants", "at": (ctx.now() + timedelta(hours=1)).replace(
        tzinfo=None).isoformat(), "repeat": {"type": "daily", "time": "09:00"}}, ctx))
    run(workplace.notes_delete(r.compensation, ctx))
    with db() as s:
        assert s.get(note_series.NoteSeries, r.data["series_id"]).active is False
