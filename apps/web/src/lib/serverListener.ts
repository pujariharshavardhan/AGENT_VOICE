/**
 * Hands-free listening through the server speech gateway (Qwen3-ASR → Nemotron), instead of the browser recogniser.
 *
 * The energy VAD (levels.vad, fed by the mic meter) cuts the microphone into utterances: recording starts when voice
 * begins (with ~0.45 s of pre-roll so the first syllable isn't clipped) and ends after a short silence. Each clip is
 * encoded as 16 kHz mono WAV and handed to `onSegment` for transcription. Bursts too short to be speech (a click,
 * a cough) are dropped before anything is sent. The turn-taker downstream still decides whether a clip finished the
 * sentence ("…flight to" waits for the next clip).
 */
import { vad } from "../core/levels";

export interface ServerListenerCallbacks {
  onSpeechStart: () => void;
  onSegment: (wav: Blob, endAt: number) => void;
}

export interface SegmenterOptions {
  /** silence (ms of VAD quiet, after its own hang-over) that ends a clip */
  endSilenceMs: number;
  /** minimum voiced time for a clip to count as speech */
  minVoicedMs: number;
  maxClipMs: number;
  prerollMs: number;
}

export const DEFAULT_SEGMENTER: SegmenterOptions = { endSilenceMs: 550, minVoicedMs: 300, maxClipMs: 30_000, prerollMs: 450 };

/** Pure segmentation state machine over (chunk, voiceActive, now) — unit-tested without audio. */
export class Segmenter {
  private pre: Float32Array[] = [];
  private preMs = 0;
  private clip: Float32Array[] = [];
  private inSpeech = false;
  private startedAt = 0;
  private lastVoiceAt = 0;
  private voicedMs = 0;
  constructor(
    private opts: SegmenterOptions,
    private emit: (samples: Float32Array[], endAt: number) => void,
    private onStart: () => void,
  ) {}

  push(chunk: Float32Array, chunkMs: number, voiceActive: boolean, now: number): void {
    if (!this.inSpeech) {
      this.pre.push(chunk);
      this.preMs += chunkMs;
      while (this.preMs - chunkMs > this.opts.prerollMs && this.pre.length > 1) {
        this.pre.shift();
        this.preMs -= chunkMs;
      }
      if (!voiceActive) return;
      this.inSpeech = true;
      this.startedAt = now;
      this.lastVoiceAt = now;
      this.voicedMs = chunkMs;
      this.clip = this.pre;
      this.pre = [];
      this.preMs = 0;
      this.onStart();
      return;
    }
    this.clip.push(chunk);
    if (voiceActive) {
      this.lastVoiceAt = now;
      this.voicedMs += chunkMs;
    }
    const silent = now - this.lastVoiceAt;
    if (silent >= this.opts.endSilenceMs || now - this.startedAt >= this.opts.maxClipMs) this.finish(now);
  }

  reset(): void {
    this.pre = [];
    this.preMs = 0;
    this.clip = [];
    this.inSpeech = false;
    this.voicedMs = 0;
  }

  private finish(now: number) {
    const clip = this.clip;
    const voiced = this.voicedMs;
    const endAt = this.lastVoiceAt || now;
    this.reset();
    if (voiced >= this.opts.minVoicedMs) this.emit(clip, endAt);
  }
}

/** Concatenate, resample (linear) to `rate`, and encode 16-bit PCM mono WAV. */
export function encodeWav(chunks: Float32Array[], inRate: number, rate = 16_000): Blob {
  const total = chunks.reduce((n, c) => n + c.length, 0);
  const all = new Float32Array(total);
  let o = 0;
  for (const c of chunks) {
    all.set(c, o);
    o += c.length;
  }
  const ratio = inRate / rate;
  const n = Math.max(0, Math.floor(total / ratio));
  const buf = new ArrayBuffer(44 + n * 2);
  const v = new DataView(buf);
  const str = (off: number, s: string) => [...s].forEach((ch, i) => v.setUint8(off + i, ch.charCodeAt(0)));
  str(0, "RIFF");
  v.setUint32(4, 36 + n * 2, true);
  str(8, "WAVE");
  str(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);          // PCM
  v.setUint16(22, 1, true);          // mono
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  str(36, "data");
  v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const pos = i * ratio;
    const a = Math.floor(pos);
    const frac = pos - a;
    const x = (all[a] ?? 0) * (1 - frac) + (all[a + 1] ?? all[a] ?? 0) * frac;
    v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, x)) * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

/** Microphone → Segmenter → WAV clips. One instance per hands-free session. */
export class ServerListener {
  private ctx: AudioContext | null = null;
  private node: ScriptProcessorNode | null = null;
  private src: MediaStreamAudioSourceNode | null = null;
  private seg: Segmenter;

  constructor(private cb: ServerListenerCallbacks, opts: SegmenterOptions = DEFAULT_SEGMENTER) {
    this.seg = new Segmenter(opts, (samples, endAt) => {
      const rate = this.ctx?.sampleRate ?? 48_000;
      this.cb.onSegment(encodeWav(samples, rate), endAt);
    }, () => this.cb.onSpeechStart());
  }

  get active(): boolean {
    return this.ctx !== null;
  }

  start(stream: MediaStream): void {
    if (this.ctx) return;
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = new Ctx();
    this.ctx = ctx;
    this.src = ctx.createMediaStreamSource(stream);
    // ScriptProcessor is deprecated but universally available and plenty for 16 kHz capture.
    this.node = ctx.createScriptProcessor(2048, 1, 1);
    const chunkMs = (2048 / ctx.sampleRate) * 1000;
    this.node.onaudioprocess = (e) => {
      const data = new Float32Array(e.inputBuffer.getChannelData(0));
      this.seg.push(data, chunkMs, vad.active, Date.now());
    };
    this.src.connect(this.node);
    this.node.connect(ctx.destination);     // required for onaudioprocess to fire; the output buffer stays silent
  }

  stop(): void {
    this.seg.reset();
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
  }
}
