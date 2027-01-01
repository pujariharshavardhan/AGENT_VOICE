# Research notes — frontier assistant design applied to ARIA

| File | What it covers |
|---|---|
| [duplex-voice.md](duplex-voice.md) | Full-duplex speech models (Moshi, dGSLM, SyncLLM, Hertz-dev, Sesame CSM, OpenAI Realtime, Gemini Live, LiveKit turn detection) versus ARIA's cascade; what runs on this PC; ten prioritised techniques for a duplex feel, mapped to files |
| [assistant-design.md](assistant-design.md) | How Claude-class assistants are made and governed (pretraining → RLHF/CAI → character → system prompt → tools → agents → evals); what ARIA can adopt; a 15-principle ARIA constitution ready to drop into `contract.py` |
| [multi-agent.md](multi-agent.md) | Router, supervisor, handoff, orchestrator-workers, evaluator-optimizer: when each helps, failure modes, cost; a design for the 100-specialist catalogue |

**Sources.** No web access was available when these were written. They are based on memory of the named papers
and docs, no URL was checked, and figures marked *(unverified)* should be checked before they are quoted.

## Executive summary: the 10 most valuable next steps

1. **Don't chase local full-duplex.** Moshi-class models need a GPU (and PyTorch's unsigned DLLs would be blocked
   by App Control anyway). Keep the cascade (ADR 0001) and make it *feel* duplex. A realistic target is ~300 ms to
   first sound and ~0.6–0.9 s to the first content clause.
2. **Instant openers.** Pre-synthesise a bank of short Piper openers ("Let me check.") at boot and play one at once
   on T2/tool turns, skipping it on fast chat turns. This is the largest perceived gain for about a day of work
   (`router.py` already emits `ack`; `perception/tts.py` cache).
3. **Semantic turn detection.** Combine Silero VAD with a text end-of-utterance model (the LiveKit EOU ONNX model
   runs on Microsoft-signed onnxruntime) and the existing `endpointing.hint_for()` prior. This saves about
   250–400 ms per turn and gives fewer cut-offs. Start with a JS heuristic in `voice.ts`.
4. **Speculative generation on stable partials.** Extend `turn.prefetch()` from retrieval to buffered LLM
   generation, released only if the final transcript matches. It hides 300–700 ms of TTFT. Never speculate on tool
   execution.
5. **Harden barge-in.** Measure what was heard from real playback position, cancel the server LLM stream, and
   store only the heard text plus "[interrupted]" (the OpenAI Realtime `truncate` semantics). Add a
   backchannel lexicon so "mm-hm" doesn't stop ARIA.
6. **Echo safety for hands-free.** Play TTS through the page's WebAudio graph so Chrome's AEC sees it, add a text
   echo-gate that drops partials matching ARIA's own current clause, and add an automatic headset → wake-phrase →
   push-to-talk mode ladder.
7. **Add the ARIA constitution.** Put the 15 principles in `assistant-design.md` into a static, cache-friendly
   `## principles` block in `cognition/contract.py`, bump `CONTRACT_VERSION`, and add one golden eval case per
   principle plus an LLM-judge rubric in `eval/`.
8. **Specialists as manifests, routed by embeddings.** Store `agents/*.yaml` cards and route rules → embedding
   top-k → the main model picks among k cards as tools (agents-as-tools). Never show the model all 100. Prune
   specialists that don't beat the generalist.
9. **One voice, a supervisor, no swarm.** Specialists return structured results with source IDs, propose memory
   candidates (they don't write them), run with tools scoped as specialist ∩ relevance ∩ user scopes, and go one hop
   deep, all through the existing policy gate.
10. **Parallel research sub-agents only where they pay.** For `tasks.start(kind="research")`, the lead writes 2–5
    explicit briefs, workers run `web.search → web.read` concurrently with step and token caps, then the existing
    critic verifies citations. Effort scales to the query, and voice gets a two-sentence summary plus a card. An
    optional later step is an OpenAI Realtime / Gemini Live "casual chat" mode that hands off to the cascade on tool
    intent.
