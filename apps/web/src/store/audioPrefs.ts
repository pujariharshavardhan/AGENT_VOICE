/**
 * Selected microphone / speaker, persisted in localStorage.
 *
 * A device is kept as {id, label}: browsers may hand out a new deviceId (cleared site data, another profile), so the
 * label lets us find the same physical device again. `null` means "system default".
 * Persistence is hand-rolled (like store/ui.ts prefs) so it stays silent where localStorage does not exist (tests, SSR).
 */
import { create } from "zustand";

export interface SavedDevice {
  id: string;
  label: string;
}

export interface AudioPrefsState {
  micDevice: SavedDevice | null;
  speakerDevice: SavedDevice | null;
}

export const AUDIO_PREFS_KEY = "aria.audioDevices.v1";

function cleanDevice(v: unknown): SavedDevice | null {
  if (!v || typeof v !== "object") return null;
  const o = v as Record<string, unknown>;
  const id = typeof o.id === "string" ? o.id : "";
  const label = typeof o.label === "string" ? o.label : "";
  if (!id && !label) return null;
  if (id === "default" && !label) return null;
  return { id, label };
}

export function loadAudioPrefs(): AudioPrefsState {
  try {
    const raw = globalThis.localStorage?.getItem(AUDIO_PREFS_KEY);
    if (!raw) return { micDevice: null, speakerDevice: null };
    const p = JSON.parse(raw) as Record<string, unknown>;
    return { micDevice: cleanDevice(p.micDevice), speakerDevice: cleanDevice(p.speakerDevice) };
  } catch {
    return { micDevice: null, speakerDevice: null };
  }
}

function saveAudioPrefs(s: AudioPrefsState): void {
  try {
    globalThis.localStorage?.setItem(AUDIO_PREFS_KEY, JSON.stringify({ micDevice: s.micDevice, speakerDevice: s.speakerDevice }));
  } catch {
    /* private mode / quota: the choice just won't survive a reload */
  }
}

export const useAudioPrefs = create<AudioPrefsState>(() => loadAudioPrefs());

useAudioPrefs.subscribe((s, prev) => {
  if (s.micDevice !== prev.micDevice || s.speakerDevice !== prev.speakerDevice) saveAudioPrefs(s);
});

/** Pick a microphone; `null` = system default. */
export function setMicDevice(d: SavedDevice | null): void {
  useAudioPrefs.setState({ micDevice: d && (d.id || d.label) ? { id: d.id, label: d.label } : null });
}

/** Pick a speaker; `null` = system default. */
export function setSpeakerDevice(d: SavedDevice | null): void {
  useAudioPrefs.setState({ speakerDevice: d && (d.id || d.label) ? { id: d.id, label: d.label } : null });
}
