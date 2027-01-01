/**
 * Neural voice-activity detection: Silero VAD v5 (ONNX, ~2 MB) running in the browser through onnxruntime-web (WASM).
 *
 * Why: an energy meter can't tell speech from noise — a fan, a door, music or a pure tone all look "loud". Silero
 * is a small speech/non-speech classifier trained on thousands of hours of audio in many languages: it scores each
 * 32 ms frame with a speech probability, and ignores non-speech sound regardless of volume.
 *
 * Pipeline: mic stream → AudioContext at 16 kHz (the browser resamples) → 512-sample frames (+64 samples of context,
 * as the reference implementation does) → model → probability → hysteresis (start ≥ 0.5 for 2 frames, end < 0.35
 * for 6 frames) → `levels.vad.active`. Everything downstream (turn-taking, clip capture, barge-in) reads that flag,
 * so the energy detector remains only as the fallback if the model can't load. ~1 ms of CPU per frame.
 */
import { vad } from "../core/levels";
import ortMjsUrl from "onnxruntime-web/ort-wasm-simd-threaded.mjs?url";
import ortWasmUrl from "onnxruntime-web/ort-wasm-simd-threaded.wasm?url";

const FRAME = 512;
const CONTEXT = 64;
const MODEL_URL = "/vad/silero_vad.onnx";

/** Speech start/end with hysteresis over per-frame probabilities (pure; unit-tested). */
export class Hysteresis {
  private above = 0;
  private below = 0;
  active = false;
  constructor(
    private on = 0.5,
    private off = 0.35,
    private startFrames = 2,
    private endFrames = 6,
  ) {}
  push(p: number): boolean {
    if (p >= this.on) {
      this.above++;
      this.below = 0;
      if (!this.active && this.above >= this.startFrames) this.active = true;
    } else if (p < this.off) {
      this.below++;
      this.above = 0;
      if (this.active && this.below >= this.endFrames) this.active = false;
    } else {
      this.above = 0;                        // between thresholds: hold the current state
    }
    return this.active;
  }
  reset() {
    this.above = this.below = 0;
    this.active = false;
  }
}

type Ort = typeof import("onnxruntime-web");

export class NeuralVad {
  private ctx: AudioContext | null = null;
  private node: ScriptProcessorNode | null = null;
  private src: MediaStreamAudioSourceNode | null = null;
  private session: import("onnxruntime-web").InferenceSession | null = null;
  private ort: Ort | null = null;
  private state: Float32Array = new Float32Array(2 * 128);
  private context = new Float32Array(CONTEXT);
  private queue: Float32Array[] = [];
  private busy = false;
  private hyst = new Hysteresis();
  private epoch = 0;
  /** last speech probability (0–1), for the UI / debugging */
  prob = 0;

  get running(): boolean {
    return this.ctx !== null && this.session !== null;
  }

  /** Start on an open microphone stream. Resolves false (energy VAD stays in charge) if the model can't load. */
  async start(stream: MediaStream): Promise<boolean> {
    if (this.ctx) return true;
    const epoch = ++this.epoch;
    try {
      if (!this.session) {
        const ort = (await import("onnxruntime-web/wasm")) as unknown as Ort;
        // runtime files resolved by Vite (served in dev, emitted as hashed assets in the build)
        ort.env.wasm.wasmPaths = { mjs: ortMjsUrl, wasm: ortWasmUrl };
        ort.env.wasm.numThreads = 1;              // no cross-origin isolation needed
        this.ort = ort;
        this.session = await ort.InferenceSession.create(MODEL_URL, { executionProviders: ["wasm"] });
      }
      if (epoch !== this.epoch) return false;      // stopped while loading
      const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      const ctx = new Ctx({ sampleRate: 16_000 });
      this.ctx = ctx;
      this.src = ctx.createMediaStreamSource(stream);
      this.node = ctx.createScriptProcessor(FRAME, 1, 1);
      this.node.onaudioprocess = (e) => this.enqueue(new Float32Array(e.inputBuffer.getChannelData(0)));
      this.src.connect(this.node);
      this.node.connect(ctx.destination);          // needed for onaudioprocess; output stays silent
      this.resetModel();
      vad.neural = true;
      return true;
    } catch (err) {
      console.warn("Neural VAD unavailable — using the energy detector.", err);
      this.stop();
      return false;
    }
  }

  stop(): void {
    this.epoch++;
    if (this.node) this.node.onaudioprocess = null;
    try {
      this.src?.disconnect();
      this.node?.disconnect();
    } catch {
      /* already disconnected */
    }
    void this.ctx?.close().catch(() => undefined);
    this.ctx = null;
    this.node = null;
    this.src = null;
    this.queue = [];
    this.hyst.reset();
    this.prob = 0;
    vad.neural = false;
    vad.active = false;
  }

  private resetModel() {
    this.state = new Float32Array(2 * 128);
    this.context = new Float32Array(CONTEXT);
    this.hyst.reset();
  }

  private enqueue(frame: Float32Array) {
    if (frame.length !== FRAME) return;
    this.queue.push(frame);
    if (this.queue.length > 8) this.queue.splice(0, this.queue.length - 8);   // never fall behind real time
    if (!this.busy) void this.drain();
  }

  private async drain() {
    const ort = this.ort;
    const session = this.session;
    if (!ort || !session) return;
    this.busy = true;
    const epoch = this.epoch;
    try {
      while (this.queue.length && epoch === this.epoch) {
        const frame = this.queue.shift()!;
        const x = new Float32Array(CONTEXT + FRAME);
        x.set(this.context);
        x.set(frame, CONTEXT);
        this.context = frame.slice(FRAME - CONTEXT);
        const out = await session.run({
          input: new ort.Tensor("float32", x, [1, CONTEXT + FRAME]),
          state: new ort.Tensor("float32", this.state, [2, 1, 128]),
          sr: new ort.Tensor("int64", BigInt64Array.from([16000n])),
        });
        if (epoch !== this.epoch) return;
        this.state = new Float32Array(out.stateN!.data as Float32Array);
        this.prob = (out.output!.data as Float32Array)[0] ?? 0;
        const now = Date.now();
        const active = this.hyst.push(this.prob);
        vad.prob = this.prob;
        if (active) {
          vad.lastVoiceAt = now;
          if (!vad.since) vad.since = now;
        }
        vad.active = active;
      }
    } catch (err) {
      console.warn("Neural VAD stopped — falling back to the energy detector.", err);
      this.stop();
    } finally {
      this.busy = false;
    }
  }
}

export const neuralVad = new NeuralVad();

// Dev builds only: inspect the live detector from the console (window.__ayraVad.vad.prob …).
if (import.meta.env.DEV && typeof window !== "undefined") {
  (window as unknown as { __ayraVad: unknown }).__ayraVad = { neuralVad, vad };
}
