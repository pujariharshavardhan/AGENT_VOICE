/**
 * Routine schedule picker ⇄ trigger JSON (POST/PATCH /v1/routines). Pure, so it is unit-tested.
 *
 * Trigger shapes understood by the core (rules use the shared recurrence format; days: Monday = 0 … Sunday = 6):
 *   { type: "schedule", rule: { type: "daily", time: "HH:MM" } }
 *   { type: "schedule", rule: { type: "weekly", time: "HH:MM", days: [0, 1, 2, 3, 4] } }
 *   { type: "schedule", rule: { type: "every", minutes: N } }
 *   { type: "startup" }
 *   { type: "idle", minutes: N, cooldown: N }
 */

export type DayKey = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";
export const DAY_KEYS: DayKey[] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const DAY_NAMES: Record<DayKey, string> = {
  mon: "Monday",
  tue: "Tuesday",
  wed: "Wednesday",
  thu: "Thursday",
  fri: "Friday",
  sat: "Saturday",
  sun: "Sunday",
};
const WORKWEEK: DayKey[] = ["mon", "tue", "wed", "thu", "fri"];
const WEEKEND: DayKey[] = ["sat", "sun"];

export type PickerMode = "daily" | "weekdays" | "weekends" | "weekly" | "interval" | "startup" | "idle";

export interface PickerState {
  mode: PickerMode;
  /** "HH:MM", 24-hour local time */
  time: string;
  /** used by mode "weekly" */
  days: DayKey[];
  /** used by mode "interval" */
  everyMinutes: number;
  /** used by mode "idle" */
  idleMinutes: number;
}

export type ScheduleRule =
  | { type: "daily"; time: string }
  | { type: "weekly"; time: string; days: number[] }
  | { type: "every"; minutes: number };

const dayIndex = (d: DayKey): number => DAY_KEYS.indexOf(d);
const dayKey = (i: unknown): DayKey | null => {
  if (typeof i === "number" && i >= 0 && i <= 6) return DAY_KEYS[i]!;
  const s = String(i).slice(0, 3).toLowerCase();
  return (DAY_KEYS as string[]).includes(s) ? (s as DayKey) : null;
};

export type RoutineTrigger =
  | { type: "schedule"; rule: ScheduleRule }
  | { type: "startup" }
  | { type: "idle"; minutes: number; cooldown: number };

export const DEFAULT_PICKER: PickerState = { mode: "weekdays", time: "08:00", days: ["mon"], everyMinutes: 60, idleMinutes: 30 };

const TIME_RE = /^([01]?\d|2[0-3]):([0-5]\d)$/;

/** Normalise "8:5"-ish input to "08:05"; null when it is not a valid clock time. */
export function normaliseTime(value: string): string | null {
  const m = TIME_RE.exec(value.trim());
  if (!m) return null;
  return `${m[1]!.padStart(2, "0")}:${m[2]}`;
}

function sortDays(days: readonly DayKey[]): DayKey[] {
  return DAY_KEYS.filter((d) => days.includes(d));
}

function sameDays(a: readonly DayKey[], b: readonly DayKey[]): boolean {
  return a.length === b.length && a.every((d) => b.includes(d));
}

const clampInt = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.round(Number.isFinite(n) ? n : lo)));

/** Picker → trigger. Throws a readable Error for input the user must fix. */
export function pickerToTrigger(p: PickerState): RoutineTrigger {
  switch (p.mode) {
    case "startup":
      return { type: "startup" };
    case "idle": {
      const minutes = clampInt(p.idleMinutes, 5, 24 * 60);
      return { type: "idle", minutes, cooldown: Math.max(60, minutes * 2) };
    }
    case "interval": {
      const minutes = clampInt(p.everyMinutes, 5, 7 * 24 * 60);
      return { type: "schedule", rule: { type: "every", minutes } };
    }
    default: {
      const at = normaliseTime(p.time);
      if (!at) throw new Error("Pick a time like 08:00");
      if (p.mode === "daily") return { type: "schedule", rule: { type: "daily", time: at } };
      const days = p.mode === "weekdays" ? WORKWEEK : p.mode === "weekends" ? WEEKEND : sortDays(p.days);
      if (days.length === 0) throw new Error("Pick at least one day");
      if (days.length === 7) return { type: "schedule", rule: { type: "daily", time: at } };
      return { type: "schedule", rule: { type: "weekly", time: at, days: days.map(dayIndex) } };
    }
  }
}

/** Trigger → picker (for editing an existing routine). Unknown shapes fall back to the default picker. */
export function triggerToPicker(t: unknown): PickerState {
  const base: PickerState = { ...DEFAULT_PICKER, days: [...DEFAULT_PICKER.days] };
  if (!t || typeof t !== "object") return base;
  const trig = t as { type?: string; rule?: Record<string, unknown>; minutes?: number };
  if (trig.type === "startup") return { ...base, mode: "startup" };
  if (trig.type === "idle") return { ...base, mode: "idle", idleMinutes: Number(trig.minutes) || 30 };
  const rule = trig.rule ?? {};
  if (rule.type === "every") return { ...base, mode: "interval", everyMinutes: Number(rule.minutes) || 60 };
  const time = normaliseTime(String(rule.time ?? "")) ?? base.time;
  if (rule.type === "daily") return { ...base, mode: "daily", time };
  if (rule.type === "weekly" && Array.isArray(rule.days)) {
    const days = sortDays((rule.days as unknown[]).map(dayKey).filter((d): d is DayKey => d !== null));
    if (sameDays(days, WORKWEEK)) return { ...base, mode: "weekdays", time };
    if (sameDays(days, WEEKEND)) return { ...base, mode: "weekends", time };
    return { ...base, mode: "weekly", time, days: days.length ? days : base.days };
  }
  return base;
}

/** "08:00" → "8 a.m.", "18:30" → "6:30 p.m." */
export function spokenClock(at: string): string {
  const t = normaliseTime(at);
  if (!t) return at;
  const [hh, mm] = t.split(":").map(Number) as [number, number];
  const h12 = hh % 12 || 12;
  const ampm = hh < 12 ? "a.m." : "p.m.";
  return mm === 0 ? `${h12} ${ampm}` : `${h12}:${String(mm).padStart(2, "0")} ${ampm}`;
}

/** Human wording, matching what AYRA says aloud ("Weekdays at 8 a.m.", "Every 2 hours"). */
export function describeTrigger(t: RoutineTrigger | unknown): string {
  let p: RoutineTrigger;
  try {
    p = pickerToTrigger(triggerToPicker(t));
  } catch {
    return "Custom schedule";
  }
  if (p.type === "startup") return "When you start AYRA";
  if (p.type === "idle") return `After ${p.minutes} idle minutes`;
  const r = p.rule;
  if (r.type === "every") {
    if (r.minutes % 60 === 0) return r.minutes === 60 ? "Every hour" : `Every ${r.minutes / 60} hours`;
    return `Every ${r.minutes} minutes`;
  }
  const clock = spokenClock(r.time);
  if (r.type === "daily") return `Every day at ${clock}`;
  const keys = r.days.map((i) => DAY_KEYS[i]!);
  if (sameDays(keys, WORKWEEK)) return `Weekdays at ${clock}`;
  if (sameDays(keys, WEEKEND)) return `Weekends at ${clock}`;
  const names = keys.map((d) => `${DAY_NAMES[d]}s`);
  const joined = names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return `${joined} at ${clock}`;
}

/** Short day labels for the picker. */
export const DAY_SHORT: Record<DayKey, string> = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };
