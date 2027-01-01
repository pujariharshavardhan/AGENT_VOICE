import { describe, expect, it } from "vitest";
import {
  MEMORY_CATEGORIES,
  categoryOf,
  countByCategory,
  filterByCategory,
  isRecapDismissed,
  normaliseCategory,
  parseImport,
  previewImport,
  recapLabel,
  rememberDismissed,
} from "./memoryCategories";

describe("memoryCategories", () => {
  it("normalises names and aliases", () => {
    expect(normaliseCategory("People")).toBe("people");
    expect(normaliseCategory("family")).toBe("people");
    expect(normaliseCategory("goal")).toBe("wishes");
    expect(normaliseCategory("bogus")).toBeNull();
    expect(MEMORY_CATEGORIES).toContain("identity");
  });

  it("reads the category from the row or attrs, else guesses from kind", () => {
    expect(categoryOf({ kind: "semantic", category: "projects" })).toBe("projects");
    expect(categoryOf({ kind: "semantic", attrs: { category: "wishes" } })).toBe("wishes");
    expect(categoryOf({ kind: "procedural" })).toBe("preferences");
    expect(categoryOf({ kind: "episodic" })).toBe("notes");
    expect(categoryOf({ kind: "semantic" })).toBe("other");
  });

  it("filters and counts", () => {
    const items = [
      { kind: "semantic", category: "people" },
      { kind: "semantic", category: "people" },
      { kind: "episodic" },
    ];
    expect(filterByCategory(items, "people")).toHaveLength(2);
    expect(filterByCategory(items, "all")).toHaveLength(3);
    const c = countByCategory(items);
    expect(c.people).toBe(2);
    expect(c.notes).toBe(1);
    expect(c.identity).toBe(0);
  });

  it("parses export JSON, string lists and plain lines", () => {
    expect(parseImport(JSON.stringify({ memories: [{ content: "Likes jazz" }, { content: "x" }] })).rows).toEqual(["Likes jazz"]);
    expect(parseImport('["a fact", "another"]').rows).toEqual(["a fact", "another"]);
    const lines = parseImport("- Likes tea\n2. Lives in Pune\n\n");
    expect(lines.rows).toEqual(["Likes tea", "Lives in Pune"]);
    expect(lines.payload).toEqual(["Likes tea", "Lives in Pune"]);
    expect(parseImport("   ").rows).toEqual([]);
  });

  it("previews new, duplicate and capped rows", () => {
    expect(previewImport(["Likes Tea", "likes tea", "Lives in Pune", "Has a cat"], ["lives in  pune"], 1)).toEqual({
      total: 4,
      fresh: 1,
      duplicates: 2,
      capped: 1,
    });
  });

  it("labels the recap with a relative day", () => {
    const now = new Date(2026, 11, 14, 10);
    const r = { id: "m1", summary: "Planned the offsite.", sessionId: "s1", at: new Date(2026, 11, 13, 18).toISOString() };
    expect(recapLabel(r, now)).toBe("Last time (yesterday): Planned the offsite.");
    expect(recapLabel({ ...r, at: new Date(2026, 11, 14, 8).toISOString() }, now)).toContain("earlier today");
    expect(recapLabel({ ...r, at: null }, now)).toContain("recently");
  });

  it("remembers a dismissed recap", () => {
    const m = new Map<string, string>();
    const s = { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) };
    expect(isRecapDismissed("m1", s)).toBe(false);
    rememberDismissed("m1", s);
    expect(isRecapDismissed("m1", s)).toBe(true);
    expect(isRecapDismissed("m2", s)).toBe(false);
    expect(isRecapDismissed("m1", null)).toBe(false);
  });
});
