/**
 * Acoustic echo guard — tells "the user is talking" apart from "the microphone is hearing AYRA's own voice",
 * for when the browser reports no echo cancellation, and for the reverberant tail just after AYRA stops.
 *
 * Every frame (20 ms) both the speaker signal (TTS output analyser) and the microphone are reduced to a handful of
 * log-spaced band magnitudes between 300 Hz and 4 kHz. Echo is, to a good approximation, the speaker signal delayed
 * by the acoustic path (0–250 ms) and scaled by a per-band-flat room gain. So for every candidate delay we fit
 *
 *     mic ≈ g · out[t − d]          (least squares, g ≥ 0)
 *
 * and measure how much of the mic energy that explanation leaves over (the residual ratio). Two residuals are used:
 *  - the free fit: catches speech whose spectral SHAPE differs from AYRA's;
 *  - the excess over the learned echo gain (an EMA updated only on frames that are clearly echo): catches a voice
 *    with a similar shape that is simply LOUDER than the echo path can produce.
 * The frame's residual is the best (lowest) over all delays. It counts as user speech only when it stays above an
 * adaptive threshold for K consecutive frames AND the voice activity detector agrees.
 *
 * The maths (`EchoGuard.push`) is pure and works on band vectors, so it is unit-tested with synthetic spectra; the
 * Web Audio part (`EchoGuardRunner`) only samples the analysers.
 */

export interface EchoGuardOptions {
  bands: number;
  loHz: number;
  hiHz: number;
  frameMs: number;
  /** longest acoustic delay (speaker → mic) considered */
  maxDelayMs: number;
  /** consecutive above-threshold frames needed before it counts as user speech */
  k: number;
  /** residual below this (with AYRA audible) = clearly echo → the echo gain may learn from this frame */
  clearEcho: number;
  /** threshold = clamp(echoResidualEma + margin, minThreshold, maxThreshold) */
  margin: number;
  minThreshold: number;
  maxThreshold: number;
  /** EMA weights */
  gainAlpha: number;
  floorAlpha: number;
  /** band energy (sum of squares) below which a vector is treated as silence */
  silence: number;
}

export const DEFAULT_ECHO_GUARD: EchoGuardOptions = {
  bands: 8,
  loHz: 300,
  hiHz: 4000,
  frameMs: 20,
  maxDelayMs: 250,
  k: 4,
  clearEcho: 0.12,
  margin: 0.22,
  minThreshold: 0.2,
  maxThreshold: 0.75,
  gainAlpha: 0.08,
  floorAlpha: 0.05,
  silence: 1e-10,
};

export interface FrameVerdict {
  /** fraction of mic energy NOT explained by AYRA's delayed output (0 = pure echo, 1 = nothing to do with it) */
  residual: number;
  /** best-fitting delay in frames, or -1 when AYRA was silent over the whole window */
  delay: number;
  /** least-squares scale at that delay */
  gain: number;
  echo: boolean;
  aboveThreshold: boolean;
}

/** Log-spaced band edges in Hz (n bands → n+1 edges). */
export function bandEdges(n = 8, lo = 300, hi = 4000): number[] {
  const out: number[] = [];
  for (let i = 0; i <= n; i++) out.push(lo * Math.pow(hi / lo, i / n));
  return out;
}

/**
 * Reduce an analyser's dB spectrum (getFloatFrequencyData) to band magnitudes: sqrt of the summed linear power of the
 * bins whose centre falls in each band. -Infinity / NaN bins count as silence.
 */
export function bandMagnitudes(db: ArrayLike<number>, sampleRate: number, fftSize: number, edges: number[], out?: Float64Array): Float64Array {
  const n = edges.length - 1;
  const res = out && out.length === n ? out : new Float64Array(n);
  res.fill(0);
  const binHz = sampleRate / fftSize;
  const first = Math.max(0, Math.floor(edges[0]! / binHz));
  const last = Math.min(db.length - 1, Math.ceil(edges[n]! / binHz));
  let band = 0;
  for (let i = first; i <= last; i++) {
    const f = i * binHz;
    if (f < edges[0]! || f >= edges[n]!) continue;
    while (band < n - 1 && f >= edges[band + 1]!) band++;
    const v = db[i]!;
    if (Number.isFinite(v)) res[band]! += Math.pow(10, v / 10);
  }
  for (let b = 0; b < n; b++) res[b] = Math.sqrt(res[b]!);
  return res;
}

function dot(a: ArrayLike<number>, b: ArrayLike<number>): number {
  let s = 0;
  for (let i = 0; i < a.length; i++) s += a[i]! * b[i]!;
  return s;
}

export class EchoGuard {
  readonly opts: EchoGuardOptions;
  /** ring of recent output band vectors; ring[(head - d) mod size] is the frame d steps ago */
  private ring: (Float64Array | null)[];
  private head = -1;
  private gainEma: number | null = null;
  private floorEma: number;
  private run = 0;
  private lastVerdict: FrameVerdict | null = null;
  private outputSeen = false;
  /** decaying votes per delay (frames) from unmistakable echo frames */
  private votes: Float64Array;

