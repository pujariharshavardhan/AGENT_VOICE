/**
 * Turn-taking: decides WHEN the user has finished talking, and WHAT of it is a real request.
 *
 * The browser recogniser finalises a phrase after ~0.7–1 s of silence — far too eager: a breath mid-sentence
 * became a prompt. This layer sits between the recogniser and the assistant:
 *
 *  - Voice activity (VAD): an energy detector with an adaptive noise floor (fed by the mic meter) says whether the
 *    user is still making speech sound; while they are, nothing is committed.
 *  - Endpointing: finals accumulate; the turn commits only after an adaptive silence. Unfinished-sounding phrases
 *    ("I want to book a flight to…", "and", "because") wait longer; short complete commands go sooner.
 *  - Send-word mode: optionally nothing is sent until the user says "send" / "enter" / "over" / "go ahead".
 *  - Clean-up: fillers (um, uh, hmm…), stutters ("I I want") and noise transcripts are removed or dropped.
 *  - Control words: "stop", "wait", "cancel", "be quiet" alone are commands to AYRA, never prompts.
 *  - Tone: a light estimate (frustrated / excited / urgent / confused / sad / neutral) from the words plus how
 *    loud and how fast they were said — a hint for the reply's style, never shown as a diagnosis.
 * Pure apart from timers; unit-tested.
 */

export type SubmitMode = "auto" | "keyword";
export type Tone = "neutral" | "frustrated" | "excited" | "urgent" | "confused" | "sad";

