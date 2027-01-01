/**
 * Mic level (input analyser) and a synthetic output envelope.
 *
 * Input: getUserMedia → AnalyserNode → RMS → inputLevel ref.
 * Output: speechSynthesis exposes no audio node, so we synthesise a plausible
 * speech envelope from utterance start/boundary/end events into outputLevel.
 * The two never share a signal.
 */
import { inputLevel, outputLevel, vad } from "../core/levels";
import { neuralVad } from "./neuralVad";
import { listDevices, micConstraints, onDeviceChange, resolveDevice, setResolvedMicId } from "./devices";
import { micFallbackNotice } from "./audioDevicesNotice";
import { useAudioPrefs } from "../store/audioPrefs";

export class MicMeter {
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private raf = 0;
  private buf: Float32Array<ArrayBuffer> | null = null;

  /** the live mic stream (for MediaRecorder), if started */
  get mediaStream(): MediaStream | null {
    return this.stream;
  }

  get active(): boolean {
    return this.stream !== null;
  }

  /** The browser reports acoustic echo cancellation as active on the capture track. */
  get echoCancellationActive(): boolean {
    const track = this.stream?.getAudioTracks?.()[0];
    try {
      return !!track?.getSettings?.().echoCancellation;
    } catch {
      return false;
    }
  }

  /** bumps on every stop(), so a getUserMedia that resolves after stop() is released at once */
  private epoch = 0;
  private pending: Promise<void> | null = null;

  async start(): Promise<void> {
    if (this.stream) return;
    if (this.pending) return this.pending;
    this.pending = this.open().finally(() => {
      this.pending = null;
    });
    return this.pending;
  }

  private async open(): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("Microphone access is not available in this browser");
    const epoch = this.epoch;
    // only look at the device list when a specific mic was chosen (keeps the default path to one await)
    const deviceId = useAudioPrefs.getState().micDevice ? await this.pickDevice() : (setResolvedMicId(null), null);
    if (epoch !== this.epoch) {
      const err = new Error("Microphone request was cancelled");
      err.name = "AbortError";
      throw err;
    }
    this.requestedId = deviceId;
    const stream = await navigator.mediaDevices.getUserMedia({ audio: micConstraints(deviceId) });
    if (epoch !== this.epoch) {
      // stop() ran while the permission prompt / device open was pending: release the device now
      stream.getTracks().forEach((t) => t.stop());
      const err = new Error("Microphone request was cancelled");
      err.name = "AbortError";
      throw err;
    }
    this.stream = stream;
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = new Ctx();
    this.ctx = ctx;
    const src = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.2;
    src.connect(analyser);
    this.analyser = analyser;
    this.buf = new Float32Array(new ArrayBuffer(analyser.fftSize * 4));
    const tick = () => {
      this.raf = requestAnimationFrame(tick);
      if (!this.analyser || !this.buf) return;
      this.analyser.getFloatTimeDomainData(this.buf);
      let sum = 0;
      for (let i = 0; i < this.buf.length; i++) sum += this.buf[i]! * this.buf[i]!;
      const rms = Math.sqrt(sum / this.buf.length);
      // Speech RMS sits roughly in 0.005–0.2; map to 0–1 on a log-ish curve.
      const norm = Math.min(1, Math.max(0, (Math.log10(rms + 1e-4) + 3) / 2.2));
      const prev = inputLevel.current;
      inputLevel.current = norm > prev ? prev + (norm - prev) * 0.6 : prev + (norm - prev) * 0.15;
      updateVad(norm);
    };
    tick();
    void neuralVad.start(stream);                     // Silero takes over speech detection once loaded
    this.watchDevices(stream);
  }

  /* ---------- device selection (Settings → Audio devices) ---------- */

  /** deviceId the current stream was opened with (null = default) */
  private requestedId: string | null = null;
  private unwatch: (() => void) | null = null;
  private restarting = false;

  /** Resolve the saved mic against the live list; toast once if it is gone and we fall back to the default. */
  private async pickDevice(): Promise<string | null> {
    const saved = useAudioPrefs.getState().micDevice;
    if (!saved) {
      setResolvedMicId(null);
      return null;
    }
    let inputs: { id: string; label: string }[] = [];
    try {
      inputs = (await listDevices({ prompt: false })).inputs;
    } catch {
      /* enumeration unavailable: resolveDevice treats an empty list as unverified */
    }
    const r = resolveDevice(saved, inputs);
    if (r.fallback) micFallbackNotice(saved.label);
    setResolvedMicId(r.id);
    return r.id;
  }

  /** Restart capture when the chosen mic changes, or when devices are plugged / unplugged. */
  private watchDevices(stream: MediaStream): void {
    this.unwatch?.();
    const offPrefs = useAudioPrefs.subscribe((s, prev) => {
      if (s.micDevice?.id !== prev.micDevice?.id || s.micDevice?.label !== prev.micDevice?.label) void this.restart();
    });
    const offDevices = onDeviceChange(() => void this.onDevicesChanged());
    const track = stream.getAudioTracks?.()[0];
    const onEnded = () => void this.restart();
    track?.addEventListener?.("ended", onEnded);
    this.unwatch = () => {
      offPrefs();
      offDevices();
      track?.removeEventListener?.("ended", onEnded);
    };
  }

  private async onDevicesChanged(): Promise<void> {
    if (!this.stream) return;
    const saved = useAudioPrefs.getState().micDevice;
    const track = this.stream.getAudioTracks?.()[0];
    const ended = track?.readyState === "ended";
    if (!saved && !ended) return;                     // default mic: the browser follows the OS default itself
    let inputs: { id: string; label: string }[] = [];
    try {
      inputs = (await listDevices({ prompt: false })).inputs;
    } catch {
      return;
    }
    const r = resolveDevice(saved, inputs);
    if (ended || r.id !== this.requestedId) await this.restart();
  }

  /** Re-open the mic with the current selection (keeps running state; errors leave the mic stopped). */
  async restart(): Promise<void> {
    if (!this.stream || this.restarting) return;
    this.restarting = true;
    try {
      this.stop();
      await this.start();
    } catch {
      /* the caller's next start() will surface the error */
    } finally {
      this.restarting = false;
    }
  }

  /** Truly stops the mic: tracks stopped, context closed. */
  stop(): void {
    this.epoch++;
    this.pending = null;
    this.unwatch?.();
    this.unwatch = null;
    if (typeof cancelAnimationFrame !== "undefined") cancelAnimationFrame(this.raf);
    neuralVad.stop();
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.analyser = null;
    this.buf = null;
    void this.ctx?.close().catch(() => undefined);
    this.ctx = null;
    inputLevel.current = 0;
    vad.active = false;
  }
}

