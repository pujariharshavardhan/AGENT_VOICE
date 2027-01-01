import { describe, expect, it } from "vitest";
import { clock, dayLabel, formatRunAt, repeatLabel, untilLabel } from "./scheduleFormat";

const now = new Date("2026-12-14T20:00:00"); // a Monday, local time

describe("scheduled task formatting", () => {
  it("labels days relative to now", () => {
    expect(dayLabel(new Date("2026-12-14T23:30:00"), now)).toBe("Today");
    expect(dayLabel(new Date("2026-12-15T07:30:00"), now)).toBe("Tomorrow");
    expect(dayLabel(new Date("2026-12-13T07:30:00"), now)).toBe("Yesterday");
    expect(dayLabel(new Date("2026-12-18T09:00:00"), now)).toBe("Fri 18 Dec");
    expect(dayLabel(new Date("2027-01-02T09:00:00"), now)).toBe("2 Jan 2027");
  });

  it("formats a 24h clock", () => {
    expect(clock(new Date("2026-12-15T07:05:00"))).toBe("07:05");
    expect(clock(new Date("2026-12-15T19:30:00"))).toBe("19:30");
  });

  it("builds the badge with the repeat rule", () => {
    expect(formatRunAt("2026-12-15T07:30:00", now)).toBe("Tomorrow 07:30");
    expect(formatRunAt("2026-12-15T07:30:00", now, "daily")).toBe("Tomorrow 07:30 · Every day");
    expect(formatRunAt("2026-12-18T09:00:00", now, "weekly")).toBe("Fri 18 Dec 09:00 · Every week");
    expect(formatRunAt(null, now)).toBe("");
    expect(formatRunAt("not a date", now)).toBe("");
  });

  it("counts down", () => {
    expect(untilLabel(0)).toBe("due now");
    expect(untilLabel(-5)).toBe("due now");
    expect(untilLabel(44_500)).toBe("in 45s");
    expect(untilLabel(12 * 60_000)).toBe("in 12m");
    expect(untilLabel(3 * 3_600_000)).toBe("in 3h");
    expect(untilLabel(3 * 3_600_000 + 5 * 60_000)).toBe("in 3h 5m");
    expect(untilLabel(52 * 3_600_000)).toBe("in 2d 4h");
  });

  it("names repeats", () => {
    expect(repeatLabel("daily")).toBe("Every day");
    expect(repeatLabel("weekly")).toBe("Every week");
    expect(repeatLabel(null)).toBe("Once");
  });
});
