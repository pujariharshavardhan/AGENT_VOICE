/** Command palette model + filtering (pure, unit-tested). */

export interface Command {
  id: string;
  title: string;
  group: string;
  /** extra words that should match (synonyms) */
  keywords?: string[];
  hint?: string;
  run: () => void;
}

/**
 * Score a command against a query. 0 = no match.
 * Every whitespace-separated query token must match the title/keywords/group, either as a
 * substring (word-start beats mid-word) or as an in-order subsequence of the title.
 */
export function scoreCommand(cmd: Pick<Command, "title" | "group" | "keywords">, query: string): number {
  const q = query.trim().toLowerCase();
  if (!q) return 1;
  const title = cmd.title.toLowerCase();
  const hay = [title, cmd.group.toLowerCase(), ...(cmd.keywords ?? []).map((k) => k.toLowerCase())].join(" ");
  let score = 0;
  for (const tok of q.split(/\s+/)) {
    const ti = title.indexOf(tok);
    if (ti === 0) score += 12;
    else if (ti > 0) score += /\W/.test(title[ti - 1] ?? "") ? 9 : 6;
    else if (hay.includes(tok)) score += 4;
    else if (isSubsequence(tok, title)) score += 1;
    else return 0;
  }
  if (title === q) score += 20;
  // shorter titles rank higher for the same match
  return score + Math.max(0, 2 - title.length / 40);
}

function isSubsequence(needle: string, hay: string): boolean {
  let i = 0;
  for (const ch of hay) if (ch === needle[i]) i++;
  return i === needle.length;
}

/** Filter + rank; stable for equal scores (keeps the authored order). Empty query returns all. */
export function filterCommands<T extends Pick<Command, "title" | "group" | "keywords">>(commands: T[], query: string, limit = 50): T[] {
  return commands
    .map((c, i) => ({ c, i, s: scoreCommand(c, query) }))
    .filter((x) => x.s > 0)
    .sort((a, b) => (query.trim() ? b.s - a.s : 0) || a.i - b.i)
    .slice(0, limit)
    .map((x) => x.c);
}
