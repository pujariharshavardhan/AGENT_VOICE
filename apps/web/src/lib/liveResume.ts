/**
 * Pure helpers for live-voice link continuity (see services/orchestrator/aria/api/live.py).
 *
 * The server resumes the Gemini Live session on its own when the service rotates the connection: the browser socket
 * stays open and only a {t:"resumed"} note arrives — audio, mic and turn-taking carry on untouched. Only when that
 * fails does the server send {t:"reconnect"}; then the browser opens a new socket with ?resume=1 (so the server can
 * reuse the context it kept) and the UI shows "Reconnecting voice…" until "ready". Kept free of DOM/audio so it can be
 * unit-tested.
 */

export type LiveLinkState = "connecting" | "live" | "reconnecting" | "lost";

export interface LinkTracker {
  state: LiveLinkState;
  /** timestamps (ms) of recent browser-side reconnects, for the retry cap */
  reconnects: number[];
}

export type LinkAction =
  /** nothing to do for link continuity (the caller handles the event as usual) */
  | { kind: "none" }
  /** the server swapped the upstream session: keep audio running, just note it */
  | { kind: "resumed" }
  /** the server could not resume: open a new socket asking it to reuse the saved context */
  | { kind: "reconnect"; resume: true }
  /** too many reconnects in a short time: stop trying and let the caller fall back */
  | { kind: "give_up" };

export const RECONNECT_WINDOW_MS = 60_000;
export const MAX_RECONNECTS = 3;

export function newLinkTracker(): LinkTracker {
  return { state: "connecting", reconnects: [] };
}

/** The label to show for a link state, or null when nothing should be shown. Only the fallback path is visible. */
export function linkLabel(state: LiveLinkState): string | null {
  return state === "reconnecting" ? "Reconnecting voice…" : null;
}

/**
 * Fold one server event into the link tracker. Returns the next tracker (never mutates the input) and what to do.
 * Events other than ready / resumed / reconnect leave the tracker unchanged.
 */
export function reduceLinkEvent(
  tracker: LinkTracker,
  event: { t?: unknown },
  now: number,
): { tracker: LinkTracker; action: LinkAction } {
  switch (event?.t) {
    case "ready":
      return { tracker: { ...tracker, state: "live" }, action: { kind: "none" } };
    case "resumed":
      // seamless: whatever state we were in, the link is live again and nothing restarts
      return { tracker: { ...tracker, state: "live" }, action: { kind: "resumed" } };
    case "reconnect": {
      const recent = tracker.reconnects.filter((t) => now - t < RECONNECT_WINDOW_MS);
      if (recent.length >= MAX_RECONNECTS) {
        return { tracker: { state: "lost", reconnects: recent }, action: { kind: "give_up" } };
      }
      return {
        tracker: { state: "reconnecting", reconnects: [...recent, now] },
        action: { kind: "reconnect", resume: true },
      };
    }
    default:
      return { tracker, action: { kind: "none" } };
  }
}

/** The live socket URL. `resume` asks the server to continue the spoken context it kept for this session. */
export function liveSocketUrl(wsBase: string, sessionId: string, voice: string, resume = false): string {
  const q = `voice=${encodeURIComponent(voice || "Aoede")}${resume ? "&resume=1" : ""}`;
  return `${wsBase.replace(/\/+$/, "")}/v1/live/${encodeURIComponent(sessionId)}?${q}`;
}

interface SinkCapable {
  setSinkId: (id: string) => Promise<void>;
}

/** Whether an AudioContext / media element can route its output to a chosen speaker. */
export function supportsSinkId(target: unknown): target is SinkCapable {
  return !!target && typeof (target as Partial<SinkCapable>).setSinkId === "function";
}

/**
 * Route `target`'s output to `deviceId` ("" or "default" = system default). Resolves true when applied, false when the
 * browser can't (no setSinkId support, device gone, permission refused) — playback simply stays on the current device.
 */
export async function applySinkId(target: unknown, deviceId: string | null | undefined): Promise<boolean> {
  if (!supportsSinkId(target)) return false;
  const id = !deviceId || deviceId === "default" ? "" : deviceId;
  try {
    await target.setSinkId(id);
    return true;
  } catch {
    return false;
  }
}
