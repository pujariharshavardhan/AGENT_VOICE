/**
 * Audio device selection: enumerate microphones / speakers, match a saved choice against the current list,
 * build getUserMedia constraints for the chosen mic, and route Web Audio output to the chosen speaker.
 *
 * Everything degrades: no mediaDevices → empty lists; no setSinkId anywhere → output stays on the system default.
 */
import { useAudioPrefs, type SavedDevice } from "../store/audioPrefs";

export interface AudioDevice {
  id: string;
  label: string;
  kind: "audioinput" | "audiooutput";
}

export interface DeviceLists {
  inputs: AudioDevice[];
  outputs: AudioDevice[];
  /** false when the browser hid device names (no mic permission yet) */
  labelled: boolean;
}

/** The slice of navigator.mediaDevices used here; injectable for tests. */
export interface MediaDevicesLike {
  enumerateDevices(): Promise<MediaDeviceInfo[] | { deviceId: string; label: string; kind: string }[]>;
  getUserMedia?(c: MediaStreamConstraints): Promise<MediaStream>;
  addEventListener?(type: "devicechange", cb: () => void): void;
  removeEventListener?(type: "devicechange", cb: () => void): void;
}

function media(): MediaDevicesLike | null {
  return typeof navigator !== "undefined" && typeof navigator.mediaDevices?.enumerateDevices === "function" ? navigator.mediaDevices : null;
}

let permissionAsked = false;

/** Test hook: forget that permission was already asked. */
export function _resetDevicesForTest(): void {
  permissionAsked = false;
  resolvedMicId = null;
}

async function enumerate(md: MediaDevicesLike): Promise<AudioDevice[]> {
  const all = await md.enumerateDevices();
  const out: AudioDevice[] = [];
  const seen = new Set<string>();
  for (const d of all) {
    if (d.kind !== "audioinput" && d.kind !== "audiooutput") continue;
    const key = `${d.kind}:${d.deviceId}`;
    if (d.deviceId && seen.has(key)) continue;
    seen.add(key);
    out.push({ id: d.deviceId, label: d.label, kind: d.kind });
  }
  return out;
}

/**
 * Microphones and speakers. If the names come back empty (no permission yet) and `prompt` is set, asks for mic
 * permission once per page load, releases the stream at once and enumerates again.
 */
export async function listDevices(opts: { prompt?: boolean; md?: MediaDevicesLike | null } = {}): Promise<DeviceLists> {
  const md = opts.md === undefined ? media() : opts.md;
  if (!md) return { inputs: [], outputs: [], labelled: false };
  let list: AudioDevice[];
  try {
    list = await enumerate(md);
  } catch {
    return { inputs: [], outputs: [], labelled: false };
  }
  const unlabelled = list.length === 0 || list.some((d) => !d.label);
  if (unlabelled && (opts.prompt ?? true) && !permissionAsked && md.getUserMedia) {
    permissionAsked = true;
    try {
      const s = await md.getUserMedia({ audio: true });
      s.getTracks().forEach((t) => t.stop());
      list = await enumerate(md);
    } catch {
      /* denied: keep the unlabelled list */
    }
  }
  return {
    inputs: list.filter((d) => d.kind === "audioinput"),
    outputs: list.filter((d) => d.kind === "audiooutput"),
    labelled: list.length > 0 && list.every((d) => !!d.label),
  };
}

/** Called when a device is plugged in or removed. Returns an unsubscribe function. */
export function onDeviceChange(cb: () => void, md: MediaDevicesLike | null = media()): () => void {
  if (!md?.addEventListener) return () => undefined;
  md.addEventListener("devicechange", cb);
  return () => md.removeEventListener?.("devicechange", cb);
}

export interface Resolution {
  /** deviceId to request, or null for the system default */
  id: string | null;
  label: string;
  matchedBy: "id" | "label" | "default" | "unverified";
  /** a specific device was chosen but is not present: we are using the default instead */
  fallback: boolean;
}

const isDefaultId = (id: string) => !id || id === "default" || id === "communications";

/**
 * Find the saved device in the current list: by id first, then by label, else the default (fallback = true).
 * When the list can't be checked (empty, or the browser hid the ids) the saved id is used as-is ("unverified").
 */
export function resolveDevice(saved: SavedDevice | null | undefined, list: readonly { id: string; label: string }[]): Resolution {
  if (!saved || (isDefaultId(saved.id) && !saved.label)) return { id: null, label: "", matchedBy: "default", fallback: false };
  const checkable = list.some((d) => d.id && !isDefaultId(d.id));
  if (!checkable) return { id: isDefaultId(saved.id) ? null : saved.id, label: saved.label, matchedBy: "unverified", fallback: false };
  if (saved.id && !isDefaultId(saved.id)) {
    const byId = list.find((d) => d.id === saved.id);
    if (byId) return { id: byId.id, label: byId.label || saved.label, matchedBy: "id", fallback: false };
  }
  if (saved.label) {
    const want = saved.label.trim().toLowerCase();
    const byLabel = list.find((d) => !isDefaultId(d.id) && d.label.trim().toLowerCase() === want);
    if (byLabel) return { id: byLabel.id, label: byLabel.label, matchedBy: "label", fallback: false };
  }
  return { id: null, label: "", matchedBy: "default", fallback: true };
}

/** The mic id the capture code resolved last (label matches can differ from the saved id). */
let resolvedMicId: string | null = null;

