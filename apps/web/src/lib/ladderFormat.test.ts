import { describe, expect, it } from "vitest";
import { chipLabel, chipTitle, chipTone, extractLadder, formatRest, ladderSummary, rungName, type LadderRung } from "./ladderFormat";

const ok: LadderRung = { id: "anthropic:primary", model: "(default)", state: "ok", restingFor: null };
const quota: LadderRung = { id: "anthropic:primary", model: "claude-sonnet-5-5", state: "resting", restingFor: 170, reason: "quota" };
const auth: LadderRung = { id: "openai-compatible", model: "gpt-x", state: "resting", restingFor: null, reason: "auth" };
const local: LadderRung = { id: "local", model: "aria-local-fallback", state: "ok", restingFor: null, kind: "local" };

describe("formatRest", () => {
  it("formats seconds, minutes and hours, rounding up", () => {
    expect(formatRest(0)).toBe("0s");
    expect(formatRest(0.2)).toBe("1s");
    expect(formatRest(45)).toBe("45s");
    expect(formatRest(60)).toBe("1m");
    expect(formatRest(170)).toBe("3m");
    expect(formatRest(3600)).toBe("1h");
    expect(formatRest(3900)).toBe("1h 5m");
    expect(formatRest(6 * 3600)).toBe("6h");
  });
  it("is empty for missing or infinite values", () => {
    expect(formatRest(null)).toBe("");
    expect(formatRest(undefined)).toBe("");
    expect(formatRest(Infinity)).toBe("");
  });
});

describe("chips", () => {
  it("labels ok / resting / auth", () => {
    expect(chipLabel(ok)).toBe("ok");
    expect(chipLabel(quota)).toBe("resting 3m");
    expect(chipLabel(auth)).toBe("check key");
  });
  it("picks tones", () => {
    expect(chipTone(ok)).toBe("ok");
    expect(chipTone(quota)).toBe("warn");
    expect(chipTone(auth)).toBe("danger");
    expect(chipTone({ ...quota, reason: "gone" })).toBe("danger");
  });
  it("names rungs and explains them", () => {
    expect(rungName(ok)).toBe("Claude");
    expect(rungName({ id: "custom-x" })).toBe("custom-x");
    expect(chipTitle(ok)).toBe("Claude: ready");
    expect(chipTitle(quota)).toBe("Claude · claude-sonnet-5-5: rate limited — resting for 3m");
    expect(chipTitle(auth)).toContain("until the key is changed");
  });
});

describe("extractLadder", () => {
  it("finds the ladder at the top level, under llm or under inference", () => {
    expect(extractLadder({ ladder: [ok, local] })).toHaveLength(2);
    expect(extractLadder({ llm: { provider: "anthropic", ladder: [quota] } })[0].restingFor).toBe(170);
    expect(extractLadder({ inference: { ladder: [auth] } })[0].reason).toBe("auth");
  });
  it("drops malformed entries and tolerates junk", () => {
    expect(extractLadder(null)).toEqual([]);
    expect(extractLadder("x")).toEqual([]);
    expect(extractLadder({ ladder: [{ id: 3 }, { id: "a", state: "weird" }, ok] })).toHaveLength(1);
    expect(extractLadder({ ladder: [{ id: "a", state: "resting", restingFor: "9" }] })[0].restingFor).toBeNull();
  });
});

describe("ladderSummary", () => {
  it("describes the active rung", () => {
    expect(ladderSummary([])).toMatch(/local engine/);
    expect(ladderSummary([ok, local])).toMatch(/^Answering with Claude/);
    expect(ladderSummary([quota, local])).toBe("Claude is resting — answering with Local engine for now.");
    expect(ladderSummary([quota, auth])).toMatch(/Every model is resting/);
  });
});
