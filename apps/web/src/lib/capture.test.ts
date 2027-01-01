import { describe, expect, it, vi } from "vitest";
import {
  CLIPBOARD_ACTIONS,
  CLIPBOARD_MAX_CHARS,
  cameraConstraints,
  clipPreview,
  clipboardCandidate,
  clipboardPrompt,
  fitSize,
  frameName,
  normaliseClip,
  stopStream,
} from "./capture";

describe("fitSize", () => {
  it("downscales the longer side to 1600", () => {
    expect(fitSize(3200, 1800)).toEqual({ width: 1600, height: 900 });
    expect(fitSize(1080, 2400)).toEqual({ width: 720, height: 1600 });
  });
  it("never upscales", () => {
    expect(fitSize(1280, 720)).toEqual({ width: 1280, height: 720 });
    expect(fitSize(1600, 1600)).toEqual({ width: 1600, height: 1600 });
  });
  it("handles a custom max and degenerate sizes", () => {
    expect(fitSize(1000, 500, 100)).toEqual({ width: 100, height: 50 });
    expect(fitSize(0, 0)).toEqual({ width: 0, height: 0 });
    expect(fitSize(5000, 1)).toEqual({ width: 1600, height: 1 });
  });
});

describe("clipboardCandidate", () => {
  const long = "This is a paragraph I just copied from a web page.";
  it("returns new text of a useful size", () => {
    expect(clipboardCandidate(null, long)).toBe(long);
    expect(clipboardCandidate("something else entirely", `  ${long}\r\n`)).toBe(long);
  });
  it("ignores unchanged text (whitespace and newline differences included)", () => {
    expect(clipboardCandidate(long, long)).toBeNull();
    expect(clipboardCandidate(`${long}\n`, `  ${long}`)).toBeNull();
  });
  it("ignores text that is too short or too long", () => {
    expect(clipboardCandidate(null, "short text")).toBeNull();
    expect(clipboardCandidate(null, "x".repeat(CLIPBOARD_MAX_CHARS + 1))).toBeNull();
    expect(clipboardCandidate(null, "x".repeat(CLIPBOARD_MAX_CHARS))).not.toBeNull();
    expect(clipboardCandidate(null, "")).toBeNull();
    expect(clipboardCandidate(null, undefined)).toBeNull();
  });
});

describe("clipboard prompts", () => {
  it("quotes every line of the copied text", () => {
    const p = clipboardPrompt("summarise", "line one\r\nline two");
    expect(p).toMatch(/^Summarise/);
    expect(p).toContain("> line one\n> line two");
  });
  it("has the five actions", () => {
    expect(CLIPBOARD_ACTIONS.map((a) => a.label)).toEqual(["Translate", "Summarise", "Explain", "Fix writing", "Ask about it"]);
    for (const a of CLIPBOARD_ACTIONS) expect(clipboardPrompt(a.id, "hello there friend").length).toBeGreaterThan(20);
  });
  it("previews on one line", () => {
    expect(clipPreview("a\n\nb   c")).toBe("a b c");
    expect(clipPreview("y".repeat(100), 10)).toBe(`${"y".repeat(9)}…`);
    expect(normaliseClip("  x\r\ny ")).toBe("x\ny");
  });
});

describe("media helpers", () => {
  it("names frames with a timestamp", () => {
    expect(frameName("screen", new Date(2026, 0, 2, 3, 4, 5))).toBe("screen-20260102-030405.jpg");
  });
  it("builds camera constraints", () => {
    expect(cameraConstraints("abc")).toMatchObject({ deviceId: { exact: "abc" } });
    expect(cameraConstraints(undefined, "environment")).toMatchObject({ facingMode: { ideal: "environment" } });
  });
  it("stops every track and tolerates null", () => {
    const a = { stop: vi.fn() };
    const b = {
      stop: vi.fn(() => {
        throw new Error("already stopped");
      }),
    };
    stopStream({ getTracks: () => [a, b] } as unknown as MediaStream);
    expect(a.stop).toHaveBeenCalledOnce();
    expect(b.stop).toHaveBeenCalledOnce();
    expect(() => stopStream(null)).not.toThrow();
  });
});
