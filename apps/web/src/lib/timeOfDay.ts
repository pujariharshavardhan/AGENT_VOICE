/** Small, pure helpers for "HH:MM" time-of-day values (quiet hours, briefs). */

export interface TimeOfDay {
  h: number;
  m: number;
}

const HHMM = /^([01]\d|2[0-3]):([0-5]\d)$/;

/** Strict 24-hour "HH:MM" → {h, m}; anything else → null. */
export function parseHHMM(value: string | null | undefined): TimeOfDay | null {
  const m = HHMM.exec((value ?? "").trim());
  return m ? { h: Number(m[1]), m: Number(m[2]) } : null;
}

export function isHHMM(value: string | null | undefined): boolean {
  return parseHHMM(value) !== null;
}

export function formatHHMM(t: TimeOfDay): string {
  return `${String(t.h).padStart(2, "0")}:${String(t.m).padStart(2, "0")}`;
}

/** Lenient input ("7", "7:5", "11pm", "6:30 am") → canonical "HH:MM", or null when it isn't a time. */
export function normalizeTime(value: string | null | undefined): string | null {
  const v = (value ?? "").trim().toLowerCase().replace(/\./g, "");
  if (!v) return null;
  if (v === "midnight") return "00:00";
  if (v === "noon" || v === "midday") return "12:00";
  const m = /^(\d{1,2})(?::(\d{1,2}))?\s*(am|pm|a|p)?$/.exec(v);
  if (!m) return null;
  let h = Number(m[1]);
  const min = m[2] === undefined ? 0 : Number(m[2]);
  const ap = m[3]?.[0];
  if (ap) {
    if (h < 1 || h > 12) return null;
    h = (h % 12) + (ap === "p" ? 12 : 0);
  }
  if (h > 23 || min > 59) return null;
  return formatHHMM({ h, m: min });
}

export interface QuietHoursCheck {
  ok: boolean;
  error?: string;
}

/** Both empty = off; otherwise both must be valid and different. */
export function validateQuietHours(from: string, to: string): QuietHoursCheck {
  if (!from && !to) return { ok: true };
  if (!isHHMM(from) || !isHHMM(to)) return { ok: false, error: "Use a start and an end time (HH:MM)." };
  if (from === to) return { ok: false, error: "Start and end must differ." };
  return { ok: true };
}

/** Minutes after midnight. */
export function minutesOf(t: TimeOfDay): number {
  return t.h * 60 + t.m;
}

/** True when `now` falls inside [from, to); windows may wrap past midnight. Invalid windows are never active. */
export function inWindow(from: string, to: string, now: TimeOfDay): boolean {
  const a = parseHHMM(from);
  const b = parseHHMM(to);
  if (!a || !b) return false;
  const lo = minutesOf(a);
  const hi = minutesOf(b);
  const cur = minutesOf(now);
  if (lo === hi) return false;
  return lo < hi ? cur >= lo && cur < hi : cur >= lo || cur < hi;
}

/** "23:00" → "11 PM", "06:30" → "6:30 AM". */
export function describeTime(value: string): string {
  const t = parseHHMM(value);
  if (!t) return value;
  const ap = t.h < 12 ? "AM" : "PM";
  const h12 = t.h % 12 === 0 ? 12 : t.h % 12;
  return t.m === 0 ? `${h12} ${ap}` : `${h12}:${String(t.m).padStart(2, "0")} ${ap}`;
}
