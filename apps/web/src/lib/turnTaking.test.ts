import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanTranscript, estimateTone, holdMs, isNoise, isStopCommand, splitSubmitCue, TurnTaker } from "./turnTaking";
import { updateVad } from "./audio";
import { vad } from "../core/levels";

describe("transcript clean-up", () => {
  it("removes fillers and stutters but keeps meaning", () => {
    expect(cleanTranscript("um so I I want uh to book a flight")).toBe("so I want to book a flight");
    expect(cleanTranscript("hmm, what's the weather")).toBe("what's the weather");
    expect(cleanTranscript("do you know the umbrella song")).toBe("do you know the umbrella song");
  });
  it("treats fillers, sounds and unsure fragments as noise", () => {
    expect(isNoise("uh")).toBe(true);
    expect(isNoise("hmm mm")).toBe(true);
    expect(isNoise("[noise]")).toBe(true);
    expect(isNoise("a")).toBe(true);
    expect(isNoise("the car", 0.2)).toBe(true);
    expect(isNoise("open notepad", 0.9)).toBe(false);
  });
  it("recognises stop commands only when said on their own", () => {
    expect(isStopCommand("stop")).toBe(true);
    expect(isStopCommand("Okay stop.")).toBe(true);
    expect(isStopCommand("hey ayra, wait")).toBe(true);
    expect(isStopCommand("how do I stop my phone from overheating")).toBe(false);
  });
  it("splits a spoken send cue", () => {
    expect(splitSubmitCue("write an email to Raj send")).toEqual({ text: "write an email to Raj", cue: true });
    expect(splitSubmitCue("press enter")).toEqual({ text: "press", cue: true });
    expect(splitSubmitCue("what is a send button").cue).toBe(false);
  });
});

describe("endpointing", () => {
  it("waits longer for unfinished sentences", () => {
    expect(holdMs("I want to book a flight to", 700)).toBeGreaterThanOrEqual(2000);
    expect(holdMs("and", 700)).toBeGreaterThanOrEqual(2000);
    expect(holdMs("open youtube", 700)).toBe(700);
    expect(holdMs("thank you", 700)).toBe(700);
    expect(holdMs("play some music please", 700)).toBe(700);
  });

  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  function taker(mode: "auto" | "keyword" = "auto", active = () => false) {
    const commits: string[] = [];
    const stops: number[] = [];
    const t = new TurnTaker({ onCommit: (x) => commits.push(x), onPending: () => undefined, onStopCommand: () => stops.push(1) },
      { mode, patienceMs: 700, voiceActive: active });
    return { t, commits, stops };
  }

  it("joins a sentence split by a pause mid-thought into one turn", () => {
    const { t, commits } = taker();
    t.pushInterim("book a table for");
    vi.advanceTimersByTime(1500);               // thinking after "for": not the end
    expect(commits).toEqual([]);
    t.pushInterim("book a table for two at eight");
    vi.advanceTimersByTime(1100);
    expect(commits).toEqual(["book a table for two at eight"]);
  });

  it("answers fast: commits ~1 s after the last word, without waiting for the recogniser's final", () => {
    const { t, commits } = taker();
    t.pushInterim("what's the weather in Delhi");
    vi.advanceTimersByTime(500);
    expect(commits).toEqual([]);
    vi.advanceTimersByTime(400);
    expect(commits).toEqual(["what's the weather in Delhi"]);
    t.pushFinal("what's the weather in Delhi");   // the late final is not sent twice
    vi.advanceTimersByTime(3000);
    expect(commits).toHaveLength(1);
  });

  it("waits while the energy VAD still hears speech, but only up to a cap", () => {
    let speaking = true;
    const { t, commits } = taker("auto", () => speaking);
    t.pushInterim("tell me about the history of Rome");
    vi.advanceTimersByTime(2000);
    expect(commits).toEqual([]);                // still voicing
    speaking = false;
    vi.advanceTimersByTime(200);
    expect(commits).toEqual(["tell me about the history of Rome"]);
    speaking = true;                             // a TV that never stops can't hold a turn open forever
    t.pushInterim("and Greece please");
    vi.advanceTimersByTime(3500);
    expect(commits).toHaveLength(2);
  });

  it("send-word mode only sends on the cue", () => {
    const { t, commits } = taker("keyword");
    t.pushFinal("draft a note about the meeting");
    vi.advanceTimersByTime(20_000);
    expect(commits).toEqual([]);
    t.pushFinal("with three action items send");
    expect(commits).toEqual(["draft a note about the meeting with three action items"]);
  });

  it("a lone stop is a command, never a prompt; noise is dropped", () => {
    const { t, commits, stops } = taker();
    t.pushFinal("stop");
    t.pushFinal("uh");
    vi.advanceTimersByTime(5000);
    expect(stops).toEqual([1]);
    expect(commits).toEqual([]);
  });
});

