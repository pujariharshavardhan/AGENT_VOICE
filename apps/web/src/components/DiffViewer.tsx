import { useState } from "react";
import { ChevronDown, FileDiff as FileDiffIcon } from "lucide-react";
import { diffStat, type DiffView, type FileDiff } from "../lib/diff";
import { cx } from "./ui";

const MAX_LINES_COLLAPSED = 80;

function Stat({ added, removed }: { added: number; removed: number }) {
  return (
    <span className="tnum shrink-0 font-mono text-[11.5px]" aria-label={`${added} lines added, ${removed} removed`}>
      <span className="text-accent-alt">+{added}</span> <span className="text-danger">−{removed}</span>
    </span>
  );
}

function FileBlock({ f, defaultOpen }: { f: FileDiff; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const [all, setAll] = useState(false);
  const total = f.hunks.reduce((s, h) => s + h.lines.length + 1, 0);
  let budget = all ? Infinity : MAX_LINES_COLLAPSED;

  return (
    <div className="overflow-hidden rounded-[12px] border border-line bg-raised">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex w-full min-w-0 items-center gap-2 border-b border-line px-3 py-1.5 text-left"
      >
        <FileDiffIcon size={13} aria-hidden className="shrink-0 text-muted" />
        <span className="min-w-0 flex-1 truncate font-mono text-[12px] text-ink" title={f.file}>
          {f.file}
        </span>
        <Stat added={f.added} removed={f.removed} />
        <ChevronDown size={12} aria-hidden className={cx("shrink-0 text-muted transition-transform duration-200", open && "rotate-180")} />
      </button>
      {open && (
        <div className="scroll-thin max-h-72 overflow-auto font-mono text-[12px] leading-[18px]">
          {f.hunks.map((h, hi) => {
            if (budget <= 0) return null;
            budget -= 1;
            const shown = h.lines.slice(0, Math.max(0, budget));
            budget -= shown.length;
            return (
              <div key={hi}>
                <p className="bg-bg/60 px-3 py-0.5 text-[11px] text-muted">{h.header}</p>
                {shown.map((l, li) => (
                  <div
                    key={li}
                    className={cx(
                      "flex min-w-max whitespace-pre",
                      l.kind === "add" && "bg-accent-alt/10 text-ink",
                      l.kind === "del" && "bg-danger/10 text-ink/85",
                      l.kind === "ctx" && "text-ink/70",
                      l.kind === "note" && "italic text-muted",
                    )}
                  >
                    <span className="tnum w-9 shrink-0 select-none pr-1 text-right text-muted/70">
                      {l.kind === "add" ? "" : (l.oldNo ?? "")}
                    </span>
                    <span className="tnum w-9 shrink-0 select-none pr-1 text-right text-muted/70">
                      {l.kind === "del" ? "" : (l.newNo ?? "")}
                    </span>
                    <span
                      aria-hidden
                      className={cx(
                        "w-4 shrink-0 select-none text-center",
                        l.kind === "add" ? "text-accent-alt" : l.kind === "del" ? "text-danger" : "text-muted",
                      )}
                    >
                      {l.kind === "add" ? "+" : l.kind === "del" ? "−" : " "}
                    </span>
                    <span className="pr-3">{l.text || " "}</span>
                  </div>
                ))}
              </div>
            );
          })}
          {!all && total > MAX_LINES_COLLAPSED && (
            <button
              type="button"
              onClick={() => setAll(true)}
              className="w-full border-t border-line px-3 py-1.5 text-left font-sans text-[12px] text-muted hover:text-ink"
            >
              Show all {total} lines
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** Compact per-file diff: file name, +/− counts, numbered hunks. Long diffs collapse after 80 lines. */
export function DiffViewer({ view, className }: { view: DiffView; className?: string }) {
  return (
    <div className={cx("grid gap-2", className)}>
      {view.files.length > 1 && (
        <p className="flex items-center gap-2 text-[12px] text-muted">
          {view.files.length} files · <span className="font-mono">{diffStat(view.added, view.removed)}</span>
        </p>
      )}
      {view.files.map((f, i) => (
        <FileBlock key={`${f.file}-${i}`} f={f} defaultOpen={view.files.length <= 3} />
      ))}
      {view.truncated && <p className="text-[12px] text-muted">The diff is long; only the first part is shown.</p>}
      {view.warning && <p className="text-[12.5px] text-attention">{view.warning}</p>}
      {view.error && (
        <p className="rounded-[10px] bg-danger/10 px-3 py-2 text-[12.5px] text-danger">Preview unavailable: {view.error}</p>
      )}
    </div>
  );
}
