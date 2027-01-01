import { describe, expect, it } from "vitest";
import {
  categoryLabel,
  groupMemories,
  inferCategory,
  isOverviewFact,
  overviewFromCard,
  overviewSummary,
  type MemoryLike,
} from "./memoryOverview";

const row = (over: Partial<MemoryLike> & { content: string }): MemoryLike => ({
  id: over.id ?? over.content,
  kind: "semantic",
  status: "kept",
  validTo: null,
  sensitive: false,
  reinforced: 1,
  createdAt: "2026-12-01T00:00:00Z",
  attrs: {},
  ...over,
});

describe("inferCategory", () => {
  it("prefers the memory's own category", () => {
    expect(inferCategory("Sister is Priya", "semantic", { category: "Friends " })).toBe("friends");
  });
  it("falls back to content rules and kind", () => {
    expect(inferCategory("Sister is Priya")).toBe("family");
    expect(inferCategory("Manager is Ravi")).toBe("work");
    expect(inferCategory("Based in Pune")).toBe("places");
    expect(inferCategory("Prefers short answers")).toBe("preferences");
    expect(inferCategory("Keep it brief", "procedural")).toBe("preferences");
    expect(inferCategory("Drives a blue scooter")).toBe("general");
  });
});

describe("groupMemories", () => {
  const items: MemoryLike[] = [
    row({ content: "Sister is Priya", reinforced: 1, createdAt: "2026-12-01T00:00:00Z" }),
    row({ content: "Brother is Arjun", reinforced: 3 }),
    row({ content: "Mother is Lata", reinforced: 1, createdAt: "2026-12-10T00:00:00Z" }),
    row({ content: "Manager is Ravi" }),
    row({ content: "Prefers tea", kind: "procedural" }),
    row({ content: "Maybe likes jazz", status: "review" }),
    row({ content: "Old desk is floor 3", validTo: "2026-11-01T00:00:00Z" }),
    row({ content: "Takes medication", sensitive: true }),
    row({ content: "Booked Toit", kind: "episodic" }),
  ];

  it("counts per category, biggest first, top two by reinforcement then recency", () => {
    const o = groupMemories(items);
    expect(o.total).toBe(5);
    expect(o.categories.map((c) => c.name)).toEqual(["family", "preferences", "work"]);
    expect(o.categories[0].count).toBe(3);
    expect(o.categories[0].top.map((t) => t.content)).toEqual(["Brother is Arjun", "Mother is Lata"]);
  });

  it("excludes review, superseded, episodic and (by default) sensitive rows", () => {
    expect(isOverviewFact(items[5])).toBe(false);
    expect(isOverviewFact(items[6])).toBe(false);
    expect(isOverviewFact(items[8])).toBe(false);
    expect(isOverviewFact(items[7])).toBe(false);
    expect(isOverviewFact(items[7], true)).toBe(true);
    expect(groupMemories(items, 2, true).total).toBe(6);
  });

  it("handles empty input", () => {
    expect(groupMemories([])).toEqual({ total: 0, categories: [] });
    expect(overviewSummary(groupMemories([]))).toBe("Nothing saved yet");
  });
});

describe("overviewFromCard", () => {
  it("accepts a server memory_overview card", () => {
    const o = overviewFromCard({
      kind: "memory_overview",
      total: 4,
      categories: [
        { name: "family", count: 3, top: [{ id: "m1", content: "Sister is Priya" }, { bad: true }] },
        { name: "work", count: 1, top: [] },
        { nope: 1 },
      ],
    });
    expect(o).not.toBeNull();
    expect(o!.total).toBe(4);
    expect(o!.categories).toHaveLength(2);
    expect(o!.categories[0].top).toEqual([{ id: "m1", content: "Sister is Priya" }]);
    expect(overviewSummary(o!)).toBe("4 things across 2 categories");
  });

  it("rejects anything else", () => {
    expect(overviewFromCard(null)).toBeNull();
    expect(overviewFromCard({ kind: "weather" })).toBeNull();
    expect(overviewFromCard({ kind: "memory_overview" })).toBeNull();
  });

  it("derives a missing total from the counts", () => {
    expect(overviewFromCard({ kind: "memory_overview", categories: [{ name: "a", count: 2, top: [] }] })!.total).toBe(2);
  });
});

describe("categoryLabel", () => {
  it("capitalises", () => {
    expect(categoryLabel("places")).toBe("Places");
    expect(categoryLabel("")).toBe("General");
  });
});
