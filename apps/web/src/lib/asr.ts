/**
 * Browser speech recognition (Web Speech API) — dev-mode perception.
 * Two modes:
 *  - push-to-talk: start() on press, stop() on release; the utterance is submitted on `end`.
 *  - hands-free: continuous; each final result is submitted (optionally gated by a wake phrase,
 *    matched in this browser on the transcript).
 * Note: in Chromium, webkitSpeechRecognition streams audio to the browser vendor's speech service.
 */

import { ServerListener } from "./serverListener";
import { currentSpeechLang, noteRecognized } from "./speechLang";
import { hasStopWord, isStopCommand } from "./turnTaking";

/* Minimal typings — SpeechRecognition is not in lib.dom. */
interface SpeechRecognitionAlternativeLike {
  transcript: string;
  confidence: number;
}
interface SpeechRecognitionResultLike {
  readonly isFinal: boolean;
  readonly length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}
interface SpeechRecognitionEventLike extends Event {
  readonly resultIndex: number;
  readonly results: { readonly length: number; [index: number]: SpeechRecognitionResultLike };
}
interface SpeechRecognitionErrorEventLike extends Event {
  readonly error: string;
}
interface SpeechRecognitionLike extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  maxAlternatives: number;
  start(): void;
  stop(): void;
  abort(): void;
  onresult: ((e: SpeechRecognitionEventLike) => void) | null;
  onerror: ((e: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  onstart: (() => void) | null;
  onspeechstart: (() => void) | null;
}
type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

export function getCtor(): SpeechRecognitionCtor | null {
  const w = window as unknown as { SpeechRecognition?: SpeechRecognitionCtor; webkitSpeechRecognition?: SpeechRecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export const asrSupported = (): boolean => typeof window !== "undefined" && getCtor() !== null;

/** Longest first so "hey ayra" wins over "ayra". "aira/eira/ira/aria" are how browser ASR often hears "AYRA". */
export const WAKE_PHRASES = [
  "hey ayra", "hi ayra", "okay ayra", "ok ayra", "hey aira", "hey eira", "hey ira", "hey aria", "hi aria", "ok aria",
  "hey jarvis", "hi jarvis", "ayra", "aira", "eira", "aria", "jarvis",
];

/** If `text` starts with a wake phrase, return the remainder (may be ""), else null. */
export function stripWakePhrase(text: string): string | null {
  const norm = text.trim().toLowerCase().replace(/[,.!?]/g, "");
  for (const w of WAKE_PHRASES) {
    if (norm === w) return "";
    if (norm.startsWith(w + " ")) {
      // Remove the same number of words from the original text.
      const words = text.trim().split(/\s+/);
      return words.slice(w.split(" ").length).join(" ").replace(/^[,.!?\s]+/, "");
    }
  }
  return null;
}

export interface AsrCallbacks {
  /** first sign of speech in this utterance (barge-in trigger) */
  onSpeechStart: () => void;
  onPartial: (text: string) => void;
  /** a finished utterance, with the epoch-ms at which speech ended */
  onFinal: (text: string, endOfSpeechAt: number, confidence?: number) => void;
  /** `permission` is true when the microphone / speech service was denied */
  onError: (message: string, permission?: boolean) => void;
  /** `requested`: false when the browser ended capture on its own and it was not restarted */
  onActiveChange: (active: boolean, requested?: boolean) => void;
  /** hands-free: may the session be restarted after the browser ends it? (muted, tab hidden, AYRA speaking…) */
  canRestart?: () => boolean;
  /** true while AYRA is speaking: a bare "stop" / "wait" then needs no wake word */
  stopWithoutWake?: () => boolean;
  /** hands-free through the server speech gateway (VAD clips → server STT) when it is usable right now */
  server?: {
    usable: () => boolean;
    stream: () => MediaStream | null;
    transcribe: (wav: Blob) => Promise<string>;
    /** the server failed: stop offering it until providers are re-checked */
    failed: () => void;
  };
}

/**
 * Restart pacing for hands-free recognition. A session that ends quickly without results counts as a
 * failure; failures back off (0 → 250 → 500 → 1000 → 2000 → 4000 ms) and after `maxFails` in a row
 * listening gives up instead of spinning. A healthy session (results, or long enough) resets it.
 */
export class RestartBackoff {
  private fails = 0;
  constructor(
    private maxFails = 6,
    private steps: number[] = [0, 250, 500, 1000, 2000, 4000],
    private healthyMs = 4000,
  ) {}
  /** delay before the next restart, or null to stop */
  next(sessionMs: number, hadResults: boolean): number | null {
    if (hadResults || sessionMs >= this.healthyMs) this.fails = 0;
    else this.fails++;
    if (this.fails >= this.maxFails) return null;
    return this.steps[Math.min(this.fails, this.steps.length - 1)]!;
  }
  reset(): void {
    this.fails = 0;
  }
  get failures(): number {
    return this.fails;
  }
}

export class Asr {
  private rec: SpeechRecognitionLike | null = null;
  private srv: ServerListener | null = null;
  private mode: "ptt" | "handsfree" | null = null;
  private finals: string[] = [];
  private interim = "";
  private lastResultAt = 0;
  private wantRunning = false;
  private sawSpeech = false;
  private sessionStartedAt = 0;
  private sessionHadResults = false;
  private restartTimer: ReturnType<typeof setTimeout> | null = null;
  private backoff = new RestartBackoff();
  requireWake = true;
  /** hands-free: after the wake phrase, the next final is accepted without it */
  private armedUntil = 0;

  constructor(private cb: AsrCallbacks) {}

  get running(): boolean {
    return this.rec !== null || this.srv !== null;
  }

  /** Which engine is listening in hands-free: the server gateway or the browser recogniser. */
  get engine(): "server" | "browser" | null {
    return this.srv ? "server" : this.rec ? "browser" : null;
  }

  /** Accept the next hands-free utterance without a wake phrase (follow-up window). */
  armFollowUp(ms: number): void {
    this.armedUntil = Math.max(this.armedUntil, Date.now() + ms);
  }

  get currentMode(): "ptt" | "handsfree" | null {
    return this.mode;
  }

  startPushToTalk(): void {
    this.begin("ptt");
  }

  /** Release: stop capture; results arrive, then `end` submits the utterance. */
  stopPushToTalk(): void {
    if (this.mode === "ptt" && this.rec) {
      this.wantRunning = false;
      try {
        this.rec.stop();
      } catch {
        /* already stopped */
      }
    }
  }

  startHandsFree(): void {
    this.begin("handsfree");
  }

  /** Abort without submitting (mute, pause, end of voice mode). */
  abort(): void {
    this.wantRunning = false;
    const srv = this.srv;
    this.srv = null;
    srv?.stop();
    if (this.restartTimer) clearTimeout(this.restartTimer);
    this.restartTimer = null;
    const r = this.rec;
    this.rec = null;
    this.mode = null;
    this.finals = [];
    this.interim = "";
    if (r) {
      r.onend = null;
      r.onresult = null;
      try {
        r.abort();
      } catch {
        /* ignore */
      }
    }
    this.cb.onActiveChange(false, true);
  }

  private begin(mode: "ptt" | "handsfree") {
    const Ctor = getCtor();
    if (!Ctor) {
      this.cb.onError("Speech recognition is not supported in this browser — use the text input.");
      return;
    }
    if (this.rec || this.srv) {
      if (this.mode === mode) return;
      this.abort();
    }
    if (mode === "handsfree" && this.startServer()) return;
    const rec = new Ctor();
    rec.lang = recognitionLang();
    rec.interimResults = true;
    rec.continuous = mode === "handsfree";
    rec.maxAlternatives = 1;
    this.rec = rec;
    this.mode = mode;
    this.finals = [];
    this.interim = "";
    this.sawSpeech = false;
    this.wantRunning = true;
    if (mode === "handsfree") this.backoff.reset();

    rec.onstart = () => {
      this.sessionStartedAt = Date.now();
      this.sessionHadResults = false;
      this.cb.onActiveChange(true);
    };
    rec.onspeechstart = () => {
      // Hands-free with a wake phrase: raw speech is not a signal until the phrase is heard.
      if (mode === "ptt" || !this.requireWake) this.speechStarted();
    };
    rec.onresult = (e) => {
      if (this.rec !== rec) return;
      this.lastResultAt = Date.now();
      this.sessionHadResults = true;
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i]!;
        const text = r[0]?.transcript ?? "";
        if (r.isFinal) {
          if (mode === "handsfree") this.handsFreeFinal(text, r[0]?.confidence);
          else this.finals.push(text.trim());
        } else interim += text;
      }
      this.interim = interim.trim();
      const live = mode === "ptt" ? [...this.finals, this.interim].filter(Boolean).join(" ") : this.interim;
      if (live) {
        if (mode === "ptt" || !this.requireWake || this.isArmed() || stripWakePhrase(live) !== null ||
            (this.cb.stopWithoutWake?.() && hasStopWord(live))) {
          this.speechStarted();
          this.cb.onPartial(mode === "handsfree" ? (stripWakePhrase(live) ?? live) : live);
        }
      }
    };
    rec.onerror = (e) => {
      if (this.rec !== rec) return;
      if (e.error === "no-speech" || e.error === "aborted") return;
      const denied = e.error === "not-allowed" || e.error === "service-not-allowed";
      const msg = denied
        ? "Microphone access is blocked. Allow the microphone for this site in your browser settings, or type instead."
        : e.error === "network"
          ? "Browser speech service unreachable (network)."
          : e.error === "audio-capture"
            ? "No microphone was found. Check that one is connected, or type instead."
            : `Speech recognition error: ${e.error}`;
      if (denied || e.error === "audio-capture") this.wantRunning = false;
      this.cb.onError(msg, denied);
    };
    rec.onend = () => {
      if (this.rec !== rec) return;
      if (mode === "ptt") {
        const text = [...this.finals, this.interim].filter(Boolean).join(" ").trim();
        this.rec = null;
        this.mode = null;
        this.cb.onActiveChange(false, true);
        if (text) {
          noteRecognized(text); // push-to-talk: the next press listens in the followed language
          this.cb.onFinal(text, this.lastResultAt || Date.now());
        }
        else {
          this.cb.onPartial("");
          // a voice was heard but no words came back: say so instead of silently doing nothing
          if (this.sawSpeech) this.cb.onError("I heard you but couldn't make out the words — please try again.");
        }
        return;
      }
      // hands-free: keep listening (browsers end sessions after silence) — paced, capped, and only while allowed
      if (this.wantRunning && (this.cb.canRestart?.() ?? true)) {
        const delay = this.backoff.next(Date.now() - (this.sessionStartedAt || Date.now()), this.sessionHadResults);
        if (delay === null) {
          this.cb.onError("Listening stopped after repeated recognition errors — turn hands-free on again to retry.");
        } else {
          const restart = () => {
            this.restartTimer = null;
            if (this.rec !== rec || !this.wantRunning) return;
            if (!(this.cb.canRestart?.() ?? true)) return this.endHandsFree(rec);
            try {
              rec.lang = recognitionLang(); // follows a pinned or auto-switched language from session to session
              rec.start();
            } catch {
              this.endHandsFree(rec);
            }
          };
          if (delay === 0) restart();
          else this.restartTimer = setTimeout(restart, delay);
          return;
        }
      }
      this.endHandsFree(rec);
    };
    try {
      rec.start();
    } catch (err) {
      this.rec = null;
      this.mode = null;
      this.cb.onError(`Could not start speech recognition: ${(err as Error).message}`);
    }
  }

  /** Hands-free through the server gateway. Returns false when it isn't usable (→ browser recogniser). */
  private startServer(): boolean {
    const server = this.cb.server;
    const stream = server?.stream();
    if (!server || !stream || !server.usable()) return false;
    const listener: ServerListener = new ServerListener({
      onSpeechStart: () => {
        if (!this.requireWake || this.isArmed()) this.speechStarted();
      },
      onSegment: (wav, endAt) => {
        void server
          .transcribe(wav)
          .then((text) => {
            if (this.srv !== listener) return;               // stopped meanwhile
            if (text.trim()) this.handsFreeFinal(text, undefined, endAt);
            else this.cb.onPartial("");
          })
          .catch(() => {
            if (this.srv !== listener) return;
            // the gateway stopped answering: carry on with the browser recogniser, no gap for the user
            server.failed();
            listener.stop();
            this.srv = null;
            this.mode = null;
            if (this.wantRunning) this.begin("handsfree");
          });
      },
    });
    try {
      listener.start(stream);
    } catch {
      return false;
    }
    this.srv = listener;
    this.mode = "handsfree";
    this.wantRunning = true;
    this.sawSpeech = false;
    this.cb.onActiveChange(true);
    return true;
  }

  private endHandsFree(rec: SpeechRecognitionLike) {
    if (this.rec !== rec) return;
    const requested = !this.wantRunning;
    this.rec = null;
    this.mode = null;
    this.wantRunning = false;
    this.cb.onActiveChange(false, requested);
  }

  /** Auto language: after two confident detections of another language, restart the recogniser in it. */
  private followLanguage(text: string, confidence?: number) {
    if (!noteRecognized(text, confidence)) return;
    const rec = this.rec;
    if (rec && this.mode === "handsfree") {
      try {
        rec.stop(); // onend restarts the session with the new recognitionLang()
      } catch {
        /* already stopping */
      }
    }
  }

  private speechStarted() {
    if (this.sawSpeech) return;
    this.sawSpeech = true;
    this.cb.onSpeechStart();
  }

  private isArmed() {
    return Date.now() < this.armedUntil;
  }

  private handsFreeFinal(raw: string, confidence?: number, endAt = Date.now()) {
    const text = raw.trim();
    this.sawSpeech = false;
    if (!text) return;
    this.followLanguage(text, confidence);
    if (!this.requireWake) {
      this.cb.onFinal(text, endAt, confidence);
      return;
    }
    const rest = stripWakePhrase(text);
    if (rest === null && this.cb.stopWithoutWake?.() && isStopCommand(text)) {
      this.cb.onFinal(text, endAt, confidence);        // "stop" while AYRA talks: no wake word needed
      return;
    }
    if (rest === null) {
      if (this.isArmed()) {
        // still talking after the wake word (a sentence split by a pause): keep the window open briefly
        this.armedUntil = Date.now() + CONTINUE_MS;
        this.cb.onFinal(text, endAt, confidence);
      } else this.cb.onPartial("");
      return;
    }
    if (rest === "") {
      // Wake phrase alone: arm for the next utterance.
      this.armedUntil = Date.now() + 8000;
      this.cb.onPartial("");
      return;
    }
    this.armedUntil = Date.now() + CONTINUE_MS;
    this.cb.onFinal(rest, endAt, confidence);
  }
}

/** After a wake-word phrase, the next few seconds of speech continue the same request without repeating it. */
const CONTINUE_MS = 5000;


/**
 * The recogniser's language: the language pinned in Settings, or (auto) the language the user has been speaking.
 * Otherwise the default English. Accent matters a lot to accuracy: English speakers in India are recognised far
 * better with the en-IN model (names, places, Hinglish words) than with the browser's default en-US.
 */
export function recognitionLang(): string {
  const chosen = currentSpeechLang();
  if (chosen) return chosen;
  return defaultRecognitionLang();
}

/** The default English recogniser language for this browser (en-IN in India). */
export function defaultRecognitionLang(): string {
  const nav = typeof navigator !== "undefined" ? navigator : undefined;
  const lang = nav?.language || "en-US";
  let tz = "";
  try {
    tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    /* no Intl: keep the browser language */
  }
  if (/^en(?:-|$)/i.test(lang) && /^Asia\/(?:Kolkata|Calcutta)$/.test(tz)) return "en-IN";
  return lang;
}
