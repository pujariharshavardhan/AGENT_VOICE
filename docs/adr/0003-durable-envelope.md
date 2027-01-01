# ADR 0003 — Graph inside a durable workflow; voice path stays in memory

**Status:** accepted · **Source:** §5.2

Turns run as an in-memory graph (`orchestration/turn.py`). Work over ~10 s or with replay-worthy side effects runs
in a journalled task engine (`orchestration/tasks.py`): persisted step outputs, retries with backoff, resume on
restart, suspension at the policy gate. The step functions are written so they can move onto Temporal at Tier B
without behavioural change.
