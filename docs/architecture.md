# Architecture — blueprint to code

Each section of the blueprint mapped to where it lives. Read with the PDF open.

## The seven planes (§2.2)

| Plane | Code | Interface |
|---|---|---|
| 1 Surface | `apps/web` | renders only from the event stream + REST read models |
| 2 Transport | `aria/api/sessions.py`, `aria/session/manager.py` | one WebSocket per session; `seq` + replay for resync |
| 3 Perception | browser (`apps/web/src/lib/{asr,tts,audio}.ts`), `aria/perception/` | audio-in/audio-out + transcript |
| 4 Cognition | `aria/cognition/` | `LLMProvider.stream()` → text deltas or proposed calls; **no side effects** |
| 5 Orchestration | `aria/orchestration/`, `aria/tools/gateway.py` | the only plane allowed to cause side effects |
| 6 Memory | `aria/memory/`, `aria/knowledge/` | read path (sync, budgeted) and write path (async) never share a thread |
| 7 Platform | `infra/` | containers, GPU pools, observability |

## Design rules (§2.2)

1. **Cognition cannot act.** Providers return `ProposedCall`s. `orchestration/policy.evaluate()` validates schema,
   scopes (user ∩ agent ∩ task), budget, rate, taint and risk tier before `tools/gateway.py` executes anything.
2. **Everything streams.** Tokens leave through `ClauseRail` on clause boundaries; tools emit `tool.start/end`;
   tasks emit `task` events; the client synthesises the first clause while generation continues.
3. **The fast path is sacred.** `cognition/router.py` classifies in microseconds; simple turns never touch the
   planner, graph or workflow engine. Multi-step goals go to `orchestration/tasks.py`.
4. **State lives in one place per kind.** Working → `memory/working.py` (Redis/in-process), durable facts →
   `db.py` tables, task state → `tasks`/`task_steps` journal, vectors/graph → derived and rebuildable at startup.

## Anatomy of a turn (§2.3) — `orchestration/turn.py`

`turn.start` → input rail → (voice approval shortcut) → `route` (+ `ack` for T2) → read path, reusing the
speculative pre-fetch started on `asr.partial` → `context` → generate → policy gate → execute (reads in parallel)
→ observe → loop → `citation` → `llm.done` → `telemetry` → `endpointing` hint → `turn.end` → Turn row with span
tree → working memory → memory write job.

## Safety (§5.5, §10)

- Retrieved and tool content is wrapped in `<retrieved>` / `<tool_result>` blocks (`security/guardrails.wrap_external`).
- Retrieval rail quarantines injected chunks at ingestion and retrieval; addresses/URLs from them become **taint**;
  any later tool call carrying a tainted value is blocked (`tainted_argument`).
- Tier 0 silent · tier 1 announce + 30 s undo (compensating action from the manifest) · tier 2 confirm ·
  tier 3 confirm on screen only. Approvals expire to refusal (`approvals.expiry_sweeper`).
- Audit is append-only and hash-chained (`security/audit.py`); `/v1/audit` reports chain integrity.

## Memory (§6)

- Write path: salience → extraction (`RuleExtractor`, model-backed extractor is a drop-in) → dedupe → entity/relation
  → commit with provenance, confidence, valid-from. Sensitive categories need opt-in.
- Functional relations are bi-temporal: a contradicting fact sets `valid_to` on the old edge and memory, so
  `/v1/memory/graph?at=` answers "what did it believe in March?".
- Right to forget: `/v1/memory/forget` hard-deletes across record, vectors, graph and working memory and writes a tombstone.
- ACL is enforced inside index traversal; memory is filtered by subject — cross-user leakage is a release gate.

## Evaluation (§11)

`eval/run_eval.py` runs the frozen golden suites through the same session contract and evaluates gates 1–5;
gate 6 (rollback) is a manual staging drill. Every production incident should become a new golden case.
