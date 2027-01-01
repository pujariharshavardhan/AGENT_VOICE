/** Memory categories, import preview and recap helpers (memory-continuity). Pure: no fetch, no DOM. */

export const MEMORY_CATEGORIES = ["identity", "preferences", "projects", "people", "wishes", "notes", "other"] as const;
export type MemoryCategory = (typeof MEMORY_CATEGORIES)[number];

export const CATEGORY_LABELS: Record<MemoryCategory, string> = {
  identity: "About you",
  preferences: "Preferences",
  projects: "Projects",
  people: "People",
  wishes: "Wishes & plans",
  notes: "Notes",
  other: "Other",
};

/** Server cap for one import (mirrors memory_ext.IMPORT_CAP). */
export const IMPORT_CAP = 500;

const ALIASES: Record<string, MemoryCategory> = {
  preference: "preferences",
  prefs: "preferences",
  person: "people",
  family: "people",
  relationships: "people",
  project: "projects",
  work: "projects",
  wish: "wishes",
  goal: "wishes",
  goals: "wishes",
  note: "notes",
};

export function normaliseCategory(value: unknown): MemoryCategory | null {
  const v = String(value ?? "").trim().toLowerCase();
  if ((MEMORY_CATEGORIES as readonly string[]).includes(v)) return v as MemoryCategory;
  return ALIASES[v] ?? null;
}

interface WithCategory {
  kind?: string;
  category?: unknown;
  attrs?: Record<string, unknown> | null;
}

/** The category the server reported (top-level or in attrs), else a light guess from the kind. */
export function categoryOf(m: WithCategory): MemoryCategory {
  return (
    normaliseCategory(m.category) ??
    normaliseCategory(m.attrs?.category) ??
    (m.kind === "procedural" ? "preferences" : m.kind === "episodic" ? "notes" : "other")
  );
}

export function filterByCategory<T extends WithCategory>(items: T[], cat: MemoryCategory | "all"): T[] {
  return cat === "all" ? items : items.filter((m) => categoryOf(m) === cat);
}

export function countByCategory(items: WithCategory[]): Record<MemoryCategory, number> {
  const out = Object.fromEntries(MEMORY_CATEGORIES.map((c) => [c, 0])) as Record<MemoryCategory, number>;
  for (const m of items) out[categoryOf(m)] += 1;
  return out;
}

/** Turn pasted/uploaded text into the import payload: ARIA export JSON, a JSON list, or one memory per line. */
export function parseImport(text: string): { payload: unknown; rows: string[] } {
  const trimmed = text.trim();
  if (!trimmed) return { payload: [], rows: [] };
  if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
    try {
      const data: unknown = JSON.parse(trimmed);
      return { payload: data, rows: importRows(data) };
    } catch {
      /* not JSON: fall through to lines */
    }
  }
  const rows = trimmed
    .split(/\r?\n/)
    .map((l) => l.replace(/^\s*(?:[-*•]|\d+[.)])\s*/, "").trim())
    .filter((l) => l.length > 1);
  return { payload: rows, rows };
}

function importRows(data: unknown): string[] {
  let list: unknown = data;
  if (data && typeof data === "object" && !Array.isArray(data)) {
    const d = data as Record<string, unknown>;
    list = d.memories ?? d.items ?? d.facts ?? (typeof d.content === "string" ? [d] : []);
  }
  if (!Array.isArray(list)) return [];
  const rows: string[] = [];
  for (const it of list) {
    if (typeof it === "string") rows.push(it.trim());
    else if (it && typeof it === "object" && typeof (it as { content?: unknown }).content === "string")
      rows.push(((it as { content: string }).content).trim());
  }
  return rows.filter((r) => r.length > 1);
}

const norm = (s: string) => s.toLowerCase().replace(/\s+/g, " ").trim();

/** Client-side preview: how many rows are new, already known, repeated in the file, or over the cap. */
export function previewImport(rows: string[], existing: string[] = [], cap = IMPORT_CAP) {
  const seen = new Set(existing.map(norm));
  let fresh = 0;
  let duplicates = 0;
  let capped = 0;
  for (const r of rows) {
    const k = norm(r);
    if (!k) continue;
    if (seen.has(k)) {
      duplicates += 1;
      continue;
    }
    seen.add(k);
    if (fresh >= cap) capped += 1;
    else fresh += 1;
  }
  return { total: rows.length, fresh, duplicates, capped };
}

export interface Recap {
  id: string;
  summary: string;
  sessionId: string | null;
  at: string | null;
}

/** "Last time (yesterday): …" — short, human relative day. */
export function recapLabel(r: Recap, now: Date = new Date()): string {
  const when = r.at ? new Date(r.at) : null;
  let rel = "recently";
  if (when && !Number.isNaN(when.getTime())) {
    const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    const days = Math.round((day(now) - day(when)) / 86400000);
    rel = days <= 0 ? "earlier today" : days === 1 ? "yesterday" : `${days} days ago`;
  }
  return `Last time (${rel}): ${r.summary}`;
}

const DISMISS_KEY = "aria.recap.dismissed";

export function isRecapDismissed(id: string, storage: Pick<Storage, "getItem"> | null): boolean {
  try {
    return (storage?.getItem(DISMISS_KEY) ?? "") === id;
  } catch {
    return false;
  }
}

export function rememberDismissed(id: string, storage: Pick<Storage, "setItem"> | null): void {
  try {
    storage?.setItem(DISMISS_KEY, id);
  } catch {
    /* private mode: dismissal lasts for this view only */
  }
}
