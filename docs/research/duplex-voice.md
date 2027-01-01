# Full-duplex voice: how the frontier does it, and how ARIA can feel like it

**Sources.** Web fetching was unavailable when this was written. Everything below comes from memory of the papers
and docs named here, so **no URL has been checked**. Figures marked *(unverified)* should be checked against the
primary source before anyone quotes them. Paper titles are given so they can be looked up.

---

## 1. Two architectures

| | Cascaded (ARIA today, ADR 0001) | Full-duplex speech-to-speech (Moshi, SyncLLM, dGSLM, Hertz-dev, GPT-4o voice) |
|---|---|---|
| Pipeline | VAD → ASR → text LLM → TTS, each stage streamed | one model consumes user audio and emits its own audio continuously |
| Turn-taking | an endpointer decides when the user has finished | none: the model hears and speaks on every frame, so overlap, backchannels and interruptions come for free |
| Latency floor | endpoint silence window + ASR finalisation + LLM TTFT + TTS first chunk (≈ 0.8–2 s typical) | one codec frame plus the model step (≈ 160–250 ms reported) |
| Paralinguistics | lost at ASR (tone, laughter, hesitation) | kept |
| Transcript, guardrails, tools, audit | natural: text exists at every boundary | hard: text is a side channel or missing |
| Reasoning quality | as good as the best text LLM you can call | well below frontier text models (7–8B backbones) |
| Hardware | each stage can run on CPU or in the cloud | needs a datacentre GPU or Apple-silicon class accelerator |

The research consensus in 2024–25 was that duplex models win on *feel* and cascades win on *intelligence,
controllability and tools*. Commercial "realtime" products (OpenAI Realtime, Gemini Live) close the gap by putting
a frontier omni model behind a duplex-ish session API with server-side turn detection.

## 2. Moshi (Kyutai, "Moshi: a speech-text foundation model for real-time dialogue", 2024)

- **Helium**: a ~7B text LLM pretrained on ~2T tokens, which provides the language knowledge *(unverified sizes)*.
- **Mimi** is a streaming neural audio codec: 24 kHz audio becomes **12.5 Hz frames** (80 ms), each a stack of
  **8 residual-VQ codebooks**, about **1.1 kbps**. The first codebook is *distilled from a self-supervised speech model*
  (WavLM), so it carries semantic content. The other codebooks carry acoustic detail. The codec is fully causal,
  which makes it streamable.
- **RQ-Transformer**: a large *temporal* transformer steps once per 80 ms frame. A small *depth* transformer
  generates the codebooks inside each frame. This keeps the sequence length manageable (12.5 steps/s, not 100+).
- **Two audio streams**: Moshi models its own output stream and the user's input stream in parallel, frame by
  frame. There are no turns. Silence, overlap, "mm-hm" and interruption are all just tokens in the two streams.
- **Inner monologue**: at each frame Moshi first predicts *time-aligned text tokens* for its own speech, then the
  audio tokens. Grounding audio in text improved linguistic quality a lot. Shifting the text/audio delay turns the
  same model into streaming ASR (text lags audio) or streaming TTS (audio lags text).
- **Acoustic delay**: the semantic and acoustic tokens are offset by 1–2 frames, which helped quality.
- **Latency**: theoretical **160 ms** (80 ms frame + 80 ms acoustic delay); about **200 ms in practice** on a single
  L4-class GPU *(unverified hardware)*. Human conversational gaps average roughly 200–250 ms.
- **Data**: about 7M hours of unsupervised audio, then Fisher two-channel telephone conversations for turn-taking,
  then synthetic dialogues made with their own TTS for instruction following *(unverified hour counts)*.
- **Weaknesses**: a small knowledge model, no tool use, weak instruction following, and running it needs a GPU.
  ARIA's policy gate, approvals and audit would have no text boundary to sit on.

### Related work (one line each)
- **dGSLM** (Nguyen et al., "Generative Spoken Dialogue Language Modeling", 2022/23): the first textless two-channel
  dialogue model. It has two transformer towers with cross-attention over HuBERT units, trained on Fisher, and
  produces natural overlap and backchannels but little meaning. It is the ancestor of the "two streams" idea.
- **SyncLLM** (Veluri et al., "Beyond Turn-Based Interfaces: Synchronous LLMs as Full-Duplex Dialogue Agents",
  2024): it adapts Llama-3-8B so that interleaved chunks of both speakers' speech units are synchronised to a
  wall clock (chunks of ~160–240 ms). It *anticipates* the user's next chunk to hide network latency.
