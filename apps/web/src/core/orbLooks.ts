/** One colour story per assistant state, shared by the 3D orb, the voice halo and the voice stage's ambient light. */
export type Look = { a: string; b: string; c: string; speed: number; glow: number };

export const LOOKS: Record<string, Look> = {
  //            deep base   bright core   accent
  idle:      { a: "#3730a3", b: "#38bdf8", c: "#e879f9", speed: 0.35, glow: 0.6 },
  listening: { a: "#1d4ed8", b: "#22d3ee", c: "#818cf8", speed: 0.7,  glow: 0.95 },
  thinking:  { a: "#5b21b6", b: "#a78bfa", c: "#f472b6", speed: 1.25, glow: 0.8 },
  acting:    { a: "#3730a3", b: "#60a5fa", c: "#c4b5fd", speed: 0.9,  glow: 0.75 },
  speaking:  { a: "#1e40af", b: "#38bdf8", c: "#e879f9", speed: 0.8,  glow: 1.0 },
  attention: { a: "#9a3412", b: "#fbbf24", c: "#fb7185", speed: 0.55, glow: 0.85 },
};

export const lookFor = (state: string): Look => LOOKS[state] ?? LOOKS.idle!;