export function setResolvedMicId(id: string | null): void {
  resolvedMicId = id;
}

/**
 * getUserMedia audio constraints for the selected mic. `ideal` (not `exact`) so a missing device opens the default
 * instead of failing. Pass a deviceId to override the saved choice; `null` forces the default.
 */
export function micConstraints(deviceId?: string | null): MediaTrackConstraints {
  const id = deviceId !== undefined ? deviceId : (resolvedMicId ?? useAudioPrefs.getState().micDevice?.id ?? null);
  const c: MediaTrackConstraints = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
  if (id && !isDefaultId(id)) c.deviceId = { ideal: id };
  return c;
}

/* ---------------------------------------------------------------- output routing */

type SinkCapableContext = AudioContext & { setSinkId?: (id: string) => Promise<void> };
type SinkCapableAudio = HTMLAudioElement & { setSinkId?: (id: string) => Promise<void> };

/** Whether this browser can send audio to a chosen speaker at all. */
export function supportsOutputSelection(): boolean {
  if (typeof window === "undefined") return false;
  const ctxOk = typeof AudioContext !== "undefined" && "setSinkId" in AudioContext.prototype;
  const elOk = typeof HTMLMediaElement !== "undefined" && "setSinkId" in HTMLMediaElement.prototype;
  return ctxOk || elOk;
}

/**
 * Owns the final output node of an AudioContext. Connect everything to `output`; `setSink(id)` sends it to that
 * speaker: AudioContext.setSinkId where supported, otherwise a MediaStreamDestination played by an <audio> element
 * whose sink is set. Rejections (device gone) resolve to false and leave audio on the default speaker.
 */
export class SinkRouter {
  readonly output: GainNode;
  private el: SinkCapableAudio | null = null;
  private msd: MediaStreamAudioDestinationNode | null = null;
  private viaElement = false;
  private current = "";

  constructor(private ctx: AudioContext) {
    this.output = ctx.createGain();
    this.output.connect(ctx.destination);
  }

  get sinkId(): string {
    return this.current;
  }

  async setSink(id: string | null): Promise<boolean> {
    const want = id && !isDefaultId(id) ? id : "";
    if (want === this.current && (want === "" || this.viaElement || this.ctxSink())) return true;
    const ctx = this.ctx as SinkCapableContext;
    if (typeof ctx.setSinkId === "function") {
      try {
        await ctx.setSinkId(want);
        this.current = want;
        return true;
      } catch {
        if (want) {
          try {
            await ctx.setSinkId("");
          } catch {
            /* ignore */
          }
        }
        this.current = "";
        return want === "";
      }
    }
    if (!want) {
      this.toDestination();
      this.current = "";
      return true;
    }
    if (typeof document === "undefined" || typeof HTMLMediaElement === "undefined" || !("setSinkId" in HTMLMediaElement.prototype)) return false;
    try {
      if (!this.el) {
        this.msd = this.ctx.createMediaStreamDestination();
        this.el = document.createElement("audio") as SinkCapableAudio;
        this.el.autoplay = true;
        this.el.srcObject = this.msd.stream;
      }
      await this.el.setSinkId!(want);
      if (!this.viaElement) {
        this.output.disconnect();
        this.output.connect(this.msd!);
        this.viaElement = true;
      }
      void this.el.play().catch(() => undefined);
      this.current = want;
      return true;
    } catch {
      this.toDestination();
      this.current = "";
      return false;
    }
  }

  /** Make sure the <audio> bridge is playing (call from a user gesture / after resume). */
  kick(): void {
    if (this.viaElement && this.el?.paused) void this.el.play().catch(() => undefined);
  }

  dispose(): void {
    this.toDestination();
    if (this.el) {
      this.el.pause();
      this.el.srcObject = null;
    }
    this.el = null;
    this.msd = null;
  }

  private ctxSink(): boolean {
    return typeof (this.ctx as SinkCapableContext).setSinkId === "function";
  }

  private toDestination(): void {
    if (!this.viaElement) return;
    try {
      this.output.disconnect();
    } catch {
      /* not connected */
    }
    this.output.connect(this.ctx.destination);
    this.viaElement = false;
    this.el?.pause();
  }
}

/** Short generated two-note chime on the given speaker (Settings → Test speaker). Resolves when it has played. */
export async function playTestChime(sinkId: string | null): Promise<{ routed: boolean }> {
  if (typeof window === "undefined") return { routed: false };
  const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctx) return { routed: false };
  const ctx = new Ctx();
  const router = new SinkRouter(ctx);
  let routed = !sinkId;
  try {
    routed = await router.setSink(sinkId);
    if (ctx.state === "suspended") await ctx.resume().catch(() => undefined);
    router.kick();
    const t0 = ctx.currentTime + 0.05;
    const notes: [number, number][] = [
      [587.33, 0],
      [880, 0.16],
      [1174.66, 0.32],
    ];
    for (const [f, dt] of notes) {
      const o = ctx.createOscillator();
      const g = ctx.createGain();
      o.type = "sine";
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, t0 + dt);
      g.gain.exponentialRampToValueAtTime(0.25, t0 + dt + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + dt + 0.45);
      o.connect(g).connect(router.output);
      o.start(t0 + dt);
      o.stop(t0 + dt + 0.5);
    }
    await new Promise((r) => setTimeout(r, 1000));
  } finally {
    router.dispose();
    void ctx.close().catch(() => undefined);
  }
  return { routed };
}
