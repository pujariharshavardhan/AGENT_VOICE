/**
 * Audio levels for the Core. These are plain mutable refs read inside the render
 * loop (useFrame / rAF) — never React state, so audio never causes a re-render.
 * Input (mic) and output (playback) are deliberately separate signals.
 */
export interface LevelRef {
  current: number;
}

/** Microphone RMS, normalised 0–1. Written by MicMeter. */
export const inputLevel: LevelRef = { current: 0 };

/** Playback envelope, normalised 0–1. Written by OutputEnvelope. Zeroed the instant playback is cancelled. */
export const outputLevel: LevelRef = { current: 0 };

/** Live count of in-flight tool calls (one orbiting marker each). */
export const toolCount: LevelRef = { current: 0 };

/**
 * Energy voice-activity detector state, written by MicMeter every frame. `floor` tracks the room's background
 * noise (rises slowly, falls quickly), so a fan or traffic is learned and ignored; `active` is true while the level
 * stays clearly above it (with a short hang-over so gaps between syllables don't flap it).
 * `sum`/`frames`/`peak` accumulate prosody for the current utterance (reset by the turn-taker).
 */
export const vad = { active: false, floor: 0.25, lastVoiceAt: 0, sum: 0, frames: 0, peak: 0, since: 0,
  /** true while the Silero model is deciding `active` (the energy detector then only tracks prosody) */
  neural: false,
  /** last Silero speech probability */
  prob: 0 };

export function vadStats(): { mean: number; peak: number; seconds: number } {
  return { mean: vad.frames ? vad.sum / vad.frames : 0, peak: vad.peak, seconds: vad.since ? (Date.now() - vad.since) / 1000 : 0 };
}

export function vadResetUtterance(): void {
  vad.sum = 0;
  vad.frames = 0;
  vad.peak = 0;
  vad.since = 0;
}
