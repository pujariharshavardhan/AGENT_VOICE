import { describe, expect, it } from "vitest";
import { LiveTurns } from "./liveTurns";

/** Drives LiveTurns with a fake clock and scripted signals (40 ms ticks, like the real loop). */
function rig(judge: (t: string) => boolean | null) {
  const s = { t: 0, voiced: false, level: 0, agent: false, words: "" };
  const log: string[] = [];
  const turns = new LiveTurns(
    {
      voiced: () => s.voiced,
      level: () => s.level,
      agentSpeaking: () => s.agent,
      words: () => s.words,
      judge: async (text) => judge(text),
    },
    { onStart: (b) => log.push(b ? "start(barge-in)" : "start"), onEnd: () => log.push(`end@${s.t}`) },
    () => s.t,
  );
  const run = async (ms: number, set: Partial<typeof s> = {}) => {
    Object.assign(s, set);
    for (let i = 0; i < ms; i += 40) {
      s.t += 40;
      turns.tick();
      await Promise.resolve();
      await Promise.resolve();
    }
  };
  return { s, log, turns, run };
}

describe("live turn-taking (neural VAD + semantic end-of-turn)", () => {
  it("a thinking pause mid-sentence does NOT end the turn", async () => {
    const { log, run } = rig((t) => !/please$/.test(t));
    await run(900, { voiced: true, level: 0.6, words: "could you please" });
    await run(2400, { voiced: false, level: 0.05 });            // 2.4 s of thinking — the old 0.5 s timer cut here
    expect(log).toEqual(["start"]);
    await run(1200, { voiced: true, level: 0.6, words: "could you please write a python function" });
    await run(900, { voiced: false, level: 0.05 });
    expect(log).toHaveLength(2);
    expect(log[1]).toMatch(/^end@/);
  });

  it("replies promptly once the sentence is finished", async () => {
    const { s, log, run } = rig(() => true);
    await run(1000, { voiced: true, level: 0.6, words: "what's the weather in Delhi" });
    const stop = s.t;
    await run(1000, { voiced: false, level: 0.05 });
    const endAt = Number(log[1]!.split("@")[1]);
    expect(endAt - stop).toBeLessThanOrEqual(760);               // ~650 ms of quiet, not seconds
  });

  it("still ends a turn when the judge is unavailable", async () => {
    const { log, run } = rig(() => null);
    await run(800, { voiced: true, level: 0.6, words: "hello there" });
    await run(1800, { voiced: false, level: 0.05 });
    expect(log).toHaveLength(2);
  });

  it("gives up waiting after a long silence even mid-thought", async () => {
    const { log, run } = rig(() => false);
    await run(800, { voiced: true, level: 0.6, words: "so basically what I was thinking is" });
    await run(3600, { voiced: false, level: 0.05 });
    expect(log).toHaveLength(2);
  });

  it("ignores a click or a cough", async () => {
    const { log, run } = rig(() => true);
    await run(80, { voiced: true, level: 0.7 });
    await run(600, { voiced: false, level: 0.05 });
    expect(log).toEqual([]);
  });

  it("AYRA's own echo never opens a turn; the user's louder voice over it is a barge-in", async () => {
    const { log, run } = rig(() => true);
    await run(3000, { agent: true, voiced: true, level: 0.45 });  // echo of AYRA through the speakers
    expect(log).toEqual([]);
    await run(400, { agent: true, voiced: true, level: 0.85, words: "stop" });   // the user talks over it
    expect(log).toEqual(["start(barge-in)"]);
  });
});
