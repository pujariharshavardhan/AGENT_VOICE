import { describe, expect, it } from "vitest";
import { prettyMath } from "./markdown";

describe("inline math → readable text", () => {
  it("turns common TeX into Unicode", () => {
    expect(prettyMath("trial division up to $\\sqrt{n}$ for $O(\\sqrt{n})$ time")).toBe("trial division up to √n for O(√n) time");
    expect(prettyMath("area $\\pi r^2$, and $a \\leq b$")).toBe("area π r², and a ≤ b");
  });
  it("leaves prices and code alone", () => {
    expect(prettyMath("It costs $5 and $10 today.")).toBe("It costs $5 and $10 today.");
    expect(prettyMath("```bash\necho $HOME_$X\n```")).toBe("```bash\necho $HOME_$X\n```");
  });
});
