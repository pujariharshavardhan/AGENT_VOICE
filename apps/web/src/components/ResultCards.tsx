/**
 * v1.3 rich result cards — HUD panels rendered under the AYRA answer.
 * Only real data from the `card` event is shown; nothing decorative is invented.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  AppWindow,
  ArrowRightLeft,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  Cloud,
  CloudFog,
  CloudLightning,
  CloudRain,
  CloudSnow,
  CloudSun,
  Download,
  Droplets,
  ExternalLink,
  Globe,
  Mail,
  Map as MapIcon,
  Maximize2,
  Moon,
  Music,
  Play,
  Settings2,
  ShieldAlert,
  Sun,
  Thermometer,
  Wind,
  X,
  Check as CheckIcon,
} from "lucide-react";
import type { Card } from "../contracts/events";
import { api, mediaUrl, openInChrome } from "../lib/api";
import { readDiffPayload } from "../lib/diff";
import { DiffViewer } from "./DiffViewer";
import { MemoryOverviewCard } from "./MemoryOverviewCard";
import { VideoSummaryCard } from "./VideoSummaryCard";
import { cardLabel, dayLabel, faviconFor, fmtAmount, weatherGlyph, type WeatherGlyph } from "../lib/cards";
import { fmtRelative, siteOf } from "../lib/format";
import { voice } from "../lib/voice";
import { setUi } from "../store/ui";
import { useDialogFocus } from "./Drawer";
import { cx } from "./ui";

type Of<K extends Card["kind"]> = Extract<Card, { kind: K }>;

/* ---------- shared bits ---------- */

function Shell({ card, children, className, aside }: { card: Card; children: ReactNode; className?: string; aside?: ReactNode }) {
  return (
    <section aria-label={cardLabel(card)} className={cx("hud-card enter overflow-hidden p-4 sm:p-5", className)}>
      <header className="mb-3 flex min-h-7 items-center justify-between gap-3">
        <span className="shrink-0 text-[12.5px] font-medium text-muted">{cardLabel(card)}</span>
        <span className="flex min-w-0 items-center justify-end">{aside}</span>
      </header>
      {children}
    </section>
  );
}

function OpenButton({ url, label = "Open in Chrome", compact = false }: { url: string; label?: string; compact?: boolean }) {
  const [state, setState] = useState<"idle" | "busy" | "host" | "tab">("idle");
  return (
    <button
      type="button"
      onClick={async (e) => {
        e.stopPropagation();
        setState("busy");
        setState(await openInChrome(url));
      }}
      disabled={state === "busy"}
      className={cx(
        "inline-flex h-7 min-w-0 shrink items-center gap-1.5 rounded-full border border-line bg-panel px-2.5 text-[12.5px] text-ink transition-colors duration-150 hover:bg-raised disabled:opacity-60",
        compact && "h-8 w-8 shrink-0 justify-center px-0",
      )}
      aria-label={compact ? `${label}: ${url}` : undefined}
      data-tip={compact ? label : undefined}
    >
      {state === "host" || state === "tab" ? <CheckIcon size={12} aria-hidden /> : <ExternalLink size={12} className="shrink-0" aria-hidden />}
      {!compact && <span className="truncate">{state === "host" ? "Opened" : state === "tab" ? "Opened here" : label}</span>}
    </button>
  );
}

function ReadButton({ url }: { url: string }) {
  return (
    <button
      type="button"
      onClick={() => void voice.submitText(`Read ${url}`, "text")}
      className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full border border-line bg-panel px-2.5 text-[12.5px] text-ink transition-colors duration-150 hover:bg-raised"
    >
      <BookOpen size={12} aria-hidden /> Summarise
    </button>
  );
}

/** Image that shows a shimmer until loaded and a quiet placeholder on error. */
function Img({ src, alt, className, imgClass, onClick }: { src: string | null; alt: string; className?: string; imgClass?: string; onClick?: () => void }) {
  const [state, setState] = useState<"loading" | "ok" | "error">(src ? "loading" : "error");
  useEffect(() => setState(src ? "loading" : "error"), [src]);
  return (
    <div className={cx("relative overflow-hidden bg-raised", className)}>
      {state === "loading" && <div className="shimmer absolute inset-0" aria-hidden />}
      {state === "error" ? (
        <div className="flex h-full w-full items-center justify-center text-caption text-muted">Image unavailable</div>
      ) : (
        <img
          src={src ?? undefined}
          alt={alt}
          loading="lazy"
          decoding="async"
          referrerPolicy="no-referrer"
          onLoad={() => setState("ok")}
          onError={() => setState("error")}
          onClick={onClick}
          className={cx("h-full w-full object-cover transition-opacity duration-[280ms]", state === "ok" ? "opacity-100" : "opacity-0", onClick && "cursor-zoom-in", imgClass)}
        />
      )}
    </div>
  );
}