  constructor(opts: Partial<EchoGuardOptions> = {}) {
    this.opts = { ...DEFAULT_ECHO_GUARD, ...opts };
    const size = Math.ceil(this.opts.maxDelayMs / this.opts.frameMs) + 1;
    this.ring = new Array<Float64Array | null>(size).fill(null);
    this.floorEma = this.opts.clearEcho / 2;
    this.votes = new Float64Array(size);
  }

  get delayFrames(): number {
    return this.ring.length;
  }

  get echoGain(): number | null {
    return this.gainEma;
  }

  get threshold(): number {
    const o = this.opts;
    return Math.min(o.maxThreshold, Math.max(o.minThreshold, this.floorEma + o.margin));
  }

  get consecutive(): number {
    return this.run;
  }

  get last(): FrameVerdict | null {
    return this.lastVerdict;
  }

  /** AYRA was audible somewhere in the current delay window. */
  get outputActive(): boolean {
    return this.outputSeen;
  }

  reset(keepGain = true): void {
    this.ring.fill(null);
    this.head = -1;
    this.run = 0;
    this.lastVerdict = null;
    this.outputSeen = false;
    if (!keepGain) {
      this.votes.fill(0);
      this.gainEma = null;
      this.floorEma = this.opts.clearEcho / 2;
    }
  }

  /** One frame: the speaker's band vector (null = silent / unknown) and the mic's. */
  push(out: ArrayLike<number> | null, mic: ArrayLike<number>): FrameVerdict {
    const o = this.opts;
    const size = this.ring.length;
    this.head = (this.head + 1) % size;
    this.ring[this.head] = out ? Float64Array.from(out) : null;

    const mm = dot(mic, mic);
    // 1) least-squares fit at every delay where AYRA was audible
    const fits: { d: number; g: number; free: number; v: Float64Array }[] = [];
    for (let d = 0; d < size; d++) {
      const v = this.ring[(this.head - d + size) % size];
      if (!v) continue;
      const oo = dot(v, v);
      if (oo < o.silence) continue;
      if (mm < o.silence) {
        fits.push({ d, g: 0, free: 0, v });
        continue;
      }
      const mo = dot(mic, v);
      const g = Math.max(0, mo / oo);
      // ||m − g·o||² / ||m||²  (closed form: g is the projection)
      const free = Math.max(0, mm - 2 * g * mo + g * g * oo) / mm;
      fits.push({ d, g, free, v });
    }
    this.outputSeen = fits.length > 0;

    let verdict: FrameVerdict;
    if (mm < o.silence) {
      verdict = { residual: 0, delay: -1, gain: 0, echo: false, aboveThreshold: false };
      this.run = 0;
      this.lastVerdict = verdict;
      return verdict;
    }

    // 2) the echo path's delay is stable: vote for the delay of every unmistakable echo frame, then judge
    //    only around the winning delay (searching all delays would let a random past frame "explain" the user)
    let fullBest: (typeof fits)[number] | null = null;
    for (const f of fits) if (!fullBest || f.free < fullBest.free) fullBest = f;
    if (fullBest && fullBest.free < o.clearEcho / 2) this.vote(fullBest.d);
    const locked = this.lockedDelay();
    const cands = locked === null ? fits : fits.filter((f) => Math.abs(f.d - locked) <= 1);

    let best: { r: number; d: number; g: number; free: number } | null = null;
    for (const f of cands) {
      // excess over what the learned echo path can produce (a louder voice of a similar shape)
      let excess = 0;
      if (this.gainEma !== null) {
        let e = 0;
        for (let i = 0; i < mic.length; i++) {
          const x = mic[i]! - this.gainEma * f.v[i]!;
          if (x > 0) e += x * x;
        }
        excess = e / mm;
      }
      const r = Math.max(f.free, excess);
      if (!best || r < best.r) best = { r, d: f.d, g: f.g, free: f.free };
    }

    if (!best) {
      // AYRA silent where her echo would be: whatever the mic hears is not her
      verdict = { residual: 1, delay: -1, gain: 0, echo: false, aboveThreshold: true };
      this.run++;
    } else {
      const thr = this.threshold;
      const above = best.r > thr;
      verdict = { residual: best.r, delay: best.d, gain: best.g, echo: !above, aboveThreshold: above };
      // learn the echo gain only from frames that are unmistakably echo: fully explained (shape AND level), or —
      // so a volume change can be followed — an almost perfect shape match at the locked delay
      // (a sudden large jump is a voice, not a volume knob: the slow path only follows changes within 0.6-1.6x)
      const atLock = locked !== null && Math.abs(best.d - locked) <= 1;   // never learn before the delay is known
      if (atLock && best.r < o.clearEcho) {
        this.gainEma = this.gainEma === null ? best.g : this.gainEma + o.gainAlpha * (best.g - this.gainEma);
      } else if (this.gainEma !== null && atLock && best.d === locked && best.free < o.clearEcho / 3 &&
        best.g > this.gainEma * 0.6 && best.g < this.gainEma * 1.6) {
        this.gainEma += (o.gainAlpha / 4) * (best.g - this.gainEma);
      }
      if (!above) this.floorEma += o.floorAlpha * (best.r - this.floorEma);
      this.run = above ? this.run + 1 : 0;
    }
    this.lastVerdict = verdict;
    return verdict;
  }

