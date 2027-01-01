/** 'This PC' — live host health on the Command Deck: CPU, RAM, GPU and disk meters, CPU and network sparklines,
 * and the apps using the most memory. Hidden entirely when the core cannot read host metrics. */
import { api } from "../lib/api";
import { usePoll, type Poll } from "../lib/hooks";
import {
  DEFAULT_HOST_THRESHOLDS,
  batteryLabel,
  fmtBytes,
  fmtPct,
  fmtRate,
  fmtUptime,
  gpuLabel,
  hasHostMetrics,
  isWarn,
  netPoints,
  processLabel,
  ramLabel,
  sparkPoints,
  thresholdsFromPrefs,
  type HostMetric,
  type HostMetrics,
  type HostThresholds,
} from "../lib/hostMetrics";
import { HBar, Sparkline } from "./charts";
import { Panel, cx } from "./ui";

export async function fetchHostMetrics(): Promise<HostMetrics> {
  return (await api.systemMetrics()) as HostMetrics;   // shared request helper: same base URL and ApiError handling
}

/** Poll host metrics (default every 2 s; paused while the tab is hidden by usePoll). */
export function useHostMetrics(intervalMs = 2000): Poll<HostMetrics> {
  return usePoll(fetchHostMetrics, intervalMs);
}

/** User alert thresholds from preferences (fetched once), with defaults for any missing key. */
export function useHostThresholds(): HostThresholds {
  const prefs = usePoll(() => api.preferences(), 0);
  return prefs.data ? thresholdsFromPrefs(prefs.data as unknown as Record<string, unknown>) : DEFAULT_HOST_THRESHOLDS;
}

function Meter({
  label,
  metric,
  value,
  display,
  thresholds,
}: {
  label: string;
  metric: HostMetric;
  value: number | null | undefined;
  display: string;
  thresholds: HostThresholds;
}) {
  const warn = isWarn(metric, value, thresholds);
  const pct = value === null || value === undefined ? 0 : Math.max(0, Math.min(100, value));
  return (
    <div className="min-w-0 py-1.5">
      <div className="mb-1 flex justify-between gap-2 text-caption">
        <span className="truncate text-muted">{label}</span>
        <span className={cx("tnum", warn ? "text-attention" : "text-ink")}>{display}</span>
      </div>
      <div
        className="h-2 w-full rounded-full bg-raised"
        role="meter"
        aria-label={label}
        aria-valuenow={value ?? undefined}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuetext={display}
      >
        <div
          className={cx("h-2 rounded-full transition-[width] duration-300 motion-reduce:transition-none", warn ? "bg-attention" : "bg-ink/70")}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

export function HostMetricsPanel({ className }: { className?: string }) {
  const poll = useHostMetrics(2000);
  const t = useHostThresholds();
  const m = poll.data;
  if (!hasHostMetrics(m)) return null;
  const c = m.current;
  const cpuPts = sparkPoints(m.history, "cpuPct");
  const net = netPoints(m.history);
  const netPeak = net.reduce((mx, p) => Math.max(mx, p.ms), 0);
  const topMem = (c.topMem ?? []).slice(0, 3);
  const memMax = topMem[0]?.memBytes ?? 1;
  const batteryWarn = isWarn("battery", c.batteryPct, t, c.batteryPlugged);
  const meta = [c.uptimeS != null ? `up ${fmtUptime(c.uptimeS)}` : null, c.batteryPct != null ? batteryLabel(c) : null]
    .filter(Boolean)
    .join(" · ");

  return (
    <Panel id="thispc" title="This PC" meta={<span className={cx("tnum", batteryWarn && "text-attention")}>{meta || "live"}</span>} className={className}>
      <div className="grid grid-cols-1 gap-x-6 sm:grid-cols-2 xl:grid-cols-4">
        <Meter label="CPU" metric="cpu" value={c.cpuPct} display={fmtPct(c.cpuPct)} thresholds={t} />
        <Meter label="Memory" metric="ram" value={c.ramPct} display={ramLabel(c)} thresholds={t} />
        <Meter label="GPU" metric="gpu" value={c.gpuUtilPct} display={gpuLabel(c)} thresholds={t} />
        <Meter
          label={`Disk ${(c.diskPath ?? "").replace(/[\\/]+$/, "")}`.trim()}
          metric="disk"
          value={c.diskPct}
          display={c.diskTotalBytes ? `${fmtPct(c.diskPct)} of ${fmtBytes(c.diskTotalBytes)}` : fmtPct(c.diskPct)}
          thresholds={t}
        />
      </div>
      <div className="mt-3 grid grid-cols-1 gap-4 md:grid-cols-2">
        <div className="min-w-0">
          <p className="mb-1 flex justify-between text-caption text-muted">
            <span>CPU · last {Math.round((m.history.length * 2) / 60) || 1} min</span>
            <span className="tnum">{fmtPct(c.cpuPct)}</span>
          </p>
          <Sparkline points={cpuPts} threshold={t.cpu} label="CPU usage" />
        </div>
        <div className="min-w-0">
          <p className="mb-1 flex justify-between text-caption text-muted">
            <span>Network</span>
            <span className="tnum">
              ↑ {fmtRate(c.netUpBps)} · ↓ {fmtRate(c.netDownBps)}
            </span>
          </p>
          {net.length >= 2 ? (
            <Sparkline points={net} threshold={Math.max(1, netPeak)} label="Network throughput" />
          ) : (
            <p className="flex h-[72px] items-center text-caption text-muted">Network rate needs psutil on the core.</p>
          )}
        </div>
      </div>
      {topMem.length > 0 && (
        <div className="mt-3">
          <p className="label-caps mb-1">Most memory</p>
          {topMem.map((p) => (
            <HBar key={p.name} label={processLabel(p)} value={p.memBytes} max={memMax} display={fmtBytes(p.memBytes)} />
          ))}
        </div>
      )}
    </Panel>
  );
}
