import { describe, expect, it } from "vitest";
import { stripWakePhrase } from "./asr";
import { heardPortion, pickBestVoice, PrefetchQueue } from "./ttsQueue";
import { cardTitle, dayLabel, faviconFor, fmtAmount, weatherGlyph } from "./cards";
import { initialSessionState, sessionReducer, cardsForTurn } from "../store/sessionReducer";
import type { SessionEvent } from "../contracts/events";

describe("wake word stripping", () => {
  it("accepts every wake word and strips it", () => {
    expect(stripWakePhrase("Hey AYRA, what's the weather?")).toBe("what's the weather?");
    expect(stripWakePhrase("aria open youtube")).toBe("open youtube");
    expect(stripWakePhrase("Hey Jarvis define serendipity")).toBe("define serendipity");
    expect(stripWakePhrase("Jarvis, convert 100 dollars to rupees")).toBe("convert 100 dollars to rupees");
  });
  it("returns empty string for the wake word alone and null without it", () => {
    expect(stripWakePhrase("Hey Jarvis")).toBe("");
    expect(stripWakePhrase("what time is it")).toBeNull();
    expect(stripWakePhrase("ariadne is a name")).toBeNull();
  });
});

describe("PrefetchQueue (server TTS clause queue)", () => {
  function makeFetcher() {
    const calls: string[] = [];
    const aborted: string[] = [];
    const fetcher = (text: string, signal: AbortSignal) => {
      calls.push(text);
      signal.addEventListener("abort", () => aborted.push(text));
      return Promise.resolve(text.toUpperCase());
    };
    return { calls, aborted, fetcher };
  }

  it("prefetches up to the window and advances on shift", async () => {
    const f = makeFetcher();
    const q = new PrefetchQueue<string>(f.fetcher, 2);
    q.push("one", "t1");
    q.push("two", "t1");
    q.push("three", "t1");
    expect(f.calls).toEqual(["one", "two"]);
    const head = q.shift()!;
    expect(await head.data).toBe("ONE");
    expect(f.calls).toEqual(["one", "two", "three"]); // window slid forward
    expect(q.texts).toEqual(["two", "three"]);
  });

  it("clear() aborts everything (barge-in) and dropTurn removes one turn", () => {
    const f = makeFetcher();
    const q = new PrefetchQueue<string>(f.fetcher, 2);
    q.push("a", "t1");
    q.push("b", "t2");
    q.push("c", "t2");
    q.dropTurn("t2");
    expect(q.texts).toEqual(["a"]);
    expect(f.aborted).toEqual(["b"]);
    q.clear();
    expect(q.length).toBe(0);
    expect(f.aborted).toEqual(["b", "a"]);
    expect(q.shift()).toBeNull();
  });
});

describe("voice selection and heard text", () => {
  const v = (name: string, lang: string) => ({ name, lang, voiceURI: name, localService: false });
  it("prefers a female voice, then natural/neural/online, then en-GB/IN/US", () => {
    expect(pickBestVoice([v("Microsoft David", "en-US"), v("Microsoft Sonia Online (Natural) - English (UK)", "en-GB")])!.name).toMatch(/Natural/);
    // female by default: never the male voice automatically, even a "Natural" one
    expect(pickBestVoice([v("Google US English", "en-US"), v("Google UK English Male", "en-GB")])!.name).toBe("Google US English");
    expect(pickBestVoice([v("Microsoft Guy Online (Natural)", "en-US"), v("Microsoft Zira", "en-US")])!.name).toBe("Microsoft Zira");
    expect(pickBestVoice([v("Google UK English Male", "en-GB"), v("Google UK English Female", "en-GB")])!.name).toBe("Google UK English Female");
    expect(pickBestVoice([v("Hindi", "hi-IN"), v("Ravi", "en-IN")])!.name).toBe("Ravi");
    expect(pickBestVoice([v("A", "en-US"), v("B", "en-GB")], "A")!.name).toBe("A");
    expect(pickBestVoice([])).toBeNull();
  });
  it("cuts heard text at a word boundary", () => {
    expect(heardPortion("The penalty is capped at eight percent", 0.5)).toBe("The penalty is");
    expect(heardPortion("abc def", 1)).toBe("abc def");
    expect(heardPortion("abc def", 0)).toBe("");
  });
});

describe("card helpers", () => {
  it("maps weather icons/conditions to glyphs", () => {
    expect(weatherGlyph("10d", "light rain")).toBe("rain");
    expect(weatherGlyph("", "Partly cloudy")).toBe("cloud-sun");
    expect(weatherGlyph("", "Overcast")).toBe("cloud");
    expect(weatherGlyph("", "Thunderstorm")).toBe("storm");
    expect(weatherGlyph("", "Clear")).toBe("sun");
  });
  it("formats titles, amounts, days, favicons", () => {
    expect(cardTitle({ kind: "conversion", from: "USD", to: "INR", amount: 100, result: 8350, rate: 83.5, asOf: "" })).toBe("100 USD → INR");
    expect(fmtAmount(8350.123)).toBe("8,350");
    expect(fmtAmount(83.456)).toBe("83.46");
    expect(dayLabel("2026-11-28", new Date("2026-11-28T09:00:00"))).toBe("Today");
    expect(faviconFor("https://www.bbc.co.uk/news")).toContain("domain=www.bbc.co.uk");
  });
});

describe("card events in the session reducer", () => {
  let seq = 0;
  const ev = (turnId: string | null, card: unknown) =>
    ({ sessionId: "s", turnId, seq: ++seq, ts: "2026-11-28T09:00:00Z", t: "card", card }) as unknown as SessionEvent;

  it("attaches cards to their turn (creating the answer slot) and tracks the latest", () => {
    const entity = { kind: "entity", title: "Narendra Modi", description: "PM", facts: [], source: { title: "Wikipedia", url: "https://en.wikipedia.org" } };
    let s = sessionReducer(initialSessionState("s"), ev("t1", entity));
    expect(cardsForTurn(s, "t1")).toHaveLength(1);
    expect(s.timeline.map((i) => i.kind)).toEqual(["answer"]);
    expect(s.latestCard?.card.kind).toBe("entity");
    s = sessionReducer(s, ev(null, { kind: "action", title: "Opened YouTube in Chrome", detail: "", icon: "browser" }));
    expect(s.timeline.map((i) => i.kind)).toEqual(["answer", "card"]);
    expect(s.latestCard?.card.kind).toBe("action");
  });

  it("ignores malformed cards", () => {
    const s0 = initialSessionState("s");
    const s = sessionReducer(s0, ev("t1", null));
    expect(s.timeline).toEqual([]);
    expect(s.latestCard).toBeNull();
  });
});