  private vote(d: number): void {
    for (let i = 0; i < this.votes.length; i++) this.votes[i]! *= 0.97;
    this.votes[d]! += 1;
  }

  /** The delay most echo frames agreed on, once there is enough evidence. */
  lockedDelay(): number | null {
    let bi = -1;
    for (let i = 0; i < this.votes.length; i++) if (bi < 0 || this.votes[i]! > this.votes[bi]!) bi = i;
    return bi >= 0 && this.votes[bi]! >= 4 ? bi : null;
  }

  /** True only when the residual has stayed above threshold for K frames AND the VAD hears speech. */
  isUserSpeech(vadSpeech: boolean): boolean {
    return vadSpeech && this.run >= this.opts.k;
  }
}

/* ------------------------------------------------------------------ Web Audio sampling ------------------------------ */

type AnalyserSource = () => AnalyserNode | null | undefined;

/** Samples the TTS output analyser and the mic analyser every frame and feeds an EchoGuard. */
export class EchoGuardRunner {
  readonly guard: EchoGuard;
  private timer: ReturnType<typeof setInterval> | null = null;
  private edges: number[];
  private outBuf: Float32Array<ArrayBuffer> | null = null;
  private micBuf: Float32Array<ArrayBuffer> | null = null;
  private outBands: Float64Array;
  private micBands: Float64Array;
  /** performance.now() of the last frame the guard confirmed as user speech (with the VAD) */
  lastUserSpeechAt = 0;
  /**
   * AYRA's output was actually heard on the output analyser since start(). Until then the guard knows nothing:
   * an analyser can exist but stay silent (e.g. the browser's speechSynthesis voice bypasses it), and then every
   * mic frame — AYRA's echo included — would look like "not her" and make her yield to her own voice.
   */
  sampled = false;

  constructor(
    private getOutput: AnalyserSource,
    private getMic: AnalyserSource,
    private vadActive: () => boolean,
    opts: Partial<EchoGuardOptions> = {},
  ) {
    this.guard = new EchoGuard(opts);
    this.edges = bandEdges(this.guard.opts.bands, this.guard.opts.loHz, this.guard.opts.hiHz);
    this.outBands = new Float64Array(this.guard.opts.bands);
    this.micBands = new Float64Array(this.guard.opts.bands);
  }

  /** Both analysers exist (the guard can say something useful). */
  get available(): boolean {
    return !!this.getOutput() && !!this.getMic();
  }

  get running(): boolean {
    return this.timer !== null;
  }

  start(): boolean {
    if (this.timer) return true;
    if (!this.available) return false;
    this.sampled = false;
    this.timer = setInterval(() => this.tick(), this.guard.opts.frameMs);
    return true;
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    this.guard.reset(true);
  }

  private read(an: AnalyserNode, buf: Float32Array<ArrayBuffer> | null, into: Float64Array): Float32Array<ArrayBuffer> {
    const b = buf && buf.length === an.frequencyBinCount ? buf : new Float32Array(new ArrayBuffer(an.frequencyBinCount * 4));
    an.getFloatFrequencyData(b);
    bandMagnitudes(b, an.context.sampleRate, an.fftSize, this.edges, into);
    return b;
  }

  private tick(): void {
    const out = this.getOutput();
    const mic = this.getMic();
    if (!mic) return;
    try {
      this.micBuf = this.read(mic, this.micBuf, this.micBands);
      if (out) this.outBuf = this.read(out, this.outBuf, this.outBands);
    } catch {
      return;
    }
    this.guard.push(out ? this.outBands : null, this.micBands);
    if (this.guard.outputActive) this.sampled = true;
    if (this.sampled && this.guard.isUserSpeech(this.vadActive())) this.lastUserSpeechAt = performance.now();
  }

  /** Confirmed user speech right now. */
  isUserSpeech(): boolean {
    return this.running && this.sampled && this.guard.isUserSpeech(this.vadActive());
  }

  /** Confirmed user speech at any point in the last `ms`. */
  userSpokeWithin(ms: number): boolean {
    return this.lastUserSpeechAt > 0 && performance.now() - this.lastUserSpeechAt <= ms;
  }
}

/**
 * Read an AnalyserNode an object keeps under `analyser` (MicMeter, Tts) without widening their public API.
 * Returns null when there is none — the guard then simply stays out of the way.
 */
export function peekAnalyser(owner: unknown): AnalyserNode | null {
  const a = (owner as { analyser?: unknown } | null)?.analyser;
  return a && typeof (a as AnalyserNode).getFloatFrequencyData === "function" ? (a as AnalyserNode) : null;
}
