import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { AlertTriangle, CheckCircle2, ExternalLink, HelpCircle } from "lucide-react";
import { prepareReport, readResearchResult, sourceStatus, type ResearchSource } from "../lib/citations";
import { siteOf } from "../lib/format";
import { Markdown } from "./Markdown";
import { Badge, cx, type Tone } from "./ui";

const FOOTNOTE_LABEL = /^[¹²³⁰-⁹]+$/;
const FROM_SUP: Record<string, string> = { "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9" };

const STATUS: Record<ReturnType<typeof sourceStatus>, { tone: Tone; label: string; title: string }> = {
  verified: { tone: "ok", label: "verified", title: "Every quote from this source was found word-for-word on the page" },
  partial: { tone: "warn", label: "partly verified", title: "Some quotes from this source could not be found on the page" },
  unverified: { tone: "danger", label: "unverified", title: "Quotes from this source could not be matched to the page text" },
  none: { tone: "muted", label: "consulted", title: "Read during research; no quoted evidence" },
};

function confidenceTone(label: string | null): Tone {
  return label === "high" ? "ok" : label === "medium" ? "warn" : label === "low" ? "danger" : "muted";
}

function SourceRow({ s, active }: { s: ResearchSource; active: boolean }) {
  const st = STATUS[sourceStatus(s)];
  const Icon = st.tone === "ok" ? CheckCircle2 : st.tone === "muted" ? HelpCircle : AlertTriangle;
  return (
    <li
      data-source={s.n}
      className={cx(
        "flex items-start gap-2.5 rounded-[10px] border px-3 py-2 transition-colors duration-300",
        active ? "border-focus bg-raised" : "border-line bg-panel",
      )}
    >
      <span className="tnum mt-[1px] inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-full bg-raised px-1 text-[11px] font-medium text-muted">{s.n}</span>
      <div className="min-w-0 flex-1">
        <a
          href={s.url}
          target="_blank"
          rel="noreferrer noopener"
          className="group inline-flex max-w-full items-center gap-1 text-[13.5px] font-medium leading-5 text-ink hover:text-accent"
          title={s.url}
        >
          <span className="truncate">{s.title}</span>
          <ExternalLink size={12} aria-hidden className="shrink-0 opacity-60 group-hover:opacity-100" />
        </a>
        <p className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[12px] text-muted">
          <span className="truncate">{siteOf(s.url)}</span>
          <span title={st.title}>
            <Badge tone={st.tone}>
              <Icon size={11} aria-hidden />
              {st.label}
            </Badge>
          </span>
          {(s.findings ?? 0) > 0 && (
            <span>
              {s.findings} finding{s.findings === 1 ? "" : "s"}
            </span>
          )}
          {s.cited === false && <span className="text-dim">· not cited</span>}
        </p>
      </div>
    </li>
  );
}

/** A research_web task result: the cited report (clickable [n] footnotes jump to the source), evidence stats and
 * the numbered source list with verified / unverified badges. Renders nothing for non-research results. */
export function ResearchReport({ result, className }: { result: unknown; className?: string }) {
  const res = useMemo(() => readResearchResult(result), [result]);
  const prep = useMemo(() => (res ? prepareReport(res) : null), [res]);
  const [active, setActive] = useState<number | null>(null);
  const [showUncited, setShowUncited] = useState(false);
  const listRef = useRef<HTMLOListElement>(null);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const focusSource = useCallback((n: number) => {
    setActive(n);
    const el = listRef.current?.querySelector<HTMLElement>(`[data-source="${n}"]`);
    el?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setActive(null), 2200);
  }, []);

  // Footnote links are ordinary Markdown links (to the source URL). A plain click jumps to the source list instead
  // of leaving the page; modifier clicks (new tab) keep the browser's behaviour.
  const onClick = useCallback(
    (e: MouseEvent<HTMLDivElement>) => {
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const a = (e.target as HTMLElement).closest("a");
      const label = a?.textContent?.trim() ?? "";
      if (!a || !FOOTNOTE_LABEL.test(label)) return;
      const n = Number(label.replace(/./g, (c) => FROM_SUP[c] ?? c));
      if (!Number.isFinite(n)) return;
      e.preventDefault();
      focusSource(n);
    },
    [focusSource],
  );

  if (!res || !prep) return null;
  const conf = res.confidence;

  return (
    <section className={cx("research-report", className)} aria-label="Research report">
      <div className="mb-3 flex flex-wrap items-center gap-1.5 text-[12px] text-muted">
        <Badge tone="accent">
          {prep.sources.length} source{prep.sources.length === 1 ? "" : "s"}
        </Badge>
        <Badge>
          {res.findings_count} finding{res.findings_count === 1 ? "" : "s"}
        </Badge>
        {res.unverified_count > 0 && (
          <span title="Quotes that could not be found word-for-word on the source page">
            <Badge tone="warn">{res.unverified_count} unverified</Badge>
          </span>
        )}
        {conf !== null && (
          <Badge tone={confidenceTone(res.confidence_label)}>
            confidence {res.confidence_label ?? ""} · {Math.round(conf * 100)}%
          </Badge>
        )}
      </div>

      <div onClick={onClick} className="[&_a[href]]:no-underline">
        <Markdown text={prep.linked} />
      </div>

      {res.uncited_sentences.length > 0 && (
        <div className="mt-3 rounded-[10px] border border-attention/40 px-3 py-2 text-[12.5px] text-muted">
          <button type="button" onClick={() => setShowUncited((v) => !v)} className="flex items-center gap-1.5 text-attention hover:underline" aria-expanded={showUncited}>
            <AlertTriangle size={12} aria-hidden />
            {res.uncited_sentences.length} sentence{res.uncited_sentences.length === 1 ? "" : "s"} without a citation
          </button>
          {showUncited && (
            <ul className="mt-1.5 list-disc space-y-1 pl-5">
              {res.uncited_sentences.map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {prep.sources.length > 0 && (
        <>
          <h3 className="mb-2 mt-5 text-[13px] font-semibold uppercase tracking-wide text-muted">Sources</h3>
          <ol ref={listRef} className="space-y-1.5" aria-label="Sources">
            {prep.sources.map((s) => (
              <SourceRow key={`${s.n}-${s.url}`} s={s} active={active === s.n} />
            ))}
          </ol>
        </>
      )}
    </section>
  );
}

export default ResearchReport;
