/**
 * VoiceHalo — the light around the orb on the voice stage. It makes the conversation legible at a glance:
 *   listening → a living waveform ring that follows YOUR voice, with a sonar ripple each time you start a phrase
 *   speaking  → the same ring driven by AYRA's voice
 *   thinking  → a comet of light orbiting the ball
 *   acting    → one orbiting spark per running tool
 *   attention → a slow amber pulse
 * Canvas 2D, additive blending, levels read from refs in rAF (no React re-renders). Static under reduced motion.
 */
import { useEffect, useRef } from "react";
import type { AgentState } from "../contracts/events";
import { inputLevel, outputLevel, toolCount } from "../core/levels";
import { lookFor } from "../core/orbLooks";

type RGB = [number, number, number];
const hex = (h: string): RGB => {
  const n = parseInt(h.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
};
const mixC = (a: RGB, b: RGB, k: number): RGB => [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k];
const rgba = (c: RGB, a: number) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a)).toFixed(3)})`;

/** `ball`: the ball's radius as a fraction of the canvas half-size. */
export function VoiceHalo({ state, ball = 0.56 }: { state: AgentState; ball?: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    const cv = ref.current;
    const ctx = cv?.getContext("2d");
    if (!cv || !ctx) return;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    let w = 0, h = 0;
    const resize = () => {
      w = Math.max(1, Math.round(cv.clientWidth * dpr));
      h = Math.max(1, Math.round(cv.clientHeight * dpr));
      cv.width = w;
      cv.height = h;
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(cv);

    let colB = hex(lookFor(stateRef.current).b), colC = hex(lookFor(stateRef.current).c);
    const weight = { wave: 0, comet: 0, sparks: 0, pulse: 0 };
    const ripples: number[] = [];
    let level = 0, t = 0, last = performance.now(), raf = 0, cometA = -Math.PI / 2, armed = true, lastRipple = 0;

    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      if (document.visibilityState !== "visible") return;
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      if (!reduced) t += dt;
      const s = stateRef.current;
      const look = lookFor(s);
      const k = 1 - Math.exp(-dt * 5);
      colB = mixC(colB, hex(look.b), k);
      colC = mixC(colC, hex(look.c), k);
      const raw = s === "speaking" ? outputLevel.current : s === "listening" ? inputLevel.current : 0;
      level += (Math.min(1, raw * 1.4) - level) * (1 - Math.exp(-dt * (raw > level ? 16 : 5)));
      const lv = reduced ? 0 : level;
      const want = {
        wave: s === "listening" || s === "speaking" ? 1 : s === "idle" ? 0.7 : 0.15,
        comet: s === "thinking" ? 1 : 0,
        sparks: s === "acting" ? 1 : 0,
        pulse: s === "attention" ? 1 : 0,
      };
      for (const key of Object.keys(weight) as (keyof typeof weight)[]) weight[key] += (want[key] - weight[key]) * k;

      // a sonar ripple each time the user starts a phrase
      if (s === "listening" && !reduced) {
        if (armed && level > 0.28 && now - lastRipple > 450) {
          ripples.push(now);
          lastRipple = now;
          armed = false;
        } else if (level < 0.12) armed = true;
      }

      const cx = w / 2, cy = h / 2;
      const R0 = (Math.min(w, h) / 2) * ball;
      ctx.clearRect(0, 0, w, h);
      ctx.globalCompositeOperation = "lighter";
      ctx.lineCap = "round";

      // ---- one clean ring of light that swells and brightens with the voice (never crosses into the ball)
      if (weight.wave > 0.01) {
        const r = R0 * (1.08 + lv * 0.07 + 0.006 * Math.sin(t * 1.2));
        const a = (0.22 + 0.6 * Math.min(1, lv * 1.6)) * weight.wave;
        const grad = ctx.createLinearGradient(cx - r, cy - r, cx + r, cy + r);
        grad.addColorStop(0, rgba(colB, a));
        grad.addColorStop(0.5, rgba(colC, a * 0.8));
        grad.addColorStop(1, rgba(colB, a));
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.strokeStyle = grad;
        ctx.lineWidth = (1.4 + lv * 1.6) * dpr;
        ctx.shadowColor = rgba(colB, Math.min(1, a * 1.5));
        ctx.shadowBlur = (10 + lv * 22) * dpr;
        ctx.stroke();
      }

      // ---- sonar ripples
      for (let i = ripples.length - 1; i >= 0; i--) {
        const age = (now - ripples[i]!) / 1300;
        if (age >= 1) { ripples.splice(i, 1); continue; }
        const e = 1 - Math.pow(1 - age, 3);
        ctx.beginPath();
        ctx.arc(cx, cy, R0 * (1.08 + e * 0.55), 0, Math.PI * 2);
        ctx.strokeStyle = rgba(colB, (1 - age) * 0.45);
        ctx.lineWidth = (2 - age * 1.4) * dpr;
        ctx.shadowColor = rgba(colB, (1 - age) * 0.6);
        ctx.shadowBlur = 12 * dpr;
        ctx.stroke();
      }

      // ---- thinking: a comet of light orbiting the ball
      if (weight.comet > 0.01) {
        cometA += dt * (reduced ? 0 : 2.6);
        const rr = R0 * 1.12, seg = 28, len = 1.5;
        for (let i = 0; i < seg; i++) {
          const a0 = cometA - (i / seg) * len, a1 = cometA - ((i + 1) / seg) * len;
          const f = 1 - i / seg;
          ctx.beginPath();
          ctx.arc(cx, cy, rr, a1, a0);
          ctx.strokeStyle = rgba(mixC(colC, colB, i / seg), f * f * 0.85 * weight.comet);
          ctx.lineWidth = (0.6 + f * 2.4) * dpr;
          ctx.shadowColor = rgba(colC, f * 0.8 * weight.comet);
          ctx.shadowBlur = 18 * dpr * f;
          ctx.stroke();
        }
        ctx.beginPath();
        ctx.arc(cx, cy, rr, 0, Math.PI * 2);
        ctx.strokeStyle = rgba(colB, 0.08 * weight.comet);
        ctx.lineWidth = 1 * dpr;
        ctx.shadowBlur = 0;
        ctx.stroke();
      }

      // ---- acting: one spark per running tool, each on its own tilted orbit
      if (weight.sparks > 0.01) {
        const n = Math.max(1, Math.min(6, toolCount.current || 1));
        for (let i = 0; i < n; i++) {
          const ph = t * (1.3 + i * 0.17) + (i * Math.PI * 2) / n;
          const tilt = 0.35 + i * 0.12;
          const x = cx + Math.cos(ph) * R0 * 1.16;
          const y = cy + Math.sin(ph) * R0 * 1.16 * tilt;
          const front = Math.sin(ph) > 0;                    // passes in front of / behind the ball
          ctx.beginPath();
          ctx.arc(x, y, (front ? 3.2 : 2) * dpr, 0, Math.PI * 2);
          ctx.fillStyle = rgba(i % 2 ? colC : colB, (front ? 0.95 : 0.35) * weight.sparks);
          ctx.shadowColor = rgba(colB, 0.9 * weight.sparks);
          ctx.shadowBlur = 14 * dpr;
          ctx.fill();
        }
      }

      // ---- attention: a slow pulse
      if (weight.pulse > 0.01) {
        const p = (t % 1.8) / 1.8;
        ctx.beginPath();
        ctx.arc(cx, cy, R0 * (1.06 + p * 0.35), 0, Math.PI * 2);
        ctx.strokeStyle = rgba(colB, (1 - p) * 0.6 * weight.pulse);
        ctx.lineWidth = 2 * dpr;
        ctx.shadowColor = rgba(colB, 0.6 * weight.pulse);
        ctx.shadowBlur = 14 * dpr;
        ctx.stroke();
      }
      ctx.shadowBlur = 0;
      ctx.globalCompositeOperation = "source-over";
    };
    raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
    };
  }, [ball]);

  return <canvas ref={ref} aria-hidden className="pointer-events-none absolute inset-0 h-full w-full" />;
}

/**
 * VoiceWave — a flowing ribbon of light under the orb: the conversation made visible. It follows YOUR voice while
 * you talk and AYRA's while it speaks; a calm, almost-flat line while waiting; a slow shimmer while thinking.
 */
export function VoiceWave({ state, className }: { state: AgentState; className?: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    const cv = ref.current;
    const ctx = cv?.getContext("2d");
    if (!cv || !ctx) return;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    let w = 0, h = 0;
    const resize = () => {
      w = Math.max(1, Math.round(cv.clientWidth * dpr));
      h = Math.max(1, Math.round(cv.clientHeight * dpr));
      cv.width = w;
      cv.height = h;
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(cv);
    let colA = hex(lookFor(stateRef.current).a), colB = hex(lookFor(stateRef.current).b), colC = hex(lookFor(stateRef.current).c);
    let level = 0, t = 0, last = performance.now(), raf = 0, calm = 0.05;

    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      if (document.visibilityState !== "visible") return;
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      const s = stateRef.current;
      const look = lookFor(s);
      const k = 1 - Math.exp(-dt * 5);
      colA = mixC(colA, hex(look.a), k);
      colB = mixC(colB, hex(look.b), k);
      colC = mixC(colC, hex(look.c), k);
      const raw = s === "speaking" ? outputLevel.current : s === "listening" ? inputLevel.current : 0;
      level += (Math.min(1, raw * 1.5) - level) * (1 - Math.exp(-dt * (raw > level ? 18 : 6)));
      calm += ((s === "thinking" || s === "acting" ? 0.12 : 0.045) - calm) * k;
      if (!reduced) t += dt * (1.4 + level * 2.2);
      const amp = reduced ? 0.04 : calm + level * 0.85;

      ctx.clearRect(0, 0, w, h);
      ctx.globalCompositeOperation = "lighter";
      const mid = h / 2;
      const layers: [RGB, number, number, number][] = [   // colour, frequency, speed, phase
        [colB, 1.6, 1.0, 0], [colC, 2.3, -1.3, 1.7], [colA, 1.1, 0.7, 3.1],
      ];
      layers.forEach(([col, f, sp, ph], li) => {
        const a = amp * (1 - li * 0.22) * (h * 0.42);
        ctx.beginPath();
        const N = 96;
        for (let i = 0; i <= N; i++) {
          const x = i / N;
          const env = Math.pow(Math.sin(Math.PI * x), 2.2);                 // tapered ends
          const y = mid + Math.sin(x * Math.PI * 2 * f + t * sp * 2 + ph) * a * env;
          if (i === 0) ctx.moveTo(x * w, y);
          else ctx.lineTo(x * w, y);
        }
        for (let i = N; i >= 0; i--) {                                      // mirror: a filled ribbon
          const x = i / N;
          const env = Math.pow(Math.sin(Math.PI * x), 2.2);
          const y = mid - Math.sin(x * Math.PI * 2 * f + t * sp * 2 + ph) * a * env * 0.35;
          ctx.lineTo(x * w, y);
        }
        ctx.closePath();
        const g = ctx.createLinearGradient(0, 0, w, 0);
        g.addColorStop(0, rgba(col, 0));
        g.addColorStop(0.5, rgba(col, 0.55 + level * 0.35));
        g.addColorStop(1, rgba(col, 0));
        ctx.fillStyle = g;
        ctx.shadowColor = rgba(col, 0.8);
        ctx.shadowBlur = 14 * dpr;
        ctx.fill();
      });
      ctx.shadowBlur = 0;
      ctx.globalCompositeOperation = "source-over";
    };
    raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
    };
  }, []);

  return <canvas ref={ref} aria-hidden className={className ?? "pointer-events-none block h-16 w-full"} />;
}
