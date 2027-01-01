/**
 * Speech language: which language AYRA listens for (browser recogniser) and speaks in.
 *
 *  - The user can pin a language in Settings (persisted in localStorage), or leave it on "auto".
 *  - In auto, the language follows the user: each recognised utterance is checked for its script (Devanagari,
 *    Tamil, …). The recogniser only switches after TWO consecutive confident detections of the same, different
 *    language, so one stray word or a mis-recognition never flips it.
 *
 * Pure logic (LangSwitcher, detectScriptLang, the preference store) is unit-tested in node.
 */

export type SpeechLangPref = "auto" | "en-IN" | "en-US" | "en-GB" | "hi-IN" | "ta-IN" | "te-IN" | "bn-IN" | "mr-IN" | "kn-IN";

export const SPEECH_LANGS: { id: SpeechLangPref; label: string; native?: string }[] = [
  { id: "auto", label: "Auto — follow the language I speak" },
  { id: "en-IN", label: "English (India)" },
  { id: "en-US", label: "English (US)" },
  { id: "en-GB", label: "English (UK)" },
  { id: "hi-IN", label: "Hindi", native: "हिन्दी" },
  { id: "ta-IN", label: "Tamil", native: "தமிழ்" },
  { id: "te-IN", label: "Telugu", native: "తెలుగు" },
  { id: "bn-IN", label: "Bengali", native: "বাংলা" },
  { id: "mr-IN", label: "Marathi", native: "मराठी" },
  { id: "kn-IN", label: "Kannada", native: "ಕನ್ನಡ" },
];

const PREFS = new Set<string>(SPEECH_LANGS.map((l) => l.id));
export const STORAGE_KEY = "aria.speechLang";

/* ------------------------------------------------------------------ script detection (client side) */

/** Unicode blocks of the Indian scripts → BCP-47 tag spoken for that script. */
const BLOCKS: [number, number, string][] = [
  [0x0900, 0x097f, "hi-IN"], // Devanagari (Hindi; Marathi shares it)
  [0x0980, 0x09ff, "bn-IN"],
  [0x0a00, 0x0a7f, "pa-IN"], // Gurmukhi
  [0x0a80, 0x0aff, "gu-IN"],
  [0x0b80, 0x0bff, "ta-IN"],
  [0x0c00, 0x0c7f, "te-IN"],
  [0x0c80, 0x0cff, "kn-IN"],
  [0x0d00, 0x0d7f, "ml-IN"],
];

export interface ScriptGuess {
  /** BCP-47 tag ("hi-IN", …) or "en" for Latin; null when no script dominates */
  lang: string | null;
  /** share of letters in the dominant script (0–1) */
  confidence: number;
}

/** Which language the text is written in, judged by script. Mixed text gives `lang: null`. */
export function detectScriptLang(text: string, minLetters = 2, dominance = 0.6): ScriptGuess {
  const counts = new Map<string, number>();
  let total = 0;
  for (const ch of text ?? "") {
    const cp = ch.codePointAt(0)!;
    let key: string | null = null;
    if (cp < 0x250) key = /\p{L}/u.test(ch) ? "en" : null;
    else if (cp !== 0x0964 && cp !== 0x0965 && !/\p{N}/u.test(ch)) {
      for (const [lo, hi, tag] of BLOCKS) {
        if (cp >= lo && cp <= hi) {
          key = tag;
          break;
        }
      }
    }
    if (!key) continue;
    counts.set(key, (counts.get(key) ?? 0) + 1);
    total++;
  }
  if (total < minLetters) return { lang: null, confidence: 0 };
  let best = "";
  let n = 0;
  for (const [k, v] of counts) if (v > n) [best, n] = [k, v];
  const share = n / total;
  return share >= dominance ? { lang: best, confidence: share } : { lang: null, confidence: share };
}

/** "hi-IN" → "hi"; "en_GB" → "en". */
export function baseLang(tag: string | null | undefined): string {
  return (tag ?? "").replace("_", "-").split("-")[0]!.toLowerCase();
}

