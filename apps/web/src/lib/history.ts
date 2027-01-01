/** Chat-history grouping and @mention parsing (pure, unit-tested). */

export type HistoryGroup = "Today" | "Yesterday" | "Previous 7 days" | "Previous 30 days" | "Older";
export const GROUP_ORDER: HistoryGroup[] = ["Today", "Yesterday", "Previous 7 days", "Previous 30 days", "Older"];

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

export function historyGroup(iso: string, now = new Date()): HistoryGroup {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "Older";
  const today = startOfDay(now);
  const day = 86_400_000;
  if (t >= today) return "Today";
  if (t >= today - day) return "Yesterday";
  if (t >= today - 7 * day) return "Previous 7 days";
  if (t >= today - 30 * day) return "Previous 30 days";
  return "Older";
}

/** Group items by recency (newest first inside each group); empty groups are omitted. */
export function groupByRecency<T>(items: T[], dateOf: (t: T) => string, now = new Date()): { group: HistoryGroup; items: T[] }[] {
  const map = new Map<HistoryGroup, T[]>();
  const sorted = [...items].sort((a, b) => (Date.parse(dateOf(b)) || 0) - (Date.parse(dateOf(a)) || 0));
  for (const it of sorted) {
    const g = historyGroup(dateOf(it), now);
    map.set(g, [...(map.get(g) ?? []), it]);
  }
  return GROUP_ORDER.filter((g) => map.has(g)).map((g) => ({ group: g, items: map.get(g)! }));
}

/* ---------- @mentions ---------- */

export interface MentionQuery {
  /** text typed after "@" (may be empty) */
  query: string;
  /** index of the "@" in the text */
  start: number;
}

/** The @mention being typed at the caret, if any ("@cod|" → {query:"cod"}). Emails don't count. */
export function activeMention(text: string, caret: number): MentionQuery | null {
  const before = text.slice(0, caret);
  const m = /(^|\s)@([\w-]{0,32})$/.exec(before);
  if (!m) return null;
  return { query: m[2]!, start: caret - m[2]!.length - 1 };
}

/** Replace the active mention with nothing and return the cleaned text (the agent is shown as a chip instead). */
export function removeMention(text: string, mention: MentionQuery, caret: number): { text: string; caret: number } {
  const after = text.slice(caret).replace(/^\s+/, "");
  const head = text.slice(0, mention.start).replace(/\s+$/, "");
  const joined = head && after ? `${head} ${after}` : head || after;
  return { text: joined, caret: head.length + (head && after ? 1 : 0) };
}

/** A leading "@agent" in a sent message picks that agent: "@coder fix this" → {agent:"coder", text:"fix this"}. */
export function leadingMention(text: string): { agent: string; text: string } | null {
  const m = /^\s*@([\w-]{2,32})\s+([\s\S]+)$/.exec(text);
  return m ? { agent: m[1]!.toLowerCase(), text: m[2]!.trim() } : null;
}

export interface AgentLike {
  id: string;
  name: string;
  domain?: string;
}

/** Rank agents for an @query: name prefix, then id prefix, then substring. */
export function matchAgents<T extends AgentLike>(agents: T[], query: string, limit = 6): T[] {
  const q = query.toLowerCase();
  const score = (a: T) => {
    const n = a.name.toLowerCase();
    const id = a.id.toLowerCase();
    if (!q) return 1;
    if (n.startsWith(q)) return 4;
    if (id.startsWith(q)) return 3;
    if (n.includes(q) || id.includes(q)) return 2;
    if ((a.domain ?? "").toLowerCase().includes(q)) return 1;
    return 0;
  };
  return agents
    .map((a, i) => ({ a, i, s: score(a) }))
    .filter((x) => x.s > 0)
    .sort((x, y) => y.s - x.s || x.i - y.i)
    .slice(0, limit)
    .map((x) => x.a);
}
