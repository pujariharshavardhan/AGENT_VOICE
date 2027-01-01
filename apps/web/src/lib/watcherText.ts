/** Pure helpers for news-topic watchers (no React, no network) — used by WatcherTopicBadge and its tests. */

export interface LastHeadline {
  title: string;
  source?: string | null;
  url?: string | null;
  at?: string | null;
  checkedAt?: string | null;
}

/** The subset of a watcher row these helpers read. The server adds `topic` and `lastHeadline` to news.topic rows. */
export interface TopicWatcherLike {
  trigger: { event: string; match?: unknown; topic?: unknown };
  topic?: string | null;
  lastHeadline?: LastHeadline | null;
}

export const NEWS_TOPIC_EVENT = "news.topic";

export function isTopicWatcher(w: TopicWatcherLike | null | undefined): boolean {
  return !!w && w.trigger?.event === NEWS_TOPIC_EVENT;
}

function asText(v: unknown): string {
  return typeof v === "string" ? v.replace(/\s+/g, " ").trim() : "";
}

/** The watched topic: the row's own field, else the trigger's topic, else trigger.match.topic. */
export function watcherTopic(w: TopicWatcherLike | null | undefined): string {
  if (!w) return "";
  const match = w.trigger?.match;
  const fromMatch = match && typeof match === "object" ? (match as Record<string, unknown>).topic : undefined;
  return asText(w.topic) || asText(w.trigger?.topic) || asText(fromMatch);
}

/** Clip to `max` characters on a word boundary where possible, with a single ellipsis. */
export function clipText(text: string, max = 90): string {
  const t = asText(text);
  if (max <= 1) return t.slice(0, Math.max(0, max));
  if (t.length <= max) return t;
  const cut = t.slice(0, max - 1);
  const space = cut.lastIndexOf(" ");
  return (space > max * 0.6 ? cut.slice(0, space) : cut).replace(/[\s.,;:–—-]+$/, "") + "…";
}

/** One line for the badge: “Headline” · Source, or a calm placeholder before the first check. */
export function headlineLine(w: TopicWatcherLike | null | undefined, max = 90): string {
  const h = w?.lastHeadline;
  const title = asText(h?.title);
  if (!title) return h?.checkedAt ? "No headlines yet" : "Waiting for the first check";
  const source = asText(h?.source);
  const quoted = `“${clipText(title, max)}”`;
  return source ? `${quoted} · ${clipText(source, 30)}` : quoted;
}

/** Only http(s) links are ever rendered as links; anything else from a feed is shown as text. */
export function safeHeadlineUrl(w: TopicWatcherLike | null | undefined): string | null {
  const raw = asText(w?.lastHeadline?.url);
  if (!raw) return null;
  try {
    const u = new URL(raw);
    return u.protocol === "https:" || u.protocol === "http:" ? u.toString() : null;
  } catch {
    return null;
  }
}
