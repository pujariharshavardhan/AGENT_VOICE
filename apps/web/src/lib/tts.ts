/**
 * Streaming TTS with two engines.
 *
 *  server  — POST /v1/tts per clause (neural voice), played through Web Audio:
 *            AudioBufferSource → AnalyserNode → destination. The analyser drives the
 *            orb's OUTPUT level for real. The next clause is synthesised while the
 *            current one plays (PrefetchQueue).
 *  browser — speechSynthesis with the best available voice; a synthetic envelope
 *            drives the output level (speechSynthesis exposes no audio node).
 *
 * "auto" prefers server and falls back to browser for a while after any server failure.
 * first-audio latency = first audible clause of the turn − end of user speech / submit.
 *
 * Reliability rules (see voice.ts for the speech policy):
 *  - cancel() is the one "silence everything" primitive: stops the playing source / utterance,
 *    aborts every pending /v1/tts fetch (including the clause being awaited), clears both queues
 *    and CLOSES every known turn so later tokens for it are never spoken. Returns heard text.
 *  - A closed turn (finished, dropped or cancelled) never accepts new clauses.
 *  - Clauses are deduped by turnId + clause index, and by normalised text within a turn
 *    (ack + identical first clause, llm.done re-sending tokens already spoken).
 */
import { ClauseChunker, SpeechFilter } from "./chunker";
import { OutputEnvelope } from "./audio";
import { API_BASE } from "./api";
import { BoundedSet, heardPortion, normalizeClause, pickBestVoice, PrefetchQueue, type QueuedClause } from "./ttsQueue";
import { outputLevel } from "../core/levels";
import { listDevices, onDeviceChange, resolveDevice, SinkRouter } from "./devices";
import { speakerFallbackNotice } from "./audioDevicesNotice";
import { useAudioPrefs } from "../store/audioPrefs";
import { currentSpeechLang, detectScriptLang } from "./speechLang";
import { voiceTrace } from "./voiceTrace";

export const ttsSupported = (): boolean =>
  typeof window !== "undefined" && ("speechSynthesis" in window || "AudioContext" in window);
export const browserTtsSupported = (): boolean => typeof window !== "undefined" && "speechSynthesis" in window;

export type TtsEngine = "auto" | "server" | "browser";

export interface TtsCallbacks {
  onSpeakingChange: (speaking: boolean) => void;
  onFirstAudio: (turnId: string, ms: number) => void;
  /** which engine actually produced the last audio */
  onEngine?: (engine: "server" | "browser") => void;
  /** anything queued, fetching or playing (wider than "speaking": includes synthesis of the first clause) */
  onActiveChange?: (active: boolean) => void;
}

interface TurnStream {
  turnId: string;
  chunker: ClauseChunker;
  /** shown Markdown → spoken prose (code blocks, tables and symbols are not read aloud) */
  filter: SpeechFilter;
  received: string;
  done: boolean;
  firstAudioReported: boolean;
  /** clause ordinal for turnId+index dedupe */
  index: number;
  /** normalised clause texts already queued for this turn */
  spoken: Set<string>;
}

interface Queued {
  turnId: string | null;
  text: string;
}

const SERVER_RETRY_MS = 60_000;

export class Tts {
  private envelope = new OutputEnvelope();
  private streams = new Map<string, TurnStream>();
  private turnStarts = new Map<string, number>();
  private pendingStart: number | null = null;
  /** clauses of `heardTurn` that played to the end */
  private heard: string[] = [];
  private heardTurn: string | null = null;
  private speaking = false;
  private activeFlag = false;
  /** bumps on every cancel so stale async work is ignored */
  private generation = 0;
  /** turns that may never queue audio again (finished, dropped, cancelled) */
  private closed = new BoundedSet<string>(500);
  /** turnId#clauseIndex keys already queued */
  private queuedKeys = new BoundedSet<string>(2000);

  /* browser engine */
  private bQueue: Queued[] = [];
  private bCurrent: { item: Queued; utt: SpeechSynthesisUtterance; charIndex: number } | null = null;
  private keepAlive: ReturnType<typeof setInterval> | null = null;

