# Multi-agent orchestration for ARIA's specialist catalogue

**Sources.** Written from memory, without web access, so **no URL has been checked**. Sources drawn on: Anthropic
"Building effective agents" (Dec 2024) and "How we built our multi-agent research system" (2025); OpenAI Agents SDK
docs (handoffs, agents-as-tools, guardrails); LangGraph docs (supervisor, swarm, hierarchical teams). Numbers
marked *(unverified)* need a check before quoting.

---

## 1. Patterns

| Pattern | Shape | Helps when | Fails when | Cost |
|---|---|---|---|---|
| **Router** (classification → one handler) | one cheap decision, then a specialised prompt/tool set | categories are distinct; you want small tool sets per turn | categories overlap; misroutes are silent | ~0 (rules/embeddings) to 1 small LLM call |
| **Supervisor + agents-as-tools** | a central agent calls specialists like functions and gets structured results back | you need one voice and one owner of the conversation (ARIA) | supervisor becomes a bottleneck; context passed to specialists is lossy | +1 LLM call per specialist hop |
| **Handoff** (OpenAI Agents SDK `transfer_to_<agent>`; LangGraph swarm) | control *moves* to another agent, which then talks to the user directly | long sub-dialogues with a distinct persona/tool set (e.g. a booking flow) | voice/persona fractures; agents ping-pong; hard to audit who decided what | cheap per turn, but loops are a risk |
| **Orchestrator-workers** | the orchestrator *dynamically* splits a task, runs workers (often in parallel), synthesises | open-ended research, multi-source analysis | subtasks overlap or duplicate; the synthesis loses citations | high: Anthropic reported multi-agent research using ~15× the tokens of chat (single agents ~4×) *(unverified)* |
| **Parallelisation** (sectioning / voting) | fixed fan-out of independent subtasks, or N samples and a vote | independent lookups (weather + calendar + news for a brief); high-stakes classification | the tasks are dependent | N× calls, lower latency |
| **Prompt chaining** | fixed sequence with checks between steps | well-understood multi-step jobs (ARIA's `ticket_analysis` plan) | the task doesn't fit the fixed plan | low, predictable |
| **Evaluator-optimizer** | a generator plus a critic loop until the bar is met | drafts that have clear criteria (emails, summaries, code) | the criteria are vague; the loop never converges | 2–4× per artefact |

### What Anthropic's research-system write-up taught (paraphrased)
- A lead agent (Opus-class) planned and spawned 3–5 parallel subagents (Sonnet-class) with *explicit* task
  briefs: objective, output format, tools/sources to use, and task boundaries. It beat a single-agent setup by a
  large margin on their internal research eval (~90% figure reported *(unverified)*).
- **Token spend explained most of the performance variance**. Multi-agent works by spending more tokens in
  parallel, so it only pays on high-value, breadth-first tasks.
- It is a poor fit for tightly coupled tasks (most coding) or tasks where every agent needs the same context.
- Lessons: teach the orchestrator to **scale effort to complexity** (1 agent for simple facts, 10+ for broad
  research); vague delegation causes duplicated work; let subagents write results to storage and return
  *references* (a lightweight "artefact" pattern) to avoid the telephone game; use LLM-as-judge with a rubric
  (factual accuracy, citation accuracy, completeness, source quality, tool efficiency) and human spot checks;
  make execution **resumable** and observable, because long agent runs fail midway.

### OpenAI Agents SDK in brief
- `Agent(name, instructions, tools, handoffs, output_type, guardrails)`. A **handoff** is exposed to the model as a
  tool `transfer_to_<name>`, and the conversation history goes along (optionally filtered by `input_filter`).
- **Agents-as-tools** (`agent.as_tool()`) keeps the caller in control. This is the recommended choice when one
  agent must own the final answer.
- Input/output guardrails run in parallel with the agent and can trip a wire to stop it. Tracing is built in.

### LangGraph in brief
- Explicit state graph. `create_supervisor` (a supervisor routes to worker agents and receives results) versus
  *swarm* (agents hand off directly to each other, and the last active agent is remembered). Hierarchical teams
  nest supervisors. Checkpointing gives durable, resumable state, the same role as ARIA's task journal.

## 2. Common failure modes (and the guard)
1. **Misrouting** → log router decisions with outcomes (already in `router.py`) and build a confusion matrix from eval.
2. **Context starvation**: a specialist lacks what the user said earlier → pass a structured brief (goal, constraints,
   relevant memory IDs), not the raw transcript or nothing.
3. **Telephone game**: the summary of a summary loses facts and citations → specialists return structured results
   with source IDs; only the conversation agent phrases (already a rule in `tasks.py`).
4. **Runaway loops / handoff ping-pong** → hop limit (ARIA: one hop deep), step budget, token budget per task.
5. **Tool sprawl**: each agent sees too many tools → per-specialist tool scoping (`registry.for_specialist`).
6. **Privilege confusion**: a sub-agent acts outside the user's scope → scopes = user ∩ agent ∩ task (already in
   `policy.evaluate`). Specialists never bypass the gate.
