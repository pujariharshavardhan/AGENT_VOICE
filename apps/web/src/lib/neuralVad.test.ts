import { describe, expect, it } from "vitest";
import { Hysteresis } from "./neuralVad";
import { hasStopWord } from "./turnTaking";

const run = (probs: number[]) => {
  const h = new Hysteresis();
  return probs.map((p) => (h.push(p) ? "█" : "·")).join("");
};

describe("Silero hysteresis", () => {
  it("starts after 2 confident frames and ends after 6 quiet ones (gaps between words don't flap)", () => {
    //            quiet  ─ speech, short dip, speech ─  6 quiet frames → off
    expect(run([0.1, 0.9, 0.9, 0.9, 0.2, 0.2, 0.9, 0.9, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1])).toBe("··███████████··");
  });
  it("ignores a single spike (a click) and an uncertain hum", () => {
    expect(run([0.1, 0.95, 0.1, 0.1, 0.4, 0.45, 0.4])).toBe("·······");
  });
});

describe("stop words on live partials", () => {
  it("catches short stop commands, not questions about stopping", () => {
    for (const t of ["stop", "no stop", "ok wait", "AYRA enough", "hold on", "stop stop"]) expect(hasStopWord(t)).toBe(true);
    for (const t of ["how do I stop my phone from overheating", "what's the weather", "play music"]) expect(hasStopWord(t)).toBe(false);
  });
});
