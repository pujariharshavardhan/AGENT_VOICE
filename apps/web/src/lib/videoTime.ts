/** Pure helpers for video timestamps: formatting, parsing, spoken form and deep links ("url&t=Ns"). */

const YT_ID = /^[A-Za-z0-9_-]{11}$/;

/** 0 → "0:00", 75 → "1:15", 3725 → "1:02:05". Negative / non-finite values clamp to 0. */
export function formatTimestamp(seconds: number): string {
  const s = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const ss = String(sec).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** "1:02:05" / "[4:10]" / "90" / "1h2m5s" → seconds; null when it isn't a timestamp. */
export function parseTimestamp(text: string): number | null {
  const t = text.trim().replace(/^\[|\]$/g, "");
  if (/^\d+$/.test(t)) return Number(t);
  const clock = /^(?:(\d+):)?(\d{1,2}):(\d{2})$/.exec(t);
  if (clock) {
    const [, h, m, s] = clock;
    if (Number(s) > 59 || (h !== undefined && Number(m) > 59)) return null;
    return Number(h ?? 0) * 3600 + Number(m) * 60 + Number(s);
  }
  const units = /^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$/i.exec(t);
  if (units && (units[1] || units[2] || units[3])) return Number(units[1] ?? 0) * 3600 + Number(units[2] ?? 0) * 60 + Number(units[3] ?? 0);
  return null;
}

/** Natural spoken form for TTS: 0 → "at the start", 250 → "at 4 minutes 10 seconds". */
export function spokenTimestamp(seconds: number): string {
  const s = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  if (s === 0) return "at the start";
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const part = (n: number, w: string) => (n ? `${n} ${w}${n === 1 ? "" : "s"}` : "");
  return `at ${[part(h, "hour"), part(m, "minute"), part(sec, "second")].filter(Boolean).join(" ")}`;
}

/** Extract the 11-char YouTube id from a link (watch, youtu.be, shorts, embed, live) or a bare id. */
export function youtubeId(url: string): string | null {
  const raw = url.trim();
  if (YT_ID.test(raw)) return raw;
  let u: URL;
  try {
    u = new URL(/^[a-z]+:\/\//i.test(raw) ? raw : `https://${raw}`);
  } catch {
    return null;
  }
  const host = u.hostname.toLowerCase().replace(/^(www|m|music)\./, "");
  const segs = u.pathname.split("/").filter(Boolean);
  let id: string | null = null;
  if (host === "youtu.be") id = segs[0] ?? null;
  else if (host === "youtube.com" || host === "youtube-nocookie.com") {
    id = u.searchParams.get("v") ?? (segs.length >= 2 && ["shorts", "embed", "live", "v"].includes(segs[0]) ? segs[1] : null);
  }
  return id && YT_ID.test(id) ? id : null;
}

/** A link that starts playback at `seconds`. YouTube links are normalised to watch?v=…&t=Ns; other links get a
 * `t` query parameter replaced/added. 0 (or less) drops the time. */
export function timestampUrl(url: string, seconds: number): string {
  const t = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  const id = youtubeId(url);
  if (id) return `https://www.youtube.com/watch?v=${id}${t ? `&t=${t}s` : ""}`;
  try {
    const u = new URL(url);
    u.searchParams.delete("t");
    if (t) u.searchParams.set("t", `${t}s`);
    return u.toString();
  } catch {
    return url;
  }
}

export interface VideoPoint {
  start: number;
  title?: string;
  text?: string;
}

/** Plain text of a summary for Read aloud: title, then each point with its spoken time. No URLs. */
export function summaryToSpeech(title: string, points: VideoPoint[], intro?: string): string {
  const lines = [intro?.trim() || (title ? `Here's ${title}.` : "")];
  for (const p of points) {
    const body = (p.title || p.text || "").trim().replace(/https?:\/\/\S+/g, "");
    if (body) lines.push(`${spokenTimestamp(p.start).replace(/^at/, "At")}: ${body.replace(/[.\s]+$/, "")}.`);
  }
  return lines.filter(Boolean).join(" ");
}
