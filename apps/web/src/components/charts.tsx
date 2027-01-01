/** Tiny token-styled SVG charts. One series, one reference line, never a second axis (§7.5). */
import { useEffect, useId, useRef } from "react";
import type { LevelRef } from "../core/levels";

export function Sparkline({
  points,
  threshold,
  width = 320,
  height = 72,
  label,
}: {
  points: { ts: string; ms: number }[];
  threshold: number;
  width?: number;
  height?: number;
  label: string;
}) {
  const gid = useId().replace(/:/g, "");
  if (points.length < 2) {
    return (
      <div className="flex h-[72px] items-center text-caption text-muted" role="img" aria-label={`${label}: not enough data yet`}>
        Not enough data yet
      </div>
    );
  }
  const pad = 4;
  const max = Math.max(threshold * 1.25, ...points.map((p) => p.ms));
  const x = (i: number) => pad + (i / (points.length - 1)) * (width - pad * 2);
  const y = (v: number) => height - pad - (v / max) * (height - pad * 2);
  const pts = points.map((p, i) => [x(i), y(p.ms)] as const);
  let d = `M${pts[0]![0].toFixed(1)},${pts[0]![1].toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] ?? pts[i]!;
    const p1 = pts[i]!;
    const p2 = pts[i + 1]!;
    const p3 = pts[i + 2] ?? p2;
    const c1x = p1[0] + (p2[0] - p0[0]) / 6;
    const c1y = Math.min(height - pad, p1[1] + (p2[1] - p0[1]) / 6);
    const c2x = p2[0] - (p3[0] - p1[0]) / 6;
    const c2y = Math.min(height - pad, p2[1] - (p3[1] - p1[1]) / 6);
    d += ` C${c1x.toFixed(1)},${c1y.toFixed(1)} ${c2x.toFixed(1)},${c2y.toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  const area = `${d} L${x(points.length - 1).toFixed(1)},${height - pad} L${x(0).toFixed(1)},${height - pad} Z`;
  const over = points.filter((p) => p.ms > threshold).length;
  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="h-[72px] w-full"
      preserveAspectRatio="none"
      role="img"
      aria-label={`${label}: ${points.length} points, ${over} above the ${threshold} ms threshold`}
    >
      <defs>
        <linearGradient id={gid} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0%" stopColor="var(--color-accent)" stopOpacity="0.18" />
          <stop offset="100%" stopColor="var(--color-accent)" stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={area} fill={`url(#${gid})`} />
      <line
        x1={pad}
        x2={width - pad}
        y1={y(threshold)}
        y2={y(threshold)}
        stroke="var(--color-dim)"
        strokeDasharray="3 4"
        strokeWidth="1"
        vectorEffect="non-scaling-stroke"
      />
      <path d={d} fill="none" stroke="var(--color-accent)" strokeWidth="2" vectorEffect="non-scaling-stroke" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}

/** Horizontal bar: baseline at zero, 4 px rounded data-end, direct label. */
export function HBar({ label, value, max = 1, display }: { label: string; value: number; max?: number; display: string }) {
  const pct = Math.max(0, Math.min(1, max ? value / max : 0)) * 100;
  return (
    <div className="py-1.5">
      <div className="mb-1 flex justify-between gap-2 text-caption">
        <span className="truncate text-muted">{label}</span>
        <span className="tnum text-ink">{display}</span>
      </div>
      <div className="h-2 w-full rounded-full bg-raised" role="meter" aria-label={label} aria-valuenow={value} aria-valuemin={0} aria-valuemax={max}>
        <div className="h-2 rounded-full bg-ink/70" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

/** A small bar meter for one audio signal. Reads its ref in rAF; never re-renders. Input and output each get their own. */
export function LevelMeter({ level, label, color = "var(--color-accent)" }: { level: LevelRef; label: string; color?: string }) {
  const bars = useRef<(HTMLSpanElement | null)[]>([]);
  useEffect(() => {
    let raf = 0;
    const hist: number[] = new Array(12).fill(0);
    let frame = 0;
    const tick = () => {
      raf = requestAnimationFrame(tick);
      if (++frame % 3) return;
      hist.shift();
      hist.push(level.current);
      bars.current.forEach((b, i) => {
        if (b) b.style.transform = `scaleY(${Math.max(0.1, Math.min(1, hist[i] ?? 0))})`;
      });
    };
    tick();
    return () => cancelAnimationFrame(raf);
  }, [level]);
  return (
    <span className="inline-flex h-4 items-center gap-[2px]" role="img" aria-label={label}>
      {Array.from({ length: 12 }, (_, i) => (
        <span
          key={i}
          ref={(el) => {
            bars.current[i] = el;
          }}
          className="h-4 w-[2px] origin-center rounded-full"
          style={{ background: color, transform: "scaleY(0.1)" }}
        />
      ))}
    </span>
  );
}