/** Same script family: Devanagari Marathi counts as "the same" as Hindi, so it doesn't flip between them. */
function sameFamily(a: string, b: string): boolean {
  const fam = (x: string) => (x === "mr" || x === "ne" ? "hi" : x);
  return fam(baseLang(a)) === fam(baseLang(b));
}

/* ------------------------------------------------------------------------------ hysteresis */

/**
 * Auto-switch with hysteresis. `observe` returns true when the language changed. A detection only counts when it
 * is confident (≥ minConfidence); an unconfident or same-language detection breaks the streak.
 */
export class LangSwitcher {
  private candidate: string | null = null;
  private streak = 0;
  constructor(
    public current: string,
    private needed = 2,
    private minConfidence = 0.6,
  ) {}

  observe(lang: string | null, confidence: number): boolean {
    if (!lang || confidence < this.minConfidence || sameFamily(lang, this.current)) {
      this.candidate = null;
      this.streak = 0;
      return false;
    }
    if (this.candidate && sameFamily(this.candidate, lang)) this.streak++;
    else {
      this.candidate = lang;
      this.streak = 1;
    }
    if (this.streak >= this.needed) {
      this.current = lang;
      this.candidate = null;
      this.streak = 0;
      return true;
    }
    return false;
  }

  reset(lang: string): void {
    this.current = lang;
    this.candidate = null;
    this.streak = 0;
  }
}

/* --------------------------------------------------------------------------------- store */

function storage(): Storage | null {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

export function getSpeechLangPref(): SpeechLangPref {
  const v = storage()?.getItem(STORAGE_KEY) ?? "auto";
  return PREFS.has(v) ? (v as SpeechLangPref) : "auto";
}

type Listener = (pref: SpeechLangPref, current: string | null) => void;
const listeners = new Set<Listener>();
/** "en" = the default English for this browser; anything else is a detected BCP-47 tag. */
const auto = new LangSwitcher("en");

function emit(): void {
  const pref = getSpeechLangPref();
  const cur = currentSpeechLang();
  for (const l of listeners) {
    try {
      l(pref, cur);
    } catch {
      /* a listener's failure must not stop the others */
    }
  }
}

export function setSpeechLangPref(pref: SpeechLangPref): void {
  if (!PREFS.has(pref)) return;
  const s = storage();
  try {
    if (pref === "auto") s?.removeItem(STORAGE_KEY);
    else s?.setItem(STORAGE_KEY, pref);
  } catch {
    /* private mode / quota: keep it for this page only */
  }
  auto.reset("en");
  emit();
}

export function subscribeSpeechLang(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/**
 * The language to listen and speak in right now: the pinned language, or in auto the detected one.
 * Null in auto while the user speaks English (callers then use their default English, e.g. en-IN in India).
 */
export function currentSpeechLang(): string | null {
  const pref = getSpeechLangPref();
  if (pref !== "auto") return pref;
  return auto.current === "en" ? null : auto.current;
}

/**
 * Feed a recognised (or typed) utterance in auto mode. `asrConfidence` (0–1, when the recogniser gives one)
 * lowers the confidence of the script guess. Returns true when the auto language just changed.
 */
export function noteRecognized(text: string, asrConfidence?: number): boolean {
  if (getSpeechLangPref() !== "auto") return false;
  const g = detectScriptLang(text, 4);
  const conf = typeof asrConfidence === "number" && asrConfidence > 0 ? Math.min(g.confidence, asrConfidence) : g.confidence;
  const changed = auto.observe(g.lang, conf);
  if (changed) emit();
  return changed;
}

/** Tests only: forget the auto-detected language. */
export function _resetAutoLang(): void {
  auto.reset("en");
}

export function speechLangLabel(tag: string | null): string {
  if (!tag) return "English";
  const hit = SPEECH_LANGS.find((l) => l.id === tag);
  if (hit) return hit.label;
  const names: Record<string, string> = { gu: "Gujarati", pa: "Punjabi", ml: "Malayalam", en: "English" };
  return names[baseLang(tag)] ?? tag;
}