  /* server engine */
  private ctx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private sQueue: PrefetchQueue<AudioBuffer>;
  /** clause taken off the queue whose synthesis is being awaited */
  private sHead: QueuedClause<AudioBuffer> | null = null;
  private sCurrent: { text: string; turnId: string | null; source: AudioBufferSourceNode; startedAt: number; duration: number } | null = null;
  private sBusy = false;
  private serverDownUntil = 0;
  private levelRaf = 0;
  private levelBuf: Float32Array<ArrayBuffer> | null = null;

  enabled = true;
  engine: TtsEngine = "auto";
  voiceURI: string | null = null;
  serverVoice: string | null = null;
  rate = 1.0;

  constructor(private cb: TtsCallbacks) {
    this.sQueue = new PrefetchQueue<AudioBuffer>((text, signal, turnId) => this.synthesize(text, signal, turnId), 2);
    // follow Settings → Speaker (only once audio exists; the context is created lazily)
    useAudioPrefs.subscribe((s, prev) => {
      if (s.speakerDevice !== prev.speakerDevice && this.ctx) void this.applySink();
    });
    // saved speaker unplugged / plugged back in: drop to the default (with a toast) and return to it when it's back
    onDeviceChange(() => {
      if (this.ctx && this.sinkOverride === undefined && useAudioPrefs.getState().speakerDevice) void this.applySink();
    });
  }

  /* ---------- output device ---------- */

  private sink: SinkRouter | null = null;
  /** explicit override (live.ts / tests); undefined = follow the saved speaker preference */
  private sinkOverride: string | null | undefined = undefined;

  /** Node every sound (speech, chime, earcons) ends at; routed to the selected speaker. */
  private outNode(ctx: AudioContext): AudioNode {
    return this.sink?.output ?? ctx.destination;
  }

  /** Send AYRA's audio to this output device (null = system default). Feature-detected; never throws. */
  async setSinkId(id: string | null): Promise<boolean> {
    this.sinkOverride = id;
    if (!this.ctx) return true;
    return this.applySink();
  }

  private async applySink(): Promise<boolean> {
    if (!this.ctx || !this.sink) return false;
    let id: string | null;
    if (this.sinkOverride !== undefined) id = this.sinkOverride;
    else {
      const saved = useAudioPrefs.getState().speakerDevice;
      if (!saved) id = null;
      else {
        let outputs: { id: string; label: string }[] = [];
        try {
          outputs = (await listDevices({ prompt: false })).outputs;
        } catch {
          /* unverified */
        }
        const r = resolveDevice(saved, outputs);
        if (r.fallback) speakerFallbackNotice(saved.label);
        id = r.id;
      }
    }
    const ok = await this.sink.setSink(id);
    if (!ok && id && this.sinkOverride === undefined) speakerFallbackNotice(useAudioPrefs.getState().speakerDevice?.label ?? "");
    return ok;
  }

  get isSpeaking(): boolean {
    return this.speaking;
  }

  /** Anything queued, being synthesised or playing. Stop controls must use this, not isSpeaking. */
  get isActive(): boolean {
    return this.speaking || this.sBusy || this.sQueue.length > 0 || this.bCurrent !== null || this.bQueue.length > 0;
  }

  /** Turn whose audio is playing (or was last heard). */
  get currentTurnId(): string | null {
    return this.sCurrent?.turnId ?? this.bCurrent?.item.turnId ?? this.sHead?.turnId ?? this.heardTurn;
  }

  /** What AYRA is saying now and is about to say (echo guard). */
  get audibleTexts(): string[] {
    const out: string[] = [];
    if (this.sCurrent) out.push(this.sCurrent.text);
    if (this.bCurrent) out.push(this.bCurrent.item.text);
    if (this.sHead) out.push(this.sHead.text);
    out.push(...this.sQueue.texts.slice(0, 2), ...this.bQueue.slice(0, 2).map((q) => q.text));
    out.push(...this.heard.slice(-2));
    return out;
  }

  /** true when the server engine will be tried for the next clause */
  get usingServer(): boolean {
    if (this.engine === "browser") return false;
    if (typeof window === "undefined" || !("AudioContext" in window)) return false;
    return this.engine === "server" || Date.now() >= this.serverDownUntil;
  }

