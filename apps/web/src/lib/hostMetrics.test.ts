import { describe, expect, it } from "vitest";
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
  type HostSample,
} from "./hostMetrics";

const GB = 1024 ** 3;
const sample = (over: Partial<HostSample> = {}): HostSample => ({
  ts: "2026-12-14T10:00:00Z",
  cpuPct: 23.4,
  ramPct: 61,
  ramTotalBytes: 16 * GB,
  diskPct: 72,
  netUpBps: null,
  netDownBps: null,
  batteryPct: 80,
  batteryPlugged: true,
  gpuUtilPct: null,
  ...over,
});

describe("formatting", () => {
  it("formats percentages, bytes, rates and uptime", () => {
    expect(fmtPct(23.4)).toBe("23%");
    expect(fmtPct(null)).toBe("—");
    expect(fmtBytes(16 * GB)).toBe("16 GB");
    expect(fmtBytes(1.5 * 1024 * 1024)).toBe("1.5 MB");
    expect(fmtBytes(512)).toBe("512 B");
    expect(fmtBytes(undefined)).toBe("—");
    expect(fmtRate(2048)).toBe("2.0 KB/s");
    expect(fmtRate(null)).toBe("—");
    expect(fmtUptime(90)).toBe("1m");
    expect(fmtUptime(3 * 3600 + 120)).toBe("3h 2m");
    expect(fmtUptime(2 * 86400 + 5 * 3600)).toBe("2d 5h");
  });

  it("labels RAM, battery, GPU and processes", () => {
    expect(ramLabel(sample())).toBe("61% of 16 GB");
    expect(batteryLabel(sample())).toBe("80% · charging");
    expect(batteryLabel(sample({ batteryPlugged: false }))).toBe("80% · on battery");
    expect(batteryLabel(sample({ batteryPct: null }))).toBe("No battery");
    expect(gpuLabel(sample())).toBe("—");
    expect(gpuLabel(sample({ gpuUtilPct: 41, gpuTempC: 63.2 }))).toBe("41% · 63°C");
    expect(processLabel({ name: "chrome.exe", cpuPct: 3, memBytes: GB, count: 30 })).toBe("chrome ×30");
    expect(processLabel({ name: "Code.exe", cpuPct: 3, memBytes: GB, count: 1 })).toBe("Code");
  });
});

describe("thresholds", () => {
  it("warns only at or above the threshold, never on missing data", () => {
    expect(isWarn("cpu", 89)).toBe(false);
    expect(isWarn("cpu", 90)).toBe(true);
    expect(isWarn("ram", null)).toBe(false);
    expect(isWarn("disk", 96)).toBe(true);
  });

  it("battery warns only when low and unplugged", () => {
    expect(isWarn("battery", 15, DEFAULT_HOST_THRESHOLDS, true)).toBe(false);
    expect(isWarn("battery", 15, DEFAULT_HOST_THRESHOLDS, false)).toBe(true);
    expect(isWarn("battery", 50, DEFAULT_HOST_THRESHOLDS, false)).toBe(false);
  });

  it("reads thresholds from prefs with per-key defaults", () => {
    expect(thresholdsFromPrefs(undefined)).toEqual(DEFAULT_HOST_THRESHOLDS);
    const t = thresholdsFromPrefs({ hostCpuAlertPct: 75, hostRamAlertPct: "junk", batteryLowPct: 500, hostDiskAlertPct: 80 });
    expect(t.cpu).toBe(75);
    expect(t.ram).toBe(90);
    expect(t.battery).toBe(15);
    expect(t.disk).toBe(80);
  });
});

describe("series", () => {
  it("builds sparkline points and skips gaps", () => {
    const h = [sample({ cpuPct: 10 }), sample({ cpuPct: null }), sample({ cpuPct: 30 })];
    expect(sparkPoints(h, "cpuPct").map((p) => p.ms)).toEqual([10, 30]);
    const n = [sample(), sample({ netUpBps: 100, netDownBps: 400 }), sample({ netUpBps: 50, netDownBps: null })];
    expect(netPoints(n).map((p) => p.ms)).toEqual([500, 50]);
  });

  it("hides the panel when metrics are unavailable", () => {
    expect(hasHostMetrics(null)).toBe(false);
    expect(hasHostMetrics({ available: false, current: null, history: [] })).toBe(false);
    expect(hasHostMetrics({ available: true, current: sample(), history: [] })).toBe(true);
  });
});