- **Hertz-dev** (Standard Intelligence, 2024): an open ~8.5B base model for full-duplex audio. It claims about 120 ms
  theoretical latency on one GPU *(unverified)*. It is a base model, not an assistant.
- **Sesame CSM** ("Crossing the uncanny valley of voice", 2025): a *conversational speech model*, which is TTS
  conditioned on the conversation's audio and text history so that prosody fits the context. It is built from a
  Llama-style backbone plus an audio decoder over Mimi codes. **CSM-1B** is open. It is a TTS layer, not a full
  duplex brain, and is far too slow on CPU for real time.
- **OpenAI Realtime API**: a WebSocket/WebRTC session with a speech-to-speech model. Server events include
  `input_audio_buffer.speech_started` and `response.audio.delta`. Turn detection is `server_vad` (silence-based) or
  `semantic_vad` (a classifier with an `eagerness` setting). On interruption the client calls
  `conversation.item.truncate` with `audio_end_ms`, so the model's memory contains **only what the user actually
  heard**. Function calling works, and text transcripts arrive as a side channel.
- **Gemini Live API**: similar bidirectional streaming, native-audio models, server VAD, interruption handling,
  tool calls. **ElevenLabs Conversational AI / Agents**: a hosted cascade (their ASR + any LLM + Flash TTS) with
  their own turn-taking model. It is good at feeling duplex but is a cascade underneath.
- **LiveKit turn detector**: a small (~100M-class) transformer fine-tuned from SmolLM on transcripts. It looks at
  the *text* of the last turns and predicts end-of-utterance probability, and is used *together with* VAD: VAD says
  "silence", the model says "silence, but the sentence is not finished, so wait". It ships as ONNX and runs on CPU
  in tens of ms *(unverified numbers)*. Pipecat has an equivalent "smart-turn" audio model.

## 3. What is feasible on this PC

Machine: Ryzen 5 (6 cores), 14 GB RAM, no discrete GPU. Windows Application Control blocks unsigned native DLLs,
but Microsoft-signed `onnxruntime` loads (Piper already runs on it).

| Option | Feasible locally? | Notes |
|---|---|---|
| Moshi / Hertz-dev / SyncLLM / CSM | **No** | 7–8B models generating 12.5+ frames/s need a GPU. The PyTorch/CUDA wheels also bring unsigned DLLs. The Moshi Rust/candle CPU path is far from real time. |
| Silero VAD (ONNX, ~2 MB) | **Yes** | under 1 ms per 30 ms frame on one core |
| Text turn detector (LiveKit EOU model, ONNX) | **Probably** | runs through onnxruntime plus a tokenizer. Check that the `tokenizers` wheel's native module is allowed by App Control; if not, use a pure-Python BPE or fall back to heuristics |
| Local streaming ASR | **Partly** | Moonshine (tiny/base, ONNX) or Whisper-small int8 through onnxruntime are CPU-viable for short utterances. Parakeet-TDT-0.6B in ONNX is borderline. sherpa-onnx ships its own unsigned DLL, so it is probably blocked. Browser Web Speech remains the low-latency default. |
| Piper TTS | **Yes, in use** | faster than real time; first clause about 100–250 ms |
| Small local LLM (Qwen3-1.7B/4B in ONNX GenAI) | **Marginal** | 5–15 tok/s on CPU. Fine for a router or a filler, too slow as the main brain |
| WebRTC AEC | **Yes, in browser** | `getUserMedia({echoCancellation:true})` is already set in `apps/web/src/lib/audio.ts` |

**Cloud paths** (key in `.env`, audio leaves the machine):

- **OpenAI Realtime** (`gpt-4o-realtime` / `gpt-realtime` family): the closest thing to real duplex. Best fit is an
  optional "casual chat" mode under ADR 0001's existing clause. Tool calls must still go through ARIA's policy gate
  through a bridge, because the model must never execute tools itself.
- **Gemini Live**: same shape. Its free tier is useful for experiments.
- **ElevenLabs Agents**: buys excellent turn-taking and voice, but hands the orchestration to their platform, which
  conflicts with ARIA owning the turn graph. Better: keep using ElevenLabs *Flash TTS* inside the cascade.
- **Deepgram nova-3 streaming** (already a slot): gives low-latency partials, and Deepgram's newer turn-taking ASR
  ("Flux") emits end-of-turn events directly *(unverified product name/state)*.

