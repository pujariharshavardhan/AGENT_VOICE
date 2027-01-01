import { describe, expect, it } from "vitest";
import { isTechnicalReason, toolVerb } from "./activity";
import { cardSources } from "./cards";
import type { Card } from "../contracts/events";

describe("toolVerb (round 6)", () => {
  it("names lookups, image search and code runs in plain words", () => {
    expect(toolVerb("knowledge.entity")).toBe("Looked it up");
    expect(toolVerb("images.search")).toBe("Found images");
    expect(toolVerb("image.generate")).toBe("Created an image");
    expect(toolVerb("code.run")).toBe("Prepared code to run");
    expect(toolVerb("documents.search")).toBe("Searched your documents");
  });
});

describe("isTechnicalReason", () => {
  it("hides internal routing reasons", () => {
    expect(isTechnicalReason("planned tool news.search")).toBe(true);
    expect(isTechnicalReason("code block in message")).toBe(true);
    expect(isTechnicalReason("")).toBe(true);
    expect(isTechnicalReason(null)).toBe(true);
  });
  it("keeps human ones", () => {
    expect(isTechnicalReason("You asked about cooking")).toBe(false);
  });
});

describe("cardSources", () => {
  const cards: Card[] = [
    { kind: "entity", title: "Taj", description: "", facts: [], source: { title: "Wikipedia", url: "https://en.wikipedia.org/wiki/Taj" } } as unknown as Card,
    { kind: "news", query: "q", items: [
      { title: "A", url: "https://www.thehindu.com/a", source: "The Hindu", published: "" },
      { title: "A again", url: "https://www.thehindu.com/a", source: "The Hindu", published: "" },
    ] },
    { kind: "weather", place: "X", current: { tempC: 1, feelsC: 1, condition: "", windKph: 1, humidity: 1, icon: "" }, daily: [] },
    { kind: "web", query: "q", results: [{ title: "", url: "https://example.com/x", snippet: "", site: "" }, { title: "bad", url: "javascript:alert(1)", snippet: "", site: "" }] },
  ];
  it("collects, dedupes, keeps order and skips non-http", () => {
    const s = cardSources(cards);
    expect(s.map((x) => x.url)).toEqual(["https://en.wikipedia.org/wiki/Taj", "https://www.thehindu.com/a", "https://example.com/x"]);
    expect(s[1]!.site).toBe("The Hindu");
    expect(s[2]!.title).toBe("example.com");
  });
  it("caps the list", () => {
    expect(cardSources(cards, 1)).toHaveLength(1);
  });
});
