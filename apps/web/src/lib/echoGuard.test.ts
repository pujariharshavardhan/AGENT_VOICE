import { describe, expect, it, vi } from "vitest";
import { bandEdges, bandMagnitudes, EchoGuard, EchoGuardRunner, peekAnalyser } from "./echoGuard";

/** Deterministic PRNG so the synthetic spectra are the same on every run. */
function rng(seed: number) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}

/** A voiced, speech-like band vector: a formant-ish bump at a random band plus a sloped floor. */
function voice(r: () => number, level = 1, centre = Math.floor(r() * 8)): number[] {
  return Array.from({ length: 8 }, (_, b) => level * (0.15 + 0.85 * Math.exp(-((b - centre) ** 2) / 2.5) * (0.6 + 0.4 * r())) * (1 - b * 0.06));
}

const scale = (v: number[], g: number) => v.map((x) => x * g);
const add = (a: number[], b: number[]) => a.map((x, i) => x + b[i]!);
const noise = (r: () => number, amp: number) => Array.from({ length: 8 }, () => amp * r());

/** Feed `frames` frames of AYRA speaking; the mic hears her through a 0.3× path delayed by `delay` frames. */
function runEcho(guard: EchoGuard, r: () => number, frames: number, delay: number, userAt?: (i: number) => number[] | null) {
  const outs: number[][] = [];
  const verdicts: { user: boolean; residual: number }[] = [];
  for (let i = 0; i < frames; i++) {
    const out = voice(r);
    outs.push(out);
    const delayed = outs[i - delay];
    let mic = delayed ? add(scale(delayed, 0.3), noise(r, 0.004)) : noise(r, 0.004);
    const u = userAt?.(i);
    if (u) mic = add(mic, u);
    const v = guard.push(out, mic);
    verdicts.push({ user: guard.isUserSpeech(true), residual: v.residual });
  }
  return verdicts;
}

describe("echo guard (synthetic band vectors)", () => {
  it("covers 0-250 ms of delay at 20 ms frames", () => {
    expect(new EchoGuard().delayFrames).toBe(14);
  });

  it("rejects echo-only frames even with VAD saying speech", () => {
    const g = new EchoGuard();
    const v = runEcho(g, rng(1), 300, 6);
    expect(v.slice(20).every((x) => !x.user)).toBe(true);
    expect(g.echoGain).not.toBeNull();
    expect(g.echoGain!).toBeGreaterThan(0.25);
    expect(g.echoGain!).toBeLessThan(0.35);
    expect(g.last!.delay).toBe(6);
    const tail = v.slice(50).map((x) => x.residual);
    expect(Math.max(...tail)).toBeLessThan(g.threshold);
  });

  it("finds echo at any delay inside the window", () => {
    for (const d of [0, 3, 12]) {
      const g = new EchoGuard();
      const v = runEcho(g, rng(10 + d), 200, d);
      expect(v.slice(20).some((x) => x.user)).toBe(false);
      expect(g.last!.delay).toBe(d);
    }
  });

  it("accepts user speech over echo (different voice) within K frames", () => {
    const g = new EchoGuard();
    const r = rng(2);
    const user = rng(99);
    const v = runEcho(g, r, 260, 5, (i) => (i >= 200 ? voice(user, 0.5) : null));
    expect(v.slice(20, 200).some((x) => x.user)).toBe(false);
    const firstUser = v.findIndex((x, i) => i >= 200 && x.user);
    expect(firstUser).toBeGreaterThanOrEqual(200 + g.opts.k - 1);
    expect(firstUser).toBeLessThan(200 + g.opts.k + 4);
    expect(v.slice(firstUser, 260).filter((x) => x.user).length).toBeGreaterThan(40);
  });

  it("accepts a voice shaped like AYRA's when it is louder than the echo path allows", () => {
    const g = new EchoGuard();
    const r = rng(3);
    // the 'user' copies the current output's shape (worst case for a pure shape test), at 3× the echo level
    let lastOut: number[] = [];
    const outs: number[][] = [];
    const users: boolean[] = [];
    for (let i = 0; i < 260; i++) {
      const out = voice(r);
      outs.push(out);
      lastOut = out;
      const d = outs[i - 4];
      let mic = d ? scale(d, 0.3) : noise(r, 0.004);
      if (i >= 200 && d) mic = add(mic, scale(d, 0.9));
      g.push(lastOut, mic);
      users.push(g.isUserSpeech(true));
    }
    expect(users.slice(20, 200).some(Boolean)).toBe(false);
    expect(users.slice(210).filter(Boolean).length).toBeGreaterThan(30);
  });

  it("needs the VAD too, and K consecutive frames", () => {
    const g = new EchoGuard({ k: 4 });
    const r = rng(4);
    for (let i = 0; i < 3; i++) g.push(null, voice(r));
    expect(g.isUserSpeech(true)).toBe(false);     // only 3 frames
    g.push(null, voice(r));
    expect(g.isUserSpeech(true)).toBe(true);
    expect(g.isUserSpeech(false)).toBe(false);    // VAD says silence
  });

  it("a silent mic is never user speech, and resets the run", () => {
    const g = new EchoGuard({ k: 2 });
    const r = rng(5);
    g.push(null, voice(r));
    g.push(null, voice(r));
    expect(g.isUserSpeech(true)).toBe(true);
    g.push(voice(r), new Array(8).fill(0));
    expect(g.isUserSpeech(true)).toBe(false);
  });

  it("echo tail: AYRA just stopped, her last words still in the ring are recognised", () => {
    const g = new EchoGuard();
    const r = rng(6);
    const outs: number[][] = [];
    for (let i = 0; i < 120; i++) {
      const out = voice(r);
      outs.push(out);
      const d = outs[i - 8];
      g.push(out, d ? scale(d, 0.3) : noise(r, 0.004));
    }
    // output stops; the mic still hears the last 8 frames through the delayed path
    const users: boolean[] = [];
    for (let j = 0; j < 8; j++) {
      g.push(null, scale(outs[120 - 8 + j]!, 0.3));
      users.push(g.isUserSpeech(true));
    }
    expect(users.some(Boolean)).toBe(false);
  });
});

