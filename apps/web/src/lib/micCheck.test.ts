import { describe, expect, it } from "vitest";
import { analyse, MIC_THRESHOLDS, verdictText } from "./micCheck";

const sine = (amp: number, n = 4800, f = 220, sr = 48000) => Float32Array.from({ length: n }, (_, i) => amp * Math.sin((2 * Math.PI * f * i) / sr));

describe("analyse", () => {
  it("all zeros → silent", () => {
    const a = analyse(new Float32Array(4800));
    expect(a.verdict).toBe("silent");
    expect(a.peak).toBe(0);
    expect(a.rms).toBe(0);
  });

  it("empty input → silent", () => {
    expect(analyse([]).verdict).toBe("silent");
  });

  it("faint hiss → silent; quiet speech → too_quiet", () => {
    expect(analyse(sine(0.002)).verdict).toBe("silent");
    const q = analyse(sine(0.02)); // rms ≈ 0.014
    expect(q.verdict).toBe("too_quiet");
    expect(q.loudRms).toBeLessThan(MIC_THRESHOLDS.quietRms);
  });

  it("healthy level → good", () => {
    const a = analyse(sine(0.3));
    expect(a.verdict).toBe("good");
    expect(a.peak).toBeCloseTo(0.3, 2);
    expect(a.rms).toBeCloseTo(0.3 / Math.SQRT2, 2);
    expect(a.clipRatio).toBe(0);
  });

  it("full-scale square-ish signal → clipping", () => {
    const a = analyse(Float32Array.from({ length: 4800 }, (_, i) => (i % 20 < 10 ? 1 : -1)));
    expect(a.clipRatio).toBe(1);
    expect(a.verdict).toBe("clipping");
  });

  it("a few stray full-scale samples are not clipping", () => {
    const s = sine(0.3, 48000);
    s[100] = 1;
    s[200] = -1;
    expect(analyse(s).verdict).toBe("good");
  });

  it("uses the loudest frame, so pauses don't make speech 'too quiet'", () => {
    const frames = [new Float32Array(1024), new Float32Array(1024), sine(0.2, 1024), new Float32Array(1024)];
    const a = analyse(frames);
    expect(a.verdict).toBe("good");
    expect(a.rms).toBeLessThan(a.loudRms);
  });

  it("every verdict has plain-language text", () => {
    for (const v of ["silent", "too_quiet", "clipping", "good"] as const) expect(verdictText(v).title.length).toBeGreaterThan(3);
  });
});
