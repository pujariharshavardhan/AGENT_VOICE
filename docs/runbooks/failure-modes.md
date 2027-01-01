# Runbooks — the eight failure modes (Blueprint §8.5)

| Failure | Detection | What ARIA does automatically | Operator action |
|---|---|---|---|
| Inference pool saturated | TTFT p95 breach; vLLM queue depth | T2 turns get a spoken acknowledgement immediately (acknowledge-then-answer). Queue-depth-driven shedding to T1 and gateway admission control are **not yet implemented** (Phase 3 scale-out item) | add a T1 replica; check KV-cache headroom (< 15 % pages) |
| GPU node lost | node readiness, DCGM | portfolio degrades to local engine and emits `inference_degraded` | reschedule; warm T1 replica first so the voice loop recovers first |
| ASR unavailable | client error | surface falls back to text input with a notice | restart perception worker |
| TTS unavailable | client error | text-only with visible notice (server tier: Piper CPU voice) | restart perception worker |
| Tool server down | circuit breaker (3 failures → open 30 s) | tells the user which capability is unavailable; rest of the plan continues | check the server's container and egress policy |
| Vector store degraded | latency / errors | retrieval over budget → answers without it, emits `retrieval_budget` | restart / rebuild index from Postgres (`rebuild_index_from_record`) |
| Memory write backlog | queue age | drops low-salience extractions first; never blocks a turn | scale the write path |
| Prompt injection detected | `security` event, audit `indirect_injection` | quarantines the chunk, taints its indicators, blocks tainted tool args, tells the user | treat a confirmed attempt as sev-2; remove/clean the source document |

## Recovery targets (§1.4)
RPO 15 min / RTO 2 h for Postgres + the task journal. Tasks in `queued`/`running` are resumed at startup
(`TaskRunner.resume_all`); tasks `waiting` on approval stay suspended until answered or expired.

## Model rollback (release gate 6)
Blue-green behind the inference service: deploy the new model as a second Deployment, run `eval/run_eval.py`
against it, switch `ARIA_LLM_BASE_URL`/`ARIA_MODEL_T1` in the ConfigMap, and roll back by reverting the
ConfigMap. Time the drill and record it.
