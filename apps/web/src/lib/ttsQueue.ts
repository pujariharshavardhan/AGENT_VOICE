/**
 * Clause queue with prefetch for server TTS (pure; unit-tested).
 * Synthesis for the next clause(s) starts while the current one plays, so gaps between
 * clauses are just decode time. clear() aborts every in-flight request (barge-in).
 */
export interface QueuedClause<T> {
  id: number;
  text: string;
  turnId: string | null;
  /** started lazily by the prefetch window */
  data: Promise<T> | null;
  controller: AbortController;
}

export class PrefetchQueue<T> {
  private items: QueuedClause<T>[] = [];
  private seq = 0;

  constructor(
    private fetcher: (text: string, signal: AbortSignal, turnId?: string | null) => Promise<T>,
    /** how many clauses (including the head) may be synthesising at once */
    private window = 2,
  ) {}

  get length(): number {
    return this.items.length;
  }

  /** texts waiting (head first) — for tests and heard-text bookkeeping */
  get texts(): string[] {
    return this.items.map((i) => i.text);
  }

  /** number of clauses whose synthesis has started */
  get started(): number {
    return this.items.filter((i) => i.data !== null).length;
  }

  push(text: string, turnId: string | null = null): void {
    this.items.push({ id: ++this.seq, text, turnId, data: null, controller: new AbortController() });
    this.fill();
  }

  /** Take the head clause (its synthesis is already running) and advance the window. */
  shift(): QueuedClause<T> | null {
    const head = this.items.shift() ?? null;
    if (head && !head.data) head.data = this.start(head);
    this.fill();
    return head;
  }

  /** Remove queued clauses for a turn (turn interrupted server-side). */
  dropTurn(turnId: string): void {
    this.items = this.items.filter((i) => {
      if (i.turnId !== turnId) return true;
      i.controller.abort();
      return false;
    });
    this.fill();
  }

  clear(): void {
    for (const i of this.items) i.controller.abort();
    this.items = [];
  }

  private start(item: QueuedClause<T>): Promise<T> {
    const p = this.fetcher(item.text, item.controller.signal, item.turnId);
    p.catch(() => undefined); // consumers handle; avoid unhandled rejections for prefetched items
    return p;
  }

  private fill(): void {
    for (let i = 0; i < this.items.length && i < this.window; i++) {
      const it = this.items[i]!;
      if (!it.data) it.data = this.start(it);
    }
  }
}

/** Minimal shape of SpeechSynthesisVoice that we need (keeps this testable in node). */
export interface VoiceLike {
  name: string;
  lang: string;
  voiceURI: string;
  localService: boolean;
}

/** Browser voices known to be female / male (Windows, macOS, Chrome, Edge). */
const FEMALE_VOICE = /\b(female|zira|hazel|susan|heera|aria|jenny|sonia|libby|maisie|michelle|ana|emma|ava|natasha|clara|neerja|samantha|victoria|karen|moira|tessa|fiona|veena|kate|serena|allison)\b|google us english|google uk english female/i;
const MALE_VOICE = /\b(male|david|mark|george|ravi|guy|ryan|thomas|william|christopher|eric|roger|steffan|brian|andrew|prabhat|daniel|alex|fred|oliver|arthur|rishi|aaron)\b/i;

export function voiceGender(name: string): "female" | "male" | "unknown" {
  if (/\bfemale\b/i.test(name)) return "female";
  if (MALE_VOICE.test(name)) return "male";
  return FEMALE_VOICE.test(name) ? "female" : "unknown";
}

/**
 * Pick the browser voice: the one chosen in Settings, otherwise the most natural FEMALE voice (the house voice is
 * female; a male voice is never picked automatically while a female one exists). Natural/Neural/Online names first,
 * then en-GB / en-IN / en-US, then anything English.
 *
 * `lang` (BCP-47, e.g. "hi-IN"): the language about to be spoken. For a non-English language a voice of that
 * language wins over every English voice — a female one first — because an English voice cannot read Devanagari or
 * Tamil. For an English variant ("en-US") the exact region gets a bonus before the en-GB / en-IN order applies.
 */
