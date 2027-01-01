import { describe, expect, it } from "vitest";
import { ClauseChunker } from "./chunker";

function feed(c: ClauseChunker, deltas: string[]): string[] {
  return deltas.flatMap((d) => c.push(d));
}

describe("ClauseChunker", () => {
  it("emits the first chunk at the first clause boundary, however short", () => {
    const c = new ClauseChunker();
    expect(c.push("Sure,")).toEqual([]); // boundary needs trailing whitespace
    expect(c.push(" here")).toEqual(["Sure,"]);
  });

  it("handles every boundary character", () => {
    for (const p of [",", ".", ";", ":", "?", "!"]) {
      const c = new ClauseChunker();
      expect(c.push(`Hi${p} there`)).toEqual([`Hi${p}`]);
    }
  });

  it("does not split inside numbers or across a boundary with no whitespace", () => {
    const c = new ClauseChunker();
    expect(feed(c, ["The cap is 8", ".5% of", " the fee"])).toEqual([]);
    expect(c.flush()).toEqual(["The cap is 8.5% of the fee"]);
  });

  it("merges later clauses until minChars to avoid choppy speech", () => {
    const c = new ClauseChunker({ minChars: 30 });
    const out = feed(c, ["Okay. ", "One, ", "two, ", "three, and then a much longer clause follows. ", "End"]);
    expect(out[0]).toBe("Okay.");
    expect(out[1]).toBe("One, two, three, and then a much longer clause follows.");
    expect(c.flush()).toEqual(["End"]);
  });

  it("works token by token across delta boundaries", () => {
    const c = new ClauseChunker({ minChars: 10 });
    const text = "Clause 7.3 caps the penalty at 8% of the quarterly fee, applied per incident. It is narrower than Orbit's.";
    const out: string[] = [];
    for (const ch of text.match(/.{1,3}/gs)!) out.push(...c.push(ch));
    out.push(...c.flush());
    expect(out.join(" ")).toBe(text);
    expect(out[0]).toBe("Clause 7.3 caps the penalty at 8% of the quarterly fee,");
    expect(out.length).toBe(3);
  });

  it("force-splits long runs without punctuation at a word boundary", () => {
    const c = new ClauseChunker({ maxChars: 40 });
    const out = c.push("alpha beta gamma delta epsilon zeta eta theta iota kappa ");
    expect(out.length).toBeGreaterThanOrEqual(1);
    expect(out[0]!.length).toBeLessThanOrEqual(40);
    expect(out[0]!.endsWith(" ")).toBe(false);
  });

  it("ignores punctuation-only chunks and resets cleanly", () => {
    const c = new ClauseChunker();
    expect(c.push("... ")).toEqual([]);
    c.reset();
    expect(c.pending).toBe("");
    expect(c.flush()).toEqual([]);
    expect(c.count).toBe(0);
  });
});