**Bottom line.** True full-duplex cannot run locally. A cascade that *feels* duplex is very achievable: a
well-tuned cascade with the techniques below can reach a **~500–800 ms perceived response** (a first sound within
~300 ms through an opener) on this hardware plus a cloud LLM.

## 4. Prioritised techniques for a duplex feel in ARIA's cascade

Latency budget today (estimate, browser ASR + cloud LLM + Piper): endpoint ~500 ms (`endpointing.py` default) +
browser ASR final ~150–300 ms + LLM TTFT 300–900 ms + first clause tokens ~200 ms + Piper ~150 ms + network ≈
**1.3–2.0 s** to first audio. Gains below are rough estimates for this stack, not measurements. Validate each with
the existing client-measured first-audio telemetry.

### P1. Semantic turn detection (VAD + text end-of-utterance model)
- **Gain**: endpoint wait drops from a fixed 500 ms to ~150–250 ms when the sentence is complete, and false
  cut-offs drop on "um… let me think" pauses. **−250 to −400 ms median**, plus fewer interruptions.
- **How**: run Silero VAD and the LiveKit EOU ONNX model in a server-side perception worker
  (`aria/perception/turn_detector.py`, new). Feed it the running partial transcript from `asr.partial` (already sent
  by `voice.ts`). Decide `commit` when `p_eou > θ` **and** silence > `window_ms(hint)` scaled by (1 − p_eou). Keep
  `endpointing.hint_for()` as the prior (yes/no → aggressive, digits → patient) and `HARD_TIMEOUT_MS` as the
  backstop. With browser ASR only, run a JS heuristic first (trailing conjunctions/fillers such as "and", "so",
  "um", "the", or a dangling preposition extend the window; terminal punctuation or a question shape shortens it).
  It is cheap and gets maybe half the gain.

### P2. Speculative LLM prefill / generation on stable partials
- **Gain**: hides most of the LLM TTFT. **−300 to −700 ms** when the final transcript equals the partial (often
  >70% for short commands).
- **How**: `turn.py` already speculatively *retrieves* on partials (`prefetch`). Extend it: once the partial has
  been stable for ~250 ms and the turn detector's `p_eou` is above ~0.5, start `provider.stream()` with that text and
  buffer the deltas **without speaking**. On commit, if `normalise(final) == normalise(partial)`, release the
  buffer. Otherwise cancel and restart. Make the composed system prompt byte-stable (it already is, per
  `contract.py`) so prompt caching cuts TTFT anyway (Anthropic prompt caching or vLLM prefix cache). Cap speculative
  starts per turn (≤2) to bound cost. Never speculate tool *execution*, only text generation and read-only
  prefetch, so the policy gate is never bypassed.

### P3. Instant opener / filler audio for slow turns
- **Gain**: perceived latency for T2/tool turns drops to **~200–300 ms**, because silence is the thing users notice.
- **How**: `router.route()` already returns an `ack` for T2. Pre-synthesise a small bank of openers with Piper at
  startup ("Sure.", "Let me check.", "One sec — looking that up.", "Hmm, good question.") and cache them as WAV in
  `perception/tts.py`. Play one the moment the turn commits if the router says T2 or a tool is likely. Rotate them
  so they don't repeat, and **skip** the opener when the real first clause will arrive within ~400 ms (T0/T1 chat),
  or it sounds robotic. Have the LLM's first clause *continue* naturally ("The forecast…" rather than another "Sure").

### P4. First-clause-fast TTS (already partly done) and shorter first clauses
- **Gain**: **−100 to −300 ms**.
- **How**: `ClauseRail` and `chunker.ts` already split on clauses. Additionally (a) flush the *first* chunk at the
  first comma or em-dash or after ~6–8 words, and only use full clause boundaries after that; (b) prompt the voice
  persona (`IDENTITY_VOICE`) to "start with a short lead-in clause of a few words"; (c) keep the Piper voice warm
  (model loaded, one dummy synthesis at boot); (d) stream Piper's PCM in 100–200 ms frames instead of whole-clause
  WAVs, if `tts.py` can yield raw chunks.