describe("energy VAD", () => {
  it("learns a steady background noise and ignores it", () => {
    let now = 0;
    for (let i = 0; i < 3000; i++) updateVad(0.45, (now += 16));     // a fan for ~50 s
    expect(vad.active).toBe(false);
    updateVad(0.8, (now += 16));                                      // a voice over it
    expect(vad.active).toBe(true);
  });
});

describe("tone", () => {
  it("estimates a style hint from words and loudness", () => {
    expect(estimateTone("why is this not working again")).toBe("frustrated");
    expect(estimateTone("I need it right now, urgent")).toBe("urgent");
    expect(estimateTone("I don't understand what you mean")).toBe("confused");
    expect(estimateTone("what's the weather today")).toBe("neutral");
  });
});

describe("semantic end-of-turn (a model judges whether the thought is finished)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vad.active = false;
  });
  afterEach(() => vi.useRealTimers());

  const make = (verdict: (t: string) => boolean | null, delay = 300) => {
    const commits: string[] = [];
    const asked: string[] = [];
    const t = new TurnTaker(
      { onCommit: (x) => commits.push(x), onPending: () => undefined, onStopCommand: () => undefined },
      {
        mode: "auto", patienceMs: 700, voiceActive: () => false,
        judge: (x) => {
          asked.push(x);
          return new Promise((r) => setTimeout(() => r(verdict(x)), delay));
        },
      },
    );
    return { t, commits, asked };
  };

  it("waits through a thinking pause mid-sentence, then takes the whole sentence", async () => {
    const { t, commits } = make((x) => !/please$/.test(x));
    t.pushFinal("could you please");
    await vi.advanceTimersByTimeAsync(2500);              // 2.5 s of quiet: an old 0.7 s rule would have sent it
    expect(commits).toEqual([]);
    t.pushFinal("play Believer on YouTube");
    await vi.advanceTimersByTimeAsync(1200);
    expect(commits).toEqual(["could you please play Believer on YouTube"]);
  });

  it("sends a finished sentence promptly once judged complete", async () => {
    const { t, commits, asked } = make(() => true);
    t.pushFinal("what's the weather in Delhi");
    await vi.advanceTimersByTimeAsync(800);
    expect(asked).toEqual(["what's the weather in Delhi"]);
    expect(commits).toEqual(["what's the weather in Delhi"]);
  });

  it("still ends the turn if the speaker never continues", async () => {
    const { t, commits } = make(() => false);
    t.pushFinal("so basically what I was thinking is");
    await vi.advanceTimersByTimeAsync(4000);
    expect(commits).toEqual(["so basically what I was thinking is"]);
  });

  it("falls back to the timing rule when the judge is unavailable", async () => {
    const { t, commits } = make(() => null, 50);
    t.pushFinal("what's the weather in Delhi today?");
    await vi.advanceTimersByTimeAsync(1000);
    expect(commits).toEqual(["what's the weather in Delhi today?"]);
  });
});

describe("repeated phrases are one request", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());
  it("merges re-delivered / repeated versions of the same phrase", async () => {
    const commits: string[] = [];
    const t = new TurnTaker({ onCommit: (x) => commits.push(x), onPending: () => undefined, onStopCommand: () => undefined },
      { mode: "auto", patienceMs: 700, voiceActive: () => false });
    t.pushFinal("open Microsoft Word");
    t.pushFinal("open Microsoft");
    t.pushFinal("open Microsoft Word");
    await vi.advanceTimersByTimeAsync(3000);
    expect(commits).toEqual(["open Microsoft Word"]);
    t.pushFinal("could you please");
    t.pushFinal("could you please open Word");
    await vi.advanceTimersByTimeAsync(3000);
    expect(commits[1]).toBe("could you please open Word");
  });
});
