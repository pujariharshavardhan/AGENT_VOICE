import { describe, expect, it } from "vitest";
import { DEFAULT_PICKER, describeTrigger, normaliseTime, pickerToTrigger, spokenClock, triggerToPicker, type PickerState } from "./routineRule";

const pick = (p: Partial<PickerState>): PickerState => ({ ...DEFAULT_PICKER, ...p });

describe("routineRule", () => {
  it("turns the weekday picker into a weekly Mon–Fri rule", () => {
    expect(pickerToTrigger(pick({ mode: "weekdays", time: "8:00" }))).toEqual({
      type: "schedule",
      rule: { type: "weekly", time: "08:00", days: [0, 1, 2, 3, 4] },
    });
  });

  it("handles daily, weekends, custom days, and all seven days as daily", () => {
    expect(pickerToTrigger(pick({ mode: "daily", time: "21:30" }))).toEqual({ type: "schedule", rule: { type: "daily", time: "21:30" } });
    expect(pickerToTrigger(pick({ mode: "weekends", time: "10:00" }))).toEqual({
      type: "schedule",
      rule: { type: "weekly", time: "10:00", days: [5, 6] },
    });
    expect(pickerToTrigger(pick({ mode: "weekly", days: ["thu", "mon"], time: "18:30" }))).toEqual({
      type: "schedule",
      rule: { type: "weekly", time: "18:30", days: [0, 3] },
    });
    const all = pickerToTrigger(pick({ mode: "weekly", days: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], time: "07:00" }));
    expect(all).toEqual({ type: "schedule", rule: { type: "daily", time: "07:00" } });
  });

  it("builds interval, startup and idle triggers with sane bounds", () => {
    expect(pickerToTrigger(pick({ mode: "interval", everyMinutes: 120 }))).toEqual({ type: "schedule", rule: { type: "every", minutes: 120 } });
    expect(pickerToTrigger(pick({ mode: "interval", everyMinutes: 1 }))).toEqual({ type: "schedule", rule: { type: "every", minutes: 5 } });
    expect(pickerToTrigger(pick({ mode: "startup" }))).toEqual({ type: "startup" });
    expect(pickerToTrigger(pick({ mode: "idle", idleMinutes: 45 }))).toEqual({ type: "idle", minutes: 45, cooldown: 90 });
  });

  it("rejects bad input with readable errors", () => {
    expect(() => pickerToTrigger(pick({ mode: "daily", time: "25:00" }))).toThrow(/time/);
    expect(() => pickerToTrigger(pick({ mode: "weekly", days: [] }))).toThrow(/day/);
    expect(normaliseTime("7:05")).toBe("07:05");
    expect(normaliseTime("7pm")).toBeNull();
  });

  it("round-trips triggers back into the picker", () => {
    const modes: PickerState[] = [
      pick({ mode: "weekdays", time: "08:00" }),
      pick({ mode: "weekends", time: "09:15" }),
      pick({ mode: "weekly", days: ["tue", "fri"], time: "18:00" }),
      pick({ mode: "daily", time: "06:45" }),
      pick({ mode: "interval", everyMinutes: 90 }),
      pick({ mode: "startup" }),
      pick({ mode: "idle", idleMinutes: 20 }),
    ];
    for (const m of modes) expect(pickerToTrigger(triggerToPicker(pickerToTrigger(m)))).toEqual(pickerToTrigger(m));
    expect(triggerToPicker(null)).toEqual(DEFAULT_PICKER);
    // rules written by the core (or by voice) come back into the picker
    expect(triggerToPicker({ type: "schedule", rule: { type: "weekly", time: "07:30", days: [2, 0] } })).toMatchObject({
      mode: "weekly",
      time: "07:30",
      days: ["mon", "wed"],
    });
  });

  it("describes schedules the way AYRA says them", () => {
    expect(spokenClock("08:00")).toBe("8 a.m.");
    expect(spokenClock("18:30")).toBe("6:30 p.m.");
    expect(spokenClock("00:00")).toBe("12 a.m.");
    expect(describeTrigger(pickerToTrigger(pick({ mode: "weekdays", time: "08:00" })))).toBe("Weekdays at 8 a.m.");
    expect(describeTrigger(pickerToTrigger(pick({ mode: "weekly", days: ["mon", "thu"], time: "18:30" })))).toBe(
      "Mondays and Thursdays at 6:30 p.m.",
    );
    expect(describeTrigger({ type: "schedule", rule: { type: "every", minutes: 120 } })).toBe("Every 2 hours");
    expect(describeTrigger({ type: "schedule", rule: { type: "every", minutes: 60 } })).toBe("Every hour");
    expect(describeTrigger({ type: "startup" })).toBe("When you start AYRA");
    expect(describeTrigger({ type: "idle", minutes: 30, cooldown: 60 })).toBe("After 30 idle minutes");
  });
});
