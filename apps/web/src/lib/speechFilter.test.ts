import { describe, expect, it } from "vitest";
import { SpeechFilter } from "./chunker";

const speak = (deltas: string[]) => {
  const f = new SpeechFilter();
  return (deltas.map((d) => f.push(d)).join("") + f.flush()).replace(/\s+/g, " ").trim();
};

describe("speech filter (shown Markdown → spoken prose)", () => {
  it("never reads code blocks aloud, even when they stream in pieces", () => {
    const md = "Here is the code:\n\n```python\nprint(\"Hello, World!\")\n```\n\nRun it with python.";
    expect(speak([md])).toBe("Here is the code: Run it with python.");
    expect(speak(md.match(/.{1,3}/gs)!)).toBe("Here is the code: Run it with python.");
  });
  it("drops Markdown symbols, list markers, tables and math", () => {
    expect(speak(["## Steps\n1. **Boil** the `water`\n- Add *tea*\n| a | b |\n|---|---|\nTime: $O(1)$ done"]))
      .toBe("Steps. Boil the water. Add tea. Time: done");
  });
  it("speaks a prose line while it is still streaming (first audio stays fast)", () => {
    const f = new SpeechFilter();
    expect(f.push("The capital of Australia is")).toBe("The capital of Australia is");
    expect(f.push(" Canberra.")).toBe(" Canberra.");
  });
});
