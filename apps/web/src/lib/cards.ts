/** Pure helpers for v1.3 result cards (unit-tested). */
import type { Card } from "../contracts/events";

export type WeatherGlyph = "sun" | "moon" | "cloud-sun" | "cloud" | "rain" | "storm" | "snow" | "fog" | "wind";

/** Map a provider icon code / condition text to one of our glyphs. */
export function weatherGlyph(icon: string | undefined, condition: string | undefined): WeatherGlyph {
  const s = `${icon ?? ""} ${condition ?? ""}`.toLowerCase();
  if (/thunder|storm|lightning/.test(s)) return "storm";
  if (/snow|sleet|blizzard|ice/.test(s)) return "snow";
  if (/rain|drizzle|shower/.test(s)) return "rain";
  if (/fog|mist|haze|smoke/.test(s)) return "fog";
  if (/wind|gust/.test(s)) return "wind";
  if (/partly|few clouds|scattered|cloud.?sun|sun.?cloud|mostly sunny/.test(s)) return "cloud-sun";
  if (/cloud|overcast/.test(s)) return "cloud";
  if (/night|moon/.test(s) && /clear/.test(s)) return "moon";
  return "sun";
}

/** Short HUD label for a card kind. */
export function cardLabel(card: Card): string {
  switch (card.kind) {
    case "entity":
      return "Knowledge";
    case "web":
      return "Web results";
    case "page":
      return "Reader";
    case "image":
      return "Generated image";
    case "images":
      return "Images";
    case "weather":
      return "Weather";
    case "news":
      return "News";
    case "video":
      return "Video";
    case "definition":
      return "Definition";
    case "conversion":
      return "Conversion";
    case "action":
      return "Action";
    case "code_run":
      return "Run result";
    case "browser":
      return "Browser agent";
    case "memory_overview":
      return "Memory";
    case "video_summary":
      return "Video summary";
    default:
      return "Result";
  }
}

/** One-line title for lists / the Now-showing header. */
export function cardTitle(card: Card): string {
  switch (card.kind) {
    case "entity":
    case "page":
    case "action":
      return card.title;
    case "web":
    case "images":
    case "news":
    case "video":
      return card.query;
    case "image":
      return card.prompt;
    case "weather":
      return card.country ? `${card.place}, ${card.country}` : card.place;
    case "definition":
      return card.word;
    case "conversion":
      return `${card.amount} ${card.from} → ${card.to}`;
    case "code_run":
      return `${card.language} · exit ${card.exitCode}`;
    case "browser":
      return card.title || card.url;
    default:
      return "";
  }
}

/** Format a conversion result with sensible precision. */
export function fmtAmount(n: number, currency?: string): string {
  if (!Number.isFinite(n)) return "—";
  const abs = Math.abs(n);
  const digits = abs >= 1000 ? 0 : abs >= 1 ? 2 : 4;
  const num = n.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: abs >= 1000 ? 0 : Math.min(2, digits) });
  return currency ? `${num} ${currency}` : num;
}

/** Day label for a forecast date ("Today", "Tue"). */
export function dayLabel(date: string, today = new Date()): string {
  const d = new Date(date.length <= 10 ? `${date}T12:00:00` : date);
  if (Number.isNaN(d.getTime())) return date;
  if (d.toDateString() === today.toDateString()) return "Today";
  return d.toLocaleDateString([], { weekday: "short" });
}

/** Favicon URL for a site (Google s2 service). */
export function faviconFor(siteOrUrl: string): string {
  let host = siteOrUrl;
  try {
    host = new URL(siteOrUrl.includes("://") ? siteOrUrl : `https://${siteOrUrl}`).hostname;
  } catch {
    /* keep raw */
  }
  return `https://www.google.com/s2/favicons?domain=${encodeURIComponent(host)}&sz=32`;
}

export interface CardSource {
  url: string;
  title: string;
  site: string;
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

/** Perplexity-style source list derived from result cards (deduplicated by URL, in order). */
export function cardSources(cards: Card[], max = 8): CardSource[] {
  const out: CardSource[] = [];
  const seen = new Set<string>();
  const add = (url: string | undefined | null, title: string, site?: string) => {
    if (!url || !/^https?:\/\//.test(url) || seen.has(url)) return;
    seen.add(url);
    const host = hostOf(url);
    out.push({ url, title: title || host, site: site || host });
  };
  for (const c of cards) {
    if (c.kind === "entity") add(c.source?.url, c.source?.title || c.title);
    else if (c.kind === "web") c.results.forEach((r) => add(r.url, r.title, r.site));
    else if (c.kind === "news") c.items.forEach((n) => add(n.url, n.title, n.source));
    else if (c.kind === "page") add(c.url, c.title, c.site);
  }
  return out.slice(0, max);
}
