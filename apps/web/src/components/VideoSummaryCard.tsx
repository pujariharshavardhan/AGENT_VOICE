import { useEffect, useState, type MouseEvent } from "react";
import { Captions, ExternalLink, Play, Volume2 } from "lucide-react";
import { mediaUrl, openInChrome } from "../lib/api";
import { formatTimestamp, summaryToSpeech, timestampUrl, type VideoPoint } from "../lib/videoTime";
import { voice } from "../lib/voice";
import { cx } from "./ui";

/** The `video_summary` card sent by media.youtube_summary. */
export interface VideoSummaryCardData {
  kind: "video_summary";
  videoId: string;
  url: string;
  title: string;
  channel?: string;
  thumbnail?: string | null;
  duration?: string | null;
  views?: number | null;
  published?: string | null;
  language?: string;
  autoCaptions?: boolean;
  coverage?: "full" | "sampled";
  points: VideoPoint[];
  pointsSource?: "chapters" | "transcript" | "summary";
}

const fmtViews = (n: number) =>
  new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 }).format(n) + " views";

export function VideoSummaryCard({ card, summary }: { card: VideoSummaryCardData; summary?: string }) {
  const [thumbOk, setThumbOk] = useState(Boolean(card.thumbnail));
  useEffect(() => setThumbOk(Boolean(card.thumbnail)), [card.thumbnail]);
  const thumb = mediaUrl(card.thumbnail ?? null);
  const points = card.points ?? [];
  const heading = card.pointsSource === "chapters" ? "Chapters" : card.pointsSource === "transcript" ? "Moments" : "Key points";

  const open = (at: number) => (e: MouseEvent) => {
    e.preventDefault();
    void openInChrome(timestampUrl(card.url, at));
  };
  const meta = [card.channel, card.duration, card.views != null ? fmtViews(card.views) : null, card.published].filter(Boolean);

  return (
    <section aria-label={`Video summary: ${card.title}`} className="enter overflow-hidden rounded-card border border-line bg-panel">
      <div className="flex flex-col gap-3 p-3 sm:flex-row">
        <a href={timestampUrl(card.url, 0)} onClick={open(0)} className="group relative block shrink-0 sm:w-56" aria-label={`Play ${card.title}`}>
          {thumb && thumbOk ? (
            <img src={thumb} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setThumbOk(false)} className="aspect-video w-full rounded-[10px] object-cover" />
          ) : (
            <div className="flex aspect-video w-full items-center justify-center rounded-[10px] bg-raised text-muted">
              <Play size={22} aria-hidden />
            </div>
          )}
          <span className="absolute inset-0 flex items-center justify-center opacity-0 transition-opacity duration-200 group-hover:opacity-100 group-focus-visible:opacity-100">
            <span className="inline-flex h-11 w-11 items-center justify-center rounded-full bg-black/60 text-white">
              <Play size={18} aria-hidden />
            </span>
          </span>
          {card.duration && (
            <span className="tnum absolute bottom-1.5 right-1.5 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[11px] text-white">{card.duration}</span>
          )}
        </a>
        <div className="min-w-0 flex-1">
          <h3 className="line-clamp-2 text-body font-semibold text-ink">{card.title}</h3>
          {meta.length > 0 && <p className="mt-0.5 truncate text-caption text-muted">{meta.join(" · ")}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => voice.speakText(summary?.trim() || summaryToSpeech(card.title, points))}
              className="inline-flex h-7 items-center gap-1.5 rounded-full border border-line bg-panel px-2.5 text-[12.5px] text-ink transition-colors duration-150 hover:bg-raised"
            >
              <Volume2 size={12} aria-hidden /> Read aloud
            </button>
            <a
              href={timestampUrl(card.url, 0)}
              onClick={open(0)}
              className="inline-flex h-7 items-center gap-1.5 rounded-full border border-line bg-panel px-2.5 text-[12.5px] text-ink transition-colors duration-150 hover:bg-raised"
            >
              <ExternalLink size={12} aria-hidden /> Open on YouTube
            </a>
            {card.autoCaptions && (
              <span className="inline-flex items-center gap-1 text-caption text-muted" title="Summarised from auto-generated captions">
                <Captions size={12} aria-hidden /> Auto captions
              </span>
            )}
          </div>
        </div>
      </div>
      {points.length > 0 && (
        <div className="border-t border-line px-3 pb-3 pt-2">
          <h4 className="label-caps mb-1.5">{heading}</h4>
          <ul className="space-y-1">
            {points.map((p, i) => (
              <li key={`${p.start}-${i}`} className="flex items-baseline gap-2.5">
                <a
                  href={timestampUrl(card.url, p.start)}
                  onClick={open(p.start)}
                  className="tnum shrink-0 rounded bg-raised px-1.5 py-0.5 font-mono text-[12px] text-ink transition-colors duration-150 hover:bg-line"
                  aria-label={`Play from ${formatTimestamp(p.start)}`}
                >
                  {formatTimestamp(p.start)}
                </a>
                <span className={cx("min-w-0 text-body text-ink/90", card.pointsSource === "transcript" && "text-muted")}>{p.title || p.text}</span>
              </li>
            ))}
          </ul>
          {card.coverage === "sampled" && <p className="mt-2 text-caption text-muted">Long video: summarised from sections across its length.</p>}
        </div>
      )}
    </section>
  );
}

export default VideoSummaryCard;
