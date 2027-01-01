import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  LangSwitcher,
  STORAGE_KEY,
  _resetAutoLang,
  currentSpeechLang,
  detectScriptLang,
  getSpeechLangPref,
  noteRecognized,
  setSpeechLangPref,
  subscribeSpeechLang,
} from "./speechLang";
import { pickBestVoice, type VoiceLike } from "./ttsQueue";

/** In-memory localStorage for node. */
class MemStorage {
  private m = new Map<string, string>();
  getItem(k: string) {
    return this.m.has(k) ? this.m.get(k)! : null;
  }
  setItem(k: string, v: string) {
    this.m.set(k, String(v));
  }
  removeItem(k: string) {
    this.m.delete(k);
  }
  clear() {
    this.m.clear();
  }
}

const v = (name: string, lang: string): VoiceLike => ({ name, lang, voiceURI: name, localService: true });

describe("script detection", () => {
  it("names the dominant Indian script and refuses mixed text", () => {
    expect(detectScriptLang("नमस्ते, आप कैसे हैं").lang).toBe("hi-IN");
    expect(detectScriptLang("வணக்கம் நண்பரே").lang).toBe("ta-IN");
    expect(detectScriptLang("Hello there").lang).toBe("en");
    expect(detectScriptLang("hello नमस्ते").lang).toBeNull();
    expect(detectScriptLang("123 !!").lang).toBeNull();
  });
});

describe("LangSwitcher hysteresis", () => {
  it("switches only after two consecutive confident detections of the same other language", () => {
    const s = new LangSwitcher("en");
    expect(s.observe("hi-IN", 0.95)).toBe(false);
    expect(s.current).toBe("en");
    expect(s.observe("hi-IN", 0.9)).toBe(true);
    expect(s.current).toBe("hi-IN");
  });

  it("an unconfident, ambiguous or different detection breaks the streak", () => {
    const s = new LangSwitcher("en");
    s.observe("hi-IN", 0.9);
    s.observe("hi-IN", 0.3); // not confident
    expect(s.observe("hi-IN", 0.9)).toBe(false);
    s.observe(null, 0); // ambiguous
    expect(s.observe("hi-IN", 0.9)).toBe(false);
    s.observe("ta-IN", 0.9); // another language restarts the count
    expect(s.observe("hi-IN", 0.9)).toBe(false);
    expect(s.current).toBe("en");
    s.observe("en", 0.9); // same as current: streak cleared
    expect(s.observe("hi-IN", 0.9)).toBe(false);
    expect(s.observe("hi-IN", 0.9)).toBe(true);
  });

  it("treats Marathi and Hindi (both Devanagari) as one, so it does not flip between them", () => {
    const s = new LangSwitcher("mr-IN");
    expect(s.observe("hi-IN", 1)).toBe(false);
    expect(s.observe("hi-IN", 1)).toBe(false);
    expect(s.current).toBe("mr-IN");
  });
});

describe("speech language preference", () => {
  beforeEach(() => {
    (globalThis as { localStorage?: unknown }).localStorage = new MemStorage();
    _resetAutoLang();
  });
  afterEach(() => {
    delete (globalThis as { localStorage?: unknown }).localStorage;
  });

  it("persists a pinned language and returns it", () => {
    expect(getSpeechLangPref()).toBe("auto");
    expect(currentSpeechLang()).toBeNull();
    setSpeechLangPref("hi-IN");
    expect(localStorage.getItem(STORAGE_KEY)).toBe("hi-IN");
    expect(currentSpeechLang()).toBe("hi-IN");
    // a pinned language is never auto-switched
    expect(noteRecognized("Hello there my friend")).toBe(false);
    expect(noteRecognized("Hello there my friend")).toBe(false);
    expect(currentSpeechLang()).toBe("hi-IN");
    setSpeechLangPref("auto");
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
  });

  it("ignores garbage in storage", () => {
    localStorage.setItem(STORAGE_KEY, "xx-YY");
    expect(getSpeechLangPref()).toBe("auto");
  });

  it("auto follows the user after two confident utterances and notifies listeners", () => {
    const seen: (string | null)[] = [];
    const off = subscribeSpeechLang((_p, cur) => seen.push(cur));
    expect(noteRecognized("मुझे आज का मौसम बताओ")).toBe(false);
    expect(currentSpeechLang()).toBeNull();
    expect(noteRecognized("और कल का भी बताना")).toBe(true);
    expect(currentSpeechLang()).toBe("hi-IN");
    expect(seen).toEqual(["hi-IN"]);
    // low recogniser confidence does not count
    expect(noteRecognized("What's the weather like", 0.2)).toBe(false);
    expect(noteRecognized("And tomorrow as well", 0.9)).toBe(false);
    expect(noteRecognized("Thanks a lot for that", 0.9)).toBe(true);
    expect(currentSpeechLang()).toBeNull(); // back to the default English
    off();
  });
});

describe("pickBestVoice with a language", () => {
  const voices = [
    v("Microsoft Sonia Online (Natural) - English (UK)", "en-GB"),
    v("Microsoft Madhur Online (Natural) - Hindi (India) male", "hi-IN"),
    v("Microsoft Swara Online (Natural) - Hindi (India) female", "hi-IN"),
    v("Google हिन्दी", "hi-IN"),
    v("Microsoft Heera - English (India)", "en-IN"),
  ];

  it("prefers a female voice whose language matches", () => {
    expect(pickBestVoice(voices, null, "hi-IN")!.name).toMatch(/Swara/);
  });

  it("uses a matching voice even of unknown gender rather than an English voice", () => {
    const only = [v("Microsoft Sonia Online (Natural)", "en-GB"), v("Google हिन्दी", "hi-IN")];
    expect(pickBestVoice(only, null, "hi-IN")!.name).toBe("Google हिन्दी");
  });

  it("Marathi falls back to a Hindi (Devanagari) voice", () => {
    expect(pickBestVoice(voices, null, "mr-IN")!.lang).toBe("hi-IN");
  });

  it("with no voice for the language, keeps the English female preference", () => {
    expect(pickBestVoice(voices, null, "ta-IN")!.name).toMatch(/Sonia/);
  });

  it("without a language the old behaviour is unchanged", () => {
    expect(pickBestVoice([v("Hindi", "hi-IN"), v("Ravi", "en-IN")])!.name).toBe("Ravi");
    expect(pickBestVoice(voices)!.name).toMatch(/Sonia/);
  });

  it("an English variant gets its region first; a chosen voice still wins", () => {
    const en = [v("Microsoft Zira", "en-US"), v("Microsoft Hazel", "en-GB")];
    expect(pickBestVoice(en, null, "en-US")!.name).toBe("Microsoft Zira");
    expect(pickBestVoice(en, null)!.name).toBe("Microsoft Hazel");
    expect(pickBestVoice(voices, "Microsoft Heera - English (India)", "hi-IN")!.name).toMatch(/Heera/);
  });
});