/** Energy VAD with an adaptive noise floor (see levels.vad). ~60 calls/s. */
export function updateVad(norm: number, now = Date.now()): void {
  // floor: drift up very slowly (a constant noise is learned in ~10 s), drop fast when the room gets quieter
  vad.floor = norm < vad.floor ? vad.floor + (norm - vad.floor) * 0.08 : vad.floor + (norm - vad.floor) * 0.002;
  vad.floor = Math.min(0.7, Math.max(0.05, vad.floor));
  if (vad.neural) {
    // Silero decides speech/non-speech; here we only measure how it sounded (loudness for the tone estimate)
    if (vad.active) {
      vad.sum += norm;
      vad.frames++;
      vad.peak = Math.max(vad.peak, norm);
    }
    return;
  }
  const speech = norm > vad.floor + 0.14;
  if (speech) {
    vad.lastVoiceAt = now;
    if (!vad.since) vad.since = now;
    vad.sum += norm;
    vad.frames++;
    vad.peak = Math.max(vad.peak, norm);
  }
  vad.active = now - vad.lastVoiceAt < 350;          // hang-over bridges gaps between syllables
}

/** Synthetic envelope driven by TTS events. */
export class OutputEnvelope {
  private speaking = false;
  private raf = 0;
  private kick = 0;
  private t0 = 0;

  start(): void {
    this.speaking = true;
    this.kick = 0.6;
    if (!this.raf) {
      this.t0 = performance.now();
      this.loop();
    }
  }

  /** Called on SpeechSynthesisUtterance boundary events (word starts). */
  boundary(): void {
    this.kick = Math.min(1, this.kick + 0.45);
  }

  /** Between utterances in a queue: let it decay, keep the loop. */
  pause(): void {
    this.speaking = false;
  }

  /** Playback cancelled or finished: zero immediately. */
  stop(): void {
    this.speaking = false;
    this.kick = 0;
    cancelAnimationFrame(this.raf);
    this.raf = 0;
    outputLevel.current = 0;
  }

  private loop = () => {
    this.raf = requestAnimationFrame(this.loop);
    const t = (performance.now() - this.t0) / 1000;
    if (this.speaking) {
      // syllable-rate wobble (~4–6 Hz) + word kicks
      const syll = 0.5 + 0.5 * Math.sin(t * 2 * Math.PI * 4.7) * Math.sin(t * 2 * Math.PI * 1.3 + 1);
      const target = Math.min(1, 0.28 + 0.32 * Math.abs(syll) + this.kick * 0.5);
      outputLevel.current += (target - outputLevel.current) * 0.35;
      this.kick *= 0.9;
    } else {
      outputLevel.current *= 0.8;
      if (outputLevel.current < 0.002) {
        outputLevel.current = 0;
        cancelAnimationFrame(this.raf);
        this.raf = 0;
      }
    }
  };
}
