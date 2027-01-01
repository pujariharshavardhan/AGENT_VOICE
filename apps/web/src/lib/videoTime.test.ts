import { describe, expect, it } from "vitest";
import { formatTimestamp, parseTimestamp, spokenTimestamp, summaryToSpeech, timestampUrl, youtubeId } from "./videoTime";

const ID = "dQw4w9WgXcQ";

describe("formatTimestamp", () => {
  it("formats minutes and hours", () => {
    expect(formatTimestamp(0)).toBe("0:00");
    expect(formatTimestamp(75.9)).toBe("1:15");
    expect(formatTimestamp(3725)).toBe("1:02:05");
  });
  it("clamps bad input", () => {
    expect(formatTimestamp(-4)).toBe("0:00");
    expect(formatTimestamp(Number.NaN)).toBe("0:00");
  });
});

describe("parseTimestamp", () => {
  it("parses clock, bracketed, seconds and unit forms", () => {
    expect(parseTimestamp("4:10")).toBe(250);
    expect(parseTimestamp("[1:02:05]")).toBe(3725);
    expect(parseTimestamp("90")).toBe(90);
    expect(parseTimestamp("1h2m5s")).toBe(3725);
    expect(parseTimestamp("3m")).toBe(180);
  });
  it("rejects non-timestamps", () => {
    expect(parseTimestamp("hello")).toBeNull();
    expect(parseTimestamp("1:75")).toBeNull();
    expect(parseTimestamp("")).toBeNull();
  });
  it("round-trips with formatTimestamp", () => {
    for (const s of [0, 59, 61, 3599, 3600, 86399]) expect(parseTimestamp(formatTimestamp(s))).toBe(s);
  });
});

describe("spokenTimestamp", () => {
  it("reads naturally", () => {
    expect(spokenTimestamp(0)).toBe("at the start");
    expect(spokenTimestamp(250)).toBe("at 4 minutes 10 seconds");
    expect(spokenTimestamp(3601)).toBe("at 1 hour 1 second");
    expect(spokenTimestamp(60)).toBe("at 1 minute");
  });
});

describe("youtubeId", () => {
  it.each([
    `https://www.youtube.com/watch?v=${ID}`,
    `https://youtu.be/${ID}?si=x`,
    `https://www.youtube.com/shorts/${ID}`,
    `https://www.youtube.com/embed/${ID}`,
    `https://m.youtube.com/watch?v=${ID}&t=5`,
    `youtube.com/live/${ID}`,
    ID,
  ])("finds the id in %s", (u) => expect(youtubeId(u)).toBe(ID));
  it("rejects other links", () => {
    expect(youtubeId("https://vimeo.com/123")).toBeNull();
    expect(youtubeId("https://example.com/watch?v=" + ID)).toBeNull();
    expect(youtubeId("not a url")).toBeNull();
  });
});

describe("timestampUrl", () => {
  it("builds url&t=Ns for YouTube links of any shape", () => {
    expect(timestampUrl(`https://youtu.be/${ID}`, 90)).toBe(`https://www.youtube.com/watch?v=${ID}&t=90s`);
    expect(timestampUrl(`https://www.youtube.com/watch?v=${ID}&t=5s`, 250.7)).toBe(`https://www.youtube.com/watch?v=${ID}&t=250s`);
    expect(timestampUrl(`https://www.youtube.com/watch?v=${ID}`, 0)).toBe(`https://www.youtube.com/watch?v=${ID}`);
  });
  it("adds or replaces t on other links and leaves junk alone", () => {
    expect(timestampUrl("https://example.com/v?id=1&t=3s", 10)).toBe("https://example.com/v?id=1&t=10s");
    expect(timestampUrl("nope", 10)).toBe("nope");
  });
});

describe("summaryToSpeech", () => {
  it("speaks points with times and no URLs", () => {
    const s = summaryToSpeech("Rocket Talk", [
      { start: 0, title: "Intro" },
      { start: 250, text: "Engines explained, see https://x.y/z." },
      { start: 300 },
    ]);
    expect(s).toBe("Here's Rocket Talk. At the start: Intro. At 4 minutes 10 seconds: Engines explained, see.");
    expect(s).not.toContain("http");
  });
});
