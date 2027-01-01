/**
 * Voice controller — glues browser perception (ASR, mic meter, TTS) to the session.
 * Singleton; React components call its methods and read state from the UI store.
 *
 * Speech policy (see speechAllowed in ttsQueue.ts): audio plays only when voice mode is open,
 * the turn was started by voice, or "Read answers aloud" is on for typed turns. The decision is
 * made once per turn and memoised. Text always reaches the transcript; only audio is gated.
 *
 * Stopping: stopAll() is the single path for End call / closing voice mode (any route) / Esc /
 * Stop buttons / barge-in. It silences audio, aborts pending synthesis, closes every in-flight turn
 * (later tokens for it are never spoken), and interrupts the server when a spoken user turn was live.
 */
import { create } from "zustand";
import { Asr, asrSupported, stripWakePhrase } from "./asr";
import { MicMeter } from "./audio";
import { browserTtsSupported, Tts, ttsSupported } from "./tts";
import { isLikelyEcho, speechAllowed, type TurnOrigin } from "./ttsQueue";
import { api, ApiError, transcribe } from "./api";
import { connection } from "./connection";
import { dispatch, useSession } from "../store/session";
import { setUi, useUi } from "../store/ui";
import { inFlightToolCount, type Attachment } from "../store/sessionReducer";
import { inputLevel, toolCount, vad, vadResetUtterance, vadStats } from "../core/levels";
import { cleanTranscript, estimateTone, holdMs, isNoise, splitSubmitCue, TurnTaker, type Tone } from "./turnTaking";
import { isBackchannel, isCameraRequest, parseVoiceCommand } from "./voiceCommands";
import { markdownToPlain } from "./markdown";
import { liveAvailable, liveVoice } from "./live";
import { postLatency, voiceTrace } from "./voiceTrace";
import { EchoGuardRunner, peekAnalyser } from "./echoGuard";

/** without echo cancellation: how long after AYRA stops the acoustic echo guard still vets what the mic hears */
const ECHO_GUARD_TAIL_MS = 1500;

/** Base silence (ms since the last word heard, live) that ends a spoken turn; unfinished sentences get more. */
const PATIENCE_MS = { quick: 450, normal: 700, patient: 1400 } as const;
/** Talking again within this long after a turn was sent (before AYRA answers aloud) = the same sentence, continued. */
const CONTINUATION_MS = 1600;
/** Duplex: sustained voice over AYRA before it yields the floor; quiet before deciding / resuming. */
const YIELD_AFTER_MS = 250;
const YIELD_DECIDE_MS = 450;
const YIELD_RESUME_MS = 1100;
type VoiceIntent = "stop" | "pause" | "resume" | "repeat" | "slower" | "faster" | "louder" | "quieter" | "end_call"
  | "backchannel" | "new_request" | "noise";
import type { SessionEvent } from "../contracts/events";

let localIdCounter = 0;
const PARTIAL_THROTTLE_MS = 120;
export const FOLLOW_UP_MS = 6000;
/** how long after AYRA stops talking a matching transcript still counts as echo */
// the recogniser often delivers its final words 1–3 s after the sound: keep the echo guard up that long
const ECHO_TAIL_MS = 4000;
/** talk-over only counts when the mic is this far above AYRA's own echo through the speakers (double-talk) */
const DOUBLE_TALK_MARGIN = 0.12;
/** after AYRA starts a song/video, it waits for "Hey AYRA" (so the music isn't taken for the user) this long */
const MEDIA_GUARD_MS = 10 * 60_000;
/** a submission waiting for its turn.start is forgotten after this */
const AWAIT_TTL_MS = 60_000;
const READ_ALOUD_KEY = "aria.voice.readAloudTyped.v1";
export const MIC_DENIED_MESSAGE = "Microphone access is blocked. Allow the microphone for this site in your browser settings, or type your message instead.";

