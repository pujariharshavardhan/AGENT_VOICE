/** Thumbs up/down per answer, stored locally (per-viewer convenience; never sent anywhere). */
const KEY = "aria.feedback.v1";

function read(): Record<string, 1 | -1> {
  try {
    return JSON.parse(globalThis.localStorage?.getItem(KEY) ?? "{}") as Record<string, 1 | -1>;
  } catch {
    return {};
  }
}

export function getFeedback(turnId: string): 1 | -1 | 0 {
  return read()[turnId] ?? 0;
}

export function setFeedback(turnId: string, v: 1 | -1 | 0): void {
  try {
    const m = read();
    if (v === 0) delete m[turnId];
    else m[turnId] = v;
    const keys = Object.keys(m);
    if (keys.length > 500) for (const k of keys.slice(0, keys.length - 500)) delete m[k];
    globalThis.localStorage?.setItem(KEY, JSON.stringify(m));
  } catch {
    /* storage unavailable */
  }
}
