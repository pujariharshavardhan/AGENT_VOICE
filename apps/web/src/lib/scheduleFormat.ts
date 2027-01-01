/** Formatting for scheduled background tasks (GET /v1/scheduled-tasks). Pure, so it is unit-tested. */

export type Repeat = "daily" | "weekly" | null | undefined;

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** "07:30" in 24h local time — stable across locales so it also reads well when spoken back. */
export function clock(d: Date): string {
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

/** Day label relative to `now`: Today · Tomorrow · Mon 15 Dec (same year) · 15 Dec 2027. */
export function dayLabel(d: Date, now: Date): string {
  const days = Math.round((startOfDay(d) - startOfDay(now)) / 86_400_000);
  if (days === 0) return "Today";
  if (days === 1) return "Tomorrow";
  if (days === -1) return "Yesterday";
  if (d.getFullYear() !== now.getFullYear()) return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
  return `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`;
}

/** Compact time-until: "in 45s", "in 12m", "in 3h 5m", "in 2d 4h"; "due now" once it has passed. */
export function untilLabel(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "due now";
  const s = Math.ceil(ms / 1000);
  if (s < 60) return `in ${s}s`;
  const m = Math.ceil(s / 60);
  if (m < 60) return `in ${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return m % 60 ? `in ${h}h ${m % 60}m` : `in ${h}h`;
  const d = Math.floor(h / 24);
  return h % 24 ? `in ${d}d ${h % 24}h` : `in ${d}d`;
}

export function repeatLabel(r: Repeat): string {
  return r === "daily" ? "Every day" : r === "weekly" ? "Every week" : "Once";
}

/** The clock badge text, e.g. "Tomorrow 07:30 · Every day". Empty string for an unreadable timestamp. */
export function formatRunAt(iso: string | null | undefined, now: Date, repeat?: Repeat): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const when = `${dayLabel(d, now)} ${clock(d)}`;
  return repeat ? `${when} · ${repeatLabel(repeat)}` : when;
}
