/**
 * Microphone check: record ~3 s from the selected mic, measure it and say in plain words whether it is usable.
 *
 * `analyse` is pure (samples in −1..1, either one array or a list of analyser frames). `runMicCheck` opens a
 * temporary stream on the selected device, feeds an AnalyserNode, streams a 0–1 level for a meter, and reports whether
 * the browser actually granted echo cancellation (track.getSettings()).
 */
import { micConstraints } from "./devices";

export type MicVerdict = "silent" | "too_quiet" | "clipping" | "good";

export interface MicAnalysis {
  /** largest absolute sample, 0..1 */
  peak: number;
  /** RMS over everything */
  rms: number;
  /** RMS of the loudest frame (speech level, ignores pauses) */
  loudRms: number;
  /** share of samples at full scale */
  clipRatio: number;
  verdict: MicVerdict;
}

/** Tuning, in linear full-scale units. */
export const MIC_THRESHOLDS = {
  /** below this peak nothing is coming through at all */
  silentPeak: 0.004,
  /** speech frames quieter than this (≈ −34 dBFS) are hard to recognise */
  quietRms: 0.02,
  /** |sample| at or above this counts as clipped */
  clipLevel: 0.985,
  /** more than this share of clipped samples = distorted */
  clipRatio: 0.002,
} as const;

const FRAME = 1024;

type Samples = ArrayLike<number>;

function isFrameList(x: Samples | readonly Samples[]): x is readonly Samples[] {
  return x.length > 0 && typeof (x as ArrayLike<unknown>)[0] === "object";
}

export function analyse(input: Samples | readonly Samples[]): MicAnalysis {
  const frames: Samples[] = [];
  if (isFrameList(input)) frames.push(...input);
  else for (let i = 0; i < input.length; i += FRAME) frames.push(Array.prototype.slice.call(input, i, i + FRAME) as number[]);

  let peak = 0;
  let sum = 0;
  let count = 0;
  let clipped = 0;
  let loudRms = 0;
  for (const f of frames) {
    let fs = 0;
    for (let i = 0; i < f.length; i++) {
      const v = f[i]!;
      if (!Number.isFinite(v)) continue;
      const a = Math.abs(v);
      if (a > peak) peak = a;
      if (a >= MIC_THRESHOLDS.clipLevel) clipped++;
      fs += v * v;
    }
    if (f.length) loudRms = Math.max(loudRms, Math.sqrt(fs / f.length));
    sum += fs;
    count += f.length;
  }
  const rms = count ? Math.sqrt(sum / count) : 0;
  const clipRatio = count ? clipped / count : 0;
  let verdict: MicVerdict;
  if (count === 0 || peak < MIC_THRESHOLDS.silentPeak) verdict = "silent";
  else if (clipRatio > MIC_THRESHOLDS.clipRatio) verdict = "clipping";
  else if (loudRms < MIC_THRESHOLDS.quietRms) verdict = "too_quiet";
  else verdict = "good";
  return { peak, rms, loudRms, clipRatio, verdict };
}

/** Plain-language explanation of a verdict. */
export function verdictText(v: MicVerdict): { title: string; detail: string } {
  switch (v) {
    case "silent":
      return { title: "I can’t hear anything", detail: "Check the mic isn’t muted (some headsets have a switch), that the right microphone is selected, and that the browser has permission." };
    case "too_quiet":
      return { title: "You’re quite quiet", detail: "Move closer to the mic or raise its input level in your system sound settings, then try again." };
    case "clipping":
      return { title: "Too loud — it’s distorting", detail: "Lower the input level in your system sound settings or move back from the mic a little." };
    case "good":
      return { title: "Sounds good", detail: "Your voice is coming through clearly." };
  }
}

/** Map a frame RMS to 0..1 for a meter (log curve, speech lands mid-scale). */
export function meterLevel(rms: number): number {
  return Math.min(1, Math.max(0, (Math.log10(rms + 1e-4) + 3) / 2.6));
}

export interface MicCheckResult extends MicAnalysis {
  /** true/false as granted by the browser; null when it doesn't say */
  echoCancellation: boolean | null;
  noiseSuppression: boolean | null;
  deviceLabel: string;
  deviceId: string | null;
}

export interface MicCheckOptions {
  /** device to test; defaults to the saved selection */
  deviceId?: string | null;
  durationMs?: number;
  /** live 0..1 level for a meter, ~20×/s */
  onLevel?: (level: number) => void;
  signal?: AbortSignal;
}

/** Record from the mic for `durationMs` (3 s) and analyse it. Rejects if the mic can't be opened or on abort. */
export async function runMicCheck(opts: MicCheckOptions = {}): Promise<MicCheckResult> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) throw new Error("Microphone access is not available in this browser");
  const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctx) throw new Error("Web Audio is not available in this browser");
  const stream = await navigator.mediaDevices.getUserMedia({ audio: micConstraints(opts.deviceId) });
  const track = stream.getAudioTracks()[0];
  const ctx = new Ctx();
  const frames: Float32Array[] = [];
  let timer: ReturnType<typeof setInterval> | null = null;
  try {
    if (ctx.state === "suspended") await ctx.resume().catch(() => undefined);
    const src = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0;
    src.connect(analyser);
    const duration = opts.durationMs ?? 3000;
    await new Promise<void>((resolve, reject) => {
      const t0 = performance.now();
      const onAbort = () => reject(new DOMException("Mic check cancelled", "AbortError"));
      if (opts.signal?.aborted) return onAbort();
      opts.signal?.addEventListener("abort", onAbort, { once: true });
      // the analyser holds the last fftSize samples; sampling at ≥ sampleRate/fftSize keeps (nearly) every sample
      const every = Math.max(20, Math.floor((analyser.fftSize / ctx.sampleRate) * 1000));
      timer = setInterval(() => {
        const buf = new Float32Array(analyser.fftSize);
        analyser.getFloatTimeDomainData(buf);
        frames.push(buf);
        let s = 0;
        for (let i = 0; i < buf.length; i++) s += buf[i]! * buf[i]!;
        opts.onLevel?.(meterLevel(Math.sqrt(s / buf.length)));
        if (performance.now() - t0 >= duration) {
          opts.signal?.removeEventListener("abort", onAbort);
          resolve();
        }
      }, every);
    });
    const settings = (track?.getSettings?.() ?? {}) as MediaTrackSettings;
    return {
      ...analyse(frames),
      echoCancellation: typeof settings.echoCancellation === "boolean" ? settings.echoCancellation : null,
      noiseSuppression: typeof settings.noiseSuppression === "boolean" ? settings.noiseSuppression : null,
      deviceLabel: track?.label ?? "",
      deviceId: settings.deviceId ?? null,
    };
  } finally {
    if (timer) clearInterval(timer);
    opts.onLevel?.(0);
    stream.getTracks().forEach((t) => t.stop());
    void ctx.close().catch(() => undefined);
  }
}
