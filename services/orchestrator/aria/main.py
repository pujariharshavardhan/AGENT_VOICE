"""AYRA orchestrator — application factory and lifecycle."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import account, artifacts as artifacts_api, extras, media, resources, secrets as secrets_api
from .api import live as live_api, sessions as sessions_api, uploads, voice_intent
from .api import (files_api, memory_ext, reminders_api, routines_api, speech_ext, system_metrics, task_schedule_api,
                  tasks_ext, voice_hotkey, voice_latency, workspace_api)
from .config import get_settings
from .contracts.events import CONTRACT_VERSION
from .db import init_db
from .code import artifacts as _artifact_tables  # noqa: F401  (registers tables before init_db)
from .tools import file_journal as _file_journal_tables  # noqa: F401  (file_journal table)
from .events.bus import bus
from .knowledge.ingest import ingest_corpora, rebuild_index_from_record
from .memory import store
from .memory.writer import writer
from .orchestration import approvals, scheduler, watchers
from .orchestration import checkin, hostwatch, note_series, routines, task_schedule, topic_sources  # noqa: F401  (tables)
from .orchestration.tasks import runner
from .orchestration import research as _research  # noqa: F401  (registers the research_web task kind)
from .seed import seed
from .session.manager import sessions
from .tools.registry import registry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s · %(message)s")
log = logging.getLogger("aria")
_s = get_settings()


async def _memory_event(session_id: str, w: dict) -> None:
    if w.get("op") not in {"write", "update", "forget"}:
        return
    ev = {"t": "memory", "op": w["op"], "summary": w["summary"], "confidence": w.get("confidence", 0.0),
          **({"memoryId": w["memoryId"]} if w.get("memoryId") else {}), **({"kind": w["kind"]} if w.get("kind") else {})}
    sess = sessions.get(session_id) if session_id else None
    if sess:
        await sessions.emit(sess, ev, w.get("turnId"))


def _rebuild_memory_index() -> int:
    from sqlalchemy import select

    from .db import Memory, db
    with db() as s:
        rows = s.execute(select(Memory).where(Memory.valid_to.is_(None))).scalars().all()
    for m in rows:
        store.index_memory(m)
    return len(rows)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    registry.load(_s.skills_dir)
    seeded = seed() if _s.seed_demo_data else False
    chunks = rebuild_index_from_record()           # the index is derived: rebuild from the record
    changed = ingest_corpora(_s.corpus_dir)        # change feed: only changed sources are re-chunked
    mems = _rebuild_memory_index() if not seeded else 0
    await bus.connect(_s.nats_url)
    watchers.install()
    writer.on_written = _memory_event
    writer.start()
    resumed = await runner.resume_all()
    from .perception import tts
    try:   # live browser-agent cards stream to the user's sessions
        from .orchestration.common import user_emitter
        from .tools.servers import browser as browser_tool
        browser_tool.set_emitter(lambda ctx, ev: user_emitter(ctx.user_id, ctx.turn_id)(ev))
    except Exception as e:  # pragma: no cover
        log.warning("browser agent not wired: %s", e)
    asyncio.get_running_loop().run_in_executor(None, tts.warm)   # load the house voice off the request path
    from .perception import gateway as _gw
    gw_probe = asyncio.create_task(_gw.prewarm())          # is the speech gateway reachable from here?
    vi_warm = asyncio.create_task(voice_intent.prewarm())  # end-of-turn + duplex intent models ready before first use
    br_warm = asyncio.create_task(live_api.prewarm_bridges())   # spoken bridges ready to play instantly
    sweeper = asyncio.create_task(approvals.expiry_sweeper())
    ticker = asyncio.create_task(scheduler.run())          # reminders and timers fire
    background = [
        asyncio.create_task(routines.run()),               # scheduled / idle routines
        asyncio.create_task(task_schedule.run()),          # background tasks scheduled for later
        asyncio.create_task(topic_sources.run()),          # news-topic watchers
    ]
    asyncio.get_running_loop().run_in_executor(None, _file_journal_tables.prune, 7)   # drop week-old undo snapshots
    if _s.env != "test":                                   # host sampling, idle check-ins and the global hotkey
        background.append(asyncio.create_task(hostwatch.run()))
        background.append(asyncio.create_task(checkin.run()))
        from .perception import hotkey
        await hotkey.start_if_enabled()
    log.info("AYRA %s up · contract %s · %d skills · %d chunks indexed · corpora changed %s · %d memories reindexed · "
             "%d tasks resumed · provider=%s", _s.version, CONTRACT_VERSION, len(registry.skills), chunks, changed,
             mems, resumed, _s.llm_provider)
    yield
    sweeper.cancel()
    ticker.cancel()
    for bg in background:
        bg.cancel()
    if _s.env != "test":
        from .perception import hotkey
        hotkey.shutdown()
        try:
            from .telemetry import hostmetrics
            hostmetrics.get_sampler().stop()
        except Exception:  # pragma: no cover
            pass
    await writer.stop()


def create_app() -> FastAPI:
    app = FastAPI(title="AYRA Orchestrator", version=_s.version, lifespan=lifespan,
                  description="Session API, turn graph, policy gate, tool gateway, memory and retrieval — "
                              "Project AYRA Blueprint Parts 5, 6, 8, 10 and 11.")
    app.add_middleware(CORSMiddleware, allow_origins=_s.cors_list, allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    app.include_router(sessions_api.router)
    app.include_router(task_schedule_api.router)   # before resources: GET /v1/tasks/{tid} would catch /tasks/scheduled
    app.include_router(tasks_ext.router)
    app.include_router(memory_ext.router)
    app.include_router(resources.router)
    app.include_router(reminders_api.router)       # before extras: its DELETE /v1/notes/{id} supports ?series=true
    app.include_router(extras.router)
    app.include_router(media.router)
    app.include_router(account.router)
    app.include_router(uploads.router)
    app.include_router(artifacts_api.router)
    app.include_router(secrets_api.router)
    app.include_router(voice_intent.router)
    app.include_router(live_api.router)
    app.include_router(routines_api.router)
    app.include_router(files_api.router)
    app.include_router(speech_ext.router)
    app.include_router(system_metrics.router)
    app.include_router(voice_latency.router)
    app.include_router(voice_hotkey.router)
    app.include_router(workspace_api.router)

    @app.get("/healthz", tags=["ops"])
    async def healthz():
        return {"ok": True}

    @app.get("/readyz", tags=["ops"])
    async def readyz():
        return {"ok": bool(registry.skills), "skills": len(registry.skills), "contract": CONTRACT_VERSION}

    return app


app = create_app()
