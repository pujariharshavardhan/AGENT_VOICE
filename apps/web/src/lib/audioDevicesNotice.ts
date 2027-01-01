/**
 * "Your microphone was unplugged" toasts. Uses the existing notice stack (Shell → Notices renders proactive
 * timeline items on the "notify" channel), adding a local item WITHOUT going through the server-event reducer so the
 * session's seq bookkeeping is untouched.
 */
import { useSession } from "../store/session";
import type { TimelineItem } from "../store/sessionReducer";

let n = 0;
const lastShown = new Map<string, number>();

export function deviceNotice(text: string, dedupeKey = text, now = Date.now()): void {
  const prev = lastShown.get(dedupeKey);
  if (prev !== undefined && now - prev < 30_000) return;
  lastShown.set(dedupeKey, now);
  const item: TimelineItem = {
    kind: "proactive",
    key: `proactive:local-audio-devices:${now}:${n++}`,
    watcherId: "audio-devices",
    text,
    channel: "notify",
    source: "watcher",
    ts: new Date(now).toISOString(),
  };
  useSession.setState((s) => ({ ...s, timeline: [...s.timeline, item] }));
}

export function micFallbackNotice(label: string): void {
  deviceNotice(`${label || "Your selected microphone"} isn’t available, so I’m using the default microphone for now.`, `mic:${label}`);
}

export function speakerFallbackNotice(label: string): void {
  deviceNotice(`${label || "Your selected speaker"} isn’t available, so I’m playing through the default speaker for now.`, `spk:${label}`);
}
