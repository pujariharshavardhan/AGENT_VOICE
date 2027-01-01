/**
 * The Core. Chooses a renderer:
 *  - prefers-reduced-motion → static CSS gradient + text
 *  - no WebGL → Canvas 2D bars
 *  - otherwise → lazy WebGL sphere (static gradient paints first while it loads)
 * A text state label is always rendered next to it by the caller (CoreWithLabel).
 */
import { Component, lazy, Suspense, type ReactNode } from "react";
import type { AgentState } from "../contracts/events";
import { usePrefersReducedMotion } from "../lib/hooks";
import { hasWebGL } from "./webgl";
import OrbStatic from "./OrbStatic";
import OrbCanvas2D from "./OrbCanvas2D";
import { STATE_CSS } from "./states";
import { STATE_LABEL, STATE_DESCRIPTION } from "../store/displayState";
import { useUi } from "../store/ui";

const OrbGL = lazy(() => import("./OrbGL"));

class GLBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  override render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

export function Orb({ state, seed }: { state: AgentState; seed: string }) {
  const reduced = usePrefersReducedMotion();
  const dark = useUi((s) => s.theme === "dark");
  let body;
  if (reduced) body = <OrbStatic state={state} reduced />;
  else if (!hasWebGL()) body = <OrbCanvas2D state={state} />;
  else
    body = (
      <GLBoundary fallback={<OrbCanvas2D state={state} />}>
        <Suspense fallback={<OrbStatic state={state} />}>
          <OrbGL state={state} seed={seed} dark={dark} />
        </Suspense>
      </GLBoundary>
    );
  return (
    <div className="relative h-full w-full">
      {/* soft contact shadow under the sphere (light theme) */}
      {!dark && (
        <div
          aria-hidden
          className="pointer-events-none absolute bottom-[14%] left-1/2 h-[7%] w-[42%] -translate-x-1/2 rounded-[50%]"
          style={{ background: "radial-gradient(closest-side, rgb(0 0 0 / 0.16), transparent)", filter: "blur(4px)" }}
        />
      )}
      {body}
    </div>
  );
}

export function StateLabel({ state, size = "md", describe = false }: { state: AgentState; size?: "sm" | "md" | "lg"; describe?: boolean }) {
  const color = STATE_CSS[state].text;
  return (
    <div className="flex flex-col items-center text-center">
      <span
        className={
          size === "lg"
            ? "text-[13px] font-semibold uppercase tracking-[0.32em]"
            : size === "sm"
              ? "text-[10px] font-semibold uppercase tracking-[0.2em]"
              : "text-[11px] font-semibold uppercase tracking-[0.26em]"
        }
        style={{ color }}
      >
        {STATE_LABEL[state]}
      </span>
      {describe && <span className="mt-1 text-caption text-muted">{STATE_DESCRIPTION[state]}</span>}
    </div>
  );
}