function Favicon({ site }: { site: string }) {
  const [ok, setOk] = useState(true);
  return ok ? (
    <img src={faviconFor(site)} alt="" width={16} height={16} className="h-4 w-4 shrink-0 rounded-sm" onError={() => setOk(false)} referrerPolicy="no-referrer" />
  ) : (
    <Globe size={16} className="shrink-0 text-muted" aria-hidden />
  );
}

/** Long text clamped to five lines with a quiet "More" toggle. */
function Clamp({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const long = text.length > 320;
  return (
    <div className="mt-3">
      <p className={cx("text-[14.5px] leading-[23px] text-ink/90", long && !open && "line-clamp-5")}>{text}</p>
      {long && (
        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="mt-1 text-[13px] font-medium text-muted transition-colors duration-150 hover:text-ink">
          {open ? "Less" : "More"}
        </button>
      )}
    </div>
  );
}

/* ---------- lightbox ---------- */

function Lightbox({ items, index, onClose, onIndex }: { items: { src: string; title: string; source?: string }[]; index: number; onClose: () => void; onIndex: (i: number) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useDialogFocus(true, ref, onClose);
  const item = items[index];
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight") onIndex((index + 1) % items.length);
      if (e.key === "ArrowLeft") onIndex((index - 1 + items.length) % items.length);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [index, items.length, onIndex]);
  if (!item) return null;
  return (
    <div ref={ref} role="dialog" aria-modal="true" aria-label={`Image ${index + 1} of ${items.length}`} className="fixed inset-0 z-[70] flex flex-col bg-black/90 p-4">
      <div className="flex items-center gap-3 text-white">
        <p className="min-w-0 flex-1 truncate text-body">{item.title}</p>
        <span className="tnum text-caption text-white/70">
          {index + 1} / {items.length}
        </span>
        <button type="button" onClick={onClose} aria-label="Close" className="inline-flex h-10 w-10 items-center justify-center rounded-control hover:bg-white/10">
          <X size={18} aria-hidden />
        </button>
      </div>
      <div className="relative flex min-h-0 flex-1 items-center justify-center">
        {items.length > 1 && (
          <button type="button" aria-label="Previous image" onClick={() => onIndex((index - 1 + items.length) % items.length)} className="absolute left-0 z-10 inline-flex h-12 w-12 items-center justify-center rounded-full text-white hover:bg-white/10">
            <ChevronLeft size={24} aria-hidden />
          </button>
        )}
        <img src={item.src} alt={item.title} className="max-h-full max-w-full rounded-card object-contain" referrerPolicy="no-referrer" />
        {items.length > 1 && (
          <button type="button" aria-label="Next image" onClick={() => onIndex((index + 1) % items.length)} className="absolute right-0 z-10 inline-flex h-12 w-12 items-center justify-center rounded-full text-white hover:bg-white/10">
            <ChevronRight size={24} aria-hidden />
          </button>
        )}
      </div>
      {item.source && <p className="truncate text-center text-caption text-white/70">{item.title || item.source}</p>}
    </div>
  );
}

/* ---------- kinds ---------- */

function EntityCard({ card, large }: { card: Of<"entity">; large?: boolean }) {
  const img = mediaUrl(card.image);
  const [zoom, setZoom] = useState(false);
  return (
    <Shell card={card} aside={card.source?.url ? <OpenButton url={card.source.url} label="Open in Chrome" compact /> : undefined}>
      <div className={cx("grid gap-5", img && (large ? "md:grid-cols-[minmax(0,260px)_1fr]" : "sm:grid-cols-[200px_1fr]"))}>
        {img && (
          <Img
            src={img}
            alt={card.title}
            onClick={() => setZoom(true)}
            className={cx("aspect-[4/5] w-full rounded-[12px]", large ? "max-w-[260px]" : "max-w-[132px] sm:max-w-[200px]")}
            imgClass="object-top"
          />
        )}
        <div className="min-w-0">
          <h3 className={cx("font-semibold tracking-[-0.02em] text-ink", large ? "text-[32px] leading-[38px]" : "text-[24px] leading-[30px] sm:text-[26px] sm:leading-[32px]")}>{card.title}</h3>
          {card.subtitle && <p className="mt-1 text-[15px] text-muted">{card.subtitle}</p>}
          {card.description && <Clamp text={card.description} />}
          {card.facts?.length > 0 && (
            <dl className="mt-4 grid grid-cols-2 gap-x-6">
              {card.facts.map((f) => (
                <div key={f.label} className="min-w-0 border-t border-line py-2.5">
                  <dt className="text-[12px] text-muted">{f.label}</dt>
                  <dd className="mt-0.5 break-words text-[14px] leading-[20px] text-ink">{f.value}</dd>
                </div>
              ))}
            </dl>
          )}
          {card.source?.url && (
            <p className="mt-3 flex items-center gap-2 text-[12.5px] text-muted">
              <Favicon site={card.source.url} />
              <a href={card.source.url} target="_blank" rel="noreferrer" className="truncate underline-offset-4 hover:text-ink hover:underline">
                {siteOf(card.source.url)}
              </a>
            </p>
          )}
        </div>
      </div>
      {zoom && img && <Lightbox items={[{ src: img, title: card.title, source: card.source?.title }]} index={0} onClose={() => setZoom(false)} onIndex={() => undefined} />}
    </Shell>
  );
}

function WebCard({ card }: { card: Of<"web"> }) {
  return (
    <Shell card={card} aside={<span className="truncate text-caption text-muted">“{card.query}”</span>}>
      {card.results.length === 0 && <p className="text-body text-muted">No results.</p>}
      <ol className="divide-y divide-line">
        {card.results.map((r, i) => (
          <li key={`${r.url}-${i}`} className="py-3 first:pt-0 last:pb-0">
            <div className="flex items-center gap-2 text-caption text-muted">
              <Favicon site={r.site || r.url} />
              <span className="truncate">{r.site || siteOf(r.url)}</span>
            </div>
            <a href={r.url} target="_blank" rel="noreferrer" className="mt-1 block text-[15px] font-medium leading-[22px] text-ink underline-offset-4 hover:underline">
              {r.title}
            </a>
            {r.snippet && <p className="mt-1 line-clamp-2 text-[13.5px] leading-[21px] text-muted">{r.snippet}</p>}
            <div className="mt-2 flex flex-wrap gap-1.5">
              <ReadButton url={r.url} />
              <OpenButton url={r.url} />
            </div>
          </li>
        ))}
      </ol>
    </Shell>
  );
}

function PageCard({ card }: { card: Of<"page"> }) {
  const [more, setMore] = useState(false);
  const img = mediaUrl(card.image);
  const paras = card.paragraphs ?? [];
  return (
    <Shell card={card} aside={<OpenButton url={card.url} />}>
      {card.quarantined && (
        <p role="alert" className="mb-3 flex items-start gap-2 rounded-control border border-attention/60 bg-attention/10 p-2.5 text-caption text-ink">
          <ShieldAlert size={14} className="mt-0.5 shrink-0 text-attention" aria-hidden />
          This page contained instruction-like text aimed at the assistant. It was quarantined — AYRA summarised it but did not follow it.
        </p>
      )}
      <div className="flex items-center gap-2 text-caption text-muted">
        <Favicon site={card.site || card.url} />
        <span className="truncate">{card.site || siteOf(card.url)}</span>
      </div>
      <h3 className="mt-1 text-title font-semibold text-ink">{card.title}</h3>
      {img && <Img src={img} alt="" className="mt-3 aspect-[21/8] w-full rounded-[12px]" />}
      {card.summary && (
        <p className="mt-3 rounded-[12px] bg-raised p-3.5 text-[15px] leading-[1.65] text-ink">
          <span className="hud-label mb-1 block">Summary</span>
          {card.summary}
        </p>
      )}
      {paras.length > 0 && (
        <div className="mt-3">
          <div className={cx("space-y-3 text-body text-ink/85", !more && "line-clamp-4")}>
            {(more ? paras : paras.slice(0, 2)).map((p, i) => (
              <p key={i}>{p}</p>
            ))}
          </div>
          {paras.length > 1 && (
            <button type="button" aria-expanded={more} onClick={() => setMore((m) => !m)} className="mt-2 text-caption text-accent hover:underline">
              {more ? "Show less" : `Read all ${paras.length} paragraphs`}
            </button>
          )}
        </div>
      )}
    </Shell>
  );
}

function ImageCard({ card, large }: { card: Of<"image">; large?: boolean }) {
  const src = mediaUrl(card.url);
  const [zoom, setZoom] = useState(false);
  const ratio = card.width && card.height ? `${card.width} / ${card.height}` : "1 / 1";
  return (
    <Shell
      card={card}
      aside={
        <span className="flex gap-2">
          {src && (
            <a href={src} download className="inline-flex h-8 items-center gap-1.5 rounded-control border border-line px-2.5 text-caption text-ink hover:border-accent hover:text-accent">
              <Download size={12} aria-hidden /> Download
            </a>
          )}
          <button type="button" onClick={() => setZoom(true)} className="inline-flex h-8 items-center gap-1.5 rounded-control border border-line px-2.5 text-caption text-ink hover:border-accent hover:text-accent">
            <Maximize2 size={12} aria-hidden /> Full size
          </button>
        </span>
      }
    >
      <div className={cx("mx-auto w-full", large ? "max-w-[520px]" : "max-w-[440px]")}>
        <div style={{ aspectRatio: ratio }}>
          <Img src={src} alt={card.prompt} onClick={() => setZoom(true)} className="hud-glow-img h-full w-full rounded-card" />
        </div>
      </div>
      <p className="mt-3 text-body text-ink/90">
        <span className="hud-label mr-2">Prompt</span>
        {card.prompt}
      </p>
      <p className="mt-1 text-[11px] text-muted">
        {card.provider} · {card.width}×{card.height}
      </p>
      {zoom && src && <Lightbox items={[{ src, title: card.prompt, source: card.provider }]} index={0} onClose={() => setZoom(false)} onIndex={() => undefined} />}
    </Shell>
  );
}

function ImagesCard({ card }: { card: Of<"images"> }) {
  const [open, setOpen] = useState<number | null>(null);
  const [all, setAll] = useState(false);
  const items = card.items.map((i) => ({ src: mediaUrl(i.url) ?? i.url, thumb: mediaUrl(i.thumb) ?? i.thumb, title: i.title, source: i.source }));
  return (
    <Shell card={card} aside={<span className="truncate text-caption text-muted">“{card.query}”</span>}>
      <ul className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
        {items.slice(0, all ? items.length : 6).map((it, i) => (
          <li key={`${it.src}-${i}`} className={cx(!all && i === 0 && items.length >= 5 && "col-span-2 row-span-2")}>
            <button type="button" onClick={() => setOpen(i)} aria-label={`Open image: ${it.title}`} className="group relative block h-full w-full overflow-hidden rounded-[10px] text-left">
              <Img src={it.thumb || it.src} alt={it.title} className="aspect-square h-full w-full" imgClass="transition-transform duration-300 ease-out group-hover:scale-[1.03]" />
              {(it.title || it.source) && (
                <span className="pointer-events-none absolute inset-x-0 bottom-0 truncate bg-gradient-to-t from-black/60 to-transparent px-2.5 pb-2 pt-6 text-[12px] text-white opacity-0 transition-opacity duration-200 group-hover:opacity-100 group-focus-visible:opacity-100">
                  {it.title || it.source}
                </span>
              )}
              {!all && i === 5 && items.length > 6 && (
                <span
                  className="absolute inset-0 flex items-center justify-center bg-black/45 text-[15px] font-semibold text-white"
                  onClick={(e) => {
                    e.stopPropagation();
                    setAll(true);
                  }}
                >
                  +{items.length - 6}
                </span>
              )}
            </button>
          </li>
        ))}
      </ul>
      {open !== null && <Lightbox items={items} index={open} onClose={() => setOpen(null)} onIndex={setOpen} />}
    </Shell>
  );
}

const GLYPH: Record<WeatherGlyph, typeof Sun> = {
  sun: Sun,
  moon: Moon,
  "cloud-sun": CloudSun,
  cloud: Cloud,
  rain: CloudRain,
  storm: CloudLightning,
  snow: CloudSnow,
  fog: CloudFog,
  wind: Wind,
};

function WeatherCard({ card, large }: { card: Of<"weather">; large?: boolean }) {
  const c = card.current;
  const Icon = GLYPH[weatherGlyph(c.icon, c.condition)];
  return (
    <Shell card={card} aside={<span className="truncate text-caption text-muted">{card.country ? `${card.place}, ${card.country}` : card.place}</span>}>
      <div className="flex flex-wrap items-center gap-x-8 gap-y-4">
        <div className="flex items-center gap-4">
          <Icon size={large ? 64 : 52} strokeWidth={1.1} className="text-ink" aria-hidden />
          <div>
            <p className={cx("tnum font-extralight leading-none tracking-[-0.04em] text-ink", large ? "text-[80px]" : "text-[64px]")}>
              {Math.round(c.tempC)}°
            </p>
            <p className="mt-1 text-body text-ink">{c.condition}</p>
          </div>
        </div>
        <dl className="grid grid-cols-3 gap-x-5 gap-y-1 text-caption max-sm:w-full">
          <div>
            <dt className="hud-label flex items-center gap-1">
              <Thermometer size={11} aria-hidden /> Feels
            </dt>
            <dd className="tnum mt-0.5 text-body text-ink">{Math.round(c.feelsC)}°</dd>
          </div>
          <div>
            <dt className="hud-label flex items-center gap-1">
              <Droplets size={11} aria-hidden /> Humidity
            </dt>
            <dd className="tnum mt-0.5 text-body text-ink">{Math.round(c.humidity)}%</dd>
          </div>
          <div>
            <dt className="hud-label flex items-center gap-1">
              <Wind size={11} aria-hidden /> Wind
            </dt>
            <dd className="tnum mt-0.5 text-body text-ink">{Math.round(c.windKph)} km/h</dd>
          </div>
        </dl>
      </div>
      {card.daily?.length > 0 && (
        <ol className="mt-5 grid grid-cols-5 gap-1.5" aria-label="Forecast">
          {card.daily.slice(0, 5).map((d) => {
            const DI = GLYPH[weatherGlyph(d.icon, d.condition)];
            return (
              <li key={d.date} className="flex min-w-0 flex-col items-center gap-1.5 rounded-[12px] bg-raised py-2.5 text-center" title={d.condition}>
                <span className="text-caption text-muted">{dayLabel(d.date)}</span>
                <DI size={20} strokeWidth={1.5} className="text-ink/80" aria-label={d.condition} />
                <span className="tnum text-caption text-ink">
                  {Math.round(d.maxC)}° <span className="text-muted">{Math.round(d.minC)}°</span>
                </span>
              </li>
            );
          })}
        </ol>
      )}
    </Shell>
  );
}

/** Publisher mark: the site's favicon, or a lettered tile for aggregator links (news.google.com). */
function SourceMark({ name, url }: { name: string; url: string }) {
  const aggregator = /news\.google\.|bing\.com\/news|msn\.com/.test(url);
  const [ok, setOk] = useState(!aggregator);
  return ok ? (
    <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[8px] border border-line bg-panel">
      <img src={faviconFor(url)} alt="" width={16} height={16} className="h-4 w-4 rounded-[3px]" referrerPolicy="no-referrer" onError={() => setOk(false)} />
    </span>
  ) : (
    <span aria-hidden className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-[8px] bg-raised text-[12px] font-semibold text-ink">
      {(name || "?").replace(/^the\s+/i, "").slice(0, 1).toUpperCase()}
    </span>
  );
}

function NewsCard({ card }: { card: Of<"news"> }) {
  const [more, setMore] = useState(false);
  return (
    <Shell card={card} aside={<span className="truncate text-caption text-muted">“{card.query}”</span>}>
      <ol className="-mx-2 flex flex-col">
        {card.items.slice(0, more ? card.items.length : 5).map((n, i) => (
          <li key={`${n.url}-${i}`} className="group flex items-start gap-3 rounded-[10px] px-2 py-2.5 transition-colors duration-150 hover:bg-raised">
            <SourceMark name={n.source} url={n.url} />
            <div className="min-w-0 flex-1">
              <a href={n.url} target="_blank" rel="noreferrer" className="line-clamp-2 text-[14.5px] font-medium leading-[21px] text-ink underline-offset-4 hover:underline">
                {n.title}
              </a>
              <p className="mt-0.5 truncate text-[12.5px] text-muted">
                {n.source}
                {n.published && <> · {fmtRelative(n.published)}</>}
              </p>
            </div>
            <span className="opacity-100 transition-opacity duration-150 md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100">
              <OpenButton url={n.url} label="Open in Chrome" compact />
            </span>
          </li>
        ))}
      </ol>
      {card.items.length > 5 && (
        <button type="button" onClick={() => setMore((m) => !m)} aria-expanded={more} className="mt-1 text-[13px] font-medium text-muted transition-colors duration-150 hover:text-ink">
          {more ? "Show fewer" : `Show ${card.items.length - 5} more`}
        </button>
      )}
    </Shell>
  );
}

function VideoCard({ card }: { card: Of<"video"> }) {
  const [opened, setOpened] = useState<string | null>(null);
  return (
    <Shell card={card} aside={<span className="truncate text-caption text-muted">“{card.query}”</span>}>
      <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {card.items.map((v, i) => {
          const playing = card.playing === v.url || opened === v.url;
          return (
            <li key={`${v.url}-${i}`}>
              <button
                type="button"
                onClick={async () => {
                  setOpened(v.url);
                  await openInChrome(v.url);
                }}
                className={cx("group block w-full rounded-[14px] text-left", playing && "ring-2 ring-ink ring-offset-2 ring-offset-[var(--color-panel)]")}
                aria-label={`${playing ? "Playing: " : "Play in Chrome: "}${v.title}`}
              >
                <div className="relative">
                  <Img src={mediaUrl(v.thumbnail)} alt="" className="aspect-video w-full rounded-card" />
                  <span className="absolute inset-0 flex items-center justify-center opacity-0 transition-opacity duration-[200ms] group-hover:opacity-100 group-focus-visible:opacity-100">
                    <span className="inline-flex h-12 w-12 items-center justify-center rounded-full bg-black/60 text-white">
                      <Play size={20} aria-hidden />
                    </span>
                  </span>
                  {v.duration && <span className="tnum absolute bottom-1.5 right-1.5 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[11px] text-white">{v.duration}</span>}
                  {playing && (
                    <span className="absolute left-1.5 top-1.5 inline-flex items-center gap-1 rounded-full bg-ink px-2 py-0.5 text-[11px] font-medium text-bg">
                      <Play size={10} aria-hidden /> Playing
                    </span>
                  )}
                </div>
                <p className="mt-1.5 line-clamp-2 text-body text-ink">{v.title}</p>
                <p className="text-caption text-muted">{v.channel}</p>
              </button>
            </li>
          );
        })}
      </ul>
    </Shell>
  );
}

function DefinitionCard({ card }: { card: Of<"definition"> }) {
  return (
    <Shell card={card}>
      <p className="flex flex-wrap items-baseline gap-x-3">
        <span className="text-[32px] font-semibold leading-10 tracking-[-0.02em] text-ink">{card.word}</span>
        {card.phonetic && <span className="font-mono text-body text-muted">{card.phonetic}</span>}
      </p>
      <div className="mt-3 space-y-4">
        {card.meanings.map((m, i) => (
          <section key={i}>
            <p className="text-[13px] font-medium italic text-muted">{m.partOfSpeech}</p>
            <ol className="mt-1 list-decimal space-y-1 pl-5 text-body text-ink">
              {m.definitions.slice(0, 4).map((d, j) => (
                <li key={j}>{d}</li>
              ))}
            </ol>
            {m.example && <p className="mt-1.5 border-l-2 border-line pl-3 text-body italic text-muted">“{m.example}”</p>}
          </section>
        ))}
      </div>
    </Shell>
  );
}

function ConversionCard({ card, large }: { card: Of<"conversion">; large?: boolean }) {
  return (
    <Shell card={card}>
      <p className="tnum text-body text-muted">
        {fmtAmount(card.amount, card.from)} <ArrowRightLeft size={13} className="mx-1 inline" aria-label="equals" />
      </p>
      <p className={cx("tnum mt-1 font-light tracking-[-0.03em] text-ink", large ? "text-[60px] leading-[64px]" : "text-[40px] leading-[48px] sm:text-[48px] sm:leading-[54px]")}>
        {fmtAmount(card.result)} <span className="text-title font-normal text-muted">{card.to}</span>
      </p>
      <p className="tnum mt-2 text-caption text-muted">
        1 {card.from} = {fmtAmount(card.rate)} {card.to} · as of {fmtRelative(card.asOf)}
      </p>
    </Shell>
  );
}

const ACTION_ICON = { browser: Globe, app: AppWindow, map: MapIcon, mail: Mail, music: Music, system: Settings2 } as const;

/** Undo for a journalled file change (POST /v1/files/undo/{id}); asks once more if the file changed since. */
function FileUndoButton({ journalId }: { journalId: string }) {
  const [state, setState] = useState<"idle" | "busy" | "confirm" | "done" | "error">("idle");
  const [msg, setMsg] = useState("");
  async function run(force: boolean) {
    setState("busy");
    try {
      const r = await api.undoFileChange(journalId, force);
      setMsg(r.message);
      setState(r.status === "needs_confirmation" ? "confirm" : "done");
    } catch (e) {
      setMsg((e as Error).message);
      setState("error");
    }
  }
  if (state === "done" || state === "error") return <span className="text-caption text-muted">{msg || (state === "done" ? "Undone." : "Undo failed.")}</span>;
  return (
    <span className="flex items-center gap-2">
      {state === "confirm" && <span className="text-caption text-muted">{msg}</span>}
      <button
        type="button"
        disabled={state === "busy"}
        onClick={() => void run(state === "confirm")}
        className="shrink-0 rounded-full border border-line px-2.5 py-1 text-caption text-ink hover:border-focus disabled:opacity-50"
      >
        {state === "confirm" ? "Undo anyway" : "Undo"}
      </button>
    </span>
  );
}

function ActionChip({ card }: { card: Of<"action"> }) {
  const Icon = ACTION_ICON[card.icon] ?? AppWindow;
  const diff = card.diff ? readDiffPayload({ diff: card.diff }) : null;
  if (diff || card.undo) {
    return (
      <div role="status" className="hud-card enter px-3 py-2.5">
        <div className="flex items-center gap-3">
          <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-raised text-ink">
            <Icon size={16} aria-hidden />
          </span>
          <div className="min-w-0 flex-1">
            <p className="line-clamp-2 text-body font-medium text-ink">{card.title}</p>
            {card.detail && <p className="truncate text-caption text-muted">{card.detail}</p>}
          </div>
          {card.undo?.journalId && <FileUndoButton journalId={card.undo.journalId} />}
        </div>
        {diff && <DiffViewer view={diff} className="mt-2" />}
      </div>
    );
  }
  return (
    <div role="status" className="hud-card enter flex items-center gap-3 px-3 py-2.5">
      <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-raised text-ink">
        <Icon size={16} aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <p className="line-clamp-2 text-body font-medium text-ink">{card.title}</p>
        {card.detail && <p className="truncate text-caption text-muted">{card.detail}</p>}
      </div>
      {card.url && <OpenButton url={card.url} label="Open again" compact />}
    </div>
  );
}

function CodeRunCard({ card }: { card: Of<"code_run"> }) {
  const ok = card.exitCode === 0;
  return (
    <section aria-label="Run result" className="enter overflow-hidden rounded-[16px] border border-line bg-[#0b0b0c] text-[#e7e7ea] shadow-[var(--shadow-card)]">
      <header className="flex items-center gap-2 border-b border-white/10 px-4 py-2.5 text-[12px]">
        <span className="flex gap-1.5" aria-hidden>
          <span className="h-2.5 w-2.5 rounded-full bg-white/20" />
          <span className="h-2.5 w-2.5 rounded-full bg-white/20" />
          <span className="h-2.5 w-2.5 rounded-full bg-white/20" />
        </span>
        <span className="ml-2 font-mono text-white/70">{card.language}</span>
        <span className="flex-1" />
        <span className={cx("inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-mono", ok ? "bg-[#16a34a]/20 text-[#4ade80]" : "bg-[#dc2626]/20 text-[#f87171]")}>
          exit {card.exitCode}
        </span>
        <span className="tnum font-mono text-white/50">{card.ms} ms</span>
      </header>
      <pre className="scroll-thin max-h-72 overflow-auto px-4 py-3 font-mono text-[12.5px] leading-5">
        {card.stdout && <span className="whitespace-pre-wrap">{card.stdout}</span>}
        {card.stderr && <span className="whitespace-pre-wrap text-[#f87171]">{card.stderr}</span>}
        {!card.stdout && !card.stderr && <span className="text-white/40">(no output)</span>}
      </pre>
      {card.images?.length > 0 && (
        <div className="grid grid-cols-1 gap-2 border-t border-white/10 bg-white p-3 sm:grid-cols-2">
          {card.images.map((src, i) => (
            <Img key={i} src={mediaUrl(src)} alt={`Output figure ${i + 1}`} className="aspect-[4/3] w-full rounded-[10px]" imgClass="object-contain bg-white" />
          ))}
        </div>
      )}
      {card.artifactId && (
        <footer className="border-t border-white/10 px-4 py-2">
          <button type="button" onClick={() => setUi({ canvasId: card.artifactId!, canvasVersion: null })} className="text-[12px] text-white/70 hover:text-white">
            Open source in canvas →
          </button>
        </footer>
      )}
    </section>
  );
}

const BROWSER_STATUS: Record<Of<"browser">["status"], { label: string; cls: string }> = {
  running: { label: "Running", cls: "bg-accent/10 text-accent" },
  done: { label: "Done", cls: "bg-accent-alt/10 text-accent-alt" },
  failed: { label: "Failed", cls: "bg-danger/10 text-danger" },
  needs_input: { label: "Needs you", cls: "bg-attention/10 text-attention" },
};

function BrowserCard({ card }: { card: Of<"browser"> }) {
  const st = BROWSER_STATUS[card.status] ?? BROWSER_STATUS.running;
  const shot = mediaUrl(card.screenshot);
  return (
    <Shell card={card} aside={<span className={cx("inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[12px] font-medium", st.cls)}>{card.status === "running" && <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-current motion-reduce:animate-none" />}{st.label}</span>}>
      <div className="overflow-hidden rounded-[12px] border border-line">
        <div className="flex items-center gap-2 border-b border-line bg-raised px-3 py-2">
          <Favicon site={card.url} />
          <span className="min-w-0 flex-1 truncate font-mono text-[12px] text-muted" title={card.url}>
            {card.url}
          </span>
          <OpenButton url={card.url} compact />
        </div>
        {shot ? (
          <Img src={shot} alt={`Screenshot of ${card.title || card.url}`} className="aspect-[16/10] w-full" imgClass="object-cover object-top" />
        ) : card.status === "running" ? (
          <div className="shimmer aspect-[16/7] w-full" aria-label="Loading page preview" />
        ) : null}
      </div>
      {card.title && <p className="mt-3 text-[15px] font-medium text-ink">{card.title}</p>}
      {card.steps?.length > 0 && (
        <ol className="mt-3 space-y-1.5">
          {card.steps.map((s, i) => (
            <li key={i} className="flex items-start gap-2.5 text-[13.5px]">
              <span className={cx("mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full", s.ok ? "bg-raised text-ink" : "bg-danger/10 text-danger")}>
                {s.ok ? <CheckIcon size={12} aria-label="done" /> : <X size={12} aria-label="failed" />}
              </span>
              <span className="min-w-0">
                <span className="font-medium text-ink">{s.action}</span>
                {s.detail && <span className="text-muted"> — {s.detail}</span>}
              </span>
            </li>
          ))}
        </ol>
      )}
      {card.summary && <p className="mt-3 rounded-[12px] bg-raised p-3 text-[14px] leading-[22px] text-ink">{card.summary}</p>}
    </Shell>
  );
}

/** Render any card. `large` is the Ambient "Now showing" presentation. */
export function ResultCard({ card, large = false }: { card: Card; large?: boolean }) {
  switch (card.kind) {
    case "entity":
      return <EntityCard card={card} large={large} />;
    case "web":
      return <WebCard card={card} />;
    case "page":
      return <PageCard card={card} />;
    case "image":
      return <ImageCard card={card} large={large} />;
    case "images":
      return <ImagesCard card={card} />;
    case "weather":
      return <WeatherCard card={card} large={large} />;
    case "news":
      return <NewsCard card={card} />;
    case "video":
      return <VideoCard card={card} />;
    case "definition":
      return <DefinitionCard card={card} />;
    case "conversion":
      return <ConversionCard card={card} large={large} />;
    case "action":
      return <ActionChip card={card} />;
    case "code_run":
      return <CodeRunCard card={card} />;
    case "browser":
      return <BrowserCard card={card} />;
    case "memory_overview":
      return <MemoryOverviewCard card={card} />;
    case "video_summary":
      return <VideoSummaryCard card={card} />;
    default:
      return null;
  }
}
