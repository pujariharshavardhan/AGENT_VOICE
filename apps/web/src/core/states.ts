import type { AgentState } from "../contracts/events";

/**
 * Per-state visual parameters for the Core. State sets colour, form and behaviour;
 * audio level only drives amplitude within the state (§7.1 principle 2).
 */
export interface OrbParams {
  colorA: [number, number, number];
  colorB: [number, number, number];
  /** base displacement amplitude (fraction of radius) */
  amp: number;
  /** extra amplitude per unit of audio level */
  levelAmp: number;
  /** base scale */
  scale: number;
  /** extra scale per unit of level */
  levelScale: number;
  /** noise flow speed (radians/sec of the loop) */
  speed: number;
  /** internal churn: high-frequency noise weight */
  churn: number;
  /** brightness 0–1 (idle is low contrast) */
  glow: number;
  /** which level drives it: 0 none, 1 input, 2 output */
  driver: 0 | 1 | 2;
  /** thinking ring opacity */
  ring: number;
  /** tool marker opacity */
  markers: number;
  /** attention pulse depth */
  pulse: number;
}

const hex = (h: string): [number, number, number] => {
  const n = parseInt(h.slice(1), 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
};

/* Pearl palette: low-saturation tints; the state reads from form + motion, with blue only for listening. */
export const PALETTE = {
  pearl: hex("#F4F6FF"),
  blush: hex("#FBEDE6"),
  ice: hex("#DDE8FF"),
  sky: hex("#C9DBFF"),
  lilac: hex("#E7E1FF"),
  mint: hex("#E3F4F1"),
  peach: hex("#FFE3C7"),
  cream: hex("#FFF3E2"),
};

const TAU = Math.PI * 2;

export const ORB_STATES: Record<AgentState, OrbParams> = {
  // gently breathing pearl, 6 s loop
  idle: {
    colorA: PALETTE.pearl, colorB: PALETTE.blush, amp: 0.035, levelAmp: 0, scale: 1, levelScale: 0,
    speed: TAU / 6, churn: 0, glow: 0.5, driver: 0, ring: 0, markers: 0, pulse: 0,
  },
  // reacts to the mic with fluid deformation + a thin blue ring
  listening: {
    colorA: PALETTE.sky, colorB: PALETTE.ice, amp: 0.04, levelAmp: 0.34, scale: 1.06, levelScale: 0.12,
    speed: TAU / 3, churn: 0.15, glow: 0.8, driver: 1, ring: 1, markers: 0, pulse: 0,
  },
  // slow swirling shimmer, no level response
  thinking: {
    colorA: PALETTE.lilac, colorB: PALETTE.ice, amp: 0.04, levelAmp: 0, scale: 0.98, levelScale: 0,
    speed: TAU / 2.4, churn: 0.8, glow: 0.65, driver: 0, ring: 0, markers: 0, pulse: 0,
  },
  // tools in flight: one small marker each
  acting: {
    colorA: PALETTE.lilac, colorB: PALETTE.mint, amp: 0.05, levelAmp: 0, scale: 0.98, levelScale: 0,
    speed: TAU / 2.6, churn: 0.5, glow: 0.65, driver: 0, ring: 0, markers: 1, pulse: 0,
  },
  // smooth amplitude-driven waves from the output level
  speaking: {
    colorA: PALETTE.ice, colorB: PALETTE.lilac, amp: 0.035, levelAmp: 0.3, scale: 1.02, levelScale: 0.08,
    speed: TAU / 3, churn: 0.1, glow: 0.9, driver: 2, ring: 0, markers: 0, pulse: 0,
  },
  // steady 1.2 s warm pulse
  attention: {
    colorA: PALETTE.peach, colorB: PALETTE.cream, amp: 0.05, levelAmp: 0, scale: 1, levelScale: 0,
    speed: TAU / 5, churn: 0, glow: 0.8, driver: 0, ring: 0, markers: 0, pulse: 1,
  },
};

/** CSS colours for the mini orb, static fallback and state labels. */
export const STATE_CSS: Record<AgentState, { a: string; b: string; text: string }> = {
  idle: { a: "#DDE4FF", b: "#FFFFFF", text: "var(--color-muted)" },
  listening: { a: "#8FB2FF", b: "#EAF1FF", text: "var(--color-accent)" },
  thinking: { a: "#D9D0FF", b: "#F3F7FF", text: "var(--color-ink)" },
  acting: { a: "#D9D0FF", b: "#EAF7F3", text: "var(--color-ink)" },
  speaking: { a: "#BFD3FF", b: "#F6F0FF", text: "var(--color-ink)" },
  attention: { a: "#FFCF99", b: "#FFF6EA", text: "var(--color-attention)" },
};

/** Live-state accent (rings, waveforms). */
export const ACCENT_HEX = "#2563EB";

/** Cross-fade time constant: ~95% of the way in 180 ms. */
export const CROSSFADE_TAU = 0.06;
export const PULSE_PERIOD_S = 1.2;