  isClosed(turnId: string): boolean {
    return this.closed.has(turnId);
  }

  markTurnStart(at: number = performance.now(), turnId?: string): void {
    if (turnId) this.turnStarts.set(turnId, at);
    else this.pendingStart = at;
  }

  bindTurn(turnId: string): void {
    if (this.pendingStart !== null && !this.turnStarts.has(turnId)) {
      this.turnStarts.set(turnId, this.pendingStart);
      this.pendingStart = null;
    }
  }

  /** Call from a user gesture so the AudioContext is allowed to start. */
  unlock(): void {
    if (!this.usingServer) return;
    const ctx = this.audio();
    if (ctx && ctx.state === "suspended") void ctx.resume().catch(() => undefined);
    this.sink?.kick();
  }

  /** Speak a whole utterance (ack, proactive, "speak again"). Returns false when skipped. */
  speakNow(text: string, turnId: string | null = null): boolean {
    const t = text.trim();
    if (!t) return false;
    if (turnId) {
      if (this.closed.has(turnId)) return false;
      const s = this.stream(turnId);
      const norm = normalizeClause(t);
      if (s.spoken.has(norm)) return false;
      s.spoken.add(norm);
    }
    return this.enqueue({ turnId, text: t });
  }

  /** Speak a sample immediately (Settings → Preview voice). */
  preview(text: string): void {
    this.cancel();
    this.enqueue({ turnId: null, text });
  }

  pushToken(turnId: string, delta: string): void {
    if (this.closed.has(turnId)) return;
    const s = this.stream(turnId);
    if (s.done) return;
    s.received += delta;
    for (const chunk of s.chunker.push(s.filter.push(delta))) this.clause(s, chunk);
  }

  finish(turnId: string, fullText: string): void {
    if (this.closed.has(turnId)) return;
    const s = this.stream(turnId);
    if (s.done) return;
    if (!s.received && fullText) {
      for (const c of s.chunker.push(s.filter.push(fullText))) this.clause(s, c);
    } else if (fullText.startsWith(s.received) && fullText.length > s.received.length) {
      for (const c of s.chunker.push(s.filter.push(fullText.slice(s.received.length)))) this.clause(s, c);
    }
    for (const c of s.chunker.push(s.filter.flush())) this.clause(s, c);
    for (const c of s.chunker.flush()) this.clause(s, c);
    s.done = true;
    this.closed.add(turnId);
  }

  /** Never speak this turn again: remove its queued clauses, abort their fetches, stop it if playing. */
  dropTurn(turnId: string): void {
    this.closed.add(turnId);
    const s = this.streams.get(turnId);
    if (s) s.done = true;
    this.bQueue = this.bQueue.filter((q) => q.turnId !== turnId);
    this.sQueue.dropTurn(turnId);
    if (this.sHead?.turnId === turnId) this.sHead.controller.abort(); // playNextServer moves on
    if (this.sCurrent?.turnId === turnId) {
      const src = this.sCurrent.source;
      src.onended = null;
      this.sCurrent = null;
      try {
        src.stop();
      } catch {
        /* already stopped */
      }
      void this.playNextServer();
    }
    if (this.bCurrent?.item.turnId === turnId) {
      const u = this.bCurrent.utt;
      u.onend = null;
      u.onerror = null;
      u.onboundary = null;
      this.bCurrent = null;
      if (browserTtsSupported()) window.speechSynthesis.cancel();
      this.nextBrowser();
    }
    this.notifyActive();
  }

