import { useEffect, useState } from "react";
import type { Trace } from "../contracts/rest";
import { api } from "../lib/api";
import { fmtMs } from "../lib/format";
import { Button, Empty, ErrorNote } from "./ui";

/** GET /v1/turns/{id}/trace as a simple span waterfall. */
export function TraceWaterfall({ turnId, onClose }: { turnId: string; onClose: () => void }) {
  const [trace, setTrace] = useState<Trace | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    setTrace(null);
    setErr(null);
    api
      .trace(turnId)
      .then((t) => alive && setTrace(t))
      .catch((e: Error) => alive && setErr(e.message));
    return () => {
      alive = false;
    };
  }, [turnId]);

  const spans = trace?.spans ?? [];
  const end = Math.max(1, ...spans.map((s) => s.startMs + s.durationMs));
  return (
    <div className="mt-3 rounded-card border border-line bg-bg p-3">
      <div className="mb-2 flex items-center justify-between">
        <span className="label-caps">Trace</span>
        <Button size="sm" variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>
      {err && <ErrorNote>Trace unavailable: {err}</ErrorNote>}
      {!err && !trace && <Empty>Loading trace…</Empty>}
      {trace && spans.length === 0 && <Empty>No spans recorded for this turn.</Empty>}
      <ol className="space-y-1.5">
        {spans.map((s, i) => (
          <li key={`${s.name}-${i}`} title={JSON.stringify(s.attrs)}>
            <div className="flex justify-between gap-2 text-[11px] leading-4">
              <span className="truncate font-mono text-ink">{s.name}</span>
              <span className="tnum shrink-0 text-muted">{fmtMs(s.durationMs)}</span>
            </div>
            <div className="relative mt-0.5 h-1.5 bg-raised">
              <div
                className="absolute h-1.5 rounded-r-[4px] bg-think"
                style={{ left: `${(s.startMs / end) * 100}%`, width: `${Math.max(0.6, (s.durationMs / end) * 100)}%` }}
              />
            </div>
          </li>
        ))}
      </ol>
      {spans.length > 0 && <p className="tnum mt-2 text-[11px] text-muted">Total {fmtMs(end)}</p>}
    </div>
  );
}
