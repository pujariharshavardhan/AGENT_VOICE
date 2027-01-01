/**
 * Pure helpers for the memory overview ("what do you know about me") — unit-tested.
 *
 * Two inputs end up in the same shape:
 *  - the `memory_overview` card the memory.recall tool returns (already grouped on the server), and
 *  - raw memory rows from GET /v1/memory (grouped here, mirroring the server's category rules).
 */

export interface MemoryOverviewFact {
  id: string;
  content: string;
}

export interface MemoryOverviewCategory {
  name: string;
  count: number;
  top: MemoryOverviewFact[];
}

export interface MemoryOverview {
  total: number;
  categories: MemoryOverviewCategory[];
}

/** The subset of a memory row (GET /v1/memory item) the grouping needs. */
export interface MemoryLike {
  id: string;
  kind: string;
  content: string;
  status?: string;
  validTo?: string | null;
  sensitive?: boolean;
  reinforced?: number;
  createdAt?: string | null;
  attrs?: Record<string, unknown> | null;
}

const CATEGORY_RULES: [string, RegExp][] = [
  ["family", /\b(sister|brother|mother|mom|mum|father|dad|wife|husband|partner|son|daughter|kid|child(ren)?|cousin|aunt|uncle|niece|nephew|grand(mother|father|ma|pa)|family|parents?|fianc[eé]e?)\b/i],
  ["work", /\b(work|job|office|manager|boss|reports? to|team|colleague|company|employer|client|project|occupation|role|title|owns)\b/i],
  ["places", /\b(based in|lives? in|living in|from|home|city|address|desk|floor|hometown)\b/i],
  ["health", /\b(allerg|diet|vegetarian|vegan|gym|workout|run(s|ning)?|sleep|health)/i],
  ["preferences", /\b(prefers?|likes?|loves?|dislikes?|hates?|favou?rite|usually|always|never|enjoys?)\b/i],
  ["identity", /\b(name|birthday|born|age|nickname|pronouns?|call me)\b/i],
];

/** Category for a memory: its own attrs.category wins, then simple content rules, else "general". */
export function inferCategory(content: string, kind = "semantic", attrs?: Record<string, unknown> | null): string {
  const own = attrs && typeof attrs.category === "string" ? attrs.category.trim().toLowerCase() : "";
  if (own) return own;
  if (kind === "procedural") return "preferences";
  for (const [name, rx] of CATEGORY_RULES) if (rx.test(content ?? "")) return name;
  return "general";
}

/** "places" → "Places". */
export function categoryLabel(name: string): string {
  const n = (name ?? "").trim();
  return n ? n[0].toUpperCase() + n.slice(1) : "General";
}

const ts = (s?: string | null): number => {
  const t = s ? Date.parse(s) : NaN;
  return Number.isFinite(t) ? t : 0;
};

/** Does this row belong in an overview of what AYRA durably knows? */
export function isOverviewFact(m: MemoryLike, includeSensitive = false): boolean {
  if (m.kind !== "semantic" && m.kind !== "procedural") return false;
  if (m.status === "review") return false;
  if (m.validTo) return false;
  if (m.sensitive && !includeSensitive) return false;
  return Boolean((m.content ?? "").trim());
}

/** Group memory rows into categories: biggest first (ties by name), top facts by reinforcement then recency. */
export function groupMemories(items: MemoryLike[], topN = 2, includeSensitive = false): MemoryOverview {
  const groups = new Map<string, MemoryLike[]>();
  let total = 0;
  for (const m of items ?? []) {
    if (!isOverviewFact(m, includeSensitive)) continue;
    total += 1;
    const cat = inferCategory(m.content, m.kind, m.attrs);
    const list = groups.get(cat);
    if (list) list.push(m);
    else groups.set(cat, [m]);
  }
  const categories: MemoryOverviewCategory[] = [...groups.entries()]
    .map(([name, list]) => ({
      name,
      count: list.length,
      top: [...list]
        .sort((a, b) => (b.reinforced ?? 1) - (a.reinforced ?? 1) || ts(b.createdAt) - ts(a.createdAt))
        .slice(0, Math.max(0, topN))
        .map((m) => ({ id: m.id, content: m.content })),
    }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
  return { total, categories };
}

/** Validate a `memory_overview` card from the server; null if it isn't one. */
export function overviewFromCard(card: unknown): MemoryOverview | null {
  if (!card || typeof card !== "object") return null;
  const c = card as Record<string, unknown>;
  if (c.kind !== "memory_overview" || !Array.isArray(c.categories)) return null;
  const categories: MemoryOverviewCategory[] = [];
  for (const raw of c.categories) {
    if (!raw || typeof raw !== "object") continue;
    const r = raw as Record<string, unknown>;
    if (typeof r.name !== "string") continue;
    const top = Array.isArray(r.top)
      ? r.top
          .filter((t): t is Record<string, unknown> => !!t && typeof t === "object" && typeof (t as Record<string, unknown>).content === "string")
          .map((t) => ({ id: String(t.id ?? ""), content: String(t.content) }))
      : [];
    const count = typeof r.count === "number" && Number.isFinite(r.count) ? Math.max(0, Math.floor(r.count)) : top.length;
    categories.push({ name: r.name, count, top });
  }
  const sum = categories.reduce((n, x) => n + x.count, 0);
  const total = typeof c.total === "number" && Number.isFinite(c.total) ? Math.max(0, Math.floor(c.total)) : sum;
  return { total, categories };
}

/** One-line summary, e.g. "7 things across 3 categories". */
export function overviewSummary(o: MemoryOverview): string {
  if (!o.total) return "Nothing saved yet";
  const n = o.categories.length;
  return `${o.total} thing${o.total === 1 ? "" : "s"} across ${n} categor${n === 1 ? "y" : "ies"}`;
}