  /** Silence everything now: stop audio, abort fetches, clear queues, close every turn. Returns heard text. */
  cancel(): string {
    this.generation++;
    if (this.pausedFlag) {
      // stopped while paused: un-freeze the audio device so the next answer is audible
      this.pausedFlag = false;
      try {
        void this.ctx?.resume();
        if (browserTtsSupported()) window.speechSynthesis.resume();
      } catch {
        /* best effort */
      }
    }
    let partial = "";
    let partialTurn: string | null = null;
    if (this.sCurrent && this.ctx) {
      const frac = (this.ctx.currentTime - this.sCurrent.startedAt) / Math.max(0.01, this.sCurrent.duration);
      partial = heardPortion(this.sCurrent.text, frac);
      partialTurn = this.sCurrent.turnId;
    }
    if (this.sCurrent) {
      const src = this.sCurrent.source;
      src.onended = null;
      try {
        src.stop();
      } catch {
        /* already stopped */
      }
      this.sCurrent = null;
    }
    if (this.bCurrent) {
      partial = this.bCurrent.item.text.slice(0, this.bCurrent.charIndex).trim();
      // cut at a word boundary: charIndex is the start of the word being spoken
      partialTurn = this.bCurrent.item.turnId;
      const u = this.bCurrent.utt;
      u.onstart = null;
      u.onend = null;
      u.onerror = null;
      u.onboundary = null;
      this.bCurrent = null;
    }
    const sameTurn = partialTurn === null || partialTurn === this.heardTurn;
    const heard = [...(sameTurn ? this.heard : []), partial].filter(Boolean).join(" ");
    if (this.sHead) {
      this.sHead.controller.abort();
      this.sHead = null;
    }
    this.sQueue.clear();
    this.sBusy = false;
    this.bQueue = [];
    for (const s of this.streams.values()) {
      s.done = true;
      this.closed.add(s.turnId);
    }
    if (browserTtsSupported()) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        /* ignore */
      }
    }
    if (this.keepAlive) clearInterval(this.keepAlive);
    this.keepAlive = null;
    this.stopLevel();
    this.envelope.stop();
    this.heard = [];
    this.heardTurn = null;
    this.setSpeaking(false);
    this.notifyActive();
    return heard;
  }

  /** Short two-tone chime (timers / reminders). */
  chime(): void {
    if (!this.enabled) return;
    const ctx = this.audio();
    if (!ctx) return;
    try {
      const t0 = ctx.currentTime;
      for (const [i, f] of [880, 1320].entries()) {
        const o = ctx.createOscillator();
        const g = ctx.createGain();
        o.frequency.value = f;
        g.gain.setValueAtTime(0.0001, t0 + i * 0.18);
        g.gain.exponentialRampToValueAtTime(0.2, t0 + i * 0.18 + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + i * 0.18 + 0.3);
        o.connect(g).connect(this.outNode(ctx));
        o.start(t0 + i * 0.18);
        o.stop(t0 + i * 0.18 + 0.32);
      }
    } catch {
      /* chime is best effort */
    }
  }

  /* ---------- duplex controls: pause / resume / volume / earcons ---------- */

  private pausedFlag = false;

  get isPaused(): boolean {
    return this.pausedFlag;
  }

  /** "Wait" / "pause": freeze AYRA mid-sentence (resumable with "continue"). */
  pause(): boolean {
    if (!this.isActive || this.pausedFlag) return false;
    this.pausedFlag = true;
    try {
      if (this.usingServer) void this.ctx?.suspend();
      else if (browserTtsSupported()) window.speechSynthesis.pause();
    } catch {
      /* best effort */
    }
    this.setSpeaking(false);
    return true;
  }

  /** "Continue" / "go on": carry on from exactly where it paused. */
  resume(): boolean {
    if (!this.pausedFlag) return false;
    this.pausedFlag = false;
    try {
      if (this.usingServer) void this.ctx?.resume();
      else if (browserTtsSupported()) window.speechSynthesis.resume();
    } catch {
      /* best effort */
    }
    if (this.isActive) this.setSpeaking(true);
    return true;
  }

  private masterGain: GainNode | null = null;
  private volumeLevel = 1;

  get volume(): number {
    return this.volumeLevel;
  }

  /** "Louder" / "quieter" (0.2–1.6, relative to the system volume). */
  setVolume(v: number): void {
    this.volumeLevel = Math.max(0.2, Math.min(1.6, v));
    const ctx = this.audio();
    if (ctx && this.masterGain) this.masterGain.gain.setTargetAtTime(this.volumeLevel, ctx.currentTime, 0.05);
  }

  /**
   * Tiny interface sounds for a voice conversation: "heard" (your turn was captured and sent), "resume", "error".
   * Soft and short so they inform without interrupting.
   */
  earcon(kind: "heard" | "resume" | "error"): void {
    if (!this.enabled) return;
    const ctx = this.audio();
    if (!ctx || ctx.state !== "running") return;
    const notes = kind === "heard" ? [[660, 0], [990, 0.07]] : kind === "resume" ? [[740, 0]] : [[330, 0], [247, 0.1]];
    try {
      const t0 = ctx.currentTime + 0.01;
      for (const [f, dt] of notes) {
        const o = ctx.createOscillator();
        const g = ctx.createGain();
        o.type = "sine";
        o.frequency.value = f!;
        g.gain.setValueAtTime(0.0001, t0 + dt!);
        g.gain.exponentialRampToValueAtTime(0.06, t0 + dt! + 0.012);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + dt! + 0.12);
        o.connect(g).connect(this.outNode(ctx));
        o.start(t0 + dt!);
        o.stop(t0 + dt! + 0.14);
      }
    } catch {
      /* best effort */
    }
  }

  /* ---------- internals ---------- */

  private stream(turnId: string): TurnStream {
    let s = this.streams.get(turnId);
    if (!s) {
      this.bindTurn(turnId);
      s = { turnId, chunker: new ClauseChunker(), filter: new SpeechFilter(), received: "", done: false, firstAudioReported: false, index: 0, spoken: new Set() };
      this.streams.set(turnId, s);
      if (this.streams.size > 20) this.streams.delete(this.streams.keys().next().value as string);
    }
    return s;
  }

  /** One streamed clause: deduped by turnId+index and by normalised text within the turn. */
  private clause(s: TurnStream, text: string) {
    const key = `${s.turnId}#${s.index++}`;
    if (this.queuedKeys.has(key)) return;
    this.queuedKeys.add(key);
    const norm = normalizeClause(text);
    if (!norm || s.spoken.has(norm)) return;
    s.spoken.add(norm);
    this.enqueue({ turnId: s.turnId, text });
  }

  private enqueue(item: Queued): boolean {
    if (!this.enabled) return false;
    if (this.usingServer) {
      this.sQueue.push(item.text, item.turnId);
      if (!this.sBusy) void this.playNextServer();
      this.notifyActive();
      return true;
    }
    if (!browserTtsSupported()) return false;
    this.bQueue.push(item);
    if (!this.bCurrent) this.nextBrowser();
    this.notifyActive();
    return true;
  }

  private duckGain: GainNode | null = null;
  private ducked = false;

  /** Lower AYRA's voice while the user talks over it (restored when they stop, or on the next clause). */
  duck(on: boolean): void {
    if (on === this.ducked || !this.duckGain || !this.ctx) return;
    this.ducked = on;
    const g = this.duckGain.gain;
    const t = this.ctx.currentTime;
    g.cancelScheduledValues(t);
    g.setValueAtTime(g.value, t);
    g.linearRampToValueAtTime(on ? 0.22 : 1, t + (on ? 0.06 : 0.25));
  }

  get isDucked(): boolean {
    return this.ducked;
  }

  private audio(): AudioContext | null {
    if (this.ctx) return this.ctx;
    try {
      const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      this.ctx = new Ctx();
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 1024;
      this.analyser.smoothingTimeConstant = 0.3;
      this.duckGain = this.ctx.createGain();      // source → duck → analyser → volume → speakers
      this.duckGain.connect(this.analyser);
      this.masterGain = this.ctx.createGain();
      this.masterGain.gain.value = this.volumeLevel;
      this.analyser.connect(this.masterGain);
      try {
        this.sink = new SinkRouter(this.ctx);
      } catch {
        this.sink = null;
      }
      this.masterGain.connect(this.outNode(this.ctx));
      if (this.sink && (this.sinkOverride != null || useAudioPrefs.getState().speakerDevice)) void this.applySink();
      this.levelBuf = new Float32Array(new ArrayBuffer(this.analyser.fftSize * 4));
    } catch {
      this.ctx = null;
    }
    return this.ctx;
  }

  private async synthesize(text: string, signal: AbortSignal, turnId?: string | null): Promise<AudioBuffer> {
    const ctx = this.audio();
    if (!ctx) throw new Error("Web Audio unavailable");
    const lang = currentSpeechLang();     // the server keeps the same voice and speaks this language
    if (turnId) voiceTrace.mark("ttsRequest", turnId);
    const res = await fetch(`${API_BASE}/v1/tts`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, ...(this.serverVoice ? { voice: this.serverVoice } : {}), rate: this.rate, ...(lang ? { lang } : {}) }),
      signal,
    });
    if (!res.ok) throw new Error(`tts ${res.status}`);
    const bytes = await res.arrayBuffer();
    if (turnId) voiceTrace.mark("ttsBytes", turnId);
    if (signal.aborted) throw new DOMException("aborted", "AbortError");
    return await ctx.decodeAudioData(bytes);
  }

  private async playNextServer(): Promise<void> {
    const gen = this.generation;
    const head = this.sQueue.shift();
    if (!head) {
      this.sBusy = false;
      this.sHead = null;
      this.sCurrent = null;
      this.stopLevel();
      this.setSpeaking(false);
      this.settleHeard();
      this.notifyActive();
      return;
    }
    this.sBusy = true;
    this.sHead = head;
    let buf: AudioBuffer;
    try {
      buf = await head.data!;
    } catch (err) {
      if (gen !== this.generation) return;
      if (this.sHead === head) this.sHead = null;
      if ((err as Error).name === "AbortError" || head.controller.signal.aborted) {
        // this clause was dropped (turn dropped) — carry on with the rest
        void this.playNextServer();
        return;
      }
      // Server voice failed: fall back to the browser for this clause and the rest of the queue.
      this.serverDownUntil = Date.now() + SERVER_RETRY_MS;
      const rest = this.sQueue.texts;
      this.sQueue.clear();
      this.sBusy = false;
      this.enqueue({ turnId: head.turnId, text: head.text });
      for (const t of rest) this.enqueue({ turnId: head.turnId, text: t });
      return;
    }
    if (gen !== this.generation) return;
    if (this.sHead === head) this.sHead = null;
    if (head.controller.signal.aborted) {
      void this.playNextServer();
      return;
    }
    const ctx = this.ctx!;
    if (ctx.state === "suspended") {
      await ctx.resume().catch(() => undefined);
      if (gen !== this.generation) return; // stopped while resuming
      if (head.controller.signal.aborted) {
        void this.playNextServer();
        return;
      }
    }
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.duckGain ?? this.analyser!);
    const entry = { text: head.text, turnId: head.turnId, source: src, startedAt: ctx.currentTime, duration: buf.duration };
    this.sCurrent = entry;
    this.beginHeard(head.turnId);
    src.onended = () => {
      if (this.sCurrent !== entry) return;
      this.heard.push(entry.text);
      if (this.heard.length > 30) this.heard.shift();
      void this.playNextServer();
    };
    src.start();
    this.sink?.kick();
    entry.startedAt = ctx.currentTime;
    this.startLevel();
    this.setSpeaking(true);
    this.cb.onEngine?.("server");
    if (head.turnId) this.reportFirstAudio(head.turnId);
  }

  private beginHeard(turnId: string | null) {
    if (turnId !== this.heardTurn) {
      this.heard = [];
      this.heardTurn = turnId;
    }
  }

  /** Queue drained: forget heard text once its turn has finished streaming. */
  private settleHeard() {
    const t = this.heardTurn;
    if (t === null || this.streams.get(t)?.done !== false) {
      this.heard = [];
      this.heardTurn = null;
    }
  }

  private startLevel() {
    if (this.levelRaf) return;
    if (typeof requestAnimationFrame === "undefined") return;
    const tick = () => {
      this.levelRaf = requestAnimationFrame(tick);
      if (!this.analyser || !this.levelBuf) return;
      this.analyser.getFloatTimeDomainData(this.levelBuf);
      let sum = 0;
      for (let i = 0; i < this.levelBuf.length; i++) sum += this.levelBuf[i]! * this.levelBuf[i]!;
      const rms = Math.sqrt(sum / this.levelBuf.length);
      const norm = Math.min(1, Math.max(0, (Math.log10(rms + 1e-4) + 2.6) / 2));
      const prev = outputLevel.current;
      outputLevel.current = norm > prev ? prev + (norm - prev) * 0.6 : prev + (norm - prev) * 0.2;
    };
    tick();
  }

  private stopLevel() {
    if (typeof cancelAnimationFrame !== "undefined") cancelAnimationFrame(this.levelRaf);
    this.levelRaf = 0;
    outputLevel.current = 0;
  }

  private nextBrowser() {
    const item = this.bQueue.shift();
    if (!item) {
      this.bCurrent = null;
      this.envelope.pause();
      this.setSpeaking(false);
      this.settleHeard();
      this.notifyActive();
      return;
    }
    const utt = new SpeechSynthesisUtterance(item.text);
    const scriptLang = detectScriptLang(item.text).lang;
    const pinned = currentSpeechLang();
    const textLang = scriptLang && scriptLang !== "en" ? scriptLang : undefined;
    // text clearly in another script (Tamil reply while Hindi is pinned) is read by a voice for that script
    const fam = (t: string) => ((b) => (b === "mr" || b === "ne" ? "hi" : b))(t.split(/[-_]/)[0]!.toLowerCase());
    const lang = textLang && (!pinned || fam(pinned) !== fam(textLang)) ? textLang : (pinned ?? undefined);
    const all = window.speechSynthesis.getVoices();
    // the chosen voice is skipped only for text in a script it can't read (an English voice and a Hindi reply)
    const chosen = this.voiceURI ? all.find((x) => x.voiceURI === this.voiceURI) : undefined;
    const keepChosen = !textLang || (!!chosen && fam(chosen.lang) === fam(textLang));
    const voice = pickBestVoice(all, keepChosen ? this.voiceURI : null, lang ?? undefined);
    if (voice) {
      utt.voice = voice;
      utt.lang = voice.lang;
    }
    if (lang) utt.lang = lang;
    utt.rate = this.rate;
    const entry = { item, utt, charIndex: 0 };
    this.bCurrent = entry;
    this.beginHeard(item.turnId);
    utt.onstart = () => {
      if (this.bCurrent !== entry) return;
      this.envelope.start();
      this.setSpeaking(true);
      this.cb.onEngine?.("browser");
      if (item.turnId) this.reportFirstAudio(item.turnId);
    };
    utt.onboundary = (e) => {
      if (this.bCurrent !== entry) return;
      entry.charIndex = e.charIndex;
      this.envelope.boundary();
    };
    const done = () => {
      if (this.bCurrent !== entry) return;
      this.heard.push(item.text);
      if (this.heard.length > 30) this.heard.shift();
      this.nextBrowser();
    };
    utt.onend = done;
    utt.onerror = done;
    window.speechSynthesis.speak(utt);
    this.ensureKeepAlive();
  }

  private reportFirstAudio(turnId: string) {
    const s = this.streams.get(turnId) ?? this.stream(turnId);
    if (s.firstAudioReported) return;
    s.firstAudioReported = true;
    const start = this.turnStarts.get(turnId);
    if (start === undefined) return;
    this.turnStarts.delete(turnId);
    this.cb.onFirstAudio(turnId, Math.max(0, Math.round(performance.now() - start)));
  }

  private setSpeaking(v: boolean) {
    if (this.speaking === v) return;
    this.speaking = v;
    this.cb.onSpeakingChange(v);
  }

  private notifyActive() {
    const a = this.isActive;
    if (a === this.activeFlag) return;
    this.activeFlag = a;
    this.cb.onActiveChange?.(a);
  }

  /** Chromium stops long speechSynthesis queues after ~15 s unless nudged. */
  private ensureKeepAlive() {
    if (this.keepAlive) return;
    this.keepAlive = setInterval(() => {
      if (!this.bCurrent) {
        if (this.keepAlive) clearInterval(this.keepAlive);
        this.keepAlive = null;
        return;
      }
      if (window.speechSynthesis.speaking && !window.speechSynthesis.paused) {
        window.speechSynthesis.pause();
        window.speechSynthesis.resume();
      }
    }, 10_000);
  }
}