export function pickBestVoice<V extends VoiceLike>(voices: V[], preferredURI?: string | null, lang?: string | null): V | null {
  if (preferredURI) {
    const v = voices.find((x) => x.voiceURI === preferredURI);
    if (v) return v;
  }
  const norm = (t: string) => t.replace(/_/g, "-").toLowerCase();
  const want = lang ? norm(lang) : "";
  const wantBase = want.split("-")[0] ?? "";
  if (wantBase && wantBase !== "en") {
    const fam = (b: string) => (b === "mr" || b === "ne" ? "hi" : b);
    const same = voices.filter((v) => norm(v.lang).split("-")[0] === wantBase);
    const family = same.length ? same : voices.filter((v) => fam(norm(v.lang).split("-")[0] ?? "") === fam(wantBase));
    if (family.length) {
      return bestBy(family, (v) => {
        let s = 0;
        const g = voiceGender(v.name);
        if (g === "female") s += 1000;
        else if (g === "male") s -= 1000;
        if (norm(v.lang) === want) s += 50;
        if (/natural|neural/i.test(v.name)) s += 100;
        else if (/online/i.test(v.name)) s += 80;
        if (/google/i.test(v.name)) s += 3;
        return s;
      });
    }
  }
  const en = voices.filter((v) => /^en(-|_|$)/i.test(v.lang));
  const pool = en.length ? en : voices;
  return bestBy(pool, (v) => {
    let s = 0;
    const g = voiceGender(v.name);
    if (g === "female") s += 1000;
    else if (g === "male") s -= 1000;
    if (/natural|neural/i.test(v.name)) s += 100;
    else if (/online/i.test(v.name)) s += 80;
    if (wantBase === "en" && norm(v.lang) === want) s += 15;
    if (/en[-_]gb/i.test(v.lang)) s += 12;
    else if (/en[-_]in/i.test(v.lang)) s += 10;
    else if (/en[-_]us/i.test(v.lang)) s += 8;
    if (/google/i.test(v.name)) s += 3;
    return s;
  });
}

function bestBy<V>(pool: V[], score: (v: V) => number): V | null {
  let best: V | null = null;
  let bestScore = -Infinity;
  for (const v of pool) {
    const sc = score(v);
    if (sc > bestScore) {
      best = v;
      bestScore = sc;
    }
  }
  return best;
}

/** Text of a clause the listener actually heard, given how far playback got (0–1), cut at a word boundary. */
export function heardPortion(text: string, fraction: number): string {
  const f = Math.max(0, Math.min(1, fraction));
  if (f >= 1) return text;
  const cut = Math.floor(text.length * f);
  // a cut landing exactly on a space keeps the whole word before it
  if (text[cut] === " ") return text.slice(0, cut).trim();
  const sp = text.lastIndexOf(" ", cut);
  return text.slice(0, sp > 0 ? sp : 0).trim();
}

/* ---------- speech policy, dedupe and echo helpers (pure; unit-tested) ---------- */

/** Who started a turn: the user by voice, the user by typing, AYRA itself (follow-ups, proactive), or a resync replay. */
export type TurnOrigin = "voice" | "text" | "aria" | "replay";

export interface SpeechPolicyInput {
  /** master "Speak replies" switch */
  speakReplies: boolean;
  /** full-screen voice mode is open */
  voiceMode: boolean;
  /** hands-free listening is on (a voice conversation outside voice mode) */
  handsFree: boolean;
  /** "Read answers aloud" for typed messages (default off) */
  readAloudTyped: boolean;
  origin: TurnOrigin;
}

/**
 * Audio output is allowed only when (a) voice mode is open, (b) the turn was started by voice, or
 * (c) the user turned on "Read answers aloud". AYRA-initiated speech (follow-ups, proactive, timers)
 * follows the same rule; a hands-free session counts as a voice conversation for it.
 * History replayed after a reconnect is never spoken.
 */
export function speechAllowed(p: SpeechPolicyInput): boolean {
  if (!p.speakReplies) return false;
  if (p.origin === "replay") return false;
  if (p.voiceMode) return true;
  if (p.origin === "voice") return true;
  if (p.origin === "text") return p.readAloudTyped;
  return p.readAloudTyped || p.handsFree;
}

/** Normalise a clause for duplicate detection (case, punctuation and spacing do not matter). */
export function normalizeClause(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s]/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
}

/** Insertion-ordered set that forgets its oldest entries past `max`. */
export class BoundedSet<T> {
  private items = new Set<T>();
  constructor(private max = 500) {}
  has(v: T): boolean {
    return this.items.has(v);
  }
  add(v: T): void {
    if (this.items.has(v)) return;
    this.items.add(v);
    if (this.items.size > this.max) this.items.delete(this.items.values().next().value as T);
  }
  delete(v: T): void {
    this.items.delete(v);
  }
  get size(): number {
    return this.items.size;
  }
}

/**
 * Echo guard: is a recognition partial most likely AYRA's own voice coming back through the mic?
 * True when most of the partial's words appear, in order-insensitive fuzzy form, in what AYRA is
 * currently saying (or just said). Short partials need a full match.
 */
export function isLikelyEcho(partial: string, spoken: string[], threshold = 0.7): boolean {
  const words = normalizeClause(partial).split(" ").filter(Boolean);
  if (!words.length) return false;
  const pool = new Set(normalizeClause(spoken.join(" ")).split(" ").filter(Boolean));
  if (!pool.size) return false;
  const stem = (w: string) => w.replace(/(ing|ed|es|s)$/, "");
  const stems = new Set([...pool].map(stem));
  let hits = 0;
  for (const w of words) if (pool.has(w) || stems.has(stem(w))) hits++;
  const ratio = hits / words.length;
  return words.length <= 2 ? ratio === 1 : ratio >= threshold;
}