### P5. Barge-in with heard-text truncation (already in place; harden it)
- **Gain**: correctness, not latency. The assistant must not "remember" saying what the user never heard.
- **How**: `voice.ts → bargeIn()` already calls `tts.cancel()`, which returns heard text (`heardPortion()` in
  `ttsQueue.ts` uses a time fraction), and `turn.interrupt(sess, heard_text)` exists. Harden it: (a) measure the
  heard portion from **actual playback position** (AudioContext `currentTime` against clause start offsets), not
  an estimate; (b) cancel the in-flight LLM stream server-side and discard pending tool proposals that are not yet
  approved; (c) store the assistant turn as `heard_text + " [interrupted]"` in working memory, as OpenAI Realtime
  does with `conversation.item.truncate(audio_end_ms)`; (d) ignore barge-ins shorter than ~250 ms of speech or that
  look like backchannels (P6), so a cough or "mm-hm" does not stop ARIA.

### P6. Backchannel handling (listening and producing)
- **Gain**: naturalness. ARIA stops getting derailed and sounds attentive.
- **How, listening**: while ARIA speaks, classify short user utterances ("yeah", "mm-hm", "right", "okay", "uh-huh")
  as **backchannels**: keep talking and don't open a turn. Anything else ("wait", "no", "stop", or a content word)
  is a barge-in. This is a small lexicon plus a duration check in `voice.ts onPartial`.
- **How, producing**: during long user turns (>4 s of speech with a pause of 300–600 ms where `p_eou` is low), ARIA
  may optionally play a very quiet "mm-hm". Use it sparingly or not at all; done badly it is creepy. Make it a
  Settings toggle, default off.

### P7. Echo cancellation and self-hearing protection
- **Gain**: enables barge-in in hands-free mode on laptop speakers, which today is guarded by the wake-phrase rule
  in `voice.ts`.
- **How**: (a) **route TTS playback through the same page's WebAudio graph** so Chrome's AEC has the far-end
  reference (AEC works best when the output is played by the same page); (b) during playback, raise the barge-in
  threshold (VAD energy plus ≥2 recognised words); (c) **text echo-gate**: drop partials whose text fuzzily matches
  the clause ARIA is currently saying (token overlap > 0.6), which catches residual echo the AEC missed; (d) with
  headphones detected or chosen in Settings, relax all of this.

### P8. Half-duplex fallbacks
- **Gain**: robustness when AEC is poor (speakers loud, no headset, Web Speech restarts).
- **How**: an explicit mode ladder: *full barge-in* (headset) → *barge-in on wake phrase only* (speakers, the current
  behaviour) → *push-to-talk* (noisy room). Choose it automatically by measuring echo during the first TTS playback
  (mic RMS correlation with output RMS in `audio.ts`), and show the mode on the orb.

### P9. Context-aware endpoint windows (already present; feed it more signals)
- `endpointing.hint_for()` uses the assistant's last reply. Add: a pending tier-2 confirmation means `yes_no` (150 ms);
  dictation intent ("take a note", "write an email saying…") means `open` (1.2 s) and the user must say "done" or
  pause 2 s.

### P10. Cloud realtime "chat mode" (optional, later)
- **Gain**: true duplex feel (~300 ms) for casual conversation.
- **How**: an `aria/perception/realtime_bridge.py` that opens an OpenAI Realtime or Gemini Live session for
  tool-less chit-chat, mirrors transcripts into the event stream (keeping memory and audit intact), and *hands off*
  to the cascade as soon as the router sees tool intent. This is exactly the escape hatch ADR 0001 left open. Cost
  is much higher per minute than the cascade, so keep it opt-in.

### Smaller wins
- Keep one warm HTTP/2 connection to the LLM provider (connection reuse saves 100–300 ms TLS on cold turns).
- Prefer a fast model for T1 voice turns (Haiku/Sonnet-class or `gpt-4o-mini`-class). TTFT matters more than IQ
  for chit-chat. Reserve Opus-class models for T2.
- Set `max_tokens` low for voice (≈150) and ask for one to three sentences (already in `IDENTITY_VOICE`).
- Log a per-turn latency waterfall (endpoint → final ASR → TTFT → first clause → first audio) in the existing span
  tree and set a release gate on p50/p90 first-audio.

## 5. Suggested build order
1. P5 hardening + P7 text echo-gate (correctness first; small).
2. P3 opener bank + P4 first-chunk flush (a day; large perceived gain).
3. P1 semantic turn detection (JS heuristic first, then ONNX EOU model server-side).
4. P2 speculative generation on stable partials.
5. P6 backchannel lexicon, P8 mode ladder.
6. P10 realtime chat mode behind a flag.