describe("band reduction", () => {
  it("log-spaced edges from 300 Hz to 4 kHz", () => {
    const e = bandEdges(8, 300, 4000);
    expect(e).toHaveLength(9);
    expect(e[0]).toBeCloseTo(300);
    expect(e[8]).toBeCloseTo(4000);
    expect(e[2]! / e[1]!).toBeCloseTo(e[1]! / e[0]!);
  });

  it("a 1 kHz tone lands in its band; out-of-range bins are ignored", () => {
    const sr = 48000;
    const fft = 1024;
    const db = new Float32Array(fft / 2).fill(-Infinity);
    const bin = Math.round(1000 / (sr / fft));
    db[bin] = -20;
    db[2] = 0; // ~94 Hz: below the range
    const edges = bandEdges();
    const m = bandMagnitudes(db, sr, fft, edges);
    const band = edges.findIndex((f, i) => 1000 >= f && 1000 < edges[i + 1]!);
    expect(m[band]).toBeCloseTo(Math.sqrt(10 ** -2));
    expect(Array.from(m).filter((_x, i) => i !== band).every((x) => x === 0)).toBe(true);
  });

  it("peekAnalyser only returns analyser-like objects", () => {
    expect(peekAnalyser(null)).toBeNull();
    expect(peekAnalyser({ analyser: 3 })).toBeNull();
    const fake = { getFloatFrequencyData: () => undefined };
    expect(peekAnalyser({ analyser: fake })).toBe(fake);
  });
});

describe("EchoGuardRunner with a silent output analyser", () => {
  const fakeAnalyser = (db: () => number) =>
    ({
      fftSize: 1024,
      frequencyBinCount: 512,
      context: { sampleRate: 48000 },
      getFloatFrequencyData(buf: Float32Array) {
        buf.fill(db());
      },
    }) as unknown as AnalyserNode;

  it("never claims user speech when AYRA's voice never reaches the output analyser (e.g. speechSynthesis)", () => {
    vi.useFakeTimers();
    try {
      const out = fakeAnalyser(() => -Infinity); // exists, but silent: the browser voice bypasses it
      const mic = fakeAnalyser(() => -30); // the mic hears AYRA's echo loudly
      const runner = new EchoGuardRunner(() => out, () => mic, () => true);
      expect(runner.start()).toBe(true);
      vi.advanceTimersByTime(400);
      expect(runner.sampled).toBe(false);
      expect(runner.isUserSpeech()).toBe(false);
      expect(runner.userSpokeWithin(1000)).toBe(false);
      runner.stop();
      // control: once AYRA is audible on the analyser the guard has evidence and reports itself as sampled
      const loud = new EchoGuardRunner(() => fakeAnalyser(() => -20), () => mic, () => true);
      loud.start();
      vi.advanceTimersByTime(100);
      expect(loud.sampled).toBe(true);
      loud.stop();
    } finally {
      vi.useRealTimers();
    }
  });
});
