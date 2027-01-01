/** Host health (GET /v1/system/metrics): types plus pure formatting and threshold helpers for the 'This PC' panel. */

export interface HostProcess {
  name: string;
  cpuPct: number;
  memBytes: number;
  count: number;
}

export interface HostSample {
  ts: string;
  cpuPct: number | null;
  ramUsedBytes?: number | null;
  ramTotalBytes?: number | null;
  ramPct: number | null;
  diskPath?: string | null;
  diskUsedBytes?: number | null;
  diskTotalBytes?: number | null;
  diskPct: number | null;
  netUpBps: number | null;
  netDownBps: number | null;
  batteryPct: number | null;
  batteryPlugged?: boolean | null;
  uptimeS?: number | null;
  gpuUtilPct: number | null;
  gpuTempC?: number | null;
  gpuMemUsedMb?: number | null;
  gpuMemTotalMb?: number | null;
  topCpu?: HostProcess[];
  topMem?: HostProcess[];
  source?: string;
}

export interface HostMetrics {
  available: boolean;
  current: HostSample | null;
  history: HostSample[];
}

export type HostMetric = "cpu" | "ram" | "gpu" | "disk" | "battery";

export interface HostThresholds {
  cpu: number;
  ram: number;
  gpu: number;
  disk: number;
  /** battery warns at or below this percentage while unplugged */
  battery: number;
}

/** Mirrors the backend preference defaults (aria/preferences.py: hostCpuAlertPct, hostRamAlertPct, hostDiskAlertPct, batteryLowPct). */
export const DEFAULT_HOST_THRESHOLDS: HostThresholds = { cpu: 90, ram: 90, gpu: 90, disk: 95, battery: 15 };

/** Read thresholds from a preferences object, falling back per key when missing or out of range. */
export function thresholdsFromPrefs(prefs: Record<string, unknown> | null | undefined): HostThresholds {
  const pick = (key: string, fallback: number) => {
    const v = Number(prefs?.[key]);
    return Number.isFinite(v) && v >= 1 && v <= 100 ? v : fallback;
  };
  return {
    ...DEFAULT_HOST_THRESHOLDS,
    cpu: pick("hostCpuAlertPct", DEFAULT_HOST_THRESHOLDS.cpu),
    ram: pick("hostRamAlertPct", DEFAULT_HOST_THRESHOLDS.ram),
    disk: pick("hostDiskAlertPct", DEFAULT_HOST_THRESHOLDS.disk),
    battery: pick("batteryLowPct", DEFAULT_HOST_THRESHOLDS.battery),
  };
}

/** Warning colour only above a threshold: never for missing values, battery only when unplugged. */
export function isWarn(metric: HostMetric, value: number | null | undefined, t: HostThresholds = DEFAULT_HOST_THRESHOLDS, plugged?: boolean | null): boolean {
  if (value === null || value === undefined || !Number.isFinite(value)) return false;
  if (metric === "battery") return plugged === false && value <= t.battery;
  return value >= t[metric];
}

export function fmtPct(v: number | null | undefined): string {
  return v === null || v === undefined || !Number.isFinite(v) ? "—" : `${Math.round(v)}%`;
}

const UNITS = ["B", "KB", "MB", "GB", "TB"];

export function fmtBytes(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n) || n < 0) return "—";
  let i = 0;
  let v = n;
  while (v >= 1024 && i < UNITS.length - 1) {
    v /= 1024;
    i++;
  }
  const digits = i === 0 || v >= 10 ? 0 : 1;
  return `${v.toFixed(digits)} ${UNITS[i]}`;
}

/** Bytes per second → "1.2 MB/s"; null when the platform cannot measure the network. */
export function fmtRate(bps: number | null | undefined): string {
  if (bps === null || bps === undefined || !Number.isFinite(bps)) return "—";
  return `${fmtBytes(bps)}/s`;
}

export function fmtUptime(s: number | null | undefined): string {
  if (s === null || s === undefined || !Number.isFinite(s) || s < 0) return "—";
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

export function ramLabel(s: HostSample): string {
  if (s.ramPct === null) return "—";
  return s.ramTotalBytes ? `${fmtPct(s.ramPct)} of ${fmtBytes(s.ramTotalBytes)}` : fmtPct(s.ramPct);
}

export function batteryLabel(s: Pick<HostSample, "batteryPct" | "batteryPlugged">): string {
  if (s.batteryPct === null || s.batteryPct === undefined) return "No battery";
  return `${fmtPct(s.batteryPct)}${s.batteryPlugged ? " · charging" : s.batteryPlugged === false ? " · on battery" : ""}`;
}

export function gpuLabel(s: HostSample): string {
  if (s.gpuUtilPct === null || s.gpuUtilPct === undefined) return "—";
  return s.gpuTempC !== null && s.gpuTempC !== undefined ? `${fmtPct(s.gpuUtilPct)} · ${Math.round(s.gpuTempC)}°C` : fmtPct(s.gpuUtilPct);
}

/** "chrome.exe" → "chrome"; keeps the process grouping count readable ("chrome ×30"). */
export function processLabel(p: HostProcess): string {
  const base = p.name.replace(/\.(exe|bin|app)$/i, "");
  return p.count > 1 ? `${base} ×${p.count}` : base;
}

/** Points for the shared Sparkline primitive (which plots `ms`); gaps (null) are dropped. */
export function sparkPoints(history: HostSample[], key: keyof HostSample): { ts: string; ms: number }[] {
  const out: { ts: string; ms: number }[] = [];
  for (const h of history) {
    const v = h[key];
    if (typeof v === "number" && Number.isFinite(v)) out.push({ ts: h.ts, ms: v });
  }
  return out;
}

/** Combined up+down network throughput, for one network sparkline. */
export function netPoints(history: HostSample[]): { ts: string; ms: number }[] {
  const out: { ts: string; ms: number }[] = [];
  for (const h of history) {
    if (h.netUpBps === null && h.netDownBps === null) continue;
    out.push({ ts: h.ts, ms: (h.netUpBps ?? 0) + (h.netDownBps ?? 0) });
  }
  return out;
}

/** Whether the panel should render at all: hidden when the host cannot report metrics. */
export function hasHostMetrics(m: HostMetrics | null | undefined): m is HostMetrics & { current: HostSample } {
  return !!m && m.available && !!m.current;
}
