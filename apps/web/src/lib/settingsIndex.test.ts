import { describe, expect, it } from "vitest";
import { isSectionId, searchSettings, SECTIONS } from "./settingsIndex";

describe("settings search", () => {
  it("returns every section for an empty query", () => {
    expect(searchSettings("  ")).toHaveLength(SECTIONS.length);
  });
  it("finds sections by title, with title matches first", () => {
    const r = searchSettings("memory");
    expect(r[0]!.section.id).toBe("memory");
    // "Save memories" lives under Privacy
    expect(r.map((m) => m.section.id)).toContain("privacy");
  });
  it("finds sections by setting label and reports the hits", () => {
    const r = searchSettings("quiet hours");
    expect(r.map((m) => m.section.id)).toEqual(["notifications"]);
    expect(r[0]!.hits).toEqual(["Quiet hours"]);
  });
  it("is case-insensitive and needs every word", () => {
    expect(searchSettings("ELEVENLABS").map((m) => m.section.id)).toEqual(["keys"]);
    expect(searchSettings("theme zebra")).toEqual([]);
  });
  it("validates section ids for deep links", () => {
    expect(isSectionId("memory")).toBe(true);
    expect(isSectionId("nope")).toBe(false);
    expect(isSectionId(undefined)).toBe(false);
  });
});
