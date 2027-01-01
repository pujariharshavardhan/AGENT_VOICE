/** Canvas 2D fallback when WebGL is unavailable: radial bars conveying the same six states. */
import { useEffect, useRef } from "react";
import type { AgentState } from "../contracts/events";
import { ORB_STATES, PULSE_PERIOD_S, STATE_CSS } from "./states";
import { inputLevel, outputLevel, toolCount } from "./levels";

const BARS = 48;

export default function OrbCanvas2D({ state }: { state: AgentState }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    let raf = 0;
    let level = 0;
    const t0 = performance.now();
    const draw = () => {
      raf = requestAnimationFrame(draw);
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== Math.round(w * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const st = stateRef.current;
      const p = ORB_STATES[st];
      const css = STATE_CSS[st];
      const t = (performance.now() - t0) / 1000;
      const raw = p.driver === 1 ? inputLevel.current : p.driver === 2 ? outputLevel.current : 0;
      level += (raw - level) * 0.4;
      const pulse = p.pulse * (0.5 + 0.5 * Math.sin((t / PULSE_PERIOD_S) * Math.PI * 2));
      const cx = w / 2;
      const cy = h / 2;
      const r = Math.min(w, h) * 0.22 * (p.scale + p.levelScale * level + pulse * 0.06);
      const g = ctx.createRadialGradient(cx, cy, r * 0.2, cx, cy, r);
      g.addColorStop(0, css.a);
      g.addColorStop(1, css.b);
      ctx.globalAlpha = 0.35 + p.glow * 0.4;
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.strokeStyle = css.a;
      ctx.lineCap = "round";
      ctx.lineWidth = 3;
      for (let i = 0; i < BARS; i++) {
        const a = (i / BARS) * Math.PI * 2;
        const wob = Math.sin(a * 3 + t * p.speed) * p.amp + Math.sin(a * 7 - t * p.speed * 2) * p.churn * 0.05;
        const len = r * (0.12 + wob + p.levelAmp * level * (0.6 + 0.4 * Math.sin(a * 5 + t * 9)));
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(a) * (r + 6), cy + Math.sin(a) * (r + 6));
        ctx.lineTo(cx + Math.cos(a) * (r + 6 + Math.max(2, len)), cy + Math.sin(a) * (r + 6 + Math.max(2, len)));
        ctx.stroke();
      }
      if (p.ring > 0) {
        ctx.strokeStyle = css.b;
        ctx.lineWidth = 2;
        ctx.beginPath();
        const s = t * 0.9;
        ctx.arc(cx, cy, r * 1.55, s, s + Math.PI * 0.4);
        ctx.stroke();
      }
      if (p.markers > 0) {
        const n = Math.min(8, toolCount.current);
        ctx.fillStyle = css.b;
        for (let i = 0; i < n; i++) {
          const a = t * 0.9 + (i / Math.max(1, n)) * Math.PI * 2;
          ctx.beginPath();
          ctx.arc(cx + Math.cos(a) * r * 1.55, cy + Math.sin(a) * r * 1.55, 4, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    };
    draw();
    return () => cancelAnimationFrame(raf);
  }, []);

  return <canvas ref={ref} style={{ width: "100%", height: "100%", display: "block" }} aria-hidden />;
}
