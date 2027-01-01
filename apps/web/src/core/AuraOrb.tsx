/**
 * AuraOrb — the assistant's presence.
 * Large orbs (home, voice call, ambient) are a real lit 3D glass sphere (Orb3D, WebGL) that swells with the voice.
 * Small orbs (top bar, message avatars) stay a glossy CSS sphere — crisp at 20 px and no extra WebGL contexts.
 * Either way: no spinning. Static under reduced motion.
 */
import { Component, lazy, Suspense, type CSSProperties, type ReactNode } from "react";
import type { AgentState } from "../contracts/events";

const Orb3D = lazy(() => import("./Orb3D"));
const THREE_D_MIN = 64;

function webglAvailable(): boolean {
  try {
    const c = document.createElement("canvas");
    return !!(c.getContext("webgl2") || c.getContext("webgl"));
  } catch {
    return false;
  }
}
let glOk: boolean | null = null;

class GLBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  override render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

function CssCore() {
  return (
    <span className="aura-core">
      <span className="aura-flow" />
      <span className="aura-sheen" />
    </span>
  );
}

export function AuraOrb({ state = "idle", size = 112, level = 0, label = true, fill = false, dark }: {
  state?: AgentState; size?: number; level?: number; label?: boolean; fill?: boolean;
  /** force dark-stage lighting (voice call) regardless of the page theme */
  dark?: boolean;
}) {
  const style = { width: fill ? "100%" : size, height: fill ? "100%" : size, "--aura-level": Math.max(0, Math.min(1, level)).toFixed(3) } as CSSProperties;
  if (glOk === null && typeof document !== "undefined") glOk = webglAvailable();
  const threeD = (fill || size >= THREE_D_MIN) && glOk === true;
  return (
    <div className={`aura aura--${state}${threeD ? " aura--3d" : ""}`} style={style} role={label ? "img" : undefined}
         aria-label={label ? `AYRA is ${state === "idle" ? "ready" : state}` : undefined} aria-hidden={label ? undefined : true}>
      <span className="aura-glow" />
      {threeD && <span className="aura-shadow" />}
      <span className="aura-ring" />
      {threeD ? (
        <GLBoundary fallback={<CssCore />}>
          <Suspense fallback={<CssCore />}>
            <span className="aura-3d">
              <Orb3D state={state} dark={dark} />
            </span>
          </Suspense>
        </GLBoundary>
      ) : (
        <CssCore />
      )}
    </div>
  );
}