const FILLERS = /\b(?:u+h+m*|u+m+|e+r+m*|h+m+|m+h*m+|a+h+|o+h+|eh|er|mm-?hmm)(?=[\s,.!?]|$)[,.]?\s*/gi;
const NOISE_ONLY = /^(?:[\s,.!?'-]|\[[^\]]*\]|\((?:noise|music|laughs?|coughs?|silence|inaudible)\))*$/i;

/** Remove fillers and stutters; keep the meaning. */
export function cleanTranscript(text: string): string {
  let t = ` ${text} `.replace(/\[(?:noise|music|laughter|inaudible|silence)\]/gi, " ");
  t = t.replace(FILLERS, " ");
  t = t.replace(/\b(\w+)(?:\s+\1\b)+/gi, "$1");                  // "I I I want" → "I want"
  t = t.replace(/\s+([,.!?])/g, "$1").replace(/\s{2,}/g, " ").trim();
  return t.replace(/^[,.;:\s-]+/, "").trim();
}

/** A transcript that carries no request: silence, fillers, single sounds, or a very unsure tiny fragment. */
export function isNoise(text: string, confidence?: number): boolean {
  const c = cleanTranscript(text);
  if (!c || NOISE_ONLY.test(c)) return true;
  const words = c.split(/\s+/).filter(Boolean);
  if (words.length === 1 && c.replace(/[^a-z0-9]/gi, "").length <= 1) return true;
  if (confidence !== undefined && confidence > 0 && confidence < 0.35 && words.length <= 2) return true;
  return false;
}

/** "stop", "wait", "cancel", "shut up"… on their own: an instruction to AYRA, not a prompt. */
export const STOP_ONLY = /^(?:(?:hey |ok(?:ay)? )?(?:ayra|aira|aria)[,\s]*)?(?:stop|stop it|stop talking|stop speaking|wait|wait a (?:sec|second|minute)|hold on|hang on|cancel|cancel that|never ?mind|shut up|be quiet|quiet|silence|pause|enough|that's enough|ok(?:ay)? stop|no stop)[.!]?$/i;
export function isStopCommand(text: string): boolean {
  return STOP_ONLY.test(cleanTranscript(text).toLowerCase());
}

/**
 * A stop word inside a short live phrase — "stop", "no stop", "ok wait", "AYRA, enough". Used on *partial* results
 * while AYRA is talking, so it can fall silent the moment the word is heard instead of after the sentence is final.
 * Long phrases ("how do I stop my phone overheating") are questions, not commands.
 */
export function hasStopWord(text: string): boolean {
  const c = cleanTranscript(text).toLowerCase().replace(/[^a-z' ]/g, " ").trim();
  const words = c.split(/\s+/).filter(Boolean);
  if (!words.length || words.length > 4) return false;
  return /\b(stop|wait|cancel|enough|quiet|shut up|hold on|hang on|pause|silence)\b/.test(c);
}

/** Spoken "send" cue at the end of the dictation (send-word mode, or an early send in auto mode). */
const SUBMIT_CUE = /(?:^|[\s,.])(?:send(?: it| that| this)?|enter|submit|over|go ahead|that's it|that is it|done)[.!]?$/i;
export function splitSubmitCue(text: string): { text: string; cue: boolean } {
  const m = text.trim().match(SUBMIT_CUE);
  if (!m) return { text: text.trim(), cue: false };
  return { text: text.trim().slice(0, m.index).replace(/[,\s]+$/, "").trim(), cue: true };
}

const CONTINUES = /(?:\b(?:and|but|or|so|because|cause|then|the|a|an|to|of|for|with|in|on|at|from|by|about|like|my|your|his|her|their|our|is|are|was|were|be|that|which|who|if|when|where|while|than|as|into|also|plus|um|uh|i|we|can|could|would|should|will|want|need)|,|-)$/i;
const COMPLETE_COMMAND = /^(?:(?:hi|hello|hey|thanks|thank you|yes|no|yeah|nope|ok(?:ay)?|sure|good (?:morning|night|evening|afternoon))\b.*|(?:open|play|pause|resume|next|previous|mute|unmute|stop|call|set|start|show|what(?:'s| is) the (?:time|weather|date))\b.{0,40})$/i;

/**
 * How long a silence (measured from the last word actually heard) must last before this text is a finished turn.
 * `patienceMs` is the base (user setting, ~0.7 s normal); the text shifts it.
 */
export function holdMs(text: string, patienceMs: number): number {
  const t = text.trim();
  const words = t.split(/\s+/).filter(Boolean).length;
  if (!t) return patienceMs;
  if (COMPLETE_COMMAND.test(t) && words <= 8 && !/\b(?:and|to|the|of|for|with)$/i.test(t)) return patienceMs;   // "open youtube", "thank you"
  if (CONTINUES.test(t)) return patienceMs + 1500;                    // clearly mid-sentence: "…flight to"
  if (/[?.!]$/.test(t) && words >= 3) return patienceMs;
  if (words <= 2) return patienceMs + 500;                             // a fragment: give them a moment
  return patienceMs + 250;
}

export interface ProsodyStats {
  /** mean / peak mic level (0–1) while speaking */
  mean: number;
  peak: number;
  /** seconds of speech */
  seconds: number;
}

export function estimateTone(text: string, p?: ProsodyStats): Tone {
  const low = text.toLowerCase();
  const words = low.split(/\s+/).filter(Boolean).length;
  const rate = p && p.seconds > 0.5 ? words / p.seconds : 0;          // words per second (~2.5 is typical)
  const loud = p ? p.mean > 0.62 || p.peak > 0.9 : false;
  if (/\b(not working|doesn'?t work|isn'?t working|again\??$|why (?:is|isn'?t|does|doesn'?t|won'?t|can'?t)|useless|stupid|annoying|wrong|broken|terrible|worst|hate|fed up|ugh|come on|seriously)\b/.test(low))
    return "frustrated";
  if (/\b(urgent|urgently|asap|immediately|right now|emergency|hurry|quick(?:ly)?)\b/.test(low) || (loud && rate > 3.6)) return "urgent";
  if (/\b(i don'?t understand|confused|what do you mean|makes no sense|i'?m lost|huh)\b/.test(low)) return "confused";
  if (/\b(sad|upset|depressed|lonely|tired of|hurt|crying|miss (?:her|him|them)|bad day)\b/.test(low)) return "sad";
  if (/\b(awesome|amazing|great|fantastic|love (?:it|this)|wow|yay|excited|perfect)\b/.test(low) || (loud && /!/.test(text))) return "excited";
  if (loud && words >= 3) return "frustrated";
  return "neutral";
}

export interface TurnTakerOptions {
  mode: SubmitMode;
  patienceMs: number;
  /** true while the energy VAD hears speech sound (the user is still talking) */
  voiceActive?: () => boolean;
  /**
   * Semantic end-of-turn judge (a language model, any language): true = they've finished their thought,
   * false = they paused mid-sentence ("could you please…"), null = unknown → fall back to the timing rule.
   * Asked the moment the user goes quiet, so a finished sentence is sent with almost no extra wait.
   */
  judge?: (text: string) => Promise<boolean | null>;
}

export interface TurnTakerCallbacks {
  /** the turn is complete */
  /** startedAt: when the user began this turn (for joining a turn that was cut off mid-thought) */
  onCommit: (text: string, endOfSpeechAt: number, startedAt: number) => void;
  /** what has been heard so far in this turn (for the live caption) */
  onPending: (text: string) => void;
  /** "stop" / "wait" / "cancel" alone */
  onStopCommand: () => void;
}

const MAX_HOLD_MS = 8_000;           // even mid-sentence, this much silence ends the turn (auto mode)
const JUDGE_AFTER_MS = 150;          // ask the end-of-turn judge once the user has been quiet this long
const JUDGE_WAIT_MS = 1_400;         // how much longer than the normal pause we'll wait for its verdict
const INCOMPLETE_EXTRA_MS = 2_800;   // judged mid-thought: this much more quiet before sending anyway
const TICK_MS = 100;
const VAD_GRACE_MS = 2_000;

/** Normalised word list for duplicate detection. */
function wordsOf(t: string): string[] {
  return t.toLowerCase().replace(/[^\p{L}\p{N}\s']/gu, " ").split(/\s+/).filter(Boolean);
}

export class TurnTaker {
  private parts: string[] = [];
  private interim = "";
  private timer: ReturnType<typeof setTimeout> | null = null;
  private lastHeardAt = 0;
  private startedAt = 0;
  /** words committed from an unfinished (interim) phrase — the recogniser's late final for it is dropped */
  private committedTail: string[] = [];
  /** end-of-turn verdicts for the text heard so far ("pending" while the judge is deciding) */
  private verdicts = new Map<string, boolean | null | "pending">();
  constructor(private cb: TurnTakerCallbacks, public opts: TurnTakerOptions) {}

  get pending(): string {
    return [...this.parts, this.interim].filter(Boolean).join(" ").trim();
  }

  /** Live words from the recogniser: the user is talking. The silence clock restarts at every new word. */
  pushInterim(text: string): void {
    const clean = cleanTranscript(text);
    if (!this.startedAt && clean) this.startedAt = Date.now();
    if (this.isLateDuplicate(clean, true)) return;
    if (clean !== this.interim) this.lastHeardAt = Date.now();
    this.interim = clean;
    if (this.pending) this.cb.onPending(this.pending);
    this.schedule();
  }

  /** A finalised phrase from the recogniser. */
  pushFinal(raw: string, confidence?: number, endAt?: number): void {
    const hadInterim = !!this.interim;
    if (!this.startedAt) this.startedAt = Date.now();
    this.interim = "";
    if (isNoise(raw, confidence)) {
      this.schedule();
      return;
    }
    const text = cleanTranscript(raw);
    if (this.isLateDuplicate(text, false)) return;
    // a server clip reports when the voice actually stopped (its transcription took time after that)
    if (!hadInterim) this.lastHeardAt = endAt !== undefined ? Math.min(endAt, Date.now()) : Date.now();
    if (!this.parts.length && isStopCommand(text)) {
      this.cb.onPending("");
      this.cb.onStopCommand();
      return;
    }
    const { text: body, cue } = splitSubmitCue(text);
    if (body) {
      // the recogniser (or the user, repeating themselves) often re-delivers the same phrase or a longer/shorter
      // version of it: "open Microsoft Word" · "open Microsoft" · "open Microsoft Word" is ONE request
      const prev = this.parts.length ? wordsOf(this.parts[this.parts.length - 1]!) : [];
      const now = wordsOf(body);
      const startsWith = (a: string[], b: string[]) => b.length > 0 && b.length <= a.length && b.every((w, i) => a[i] === w);
      if (prev.length && startsWith(prev, now)) {
        /* a repeat (or its beginning) of the phrase we already have: keep the fuller one */
      } else if (prev.length && startsWith(now, prev)) this.parts[this.parts.length - 1] = body;
      else this.parts.push(body);
    }
    this.cb.onPending(this.pending);
    if (cue) return this.commit();
    this.schedule();
  }

  /**
   * How close the current turn is to being sent (0 → 1), for the end-of-turn indicator; null while the user is
   * still talking or nothing is pending. Talking again resets it.
   */
  progress(): number | null {
    if (!this.pending || this.opts.mode === "keyword") return null;
    if (this.opts.voiceActive?.()) return null;
    const need = this.needFor(this.pending);
    return Math.max(0, Math.min(1, (Date.now() - this.lastHeardAt) / need));
  }

  /** Force the turn to end now (e.g. the user pressed the send button). */
  flush(): void {
    this.commit();
  }

  /** Drop everything heard (mute, end of call, AYRA was stopped). */
  reset(): void {
    this.clear();
    this.parts = [];
    this.interim = "";
    this.committedTail = [];
    this.startedAt = 0;
    this.verdicts.clear();
  }

  /** After committing an interim phrase early, the recogniser still delivers it (as interims, then a final). */
  private isLateDuplicate(text: string, interim: boolean): boolean {
    if (!this.committedTail.length) return false;
    const w = wordsOf(text);
    if (!w.length) return true;
    const tail = new Set(this.committedTail);
    const overlap = w.filter((x) => tail.has(x)).length / w.length;
    if (overlap >= 0.7 && w.length <= this.committedTail.length + 1) {
      if (!interim) this.committedTail = [];             // its final arrived: the phrase is closed
      return true;
    }
    this.committedTail = [];                             // genuinely new speech
    return false;
  }

  private clear() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  /** How much quiet ends this turn: the judge's verdict when there is one, else the timing rule. */
  private needFor(text: string): number {
    const base = this.opts.patienceMs;
    if (this.opts.judge) {
      const v = this.verdicts.get(text);
      if (v === true) return base;
      if (v === false) return Math.min(MAX_HOLD_MS, base + INCOMPLETE_EXTRA_MS);
      if (v === undefined || v === "pending") return base + JUDGE_WAIT_MS;   // a verdict usually lands well before
    }
    return Math.min(MAX_HOLD_MS, holdMs(text, base));
  }

  private startJudge(text: string) {
    if (!text || this.verdicts.has(text)) return;
    this.verdicts.set(text, "pending");
    const settle = (v: boolean | null) => {
      if (this.verdicts.get(text) === "pending") this.verdicts.set(text, v);
    };
    try {
      this.opts.judge!(text).then((v) => settle(v ?? null), () => settle(null));
    } catch {
      settle(null);                                      // a broken judge never stalls the conversation
    }
  }

  private schedule() {
    this.clear();
    if (this.opts.mode === "keyword" || !this.pending) return;           // send-word mode waits for "send"
    const check = () => {
      this.timer = null;
      if (!this.pending) return;
      const silent = Date.now() - this.lastHeardAt;
      if (this.opts.judge && silent >= JUDGE_AFTER_MS && !this.opts.voiceActive?.()) this.startJudge(this.pending);
      const need = this.needFor(this.pending);
      // the energy VAD still hears voice: they're mid-word even if the recogniser hasn't caught up
      // (capped, so a TV or chatter in the room can delay a turn by ~2 s at most, never hold it open)
      if (this.opts.voiceActive?.() && silent < Math.min(MAX_HOLD_MS, need + VAD_GRACE_MS)) {
        this.timer = setTimeout(check, TICK_MS);
        return;
      }
      if (silent >= need) return this.commit();
      this.timer = setTimeout(check, Math.min(TICK_MS, need - silent));
    };
    this.timer = setTimeout(check, TICK_MS);
  }

  private commit() {
    this.clear();
    const text = this.pending;
    const endAt = this.lastHeardAt || Date.now();
    this.committedTail = this.interim ? wordsOf(this.interim) : [];
    this.parts = [];
    this.interim = "";
    this.verdicts.clear();
    if (!text) return;
    const started = this.startedAt || endAt;
    this.startedAt = 0;
    this.cb.onCommit(text, endAt, started);
  }
}