function readFlag(key: string): string | null {
  try {
    return globalThis.localStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

/** Voice-owned UI state (kept out of the shared UI store). */
export interface VoiceState {
  /** audio queued, synthesising or playing — drives Stop controls */
  outputActive: boolean;
  /** "Read answers aloud" for typed messages (default off) */
  readAloudTyped: boolean;
  /** microphone permission was denied — show typing fallback */
  micDenied: boolean;
  /** listening is paused (tab hidden, or AYRA speaking without echo cancellation) */
  listeningPaused: boolean;
  /** AYRA's answer is paused mid-sentence ("wait") — "continue" resumes it */
  paused: boolean;
  /** media AYRA started is playing: only "Hey AYRA …" is taken as speech, so the music/video isn't heard as the user */
  mediaGuard: boolean;
  /** which voice engine runs the call: "live" = full-duplex speech model + AYRA backend; "classic" = browser ASR + TTS */
  engine: "live" | "classic" | null;
  /** live engine captions */
  liveUser: string;
  liveAgent: string;
  /** the backend brain is working on this request (live engine) */
  liveThinking: string | null;
}
export const useVoice = create<VoiceState>(() => ({
  outputActive: false,
  readAloudTyped: readFlag(READ_ALOUD_KEY) === "1",
  micDenied: false,
  listeningPaused: false,
  paused: false,
  mediaGuard: false,
  engine: null,
  liveUser: "",
  liveAgent: "",
  liveThinking: null,
}));

interface Awaiting {
  text: string;
  modality: "voice" | "text";
  /** stopEpoch at submit time: a stop after this drops the turn's audio */
  epoch: number;
  at: number;
}

type StopReason = "stop" | "end" | "bargein";

class VoiceController {
  private mic = new MicMeter();
  private tts: Tts;
  private asr: Asr;
  private lastPartialSent = 0;
  private initialised = false;

  /* speech policy bookkeeping */
  private origins = new Map<string, TurnOrigin>();
  private decisions = new Map<string, boolean>();
  private openTurns = new Set<string>();
  private awaiting: Awaiting[] = [];
  private stopEpoch = 0;
  private voiceRestore: { handsFree: boolean } | null = null;
  /** last stop (diagnostics / dev hook) */
  lastStop: { reason: StopReason; at: number } | null = null;

  /* echo safety */
  private echoCancellation = false;
  private echoPaused = false;
  private lastAudibleAt = 0;
  private lastAudible: string[] = [];
  private hiddenPaused = false;
  /** acoustic echo guard: AYRA's output vs the mic, band by band (see echoGuard.ts) */
  private echoGuard = new EchoGuardRunner(
    () => peekAnalyser(this.tts),
    () => peekAnalyser(this.mic),
    () => vad.active,
  );
  private echoGuardStop: ReturnType<typeof setTimeout> | null = null;

  constructor() {
    this.tts = new Tts({
      onSpeakingChange: (speaking) => {
        this.snapshotAudible();
        setUi({ ttsSpeaking: speaking });
        // after AYRA finishes, allow a short follow-up without the wake word
        if (!speaking && useUi.getState().handsFree) {
          this.asr.armFollowUp(FOLLOW_UP_MS);
          setUi({ followUpUntil: Date.now() + FOLLOW_UP_MS });
        }
      },
      onActiveChange: (active) => this.onOutputActive(active),
      onEngine: (engine) => {
        if (useUi.getState().activeTtsEngine !== engine) setUi({ activeTtsEngine: engine });
      },
      onFirstAudio: (turnId, ms) => {
        dispatch({ t: "local/firstAudio", turnId, ms });
        setUi({ lastFirstAudioMs: ms });
        // per-stage trace rides along in the same metric message, and is stored for the Diagnostics waterfall
        voiceTrace.mark("playbackStart", turnId);
        const traced = voiceTrace.finish(turnId);
        const metric = { t: "metric" as const, turnId, firstAudioMs: ms, ...(traced ? { marks: traced.summary.at, stages: traced.summary.segments } : {}) };
        connection.send(metric);
        if (traced) postLatency(turnId, traced.marks);
      },
    });
    this.asr = new Asr({
      onSpeechStart: () => this.onUserSpeechStart(),
      onPartial: (text) => this.onPartial(text),
      onFinal: (text, endAt, confidence) => this.onAsrFinal(text, endAt, confidence),
      onError: (message, permission) => {
        if (permission) this.onMicDenied();
        else setUi({ micError: message });
      },
      onActiveChange: (active, requested) => {
        if (!active) setUi({ userSpeaking: false });
        // the browser ended hands-free capture on its own (permission, repeated errors): reflect it
        if (!active && requested === false && useUi.getState().handsFree && !useUi.getState().muted) setUi({ handsFree: false });
      },
      canRestart: () => this.listeningAllowed(),
      stopWithoutWake: () => this.tts.isActive,
      server: {
        usable: () => this.useServerStt,
        stream: () => this.mic.mediaStream,
        transcribe: async (wav) => {
          setUi({ transcribing: true });
          try {
            return ((await transcribe(wav, navigator.language || undefined)).text ?? "").trim();
          } finally {
            setUi({ transcribing: false });
          }
        },
        failed: () => this.serverSttFailed(),
      },
    });
    this.turns = new TurnTaker(
      {
        onCommit: (text, endAt, startedAt) => this.onVoiceCommit(text, endAt, startedAt),
        onPending: (text) => dispatch({ t: "local/partial", text: text || null }),
        onStopCommand: () => this.onStopCommand(),
      },
      {
        mode: "auto", patienceMs: PATIENCE_MS.normal, voiceActive: () => vad.active,
        // a language model decides whether a pause ends the turn ("could you please…" waits; "play Believer" goes)
        // duplex front model (fast): decides end of turn AND the short line to say at once while the backend works
        judge: (text) => api.voiceTurn(text, this.lastReplyText() || undefined).then((r) => {
          if (r.complete && r.bridge) this.rememberBridge(text, r.bridge);
          return r.complete;
        }, () => null),
      },
    );
  }

  private turns: TurnTaker;
  /** front-model bridges ("Sure, writing that now.") by the exact text they were judged for */
  private bridges = new Map<string, string>();

  private rememberBridge(text: string, bridge: string) {
    this.bridges.set(text.trim(), bridge);
    if (this.bridges.size > 20) this.bridges.delete(this.bridges.keys().next().value!);
  }

  /** The end of AYRA's last answer — context for "is that a complete reply?" ("Which song?" → "Believer"). */
  private lastReplyText(max = 240): string {
    const st = useSession.getState();
    for (let i = st.turnOrder.length - 1; i >= 0; i--) {
      const t = st.turns[st.turnOrder[i]!];
      if (t?.answer) return markdownToPlain(t.answer).slice(-max);
    }
    return "";
  }

  init(): void {
    if (this.initialised) return;
    this.initialised = true;
    setUi({ asrSupported: asrSupported(), ttsSupported: ttsSupported() });
    if (browserTtsSupported()) {
      // voices load asynchronously in Chromium
      window.speechSynthesis.getVoices();
    }
    const syncPrefs = () => {
      const u = useUi.getState();
      this.tts.enabled = u.speakReplies;
      this.tts.voiceURI = u.voiceURI;
      this.tts.rate = u.speechRate;
      this.tts.engine = u.ttsEngine;
      this.tts.serverVoice = u.serverVoice;
      // voice mode is always listening without a wake word (the stored preference is left untouched)
      this.asr.requireWake = (u.requireWakePhrase && !u.voiceMode) || useVoice.getState().mediaGuard;
      this.turns.opts.mode = u.voiceSubmit;
      this.turns.opts.patienceMs = PATIENCE_MS[u.voicePatience] ?? PATIENCE_MS.normal;
    };
    syncPrefs();
    useUi.subscribe((s, prev) => {
      syncPrefs();
      if (s.voiceMode !== prev.voiceMode) {
        if (s.voiceMode) this.enterVoiceMode(prev);
        else this.exitVoiceMode();
      }
      if (prev.speakReplies && !s.speakReplies) this.stopAll("stop");
    });

    // tool-call count → orb markers (a ref, not React state)
    useSession.subscribe((s) => {
      toolCount.current = inFlightToolCount(s);
    });

    connection.onEvent((e, { replay }) => this.handleEvent(e, replay));

    if (typeof document !== "undefined") document.addEventListener("visibilitychange", () => this.onVisibility());
    if (typeof window !== "undefined") {
      window.addEventListener("pagehide", () => {
        this.stopAll("end");
        this.releaseMic();
      });
      window.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        const u = useUi.getState();
        const dialogOpen = u.paletteOpen || u.helpOpen || u.historyOpen || !!u.openTaskId || u.notificationsOpen || u.menuOpen || u.screen === "settings";
        if (dialogOpen && !u.voiceMode) return;
        // isActive (not ttsSpeaking): also catches the first clause while it is still being synthesised
        if (this.tts.isActive) this.stopSpeaking();
      });
      if (import.meta.env?.DEV) {
        // Dev hook for headless checks: inject server events straight into the voice pipeline.
        (window as unknown as { __ariaVoice: unknown }).__ariaVoice = {
          inject: (e: SessionEvent, replay = false) => this.handleEvent(e, replay),
          stop: () => this.stopSpeaking(),
          state: () => ({ active: this.tts.isActive, speaking: this.tts.isSpeaking, openTurns: [...this.openTurns], stopEpoch: this.stopEpoch }),
        };
      }
    }
  }

  /* ---------- server events → speech ---------- */

  /** @internal exported for tests via `voice` */
  /* ---------- media guard: music/video AYRA started must not be heard as the user ---------- */
  private mediaCalls = new Set<string>();
  private mediaTimer: ReturnType<typeof setTimeout> | null = null;

  private startMediaGuard() {
    if (this.mediaTimer) clearTimeout(this.mediaTimer);
    this.mediaTimer = setTimeout(() => this.clearMediaGuard(), MEDIA_GUARD_MS);
    useVoice.setState({ mediaGuard: true });
    this.asr.requireWake = true;
    this.turns.reset();
    dispatch({ t: "local/partial", text: null });
  }

  /** "Listen now" (or the guard timing out): back to normal always-on listening. */
  clearMediaGuard(): void {
    if (this.mediaTimer) clearTimeout(this.mediaTimer);
    this.mediaTimer = null;
    if (!useVoice.getState().mediaGuard) return;
    useVoice.setState({ mediaGuard: false });
    const u = useUi.getState();
    this.asr.requireWake = u.requireWakePhrase && !u.voiceMode;
  }

  handleEvent(e: SessionEvent, replay: boolean): void {
    if (!replay && e.t === "tool.start" && e.tool === "media.youtube" && (e.args as { play?: boolean }).play !== false)
      this.mediaCalls.add(e.callId);
    if (!replay && e.t === "tool.end" && this.mediaCalls.delete(e.callId) && e.ok) this.startMediaGuard();
    switch (e.t) {
      case "state":
        if (useUi.getState().speakingSuppressed) setUi({ speakingSuppressed: false });
        break;
      case "turn.start":
        this.tts.bindTurn(e.turnId);
        setUi({ suggestionsDismissed: true });
        if (replay) {
          if (!this.origins.has(e.turnId)) this.remember(this.origins, e.turnId, "replay");
          break;
        }
        this.openTurns.add(e.turnId);
        if (!this.origins.has(e.turnId)) {
          const entry = this.takeAwaiting(e.text);
          if (entry) {
            this.remember(this.origins, e.turnId, entry.modality);
            if (entry.modality === "voice") voiceTrace.bind(e.turnId);
            if (entry.epoch !== this.stopEpoch) this.tts.dropTurn(e.turnId); // submitted before a Stop/End
          } else {
            // a turn this client did not submit (another tab / device)
            this.remember(this.origins, e.turnId, e.modality === "text" ? "text" : "aria");
          }
        }
        break;
    }
    if (replay) return; // never speak history
    if (e.t === "artifact" && e.artifact?.id) setUi({ canvasId: e.artifact.id, canvasVersion: null });
    switch (e.t) {
      case "ack":
        if (this.maySpeak(e.turnId)) this.tts.speakNow(e.text, e.turnId);
        this.traceQueued(e.turnId);
        break;
      case "llm.token":
        voiceTrace.mark("firstToken", e.turnId);
        if (this.maySpeak(e.turnId)) this.tts.pushToken(e.turnId, e.delta);
        this.traceQueued(e.turnId);
        break;
      case "llm.done":
        if (this.maySpeak(e.turnId)) this.tts.finish(e.turnId, e.text);
        this.traceQueued(e.turnId);
        break;
      case "turn.end":
        this.openTurns.delete(e.turnId);
        if (e.interrupted) this.tts.dropTurn(e.turnId);
        // suggestions may return once the exchange has settled
        setTimeout(() => {
          const u = useUi.getState();
          if (!u.userSpeaking && !u.ttsSpeaking) setUi({ suggestionsDismissed: false });
        }, 15_000);
        break;
      case "proactive": {
        // speak-channel watchers, and reminders/timers (which fire through the same interruption policy)
        const timer = e.source === "reminder" || e.source === "timer";
        if (e.channel === "speak" || (timer && e.channel !== "brief")) {
          if (this.policy("aria")) {
            if (timer) this.tts.chime();
            this.tts.speakNow(e.text);
          }
        }
        break;
      }
    }
  }

  /** Latency trace: the first time this turn has audio queued (a clause handed to the synthesiser). */
  private traceQueued(turnId: string) {
    if (voiceTrace.has(turnId) && this.tts.isActive) voiceTrace.mark("firstClauseQueued", turnId);
  }

  /** Global push-to-talk shortcut (the core's hotkey watcher, via a 'ptt' event): held → talk, released → send. */
  hotkeyPtt(held: boolean): void {
    if (this.liveOn) return;                       // a live call is already listening full-duplex
    const u = useUi.getState();
    if (held) {
      if (u.pttHeld) return;
      const started = this.pttDown();
      this.tts.earcon("resume");
      void started;
    } else {
      if (!u.pttHeld) return;
      this.pttUp();
      this.tts.earcon("heard");
    }
  }

  private policy(origin: TurnOrigin): boolean {
    const u = useUi.getState();
    return speechAllowed({
      speakReplies: u.speakReplies,
      voiceMode: u.voiceMode,
      handsFree: u.handsFree,
      readAloudTyped: useVoice.getState().readAloudTyped,
      origin,
    });
  }

  /** Decide once per turn whether its audio may play. */
  private maySpeak(turnId: string): boolean {
    if (this.liveOn) return false;                       // the live voice speaks during a call — never two voices
    if (this.tts.isClosed(turnId)) return false;
    let d = this.decisions.get(turnId);
    if (d === undefined) {
      const origin = this.origins.get(turnId);
      if (origin) d = this.policy(origin);
      else {
        // e.g. an admission-queue ack before turn.start: attribute it to our latest pending submission
        this.pruneAwaiting();
        const pending = this.awaiting[this.awaiting.length - 1];
        if (pending && pending.epoch !== this.stopEpoch) d = false;
        else d = this.policy(pending ? pending.modality : "aria");
      }
      this.remember(this.decisions, turnId, d);
    }
    return d;
  }

  private remember<V>(map: Map<string, V>, key: string, value: V) {
    map.set(key, value);
    if (map.size > 300) map.delete(map.keys().next().value as string);
  }

  private pruneAwaiting() {
    const now = Date.now();
    this.awaiting = this.awaiting.filter((a) => now - a.at < AWAIT_TTL_MS);
  }

  private takeAwaiting(text: string): Awaiting | null {
    this.pruneAwaiting();
    if (!this.awaiting.length) return null;
    let i = this.awaiting.findIndex((a) => a.text === text.trim());
    if (i < 0) i = 0;
    return this.awaiting.splice(i, 1)[0] ?? null;
  }

  /** Would this turn be spoken (decision so far, or what the policy says now)? */
  private wouldSpeak(turnId: string): boolean {
    const d = this.decisions.get(turnId);
    if (d !== undefined) return d;
    const o = this.origins.get(turnId);
    return o === "voice" || (o !== undefined && this.policy(o));
  }

  /**
   * A voice turn whose audio is playing or still to come, or a voice submission awaiting its turn.
   * (Typed turns read aloud are silenced but not interrupted, so their text answer completes.)
   */
  private hasLiveSpokenWork(audibleTurn: string | null = null): boolean {
    const userTurn = (id: string) => this.origins.get(id) === "voice" && this.wouldSpeak(id);
    if (audibleTurn && userTurn(audibleTurn)) return true;
    for (const id of this.openTurns) if (!this.tts.isClosed(id) && userTurn(id)) return true;
    this.pruneAwaiting();
    return this.awaiting.some((a) => a.modality === "voice" && a.epoch === this.stopEpoch);
  }

  /**
   * Silence everything now (End call, closing voice mode, Esc, Stop, barge-in): stop audio, abort
   * pending synthesis, drop every in-flight turn and pending submission so nothing queued later is
   * spoken, and tell the server to stop generating when a spoken user turn was live.
   */
  stopAll(reason: StopReason = "stop"): string {
    const wasActive = this.tts.isActive;
    const audibleTurn = wasActive ? this.tts.currentTurnId : null;
    const live = this.hasLiveSpokenWork(audibleTurn);
    const heardText = this.tts.cancel();
    if (useVoice.getState().paused) useVoice.setState({ paused: false });
    this.stopEpoch++;
    for (const id of this.openTurns) this.tts.dropTurn(id);
    if (wasActive || useUi.getState().ttsSpeaking) setUi({ ttsSpeaking: false, speakingSuppressed: true });
    // Only a live spoken USER turn is interrupted server-side: interrupting for AYRA-initiated speech would
    // truncate the previous user turn's memory, and a silent typed answer should keep generating.
    if (live) this.sendInterrupt(heardText);
    this.lastStop = { reason, at: Date.now() };
    return heardText;
  }

  private sendInterrupt(heardText: string) {
    if (!connection.send({ t: "interrupt", heardText })) {
      const id = connection.id;
      if (id) void api.interrupt(id, heardText).catch(() => undefined);
    }
  }

  /* ---------- voice mode lifecycle ---------- */

  private enterVoiceMode(prev: { handsFree: boolean }) {
    this.voiceRestore = { handsFree: prev.handsFree };
    useVoice.setState({ micDenied: false, engine: null, liveUser: "", liveAgent: "", liveThinking: null });
    void this.startCallEngine();
  }

  /** Full-duplex speech model when available (no self-echo, ~1 s replies); otherwise the classic pipeline. */
  private liveOn = false;

  private async startCallEngine() {
    const sid = connection.id ?? (await connection.whenReady(5000));
    const u0 = useUi.getState();
    if (sid && u0.voiceMode && (await liveAvailable())) {
      this.asr.abort();                                   // the live engine owns the mic
      this.tts.cancel();
      const voiceName = (u0.serverVoice ?? "").startsWith("gemini:") ? u0.serverVoice!.slice(7) : "Aoede";
      const ok = await liveVoice.start(sid, voiceName, {
        onUserText: (text, final) => {
          useVoice.setState({ liveUser: text });
          setUi({ userSpeaking: !final, suggestionsDismissed: true });
        },
        onAgentText: (text) => useVoice.setState({ liveAgent: text }),
        onSpeaking: (on) => setUi({ ttsSpeaking: on }),
        onThinking: (req) => useVoice.setState({ liveThinking: req }),
        onError: (message) => setUi({ micError: message }),
        onLinkState: (_state, label) => setUi({ micError: label ?? null }),   // "Reconnecting voice…" on fallback only
        onClosed: () => {
          if (this.liveOn && useUi.getState().voiceMode) {
            this.liveOn = false;
            useVoice.setState({ engine: "classic" });
            setUi({ ttsSpeaking: false, userSpeaking: false });
            if (!useUi.getState().muted) void this.setHandsFree(true);
          }
        },
      });
      if (ok && useUi.getState().voiceMode) {
        this.liveOn = true;
        liveVoice.setMuted(useUi.getState().muted);
        useVoice.setState({ engine: "live", micDenied: false });
        return;
      }
      liveVoice.stop();
      if (!useUi.getState().voiceMode) return;
    }
    useVoice.setState({ engine: "classic" });
    if (!useUi.getState().muted) void this.setHandsFree(true);
  }

  private stopLive() {
    if (!this.liveOn && !liveVoice.active) return;
    this.liveOn = false;
    liveVoice.stop();
    useVoice.setState({ engine: null, liveThinking: null });
    setUi({ ttsSpeaking: false, userSpeaking: false });
  }

  /** Any route out of voice mode (End, X, Esc, switch to chat, tab hidden, unmount). */
  private exitVoiceMode() {
    this.stopLive();
    this.turns.reset();
    this.stopAll("end");
    this.cancelCapture();
    const restore = this.voiceRestore;
    this.voiceRestore = null;
    if (restore?.handsFree && !useUi.getState().muted) this.resumeListening();
    else void this.setHandsFree(false);
    setUi({ userSpeaking: false, pttHeld: false });
    dispatch({ t: "local/partial", text: null });
  }

  /** Close voice mode (End call / X / switch to chat). Idempotent. */
  endVoiceMode(toChat = true): void {
    if (useUi.getState().voiceMode) setUi({ voiceMode: false, ...(toChat ? { screen: "assistant" as const } : {}) });
    else this.stopAll("end");
  }

  /* ---------- text ---------- */

  async submitText(
    text: string,
    modality: "voice" | "text" = "text",
    endOfSpeechAt?: number,
    extra: { attachments?: Attachment[]; agentId?: string; bridge?: string } = {},
  ): Promise<boolean> {
    const clean = text.trim();
    if (!clean) return false;
    if (this.tts.isActive) this.bargeIn();
    this.tts.unlock();
    setUi({ suggestionsDismissed: true });
    this.tts.markTurnStart(endOfSpeechAt !== undefined ? performance.now() - (Date.now() - endOfSpeechAt) : performance.now());
    const entry: Awaiting = { text: clean, modality, epoch: this.stopEpoch, at: Date.now() };
    this.awaiting.push(entry);
    const localId = `l${++localIdCounter}`;
    dispatch({ t: "local/userSubmit", localId, text: clean, ts: new Date().toISOString(), attachments: extra.attachments });
    const sessionId = connection.id ?? (await connection.whenReady(5000));
    if (!sessionId) {
      this.awaiting = this.awaiting.filter((a) => a !== entry);
      dispatch({ t: "local/userSubmitFailed", localId, reason: "Not sent — AYRA core is unreachable." });
      return false;
    }
    try {
      const agentId = extra.agentId ?? (useUi.getState().agentId || undefined);
      const { turnId } = await api.submitText(sessionId, clean, modality, { attachments: extra.attachments?.map((a) => a.id), agentId, bridge: extra.bridge });
      if (turnId) {
        this.claimAwaiting(entry, turnId);
        this.tts.bindTurn(turnId);
        dispatch({ t: "local/userSubmitAck", localId, turnId });
      }
      return true;
    } catch (e) {
      this.awaiting = this.awaiting.filter((a) => a !== entry);
      dispatch({ t: "local/userSubmitFailed", localId, reason: `Not sent — ${(e as Error).message}` });
      return false;
    }
  }

  private claimAwaiting(entry: Awaiting, turnId: string) {
    this.awaiting = this.awaiting.filter((a) => a !== entry);
    if (!this.origins.has(turnId)) this.remember(this.origins, turnId, entry.modality);
    if (entry.epoch !== this.stopEpoch) this.tts.dropTurn(turnId);
  }

  /* ---------- push-to-talk / hands-free ---------- */

  /** Server STT is used for push-to-talk when the backend reports a configured provider. */
  private get useServerStt(): boolean {
    const stt = useUi.getState().providers?.stt;
    return !!stt?.configured && stt.reachable !== false && typeof MediaRecorder !== "undefined";
  }

  /** The server STT stopped answering: use browser speech until the next provider check says it's back. */
  private serverSttFailed() {
    const p = useUi.getState().providers;
    if (p) setUi({ providers: { ...p, stt: { ...p.stt, reachable: false } } });
  }

  async pttDown(): Promise<void> {
    const u = useUi.getState();
    if (u.pttHeld) return;
    // React before the server does: orb → listening, suggestions clear.
    setUi({ pttHeld: true, userSpeaking: true, suggestionsDismissed: true, micError: null });
    this.tts.unlock();
    if (this.tts.isActive) this.bargeIn();
    if (u.muted) {
      setUi({ micError: "Microphone is muted — unmute to talk, or type below." });
      setUi({ pttHeld: false, userSpeaking: false });
      return;
    }
    const server = this.useServerStt;
    if (!server && !u.asrSupported) {
      setUi({ micError: "Speech recognition isn't supported in this browser — type instead." });
      setUi({ pttHeld: false, userSpeaking: false });
      return;
    }
    const mic = await this.ensureMic();
    if (mic === "denied") return;
    // released (or muted) while the permission prompt / device open was pending
    if (!useUi.getState().pttHeld || useUi.getState().muted) {
      if (!useUi.getState().handsFree && !this.recorder) this.mic.stop();
      return;
    }
    if (useUi.getState().handsFree) this.asr.abort();
    if (server) this.startRecording();
    else this.asr.startPushToTalk();
  }

  pttUp(): void {
    if (!useUi.getState().pttHeld) return;
    setUi({ pttHeld: false, userSpeaking: false });
    if (this.recorder) this.stopRecording();
    else this.asr.stopPushToTalk();
    // resume hands-free afterwards
    if (useUi.getState().handsFree) setTimeout(() => this.resumeListening(), 300);
  }

  /**
   * The composer mic: click, speak, stop — it sends by itself when the voice detector hears you've finished
   * (≈1 s after a complete sentence, longer if it sounds unfinished). Clicking again sends right away.
   */
  toggleTalk(): void {
    if (useUi.getState().pttHeld) {
      this.stopAutoEnd();
      this.pttUp();
      return;
    }
    void this.pttDown().then(() => {
      if (useUi.getState().pttHeld) this.watchAutoEnd();
    });
  }

  /** Tap-to-talk started elsewhere (the mic button's pointer path): send automatically at end of speech. */
  startAutoSend(): void {
    if (useUi.getState().pttHeld) this.watchAutoEnd();
  }

  private autoEndTimer: ReturnType<typeof setInterval> | null = null;
  private pttText = "";
  private pttTextAt = 0;

  private stopAutoEnd() {
    if (this.autoEndTimer) clearInterval(this.autoEndTimer);
    this.autoEndTimer = null;
  }

  /** End-of-speech for click-to-talk: Silero/energy VAD + the words so far decide when the user is done. */
  private watchAutoEnd() {
    this.stopAutoEnd();
    const started = Date.now();
    this.pttText = "";
    this.pttTextAt = 0;
    vadResetUtterance();
    let spoke = false;
    this.autoEndTimer = setInterval(() => {
      const u = useUi.getState();
      if (!u.pttHeld) return this.stopAutoEnd();
      const now = Date.now();
      if (vad.active || this.pttText) spoke = true;
      if (!spoke) {
        // nothing said: give up quietly after 8 s
        if (now - started > 8000) {
          this.stopAutoEnd();
          this.pttUp();
          setUi({ micError: "I didn't hear anything — tap the mic and try again." });
        }
        return;
      }
      if (vad.active) return;                                     // still talking
      const lastHeard = Math.max(vad.lastVoiceAt || 0, this.pttTextAt || 0);
      const patience = PATIENCE_MS[u.voicePatience] ?? PATIENCE_MS.normal;
      const need = Math.max(800, holdMs(this.pttText, patience));
      if (now - lastHeard >= need || now - started > 60_000) {
        this.stopAutoEnd();
        this.pttUp();                                             // → the recogniser finalises and it's sent
      }
    }, 100);
  }

  /* ---------- server STT (MediaRecorder → POST /v1/stt) ---------- */

  private recorder: MediaRecorder | null = null;
  private chunks: Blob[] = [];

  private startRecording() {
    const stream = this.mic.mediaStream;
    if (!stream) {
      setUi({ micError: "Microphone unavailable.", pttHeld: false, userSpeaking: false });
      return;
    }
    const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"].find((m) => MediaRecorder.isTypeSupported?.(m));
    try {
      this.recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
    } catch (e) {
      setUi({ micError: `Recording failed: ${(e as Error).message}`, pttHeld: false, userSpeaking: false });
      return;
    }
    this.chunks = [];
    this.recorder.ondataavailable = (e) => e.data.size > 0 && this.chunks.push(e.data);
    this.recorder.start(250);
  }

  private stopRecording() {
    const rec = this.recorder;
    this.recorder = null;
    if (!rec) return;
    const endOfSpeechAt = Date.now();
    const epoch = this.stopEpoch;
    rec.onstop = async () => {
      const blob = new Blob(this.chunks, { type: rec.mimeType || "audio/webm" });
      this.chunks = [];
      if (!useUi.getState().handsFree) this.mic.stop(); // release the device once the clip is captured
      if (blob.size < 2000) return; // a tap, not speech
      setUi({ transcribing: true });
      try {
        const r = await transcribe(blob, navigator.language || undefined);
        const text = (r.text ?? "").trim();
        if (epoch !== this.stopEpoch) return; // stopped / voice mode ended while transcribing
        if (text) {
          dispatch({ t: "local/partial", text: null });
          this.onAsrFinal(text, endOfSpeechAt);        // same clean-up as browser speech: fillers, "stop", "send"
        } else setUi({ micError: "Didn't catch that — try again." });
      } catch (e) {
        if (e instanceof ApiError && e.status === 503) {
          // provider not configured after all: fall back to browser speech from now on
          const p = useUi.getState().providers;
          if (p) setUi({ providers: { ...p, stt: { ...p.stt, configured: false } } });
          setUi({ micError: "Server speech-to-text isn't configured — using browser speech. Please say it again." });
        } else if (e instanceof ApiError && e.status === 502) {
          this.serverSttFailed();
          setUi({ micError: "The speech server isn't reachable right now — switched to browser speech. Please say it again." });
        } else setUi({ micError: `Transcription failed: ${(e as Error).message}` });
      } finally {
        setUi({ transcribing: false });
      }
    };
    try {
      rec.stop();
    } catch {
      /* already stopped */
    }
  }

  /** Drop any capture in progress without submitting it. */
  private cancelCapture() {
    if (this.recorder) {
      this.recorder.onstop = null;
      try {
        this.recorder.stop();
      } catch {
        /* ignore */
      }
      this.recorder = null;
      this.chunks = [];
    }
    if (this.asr.currentMode === "ptt") this.asr.abort();
  }

  async setHandsFree(on: boolean): Promise<void> {
    if (on && this.liveOn) return;                       // the live engine owns the mic during a call
    if (on) {
      if (useUi.getState().muted) {
        setUi({ micError: "Unmute the microphone to use hands-free." });
        return;
      }
      if (!asrSupported()) {
        setUi({ micError: "Speech recognition isn't supported in this browser." });
        return;
      }
      setUi({ handsFree: true, micError: null });
      const mic = await this.ensureMic();
      if (mic === "denied") return;
      // turned off / muted / hidden while the permission prompt was pending
      const u = useUi.getState();
      if (!u.handsFree || u.muted) return;
      this.resumeListening();
    } else {
      setUi({ handsFree: false, userSpeaking: false });
      this.turns.reset();
      this.echoPaused = false;
      useVoice.setState({ listeningPaused: false });
      this.asr.abort();
      if (!useUi.getState().pttHeld && !this.recorder) this.mic.stop();
    }
  }

  /** Start hands-free recognition if it is allowed right now. */
  private resumeListening() {
    if (this.liveOn) return;
    if (!this.listeningAllowed()) {
      if (useUi.getState().handsFree) useVoice.setState({ listeningPaused: true });
      return;
    }
    useVoice.setState({ listeningPaused: false });
    if (!this.mic.active) {
      void this.ensureMic().then((r) => {
        if (r !== "denied" && this.listeningAllowed() && !useUi.getState().pttHeld) this.asr.startHandsFree();
      });
      return;
    }
    if (!useUi.getState().pttHeld) this.asr.startHandsFree();
  }

  /** Hands-free may listen: on, unmuted, tab visible, not paused for echo. */
  private listeningAllowed(): boolean {
    const u = useUi.getState();
    const visible = typeof document === "undefined" || document.visibilityState !== "hidden";
    return u.handsFree && !u.muted && visible && !this.echoPaused && !useVoice.getState().micDenied;
  }

  /** Mute truly stops capture: recognition aborted, tracks stopped. */
  setMuted(muted: boolean): void {
    setUi({ muted });
    if (this.liveOn) {                                    // live call: just stop/start sending the mic
      liveVoice.setMuted(muted);
      return;
    }
    if (muted) {
      this.turns.reset();
      this.cancelCapture();
      this.asr.abort();
      this.mic.stop();
      this.echoPaused = false;
      useVoice.setState({ listeningPaused: false });
      setUi({ handsFree: false, userSpeaking: false, pttHeld: false });
      dispatch({ t: "local/partial", text: null });
    }
  }

  /** "Read answers aloud" for typed messages. */
  setReadAloudTyped(on: boolean): void {
    useVoice.setState({ readAloudTyped: on });
    try {
      globalThis.localStorage?.setItem(READ_ALOUD_KEY, on ? "1" : "0");
    } catch {
      /* per-tab only */
    }
    if (!on) {
      // silence a typed answer that is being read right now
      const cur = this.tts.currentTurnId;
      if (this.tts.isActive && cur && this.origins.get(cur) === "text" && !useUi.getState().voiceMode) this.stopAll("stop");
    }
  }

  /** Speak a finished answer again (message action). */
  speakText(text: string): void {
    if (this.tts.isActive) this.stopAll("stop");
    this.tts.unlock();
    this.tts.speakNow(text);
  }

  /** Settings → Preview voice. */
  previewVoice(text = "Hello, I'm AYRA. This is how I'll sound when I answer you."): void {
    this.tts.unlock();
    this.tts.preview(text);
  }

  /** Global Stop (Esc, Stop buttons): silence everything, including queued and in-flight speech. */
  stopSpeaking(): void {
    this.stopAll("stop");
  }

  /** Audio is queued, synthesising or playing. */
  get isOutputActive(): boolean {
    return this.tts.isActive;
  }

  private async ensureMic(): Promise<"ok" | "denied" | "error"> {
    if (this.mic.active) return "ok";
    try {
      await this.mic.start();
      this.echoCancellation = this.mic.echoCancellationActive;
      if (useVoice.getState().micDenied) useVoice.setState({ micDenied: false });
      return "ok";
    } catch (e) {
      const name = (e as Error).name;
      if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
        this.onMicDenied();
        return "denied";
      }
      if (name === "AbortError") return "error"; // cancelled by stop()
      if (name === "NotFoundError" || name === "OverconstrainedError") {
        setUi({ micError: "No microphone was found. Check that one is connected, or type instead." });
        return "error";
      }
      // The meter is cosmetic; recognition may still work.
      setUi({ micError: `Mic level unavailable: ${(e as Error).message}` });
      return "error";
    }
  }

  private onMicDenied() {
    this.turns.reset();
    this.cancelCapture();
    this.asr.abort();
    this.mic.stop();
    useVoice.setState({ micDenied: true, listeningPaused: false });
    setUi({ micError: MIC_DENIED_MESSAGE, handsFree: false, pttHeld: false, userSpeaking: false });
  }

  private releaseMic() {
    this.turns.reset();
    this.cancelCapture();
    this.asr.abort();
    this.mic.stop();
  }

  /* ---------- tab visibility ---------- */

  private onVisibility() {
    if (document.visibilityState === "hidden") {
      // leaving the tab ends a voice call; listening pauses either way
      if (useUi.getState().voiceMode) setUi({ voiceMode: false });
      if (this.asr.running || this.mic.active) {
        this.hiddenPaused = useUi.getState().handsFree;
        if (useUi.getState().pttHeld) this.pttUp();
        this.releaseMic();
        if (this.hiddenPaused) useVoice.setState({ listeningPaused: true });
      }
    } else if (this.hiddenPaused) {
      this.hiddenPaused = false;
      if (useUi.getState().handsFree && !useUi.getState().muted) this.resumeListening();
      else useVoice.setState({ listeningPaused: false });
    }
  }

  /* ---------- echo safety ---------- */

  private snapshotAudible() {
    const now = this.tts.audibleTexts;
    if (now.length) this.lastAudible = now.slice(-6);
    this.lastAudibleAt = Date.now();
  }

  /* ---------- full-duplex turn-taking ----------
   * While AYRA talks, the neural VAD (Silero) decides THAT the user is speaking — any voice, any language, no word
   * lists — and AYRA yields the floor at once (paused, resumable). What the user MEANT is then decided by the intent
   * model on the server (stop / pause / resume / repeat / slower / louder / end call / backchannel / new request),
   * semantically. Coughs and noise that produce no words just let AYRA carry on. */

  private floorTimer: ReturnType<typeof setInterval> | null = null;
  /** AYRA yielded the floor because the user started talking over it */
  private yielded: { at: number; finals: string; live: string; deciding: boolean } | null = null;

  private yieldText(): string {
    const y = this.yielded;
    return y ? `${y.finals} ${y.live}`.replace(/\s+/g, " ").trim() : "";
  }

  private watchForTalkOver(on: boolean) {
    if (this.floorTimer) clearInterval(this.floorTimer);
    this.floorTimer = null;
    // with echo cancellation: level above the learned echo floor; without it: the acoustic echo guard decides
    if (!on || (!this.echoCancellation && !this.echoGuard.available)) return;
    let voicedSince = 0;
    let echoFloor = 0;
    this.floorTimer = setInterval(() => {
      const now = Date.now();
      const y = this.yielded;
      if (y) {
        if (y.deciding) return;
        if (vad.active) return;                                        // still talking
        const quietFor = now - Math.max(vad.lastVoiceAt || 0, y.at);
        if (!this.yieldText() && quietFor > YIELD_RESUME_MS) this.takeFloorBack();      // a cough, a door, the TV
        else if (this.yieldText() && quietFor > YIELD_DECIDE_MS) void this.decideTalkOver();
        return;
      }
      if (!this.tts.isActive || this.tts.isPaused) {
        voicedSince = 0;
        return;
      }
      // AYRA's own voice leaks back through the speakers: learn its level (rises slowly, falls fast) and only treat
      // voice clearly ABOVE it as the user talking over — echo alone never makes AYRA stop mid-sentence.
      const inp = inputLevel.current;
      echoFloor += (inp - echoFloor) * (inp > echoFloor ? 0.015 : 0.12);
      const talkingOver = this.echoCancellation
        ? vad.neural && vad.active && inp > echoFloor + DOUBLE_TALK_MARGIN
        : this.echoGuard.isUserSpeech();                              // residual above AYRA's echo for K frames + VAD
      if (talkingOver) {
        voicedSince ||= now;
        if (now - voicedSince >= YIELD_AFTER_MS) this.yieldFloor();
      } else voicedSince = 0;
    }, 40);
  }

  /** The user's voice was detected over AYRA: stop talking now (paused, resumable) and listen. */
  private yieldFloor() {
    if (this.yielded || !this.tts.pause()) return;
    this.yielded = { at: Date.now(), finals: "", live: "", deciding: false };
    setUi({ userSpeaking: true });
    // no echo cancellation: recognition was paused while AYRA talked — the guard heard the user, so listen now
    if (this.echoPaused) {
      this.echoPaused = false;
      useVoice.setState({ listeningPaused: false });
      this.resumeListening();
    }
  }

  /** Nothing meaningful was said: carry on from exactly where AYRA stopped. */
  private takeFloorBack() {
    this.yielded = null;
    dispatch({ t: "local/partial", text: null });
    if (this.tts.isPaused && !useVoice.getState().paused && this.tts.resume() && !this.echoCancellation) {
      this.onOutputActive(true);                 // re-apply the no-AEC policy (pause recognition) for the rest
    }
  }

  private async decideTalkOver() {
    const y = this.yielded;
    if (!y || y.deciding) return;
    y.deciding = true;
    const intent = await this.classify(this.yieldText(), "speaking");
    if (this.yielded !== y) return;                                    // superseded (Stop button, end call…)
    const text = this.yieldText();                                     // words that arrived while deciding count too
    this.yielded = null;
    dispatch({ t: "local/partial", text: null });
    this.applyIntent(intent, text, y.at);
  }

  /** What the user meant — the server's intent model; a small offline heuristic only if that's unavailable. */
  private async classify(text: string, state: "speaking" | "paused" | "idle"): Promise<VoiceIntent> {
    if (!text.trim()) return "noise";
    try {
      const r = await api.voiceIntent(text, state, this.tts.audibleTexts.join(" ").slice(-300) || undefined);
      return r.intent as VoiceIntent;
    } catch {
      const c = parseVoiceCommand(text);
      if (c) return c === "endCall" ? "end_call" : c;
      if (isBackchannel(text)) return "backchannel";
      if (isNoise(text)) return "noise";
      return "new_request";
    }
  }

  private applyIntent(intent: VoiceIntent, text: string, startedAt: number) {
    const u = useUi.getState();
    switch (intent) {
      case "backchannel":
      case "noise":
      case "resume":
        if (this.tts.isPaused) this.resumeSpeaking();
        else if (intent === "resume" && text) this.onVoiceCommit(text, Date.now(), startedAt);   // "go on" → the model
        return;
      case "pause":
        if (this.tts.isActive && !this.tts.isPaused) this.tts.pause();
        if (this.tts.isPaused) this.pauseSpeaking();
        return;
      case "stop":
        this.onStopCommand();
        return;
      case "repeat": {
        const s = useSession.getState();
        const last = [...s.turnOrder].reverse().map((id) => s.turns[id]).find((t) => t && t.answer);
        this.stopAll("stop");
        if (last) this.speakText(markdownToPlain(last.answer));
        return;
      }
      case "slower":
      case "faster": {
        const rate = Math.round(Math.max(0.7, Math.min(1.5, u.speechRate + (intent === "faster" ? 0.15 : -0.15))) * 100) / 100;
        setUi({ speechRate: rate });
        this.tts.rate = rate;
        if (this.tts.isPaused) this.resumeSpeaking();
        else if (!this.tts.isActive) this.tts.speakNow(intent === "faster" ? "Okay, a bit faster." : "Okay, a bit slower.");
        return;
      }
      case "louder":
      case "quieter":
        this.tts.setVolume(this.tts.volume + (intent === "louder" ? 0.25 : -0.25));
        if (this.tts.isPaused) this.resumeSpeaking();
        else if (!this.tts.isActive) this.tts.speakNow(intent === "louder" ? "Is this better?" : "Okay, quieter.");
        return;
      case "end_call":
        if (u.voiceMode) this.endVoiceMode();
        else this.onStopCommand();
        return;
      case "new_request":
        // a real question or instruction over AYRA: drop the old answer and handle this one
        this.stopAll("bargein");
        if (text) this.onVoiceCommit(text, Date.now(), startedAt);
        return;
    }
  }

  private onOutputActive(active: boolean) {
    this.runEchoGuard(active);
    this.watchForTalkOver(active);
    if (!active && this.yielded && !this.tts.isPaused) this.yielded = null;
    useVoice.setState({ outputActive: active });
    const u = useUi.getState();
    if (active) {
      this.snapshotAudible();
      // no echo cancellation reported: don't listen to ourselves — pause recognition while AYRA talks
      if (u.handsFree && !this.echoCancellation && this.asr.currentMode === "handsfree") {
        this.echoPaused = true;
        this.asr.abort();
        useVoice.setState({ listeningPaused: true });
      }
    } else {
      this.lastAudibleAt = Date.now();
      if (this.echoPaused) {
        this.echoPaused = false;
        setTimeout(() => {
          if (!this.tts.isActive && !this.asr.running) this.resumeListening();
        }, 250);
      }
    }
  }

  /** Sample AYRA's output against the mic while she talks and through the echo tail; idle otherwise. */
  private runEchoGuard(active: boolean) {
    if (this.echoGuardStop) clearTimeout(this.echoGuardStop);
    this.echoGuardStop = null;
    if (active) {
      if (!this.echoCancellation) this.echoGuard.start();
      return;
    }
    if (this.echoGuard.running) this.echoGuardStop = setTimeout(() => this.echoGuard.stop(), ECHO_GUARD_TAIL_MS);
  }

  /**
   * No echo cancellation, AYRA audible now or a moment ago, and the acoustic guard never confirmed the user's own
   * voice (residual above her echo + VAD) in that time: what the recogniser heard is her.
   */
  private acousticEcho(): boolean {
    if (this.echoCancellation || !this.echoGuard.sampled) return false;
    if (!this.tts.isActive && Date.now() - this.lastAudibleAt > ECHO_GUARD_TAIL_MS) return false;
    return !this.echoGuard.userSpokeWithin(ECHO_TAIL_MS);
  }

  /** Does this transcript look like AYRA's own voice picked up by the mic? */
  private isEcho(text: string): boolean {
    const active = this.tts.isActive;
    if (!active && Date.now() - this.lastAudibleAt > ECHO_TAIL_MS) return false;
    if (this.acousticEcho()) return true;
    const spoken = [...(active ? this.tts.audibleTexts : []), ...this.lastAudible, this.lastReplyText(2000)];
    return isLikelyEcho(stripWakePhrase(text) ?? text, spoken);
  }

  private onUserSpeechStart() {
    setUi({ userSpeaking: true, suggestionsDismissed: true });
    if (this.tts.isActive) {
      // Hands-free: the VAD + intent model decide (see watchForTalkOver); push-to-talk is an explicit barge-in.
      if (this.asr.currentMode === "handsfree") return;
      this.bargeIn();
    }
  }

  private onPartial(text: string) {
    const handsFree = this.asr.currentMode === "handsfree";
    if (!handsFree && text && text !== this.pttText) {
      this.pttText = text;                                        // click-to-talk: words so far, for auto-send
      this.pttTextAt = Date.now();
    }
    if (text && handsFree && this.isEcho(text)) return; // AYRA hearing itself
    // AYRA holds the floor (speaking or paused): the user's words go to the duplex decision, not a new turn
    if (handsFree && text && (this.tts.isActive || this.tts.isPaused)) {
      if (!this.yielded && !useVoice.getState().paused) this.yieldFloor();     // words arrived before the VAD fired
      if (this.yielded) this.yielded.live = text;
      dispatch({ t: "local/partial", text: this.yielded ? this.yieldText() : text });
      setUi({ userSpeaking: true });
      return;
    }
    if (handsFree && text) {
      this.turns.pushInterim(text);                    // still talking: hold the turn open, show all of it
    } else if (handsFree && this.turns.pending) {
      dispatch({ t: "local/partial", text: this.turns.pending });
    } else dispatch({ t: "local/partial", text: text || null });
    if (!text) {
      if (!useUi.getState().pttHeld) setUi({ userSpeaking: false });
      return;
    }
    setUi({ userSpeaking: true, suggestionsDismissed: true });
    const now = Date.now();
    if (now - this.lastPartialSent > PARTIAL_THROTTLE_MS) {
      this.lastPartialSent = now;
      connection.send({ t: "asr.partial", text });
    }
  }

  /** A finalised phrase from the recogniser. Hands-free: the turn-taker decides when the turn is over. */
  private onAsrFinal(text: string, endAt: number, confidence?: number) {
    if (this.asr.currentMode === "handsfree") {
      if (this.isEcho(text)) {
        dispatch({ t: "local/partial", text: this.turns.pending || null });
        return;
      }
      if (this.yielded) {                                  // talking over AYRA: collect, then decide once they pause
        this.yielded.finals = `${this.yielded.finals} ${text}`.trim();
        this.yielded.live = "";
        const y = this.yielded;
        setTimeout(() => {
          if (this.yielded === y && !y.deciding && !vad.active) void this.decideTalkOver();
        }, YIELD_DECIDE_MS);
        return;
      }
      if (this.tts.isPaused && useVoice.getState().paused) {
        // AYRA is paused: whatever comes next — "go on", "stop", or a new question, said any way — is understood
        const at = Date.now();
        const said = cleanTranscript(text);
        void this.classify(said, "paused").then((intent) => this.applyIntent(intent, said, at));
        return;
      }
      this.turns.pushFinal(text, confidence, endAt);
      return;
    }
    // push-to-talk: releasing the button IS the end of the turn — just clean it up
    if (isNoise(text, confidence)) {
      dispatch({ t: "local/partial", text: null });
      setUi({ micError: "Didn't catch that — try again." });
      return;
    }
    const { text: body } = splitSubmitCue(cleanTranscript(text));
    if (body) void this.onFinal(body, endAt);
  }

  /* ---------- duplex conversation controls ---------- */

  /** Pause AYRA mid-sentence; "continue" (said any way) picks up exactly there. */
  pauseSpeaking(): void {
    if (this.tts.isPaused || this.tts.pause()) {
      dispatch({ t: "local/partial", text: null });
      setUi({ userSpeaking: false });
      useVoice.setState({ paused: true });
      // listen while paused (even where we normally mute the mic while AYRA talks) so "continue" is heard
      if (this.echoPaused) {
        this.echoPaused = false;
        useVoice.setState({ listeningPaused: false });
        this.resumeListening();
      }
    }
  }

  resumeSpeaking(): void {
    this.yielded = null;
    if (this.tts.resume()) {
      this.tts.earcon("resume");
      useVoice.setState({ paused: false });
      this.onOutputActive(true);                 // re-apply the echo policy for the rest of the answer
    } else useVoice.setState({ paused: false });
  }

  /** Last committed spoken turn — to join a sentence the user was still finishing. */
  private lastCommit: { text: string; at: number; epoch: number } | null = null;
  private patienceBoost = 0;

  /**
   * A spoken turn is complete. If the user started talking again within a moment of the previous commit — before
   * AYRA said anything — the previous turn was cut off mid-thought: cancel it, send both halves as one request,
   * and wait a little longer for this user from now on (adaptive patience).
   */
  private onVoiceCommit(text: string, endAt: number, startedAt: number) {
    if (isCameraRequest(text)) {                 // "look at this": show the camera; the photo goes with the next turn
      this.tts.earcon("heard");
      setUi({ cameraOpen: true });
      return;
    }
    const prev = this.lastCommit;
    const now = Date.now();
    const ayraSpokeSince = prev ? this.tts.isActive || this.lastAudibleAt > prev.at : true;
    if (prev && startedAt - prev.at < CONTINUATION_MS && startedAt >= prev.at && !ayraSpokeSince && prev.epoch === this.stopEpoch) {
      const merged = `${prev.text} ${text}`.replace(/\s+/g, " ").trim();
      this.stopAll("stop");                                    // drop the answer to the half-sentence
      this.patienceBoost = Math.min(1200, this.patienceBoost + 300);
      this.turns.opts.patienceMs = (PATIENCE_MS[useUi.getState().voicePatience] ?? PATIENCE_MS.normal) + this.patienceBoost;
      this.lastCommit = { text: merged, at: now, epoch: this.stopEpoch };
      this.tts.earcon("heard");
      void this.onFinal(merged, endAt);
      return;
    }
    this.lastCommit = { text, at: now, epoch: this.stopEpoch };
    if (useUi.getState().voiceMode || useUi.getState().handsFree) this.tts.earcon("heard");
    void this.onFinal(text, endAt);
  }

  /** End-of-turn indicator for the UI: 0→1 while a pause is about to send the turn, null otherwise. */
  turnProgress(): number | null {
    return this.liveOn ? liveVoice.turnProgress() : this.turns.progress();
  }

  /** "stop" / "wait" / "cancel" on its own: silence AYRA; never sent as a prompt. */
  private onStopCommand() {
    dispatch({ t: "local/partial", text: null });
    setUi({ userSpeaking: false });
    vadResetUtterance();
    this.stopAll("stop");
  }

  private async onFinal(text: string, endOfSpeechAt: number) {
    setUi({ userSpeaking: useUi.getState().pttHeld });
    const clean = text.trim();
    if (!clean) return;
    if (this.asr.currentMode === "handsfree" && this.isEcho(clean)) {
      dispatch({ t: "local/partial", text: null });
      return;
    }
    if (this.tts.isActive) this.bargeIn();
    this.tts.markTurnStart(performance.now() - (Date.now() - endOfSpeechAt));
    // latency trace: speech ended (back-dated to the recogniser's end-of-speech), transcript committed now
    voiceTrace.begin();
    voiceTrace.mark("speechEnd", null, performance.now() - Math.max(0, Date.now() - endOfSpeechAt));
    voiceTrace.mark("finalTranscript");
    const entry: Awaiting = { text: clean, modality: "voice", epoch: this.stopEpoch, at: Date.now() };
    this.awaiting.push(entry);
    const tone: Tone = estimateTone(clean, vadStats());
    vadResetUtterance();
    const bridge = this.bridges.get(clean);              // only when this exact sentence was judged (not a merged one)
    this.bridges.clear();
    if (connection.send({ t: "asr.final", text: clean, endOfSpeechAt, ...(tone !== "neutral" ? { tone } : {}), ...(bridge ? { bridge } : {}) })) {
      voiceTrace.mark("sent");
      // The server creates the turn; show the line optimistically until turn.start arrives.
      dispatch({ t: "local/userSubmit", localId: `v${++localIdCounter}`, text: clean, ts: new Date().toISOString() });
      return;
    }
    this.awaiting = this.awaiting.filter((a) => a !== entry);
    voiceTrace.mark("sent");
    await this.submitText(clean, "voice", endOfSpeechAt, { bridge });
  }

  /** The user started talking over AYRA: stop within one event, report what was actually heard. */
  private bargeIn() {
    this.stopAll("bargein");
  }
}

export const voice = new VoiceController();