7. **Duplicate side effects** on retry → idempotency keys in manifests (already present) and the journalled steps.
8. **Cost blow-up** → only T2/tasks may fan out; cap parallel subagents; show the spend in telemetry.
9. **Persona fracture in voice** → specialists never speak to the user directly.

## 3. Recommendations for ARIA's 100-specialist catalogue + supervisor

**Core position: keep one voice.** ARIA should be a *supervisor with agents-as-tools*, not a swarm of handoffs. The
conversation agent owns the dialogue, memory writes and phrasing, and specialists are capabilities it invokes. Use
true handoffs only for long, self-contained sub-dialogues (e.g. a "travel booking" flow), and even then render them
in ARIA's voice.

### Routing: three stages, cheapest first
1. **Rules / T0 router** (`cognition/router.py`, microseconds): reflex commands, timers, apps, undo, confirmations.
   No specialist is needed.
2. **Embedding retrieval over the catalogue** (milliseconds, local): embed each specialist's card (name,
   description, example utterances, tool list) with the existing `memory/embeddings.py`, and take the top-k (k≈3–5)
   by similarity to the utterance plus recent context. This is what makes 100 specialists tractable: the model
   never sees all 100.
3. **LLM router only when needed**: if the top-1 score margin is small (ambiguous), or the turn is T2/multi-step,
   pass the top-k cards (not 100) to the main model as tools (agents-as-tools) and let it choose. This merges routing
   into the call you already make, so no extra round-trip. A separate LLM router call costs 300–800 ms of voice
   latency and is only worth it for task planning, not chat.

### Specialist card (data, like tool manifests)
Make specialists YAML manifests next to `skills/` (`agents/*.yaml`): `name`, `description`, `examples[]`,
`tools[]` (scoped subset), `scopes[]`, `model_tier` (T1/T2), `max_steps`, `output_schema`, `can_parallel`,
`owner_persona: false`. Generate the routing index, the UI catalogue and the policy scopes from them, the same
principle as "tools are manifests" (ADR 0004). With 100 specialists, **most should be prompt + tool-subset
configurations, not separate code**. Many will collapse into ~10–15 families; prune specialists that the router
never picks or that score no better than the generalist on eval.

### Shared memory
- **One memory plane**: specialists read through the same budgeted read path (`memory/retrieval.py`), ACL-filtered
  by user. They **never write memory directly**; they return candidate facts and the async writer
  (`memory/writer.py`) decides, keeping provenance (`agent=<specialist>`).
- **Task scratchpad**: for multi-step tasks, keep intermediate artefacts in the task journal (`tasks.state`) and
  pass *references* between steps, not prose (Anthropic's artefact lesson).
- **Working memory** stays conversation-level. Specialists get a compact brief, not the full history.

### Tool scoping
- Each specialist has an allow-list of tools. The effective set for a call = specialist tools ∩ `scope_tools()`
  relevance ∩ user scopes. Keep ≤8–10 tools visible per call.
- Risk-tier ceilings per specialist (e.g. `research` max tier 0; `comms` up to tier 2 with confirmation;
  nothing above tier 2 without on-screen approval, as today).

### Parallel sub-agents for research (where multi-agent truly pays)
- Only for `tasks.start(kind="research")` or when the router flags breadth ("compare", "everything about",
  "landscape"). The lead (T2 model) writes 2–5 **explicit briefs** (question, sources to use, what to exclude, output
  schema with citations) and runs them concurrently (`asyncio.gather` in `tasks.py`). Each worker runs the
  `web.search → web.read` loop with a step cap. The lead synthesises, then the existing **critic** step checks
  citations before speaking.
- Scale effort to the query: a simple fact gets 0 sub-agents (just `web.answer`), comparisons get 2–3, broad
  surveys get 4–5. Budget tokens per task and show progress on the Deck.
- In voice, announce ("I'll dig into that — give me a minute") and deliver the result as a card plus a
  two-sentence spoken summary.

### Evaluation
- Router accuracy (top-1 / top-3) on a labelled utterance set per specialist.
- Specialist-vs-generalist A/B: keep a specialist only if it wins on its own golden cases.
- Research tasks: LLM-judge rubric (accuracy, citation accuracy, completeness, source quality, tool efficiency)
  plus cost and latency per task.
