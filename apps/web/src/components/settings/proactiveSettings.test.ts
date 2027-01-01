import { describe, expect, it } from "vitest";
import { describeTime, inWindow, isHHMM, normalizeTime, parseHHMM, validateQuietHours } from "../../lib/timeOfDay";

describe("parseHHMM", () => {
  it("accepts strict 24-hour times", () => {
    expect(parseHHMM("00:00")).toEqual({ h: 0, m: 0 });
    expect(parseHHMM("23:59")).toEqual({ h: 23, m: 59 });
    expect(parseHHMM(" 07:05 ")).toEqual({ h: 7, m: 5 });
  });
  it("rejects anything else", () => {
    for (const bad of ["24:00", "7:00", "12:60", "11pm", "", "ab:cd", "1200"]) expect(parseHHMM(bad)).toBeNull();
    expect(parseHHMM(undefined)).toBeNull();
    expect(isHHMM("23:00")).toBe(true);
    expect(isHHMM("23")).toBe(false);
  });
});

describe("normalizeTime", () => {
  it("canonicalises lenient input", () => {
    expect(normalizeTime("11pm")).toBe("23:00");
    expect(normalizeTime("6:30 a.m.")).toBe("06:30");
    expect(normalizeTime("12am")).toBe("00:00");
    expect(normalizeTime("12 pm")).toBe("12:00");
    expect(normalizeTime("7")).toBe("07:00");
    expect(normalizeTime("midnight")).toBe("00:00");
  });
  it("returns null for non-times", () => {
    for (const bad of ["13pm", "25", "7:75", "soon", ""]) expect(normalizeTime(bad)).toBeNull();
  });
});

describe("validateQuietHours", () => {
  it("treats both empty as off", () => expect(validateQuietHours("", "")).toEqual({ ok: true }));
  it("needs both ends", () => expect(validateQuietHours("23:00", "").ok).toBe(false));
  it("needs different ends", () => expect(validateQuietHours("23:00", "23:00").ok).toBe(false));
  it("accepts overnight windows", () => expect(validateQuietHours("23:00", "07:00").ok).toBe(true));
});

describe("inWindow", () => {
  it("handles same-day and overnight windows", () => {
    expect(inWindow("13:00", "15:00", { h: 14, m: 0 })).toBe(true);
    expect(inWindow("13:00", "15:00", { h: 15, m: 0 })).toBe(false);
    expect(inWindow("23:00", "07:00", { h: 2, m: 0 })).toBe(true);
    expect(inWindow("23:00", "07:00", { h: 12, m: 0 })).toBe(false);
    expect(inWindow("", "07:00", { h: 2, m: 0 })).toBe(false);
  });
});

describe("describeTime", () => {
  it("speaks times the way people say them", () => {
    expect(describeTime("23:00")).toBe("11 PM");
    expect(describeTime("06:30")).toBe("6:30 AM");
    expect(describeTime("00:00")).toBe("12 AM");
  });
});
