import { describe, expect, it } from "vitest";
import { readTaskResult, toBarModel } from "./artefact";

describe("toBarModel", () => {
  it("uses the chart spec, sorts descending and clamps to a zero baseline", () => {
    const m = toBarModel(
      { type: "bar-horizontal", title: "Top issues", x: "tickets", y: "issue", data: [
        { key: "Login", count: 12, share: 0.3 },
        { key: "Billing", count: 20, share: 0.5 },
        { key: "Bogus", count: -3, share: 0 },
      ] },
      [],
    )!;
    expect(m.title).toBe("Top issues");
    expect(m.rows.map((r) => r.key)).toEqual(["Billing", "Login", "Bogus"]);
    expect(m.rows[2]!.value).toBe(0);
    expect(m.max).toBe(20);
    expect(m.valueLabel).toBe("tickets");
  });
  it("derives bars from a table when there is no chart, filling shares", () => {
    const m = toBarModel(null, [
      { issue: "A", count: 3 },
      { issue: "B", count: 1 },
    ])!;
    expect(m.categoryLabel).toBe("issue");
    expect(m.valueLabel).toBe("count");
    expect(m.rows[0]).toEqual({ key: "A", value: 3, share: 0.75 });
  });
  it("normalises percentage shares to 0–1", () => {
    const m = toBarModel({ type: "bar-horizontal", title: "", x: "n", y: "k", data: [{ key: "a", count: 1, share: 40 }, { key: "b", count: 2, share: 60 }] }, null)!;
    expect(m.rows[0]!.share).toBeCloseTo(0.6);
  });
  it("returns null when nothing chartable", () => {
    expect(toBarModel(null, [{ a: "x", b: "y" }])).toBeNull();
    expect(toBarModel(null, null)).toBeNull();
  });
});

describe("readTaskResult", () => {
  it("reads summary/chart/table defensively", () => {
    expect(readTaskResult(null)).toEqual({ summary: null, chart: null, table: [] });
    expect(readTaskResult("done")).toEqual({ summary: "done", chart: null, table: [] });
    const r = readTaskResult({ summary: "Top five", table: [{ k: "a", n: 1 }, 3] });
    expect(r.summary).toBe("Top five");
    expect(r.table).toHaveLength(1);
  });
});
