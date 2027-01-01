/**
 * Small docked orb (header state pill, message avatars). The same glossy AuraOrb as the home screen, scaled down —
 * calm breathing only, no spinning.
 */
import type { AgentState } from "../contracts/events";
import { AuraOrb } from "./AuraOrb";
import { cx } from "../components/ui";

export function MiniOrb({ state, size = 28, className }: { state: AgentState; size?: number; className?: string }) {
  return (
    <span className={cx("inline-flex shrink-0 items-center justify-center", className)} style={{ width: size, height: size }}>
      <AuraOrb state={state} size={size} label={false} />
    </span>
  );
}
