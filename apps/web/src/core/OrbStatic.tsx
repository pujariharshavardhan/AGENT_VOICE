/** Static CSS gradient — used under prefers-reduced-motion and as the instant first paint. */
import type { AgentState } from "../contracts/events";
import { STATE_CSS } from "./states";

export default function OrbStatic({ state, reduced }: { state: AgentState; reduced?: boolean }) {
  const c = STATE_CSS[state];
  return (
    <div className="flex h-full w-full items-center justify-center" aria-hidden>
      <div
        className="orb-static aspect-square w-[46%]"
        style={{
          background: `radial-gradient(circle at 34% 28%, #ffffff 0%, ${c.b} 30%, ${c.a} 78%, color-mix(in oklab, ${c.a} 70%, #9aa3b5) 100%)`,
          boxShadow: `0 18px 40px -18px rgb(0 0 0 / 0.25), inset 0 -10px 30px color-mix(in oklab, ${c.a} 60%, transparent)`,
          // a ring distinguishes states without relying on hue alone
          outline: state === "attention" ? "2px solid var(--color-attention)" : state === "listening" ? "2px solid var(--color-accent)" : state === "thinking" ? "1px dashed var(--color-focus)" : "none",
          outlineOffset: 10,
          animation: !reduced && state === "attention" ? "aria-attention-pulse 1.2s linear infinite" : undefined,
        }}
      />
    </div>
  );
}
