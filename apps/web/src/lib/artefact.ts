/** Normalise artefact / task-result payloads into bar rows (pure, unit-tested). */
import type { ArtefactChart } from "../contracts/rest";

export interface BarRow {
  key: string;
  value: number;
  /** 0–1, or null if unknown */
  share: number | null;
}

export interface BarModel {
  title: string;
  /** label of the value axis, e.g. "tickets" */
  valueLabel: string;
  /** label of the category axis, e.g. "issue" */
  categoryLabel: string;
  rows: BarRow[];
  max: number;
}

const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/**
 * Build bar rows from a chart spec, or failing that from a table:
 * first string column = category, first numeric column = value.
 * Rows are sorted descending (rankings read top-down); negative values clamp to 0 (baseline at zero).
 */
export function toBarModel(chart: ArtefactChart | null | undefined, table: Record<string, unknown>[] | null | undefined, title = ""): BarModel | null {
  let rows: BarRow[] = [];
  let valueLabel = "count";
  let categoryLabel = "";
  let t = title;
  if (chart && Array.isArray(chart.data) && chart.data.length) {
    rows = chart.data
      .filter((d) => d && typeof d.key === "string" && isNum(d.count))
      .map((d) => ({ key: d.key, value: Math.max(0, d.count), share: isNum(d.share) ? d.share : null }));
    valueLabel = chart.x || valueLabel;
    categoryLabel = chart.y || "";
    t = chart.title || title;
  } else if (Array.isArray(table) && table.length) {
    const cols = Object.keys(table[0] ?? {});
    const cat = cols.find((c) => table.every((r) => typeof r[c] === "string"));
    const val = cols.find((c) => table.every((r) => isNum(r[c])));
    if (!cat || !val) return null;
    const share = cols.find((c) => c !== val && /share|pct|percent/i.test(c) && table.every((r) => isNum(r[c])));
    rows = table.map((r) => ({ key: String(r[cat]), value: Math.max(0, r[val] as number), share: share ? (r[share] as number) : null }));
    valueLabel = val;
    categoryLabel = cat;
  } else return null;
  if (!rows.length) return null;
  // Fill missing shares from the total so direct labels can show both.
  const total = rows.reduce((a, r) => a + r.value, 0);
  rows = rows.map((r) => ({ ...r, share: r.share ?? (total ? r.value / total : null) })).sort((a, b) => b.value - a.value);
  // Shares may come as percentages (0–100); normalise to 0–1.
  if (rows.some((r) => (r.share ?? 0) > 1)) rows = rows.map((r) => ({ ...r, share: r.share === null ? null : r.share / 100 }));
  return { title: t, valueLabel, categoryLabel, rows, max: Math.max(...rows.map((r) => r.value), 0) };
}

/** Pull {chart, table, summary} out of an untyped task.result. */
export function readTaskResult(result: unknown): { summary: string | null; chart: ArtefactChart | null; table: Record<string, unknown>[] } {
  if (!result || typeof result !== "object") return { summary: typeof result === "string" ? result : null, chart: null, table: [] };
  const r = result as Record<string, unknown>;
  const summary = typeof r.summary === "string" ? r.summary : typeof r.text === "string" ? r.text : null;
  const chart = r.chart && typeof r.chart === "object" ? (r.chart as ArtefactChart) : null;
  const table = Array.isArray(r.table) ? (r.table.filter((x) => x && typeof x === "object") as Record<string, unknown>[]) : [];
  return { summary, chart, table };
}
