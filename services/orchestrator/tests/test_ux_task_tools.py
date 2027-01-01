"""task-voice-control: voice tools over background tasks, plus scheduled tasks with a frozen clock.

Modules are imported directly (they are wired into the gateway/main only at integration). The TaskRunner is
replaced by a fake so nothing real is spawned."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aria.db import Base, Task, TaskStep, db, engine, new_id, utcnow
from aria.orchestration import task_schedule as ts
from aria.tools.servers import tasks_tools as tt
from aria.tools.servers.base import ToolContext, ToolError
from pathlib import Path

import yaml

IST = ZoneInfo("Asia/Kolkata")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def _tables():
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def user():
    return f"u_tt_{new_id('x')[-8:]}"


@pytest.fixture
def ctx(user):
    return ToolContext(user_id=user, user_name="Tester", user_email="", groups=["all"], tz="Asia/Kolkata")


def make_task(user, status, *, kind="research", goal="Research the EV battery market", minutes_ago=10,
              updated_ago=0, events=None, result=None, step=1, plan_len=3):
    created = utcnow() - timedelta(minutes=minutes_ago)
    state = {"params": {}}
    if events is not None:
        state["events"] = events
    t = Task(id=new_id("task"), user_id=user, title=f"Research: {goal[:40]}", goal=goal, kind=kind,
             status=status, plan=[{"name": f"s{i}", "specialist": "research", "fn": "x"} for i in range(plan_len)],
             state=state, step=step, result=result, created_at=created,
             updated_at=utcnow() - timedelta(minutes=updated_ago))
    with db() as s:
        s.add(t)
        for i in range(plan_len):
            s.add(TaskStep(task_id=t.id, index=i, name=f"Step {i}", status="done" if i < step else "pending",
                           note=f"note {i}" if i < step else ""))
    return t


class FakeRunner:
    def __init__(self, with_extras=True):
        self.cancelled, self.finished, self.steered, self.started = [], [], [], []
        if with_extras:
            self.finish = self._finish
            self.steer = self._steer

    async def cancel(self, task_id, user_id):
        self.cancelled.append((task_id, user_id))
        with db() as s:
            s.get(Task, task_id).status = "cancelled"
        return True

    async def _finish(self, task_id, user_id):
        self.finished.append(task_id)
        return True

    async def _steer(self, task_id, user_id, note):
        self.steered.append((task_id, note))
        return True

    async def start(self, *, kind, goal, user_id, session_id, params):
        tid = new_id("task")
        self.started.append({"id": tid, "kind": kind, "goal": goal, "user": user_id, "params": params})

        class T:
            id = tid
        return T()


# ------------------------------------------------------------------------------------------------ manifests
def test_manifests_valid_and_state_latest_rule():
    from jsonschema import Draft202012Validator
    skills = Path(__file__).resolve().parent.parent / "skills"
    tiers = {}
    for name in ("tasks.list", "tasks.status", "tasks.result", "tasks.control", "tasks.schedule"):
        raw = yaml.safe_load((skills / f"{name}.yaml").read_text(encoding="utf-8"))
        assert raw["name"] == name
        Draft202012Validator.check_schema(raw["input_schema"])
        tiers[name] = raw["risk_tier"]
    assert tiers == {"tasks.list": 0, "tasks.status": 0, "tasks.result": 0, "tasks.control": 1, "tasks.schedule": 1}
    for name in ("tasks.status", "tasks.result", "tasks.control"):
        raw = yaml.safe_load((skills / f"{name}.yaml").read_text(encoding="utf-8"))
        assert "with no task_id, use the latest task" in raw["describe_for_model"]
    from aria.tools.servers.base import HANDLERS
    for name in tiers:
        assert name in HANDLERS


# ------------------------------------------------------------------------------------------------ id resolution
def test_status_uses_latest_active_and_last_three_events(ctx, user):
    make_task(user, "done", minutes_ago=2)                          # newer, but finished
    older_active = make_task(user, "running", minutes_ago=30, goal="Old research")
    newest_active = make_task(user, "running", minutes_ago=5,
                              events=["searching", {"text": "read 4 sources"}, {"note": "verifying quotes"},
                                      {"msg": "drafting summary"}])
    out = run(tt.tasks_status({}, ctx))
    assert out.data["id"] == newest_active.id != older_active.id
    assert out.data["events"] == ["read 4 sources", "verifying quotes", "drafting summary"]
    assert out.data["status"] == "running" and out.data["minutesUsed"] >= 4.9
    assert "drafting summary" in out.data["spoken"]


def test_status_falls_back_to_step_journal_without_events(ctx, user):
    t = make_task(user, "running", step=2)
    out = run(tt.tasks_status({"task_id": t.id[:10]}, ctx))   # unique prefix accepted
    assert out.data["id"] == t.id
    assert out.data["events"] == ["Step 0 — done (note 0)", "Step 1 — done (note 1)"]
    assert (out.data["step"], out.data["total"]) == (3, 3)


def test_result_uses_latest_finished_and_wraps_output(ctx, user):
    make_task(user, "done", updated_ago=20, result={"summary": "old"})
    newest = make_task(user, "done", updated_ago=1, result={"summary": "x" * 9000, "sources": ["a", "b"]})
    make_task(user, "running", minutes_ago=0)                     # active tasks are not candidates
    out = run(tt.tasks_result({}, ctx))
    assert out.data["id"] == newest.id
    assert out.data["untrusted"] is True and out.data["truncated"] is True
    assert out.data["output"].startswith(f'<task_output task_id="{newest.id}">')
    assert out.data["output"].endswith("</task_output>")
    assert len(out.data["output"]) < 6200
    assert out.data["sources"] == ["a", "b"]


def test_unknown_or_foreign_id_and_no_tasks(ctx, user):
    with pytest.raises(ToolError):
        run(tt.tasks_status({}, ctx))
    other = make_task("u_someone_else", "running")
    with pytest.raises(ToolError):
        run(tt.tasks_status({"task_id": other.id}, ctx))


def test_list(ctx, user):
    make_task(user, "running", goal="Alpha " * 40)
    make_task(user, "done")
    out = run(tt.tasks_list({}, ctx))
    assert len(out.data["tasks"]) == 2
    first = out.data["tasks"][0]
    assert set(first) >= {"id", "kind", "status", "step", "total", "minutesUsed", "goal"}
    assert len(first["goal"]) <= 120
    active = run(tt.tasks_list({"status": "active"}, ctx))
    assert [t["status"] for t in active.data["tasks"]] == ["running"]


# ------------------------------------------------------------------------------------------------ control
def test_control_cancel_finish_steer(ctx, user, monkeypatch):
    fake = FakeRunner()
    monkeypatch.setattr(tt, "get_runner", lambda: fake)
    t = make_task(user, "running")
    run(tt.tasks_control({"action": "finish"}, ctx))
    assert fake.finished == [t.id]
    run(tt.tasks_control({"action": "steer", "note": "focus on India"}, ctx))
    assert fake.steered == [(t.id, "focus on India")]
    out = run(tt.tasks_control({"action": "cancel"}, ctx))
    assert out.data["ok"] and fake.cancelled == [(t.id, user)]
    with pytest.raises(ToolError):                       # already ended
        run(tt.tasks_control({"action": "cancel", "task_id": t.id}, ctx))


def test_control_degrades_without_finish_steer(ctx, user, monkeypatch):
    fake = FakeRunner(with_extras=False)
    monkeypatch.setattr(tt, "get_runner", lambda: fake)
    make_task(user, "running")
    with pytest.raises(ToolError, match="cancel it instead"):
        run(tt.tasks_control({"action": "finish"}, ctx))
    with pytest.raises(ToolError, match="needs a note"):
        run(tt.tasks_control({"action": "steer"}, ctx))
    with pytest.raises(ToolError, match="can't steer"):
        run(tt.tasks_control({"action": "steer", "note": "x"}, ctx))


def test_control_cancel_with_real_runner(ctx, user):
    """The real TaskRunner.cancel on a row it never spawned: status flips, steps are marked."""
    from aria.orchestration import common
    sent = []

    def emitter(_uid, _turn=None):
        async def emit(ev):
            sent.append(ev)
        return emit

    import aria.orchestration.tasks as tasks_mod
    orig = tasks_mod.user_emitter
    tasks_mod.user_emitter = emitter
    try:
        t = make_task(user, "running", step=1)
        out = run(tt.tasks_control({"action": "cancel", "task_id": t.id}, ctx))
    finally:
        tasks_mod.user_emitter = orig
    assert out.data["ok"]
    with db() as s:
        assert s.get(Task, t.id).status == "cancelled"
    assert common  # imported for side-effect parity with the app


# ------------------------------------------------------------------------------------------------ time parsing
def test_parse_at_rollover_and_formats():
    now = datetime(2026, 12, 14, 20, 30, tzinfo=IST)
    assert ts.parse_at("21:15", now) == datetime(2026, 12, 14, 21, 15, tzinfo=IST)
    assert ts.parse_at("07:00", now) == datetime(2026, 12, 15, 7, 0, tzinfo=IST)        # past → tomorrow
    assert ts.parse_at("20:30", now) == datetime(2026, 12, 15, 20, 30, tzinfo=IST)      # exactly now → tomorrow
    assert ts.parse_at("7pm", now) == datetime(2026, 12, 15, 19, 0, tzinfo=IST)
    assert ts.parse_at("9:45 p.m.", now) == datetime(2026, 12, 14, 21, 45, tzinfo=IST)
    assert ts.parse_at("12am", now) == datetime(2026, 12, 15, 0, 0, tzinfo=IST)
    assert ts.parse_at("in 20 minutes", now) == now + timedelta(minutes=20)
    assert ts.parse_at("in 2 hours", now) == now + timedelta(hours=2)
    assert ts.parse_at("2026-12-20T08:00", now) == datetime(2026, 12, 20, 8, 0, tzinfo=IST)
    assert ts.parse_at("2026-12-14T09:00:00+05:30", now) == datetime(2026, 12, 15, 9, 0, tzinfo=IST)
    for bad in ("25:00", "7", "13pm", "soonish", "2026-01-01T08:00", ""):
        with pytest.raises(ts.ScheduleError):
            ts.parse_at(bad, now)


def test_next_occurrence_skips_missed():
    base = datetime(2026, 12, 1, 1, 30, tzinfo=timezone.utc)
    now = datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc)
    assert ts.next_occurrence(base, "daily", now) == datetime(2026, 12, 5, 1, 30, tzinfo=timezone.utc)
    assert ts.next_occurrence(base, "weekly", now) == datetime(2026, 12, 8, 1, 30, tzinfo=timezone.utc)
    assert ts.next_occurrence(base, None, now) is None


# ------------------------------------------------------------------------------------------------ ticker
def test_schedule_past_hhmm_rolls_and_fires_with_frozen_clock(ctx, user, monkeypatch):
    fake = FakeRunner()
    monkeypatch.setattr(ts, "get_runner", lambda: fake)
    frozen = datetime(2026, 12, 14, 20, 0, tzinfo=IST)
    monkeypatch.setattr(ctx.__class__, "now", lambda self: frozen)
    out = run(tt.tasks_schedule({"goal": "Summarise AI news", "at": "07:30", "minutes": 15}, ctx))
    sid = out.data["id"]
    due = datetime(2026, 12, 15, 7, 30, tzinfo=IST)
    assert datetime.fromisoformat(out.data["runAt"]) == due
    assert "tomorrow" in out.data["spoken"]

    assert run(ts.tick(now=frozen)) == []                              # not yet
    assert run(ts.tick(now=due - timedelta(seconds=1))) == []
    started = run(ts.tick(now=due + timedelta(seconds=5)))             # clock reaches it
    assert len(started) == 1 and fake.started[0]["goal"] == "Summarise AI news"
    assert fake.started[0]["params"]["minutes"] == 15 and fake.started[0]["user"] == user
    row = ts.get(user, sid)
    assert row.status == "fired" and row.last_task_id == started[0]
    assert run(ts.tick(now=due + timedelta(minutes=1))) == []          # at-most-once


def test_repeating_schedule_reschedules(user, monkeypatch):
    fake = FakeRunner()
    monkeypatch.setattr(ts, "get_runner", lambda: fake)
    at = datetime(2026, 12, 14, 7, 0, tzinfo=IST)
    row = ts.create(user, kind="research", goal="Daily brief", run_at=at, repeat="daily")
    monkeypatch.setattr(ts, "now_fn", lambda: at + timedelta(seconds=3))
    assert len(run(ts.tick())) == 1
    r = ts.get(user, row.id)
    assert r.status == "scheduled"
    assert r.run_at.replace(tzinfo=timezone.utc) == (at + timedelta(days=1)).astimezone(timezone.utc)


def test_failed_start_marks_one_shot_failed(user, monkeypatch):
    class Boom(FakeRunner):
        async def start(self, **kw):
            raise RuntimeError("no capacity")
    monkeypatch.setattr(ts, "get_runner", lambda: Boom())
    at = datetime(2026, 12, 14, 7, 0, tzinfo=IST)
    row = ts.create(user, kind="research", goal="Will fail", run_at=at)
    assert run(ts.tick(now=at + timedelta(seconds=1))) == []
    r = ts.get(user, row.id)
    assert r.status == "failed" and "no capacity" in r.last_error


def test_cancel_schedule_and_rest_api(user, monkeypatch):
    from aria.api import task_schedule_api
    fake = FakeRunner()
    monkeypatch.setattr(ts, "get_runner", lambda: fake)
    at = datetime(2030, 1, 1, 7, 0, tzinfo=IST)
    a = ts.create(user, kind="research", goal="Keep me", run_at=at, repeat="weekly")
    b = ts.create(user, kind="research", goal="Drop me", run_at=at)
    app = FastAPI()
    app.include_router(task_schedule_api.router)
    c = TestClient(app)
    h = {"X-ARIA-User": user}
    rows = c.get("/v1/tasks/scheduled", headers=h).json()
    assert {r["goal"] for r in rows} == {"Keep me", "Drop me"}
    assert c.get("/v1/scheduled-tasks", headers=h).json() == rows
    assert c.delete(f"/v1/tasks/scheduled/{b.id}", headers=h).json() == {"ok": True}
    assert c.delete(f"/v1/tasks/scheduled/{b.id}", headers=h).status_code == 404
    assert c.delete(f"/v1/tasks/scheduled/{a.id}", headers={"X-ARIA-User": "u_other"}).status_code == 404
    r = c.post(f"/v1/tasks/scheduled/{a.id}/run-now", headers=h).json()
    assert r["ok"] and fake.started[-1]["goal"] == "Keep me"
    assert ts.get(user, a.id).status == "scheduled"          # repeating schedule survives run-now
    assert [x["goal"] for x in c.get("/v1/tasks/scheduled", headers=h).json()] == ["Keep me"]
    assert not ts.cancel(user, "sched_missing")


def test_schedule_rejects_unknown_kind(ctx, user):
    with pytest.raises(ToolError):
        run(tt.tasks_schedule({"goal": "Do a thing", "at": "in 5 minutes", "kind": "rm -rf"}, ctx))
