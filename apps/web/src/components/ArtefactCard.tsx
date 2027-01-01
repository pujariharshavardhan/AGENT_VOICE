import { useState } from "react";
import { BarChart3, Table2 } from "lucide-react";
import type { ArtefactChart } from "../contracts/rest";
import { toBarModel, type BarModel } from "../lib/artefact";
import { Empty, cx } from "./ui";

/**
 * Horizontal bar chart (§7.5): baseline at zero, 4 px rounded data-ends, direct labels,
 * one series in one hue (a ranking — colour would only repeat the label), no second axis.
 */
export function BarChart({ model }: { model: BarModel }) {
  return (
    <figure className="m-0">
      <ol className="space-y-2" aria-label={`${model.title || "Chart"}: ${model.categoryLabel} by ${model.valueLabel}`}>
        {model.rows.map((r, i) => {
          const pct = model.max ? (r.value / model.max) * 100 : 0;
          return (
            <li key={`${r.key}-${i}`} className="group grid grid-cols-[minmax(0,1fr)_auto] items-baseline gap-x-3" title={`${r.key}: ${r.value.toLocaleString()}`}>
              <span className="truncate text-body text-ink" title={r.key}>
                {r.key}
              </span>
              <span className="tnum text-caption text-muted">
                <span className="text-ink">{r.value.toLocaleString()}</span>
                {r.share !== null && <> · {(r.share * 100).toFixed(r.share < 0.1 ? 1 : 0)}%</>}
              </span>
              <span className="col-span-2 mt-1 block h-2.5 rounded-full bg-raised" aria-hidden>
                <span className={cx("block h-2.5 rounded-full transition-colors duration-150", i === 0 ? "bg-accent" : "bg-ink/70 group-hover:bg-accent")} style={{ width: `${Math.max(pct, r.value > 0 ? 0.8 : 0)}%` }} />
              </span>
            </li>
          );
        })}
      </ol>
      <figcaption className="mt-2 text-[11px] text-muted">
        {model.valueLabel}
        {model.categoryLabel && <> per {model.categoryLabel}</>} · bars start at zero
      </figcaption>
    </figure>
  );
}

export function DataTable({ rows, max = 50 }: { rows: Record<string, unknown>[]; max?: number }) {
  if (!rows.length) return <Empty>No data table attached.</Empty>;
  const cols = Object.keys(rows[0] ?? {});
  return (
    <div className="scroll-thin max-h-72 overflow-auto">
      <table className="w-full text-left text-caption">
        <thead className="sticky top-0 bg-panel">
          <tr>
            {cols.map((c) => (
              <th key={c} scope="col" className="py-1.5 pr-3 font-medium text-muted">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.slice(0, max).map((r, i) => (
            <tr key={i}>
              {cols.map((c) => {
                const v = r[c];
                const num = typeof v === "number";
                return (
                  <td key={c} className={cx("py-1.5 pr-3", num ? "tnum text-right text-ink" : "text-ink")}>
                    {num ? (v as number).toLocaleString() : typeof v === "string" ? v : JSON.stringify(v)}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > max && <p className="pt-1 text-[11px] text-muted">Showing {max} of {rows.length} rows.</p>}
    </div>
  );
}

/** Chart with a "data table" toggle — the data always travels with the picture. */
export function ChartWithTable({
  title,
  chart,
  table,
  compact = false,
}: {
  title: string;
  chart: ArtefactChart | null;
  table: Record<string, unknown>[];
  compact?: boolean;
}) {
  const model = toBarModel(chart, table, title);
  const [view, setView] = useState<"chart" | "table">(model ? "chart" : "table");
  return (
    <div>
      <div className="mb-3 flex items-center justify-between gap-3">
        <p className={cx("min-w-0 truncate font-semibold text-ink", compact ? "text-body" : "text-transcript")}>{model?.title || title}</p>
        <div role="group" aria-label="View" className="flex shrink-0 rounded-control border border-line p-0.5">
          {model && (
            <button
              type="button"
              aria-pressed={view === "chart"}
              onClick={() => setView("chart")}
              className={cx("inline-flex h-8 items-center gap-1 rounded-[4px] px-2 text-caption", view === "chart" ? "bg-raised text-ink" : "text-muted hover:text-ink")}
            >
              <BarChart3 size={13} aria-hidden /> Chart
            </button>
          )}
          <button
            type="button"
            aria-pressed={view === "table"}
            onClick={() => setView("table")}
            className={cx("inline-flex h-8 items-center gap-1 rounded-[4px] px-2 text-caption", view === "table" ? "bg-raised text-ink" : "text-muted hover:text-ink")}
          >
            <Table2 size={13} aria-hidden /> Data
          </button>
        </div>
      </div>
      {view === "chart" && model ? <BarChart model={model} /> : <DataTable rows={table.length ? table : (model?.rows.map((r) => ({ [model.categoryLabel || "key"]: r.key, [model.valueLabel]: r.value, share: r.share })) ?? [])} />}
    </div>
  );
}

export function ArtefactCard({ title, chart, table, taskId }: { title: string; chart: ArtefactChart | null; table: Record<string, unknown>[]; taskId: string | null }) {
  return (
    <section aria-label={`Artefact: ${title}`} className="enter rounded-card border border-line bg-panel p-4">
      <p className="label-caps mb-2">Artefact{taskId && <span className="font-mono normal-case tracking-normal"> · task {taskId.slice(0, 10)}</span>}</p>
      <ChartWithTable title={title} chart={chart} table={table} />
    </section>
  );
}
