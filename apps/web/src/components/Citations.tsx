import { useEffect, useRef, useState } from "react";
import { FileText, Globe } from "lucide-react";
import type { Source } from "../contracts/events";
import type { CardSource } from "../lib/cards";
import { cx } from "./ui";
import { faviconFor } from "../lib/cards";
import { siteOf } from "../lib/format";

const MAX_VISIBLE = 5;

function Fav({ uri }: { uri: string }) {
  const [ok, setOk] = useState(true);
  if (!/^https?:\/\//.test(uri)) return <FileText size={12} aria-hidden className="shrink-0 text-muted" />;
  return ok ? (
    <img src={faviconFor(uri)} alt="" width={14} height={14} className="h-3.5 w-3.5 shrink-0 rounded-[3px]" referrerPolicy="no-referrer" onError={() => setOk(false)} />
  ) : (
    <Globe size={12} aria-hidden className="shrink-0 text-muted" />
  );
}

const CHIP =
  "inline-flex h-7 max-w-[220px] items-center gap-1.5 rounded-full border pl-1 pr-2.5 text-[12.5px] transition-colors duration-150";

function Num({ n }: { n: number }) {
  return <span className="tnum inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-raised px-1 text-[11px] font-medium text-muted">{n}</span>;
}

/** Perplexity-style source chips (number + favicon + site). Links straight out. */
export function SourceChips({ sources }: { sources: CardSource[] }) {
  const [all, setAll] = useState(false);
  if (sources.length === 0) return null;
  const shown = all ? sources : sources.slice(0, MAX_VISIBLE);
  return (
    <ul className="mt-3 flex flex-wrap gap-1.5" aria-label="Sources">
      {shown.map((s, i) => (
        <li key={s.url}>
          <a href={s.url} target="_blank" rel="noreferrer noopener" title={s.title} className={cx(CHIP, "border-line bg-panel text-muted hover:border-focus/60 hover:text-ink")}>
            <Num n={i + 1} />
            <Fav uri={s.url} />
            <span className="truncate">{s.site || siteOf(s.url)}</span>
          </a>
        </li>
      ))}
      {!all && sources.length > MAX_VISIBLE && (
        <li>
          <button type="button" onClick={() => setAll(true)} className={cx(CHIP, "border-line px-2.5 text-muted hover:text-ink")}>
            +{sources.length - MAX_VISIBLE} more
          </button>
        </li>
      )}
    </ul>
  );
}

/** Citation chips under the answer. Clicking opens the source snippet + locator in a popover. */
export function Citations({ sources, grounded }: { sources: Source[]; grounded: boolean | null }) {
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(null);
    const onClick = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(null);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onClick);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onClick);
    };
  }, [open]);

  if (sources.length === 0) {
    // visibly absent when an answer is ungrounded
    return grounded === false ? <p className="mt-2 text-caption text-muted">No sources — answer not grounded in documents or memory.</p> : null;
  }
  const active = sources.find((s) => s.id === open);
  const shown = all ? sources : sources.slice(0, MAX_VISIBLE);
  return (
    <div ref={wrap} className="relative mt-3">
      <ul className="flex flex-wrap gap-1.5" aria-label="Sources">
        {shown.map((s, i) => {
          const web = /^https?:\/\//.test(s.uri);
          return (
            <li key={s.id}>
              <button
                type="button"
                aria-expanded={open === s.id}
                aria-controls={`cite-${s.id}`}
                title={s.title}
                onClick={() => setOpen((o) => (o === s.id ? null : s.id))}
                className={cx(CHIP, open === s.id ? "border-focus bg-raised text-ink" : "border-line bg-panel text-muted hover:border-focus/60 hover:text-ink")}
              >
                <Num n={i + 1} />
                <Fav uri={s.uri} />
                <span className="truncate">{web ? siteOf(s.uri) : s.title}</span>
                {s.locator && !web && <span className="shrink-0 text-dim">· {s.locator}</span>}
              </button>
            </li>
          );
        })}
        {!all && sources.length > MAX_VISIBLE && (
          <li>
            <button type="button" onClick={() => setAll(true)} className={cx(CHIP, "border-line px-2.5 text-muted hover:text-ink")}>
              +{sources.length - MAX_VISIBLE} more
            </button>
          </li>
        )}
      </ul>
      {active && (
        <div
          id={`cite-${active.id}`}
          role="dialog"
          aria-label={`Source: ${active.title}`}
          className="pop-enter absolute left-0 top-full z-20 mt-2 w-full max-w-[460px] rounded-[14px] border border-line bg-panel p-4 shadow-pop"
        >
          <p className="flex items-center gap-2 text-[12px] text-muted">
            <Fav uri={active.uri} />
            <span className="truncate">{/^https?:\/\//.test(active.uri) ? siteOf(active.uri) : active.locator}</span>
          </p>
          <p className="mt-1.5 text-[14px] font-semibold leading-[20px] text-ink">{active.title}</p>
          {active.snippet ? (
            <p className="mt-2 line-clamp-5 text-[13.5px] leading-[21px] text-ink/85">{active.snippet}</p>
          ) : (
            <p className="mt-2 text-[13px] text-muted">No preview for this source.</p>
          )}
          {/^https?:\/\//.test(active.uri) && (
            <a href={active.uri} target="_blank" rel="noreferrer noopener" className="mt-3 inline-block text-[13px] font-medium text-accent underline-offset-2 hover:underline">
              Open source ↗
            </a>
          )}
        </div>
      )}
    </div>
  );
}
