/** Settings → Diagnostics: where a spoken turn's time goes, stage by stage (GET /v1/voice/latency, p50 and p95
 * over the last N voice turns). Each row is one stage; the bar spans the segment that ends at that stage. */
import { useState } from "react";
import { fmtMs } from "../lib/format";
import { usePoll } from "../lib/hooks";
import { fetchLatency, STAGE_LABELS, type LatencyReport, type StageStat } from "../lib/voiceTrace";
import { Button, Empty, ErrorNote, cx } from "./ui";

const WINDOWS = [20, 100, 500];

function ms(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : fmtMs(v);
}

/** Rows with data, each with the bar's start (previous stage's p50 offset) and its p50/p95 segment. */
export function waterfallRows(report: LatencyReport | null): { stat: StageStat; start: number; end: number; slow: boolean }[] {
  if (!report) return [];
  const rows = report.stages.filter((s) => s.n > 0 && s.p50 !== null);
  const out: { stat: StageStat; start: number; end: number; slow: boolean }[] = [];
  let prev = 0;
  const segs = rows.map((s) => s.segP50 ?? 0);
  const worst = Math.max(0, ...segs);
  for (const s of rows) {
    const end = s.p50 ?? prev;
    out.push({ stat: s, start: Math.min(prev, end), end, slow: worst > 0 && (s.segP50 ?? 0) === worst });
    prev = end;
  }
  return out;
}

export function LatencyWaterfall({ className }: { className?: string }) {
  const [n, setN] = useState(100);
  const poll = usePoll(() => fetchLatency(n), 15_000, [n]);
  const rows = waterfallRows(poll.data);
  const span = Math.max(1, ...rows.map((r) => Math.max(r.end, r.stat.p95 ?? 0)));
  const total = poll.data?.total;

  return (
    <div className={cx("rounded-card border border-line bg-bg p-3", className)}>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <span className="label-caps">Voice latency by stage</span>
        <div className="flex items-center gap-1" role="group" aria-label="Turns to include">
          {WINDOWS.map((w) => (
            <Button key={w} size="sm" variant={w === n ? "subtle" : "ghost"} onClick={() => setN(w)} aria-pressed={w === n}>
              Last {w}
            </Button>
          ))}
        </div>
      </div>
      {poll.error && <ErrorNote>Latency trace unavailable: {poll.error}</ErrorNote>}
      {!poll.error && !poll.data && <Empty>Loading…</Empty>}
      {poll.data && rows.length === 0 && <Empty>No voice turns traced yet. Talk to AYRA and the stages show up here.</Empty>}
      {rows.length > 0 && (
        <>
          <ol className="space-y-1.5">
            {rows.map(({ stat, start, end, slow }) => (
              <li key={stat.stage} title={`${stat.n} turns · reached at p50 ${ms(stat.p50)}, p95 ${ms(stat.p95)}`}>
                <div className="flex justify-between gap-2 text-[11px] leading-4">
                  <span className={cx("truncate", slow ? "text-attention" : "text-ink")}>{STAGE_LABELS[stat.stage]}</span>
                  <span className="tnum shrink-0 text-muted">
                    {stat.segP50 === null ? "start" : `+${ms(stat.segP50)}`}
                    <span className="text-dim"> · p95 {stat.segP95 === null ? "—" : `+${ms(stat.segP95)}`}</span>
                  </span>
                </div>
                <div className="relative mt-0.5 h-1.5 bg-raised" aria-hidden>
                  {stat.p95 !== null && (
                    <div className="absolute h-1.5 bg-think/25" style={{ left: `${(start / span) * 100}%`, width: `${Math.max(0.6, ((stat.p95 - start) / span) * 100)}%` }} />
                  )}
                  <div
                    className={cx("absolute h-1.5 rounded-r-[4px]", slow ? "bg-attention" : "bg-think")}
                    style={{ left: `${(start / span) * 100}%`, width: `${Math.max(0.6, ((end - start) / span) * 100)}%` }}
                  />
                </div>
              </li>
            ))}
          </ol>
          <p className="tnum mt-2 text-[11px] text-muted">
            {poll.data!.turns} turns · you stop talking → AYRA audible: p50 {ms(total?.p50)}, p95 {ms(total?.p95)}
          </p>
        </>
      )}
    </div>
  );
}
