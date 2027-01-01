/**
 * LiveVoice — the browser half of full-duplex voice (see services/orchestrator/aria/api/live.py).
 *
 *   mic (getUserMedia with echo cancellation + noise suppression) → AudioWorklet → 16 kHz PCM16 → /v1/live/{sid}
 *   /v1/live/{sid} → 24 kHz PCM16 → gap-free scheduled playback → speakers
 *
 * The speech model on the other end does voice activity detection, end-of-turn, barge-in and echo-robust listening;
 * this class just moves audio both ways, plays the instant "bridge" line while the backend works, flushes playback the
 * moment the user interrupts, and reports levels/captions for the UI. The browser's own speech recogniser is NOT used
 * here — it can't cancel AYRA's echo, which is why AYRA used to hear itself.
 */
import { api, API_BASE } from "./api";
import { getCtor, recognitionLang } from "./asr";
import { neuralVad } from "./neuralVad";
import { micConstraints } from "./devices";
import { useAudioPrefs } from "../store/audioPrefs";
import { LiveTurns } from "./liveTurns";
import {
  applySinkId,
  linkLabel,
  liveSocketUrl,
  newLinkTracker,
  reduceLinkEvent,
  supportsSinkId,
  type LinkTracker,
  type LiveLinkState,
} from "./liveResume";
import { inputLevel, outputLevel, vad } from "../core/levels";

export interface LiveCallbacks {
  onReady?: () => void;
  /** live transcript of what the user is saying (accumulating) */
  onUserText?: (text: string, final: boolean) => void;
  /** what AYRA is saying (accumulating per turn) */
  onAgentText?: (text: string) => void;
  onSpeaking?: (speaking: boolean) => void;
  /** the backend brain is working on `request` (null when done) */
  onThinking?: (request: string | null) => void;
  onError?: (message: string) => void;
  onClosed?: () => void;
  /** link continuity: "reconnecting" (with the label to show) only when the server could not resume on its own */
  onLinkState?: (state: LiveLinkState, label: string | null) => void;
}

/** Whether this browser can route live-voice playback to a chosen speaker (AudioContext.setSinkId). */
export function liveSinkSupported(): boolean {
  return typeof AudioContext !== "undefined" && supportsSinkId(AudioContext.prototype);
}

const WORKLET = `
class AyraCapture extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) this.port.postMessage(ch.slice(0));
    return true;
  }
}
registerProcessor("ayra-capture", AyraCapture);
`;

const wsBase = (): string => {
  const base = API_BASE || window.location.origin;
  return base.replace(/^http/, "ws");
};

export async function liveAvailable(): Promise<boolean> {
  try {
    const r = await fetch(`${API_BASE}/v1/live/status`);
    return r.ok && (await r.json()).available === true;
  } catch {
    return false;
  }
}

export class LiveVoice {
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private micCtx: AudioContext | null = null;
  private playCtx: AudioContext | null = null;
  private outGain: GainNode | null = null;
  private inAnalyser: AnalyserNode | null = null;
  private outAnalyser: AnalyserNode | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private nextTime = 0;
  private pending: Float32Array[] = [];
  private pendingLen = 0;
  private raf = 0;
  private muted = false;
  private userText = "";
  private agentText = "";
  private agentTurnOpen = false;
  private bridges = new Map<string, AudioBuffer>();
  private voice = "Aoede";
  private cb: LiveCallbacks = {};
  private closedByUs = false;
  private link: LinkTracker = newLinkTracker();
  /** chosen speaker for live playback ("" = system default); re-applied whenever playback restarts */
  private sinkId = "";
  /** turn-taking: neural VAD + ASR head + semantic end-of-turn → explicit start/end of the user's turn */
  private turns: LiveTurns | null = null;
  private rec: { stop(): void; abort(): void } | null = null;
  private recWanted = false;
  private heard: string[] = [];          // ASR head results across recogniser restarts
  private heardOffset = 0;
  private turnBase = 0;

  /** what the user has said in the current turn (ASR head) */
  private turnWords(): string {
    return this.heard.slice(this.turnBase).join(" ").replace(/\s+/g, " ").trim();
  }

  /** 0 → 1 as AYRA gets ready to reply during a pause (for the "sending when you pause" bar) */
  turnProgress(): number | null {
    return this.turns?.progress() ?? null;
  }

  get active(): boolean {
    return this.ws !== null;
  }

  /** Connect mic ⇄ voice model for this chat session. Resolves false (and cleans up) if anything fails. */
  async start(sessionId: string, voice: string, cb: LiveCallbacks): Promise<boolean> {
    this.stop();
    this.cb = cb;
    this.voice = voice;
    this.closedByUs = false;
    this.link = newLinkTracker();
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { ...micConstraints(), channelCount: 1 },   // the mic chosen in Settings → Audio devices
      });
      this.micCtx = new AudioContext({ sampleRate: 16000 });
      const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
      await this.micCtx.audioWorklet.addModule(url);
      URL.revokeObjectURL(url);
      const src = this.micCtx.createMediaStreamSource(this.stream);
      this.inAnalyser = this.micCtx.createAnalyser();
      this.inAnalyser.fftSize = 512;
      const node = new AudioWorkletNode(this.micCtx, "ayra-capture");
      node.port.onmessage = (e: MessageEvent<Float32Array>) => this.capture(e.data);
      src.connect(this.inAnalyser);
      src.connect(node);
      const sink = this.micCtx.createGain();              // keep the graph pulling without making a sound
      sink.gain.value = 0;
      node.connect(sink).connect(this.micCtx.destination);

      this.playCtx = new AudioContext({ sampleRate: 24000 });
      this.outGain = this.playCtx.createGain();
      this.outAnalyser = this.playCtx.createAnalyser();
      this.outAnalyser.fftSize = 512;
      this.outGain.connect(this.outAnalyser).connect(this.playCtx.destination);
      await this.playCtx.resume().catch(() => undefined);
      if (!this.sinkId) {
        const chosen = useAudioPrefs.getState().speakerDevice?.id;   // the speaker chosen in Settings
        if (chosen && chosen !== "default") this.sinkId = chosen;
      }
      if (this.sinkId) void applySinkId(this.playCtx, this.sinkId);

      this.loopLevels();
      await neuralVad.start(this.stream);                // Silero on the same echo-cancelled stream
      this.startAsrHead();
      this.turns = new LiveTurns(
        {
          voiced: () => (vad.neural ? vad.active : inputLevel.current > 0.45),
          level: () => inputLevel.current,
          agentSpeaking: () => this.sources.size > 0,
          words: () => this.turnWords(),
          judge: (text) => api.voiceTurn(text, this.agentText.slice(-240) || undefined).then((r) => r.complete, () => null),
        },
        {
          onStart: (bargeIn) => {
            if (bargeIn) this.flush();                   // the user talked over AYRA: stop at once
            this.turnBase = this.heard.length ? this.heard.length - (this.heardLive ? 1 : 0) : 0;
            this.userText = "";
            this.sendCtl("activity_start");
            this.cb.onUserText?.("", false);
          },
          onEnd: () => {
            this.sendCtl("activity_end");
            const said = this.turnWords();
            if (said) this.cb.onUserText?.(said, true);
          },
        },
      );
      this.turns.start();
      // Listening has already started: anything said while the voice model connects is queued, not lost.
      const ok = await this.connect(sessionId);
      if (!ok) {
        this.stop();
        return false;
      }
      void this.loadBridges();
      return true;
    } catch (err) {
      this.stop();
      if ((err as Error).name === "NotAllowedError") cb.onError?.("Microphone access is blocked.");
      return false;
    }
  }

  private connect(sessionId: string, resume = false): Promise<boolean> {
    return new Promise((resolve) => {
      const ws = new WebSocket(liveSocketUrl(wsBase(), sessionId, this.voice, resume));
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      let settled = false;
      const settle = (v: boolean) => {
        if (!settled) {
          settled = true;
          resolve(v);
        }
      };
      const timer = setTimeout(() => settle(false), 8000);
      ws.onmessage = (m) => {
        if (m.data instanceof ArrayBuffer) {
          this.play(m.data);
          return;
        }
        const e = JSON.parse(String(m.data)) as { t: string; text?: string; request?: string; message?: string };
        const prevLink = this.link.state;
        const { tracker, action } = reduceLinkEvent(this.link, e, Date.now());
        this.link = tracker;
        if (tracker.state !== prevLink) this.cb.onLinkState?.(tracker.state, linkLabel(tracker.state));
        switch (e.t) {
          case "ready":
            clearTimeout(timer);
            this.ready = true;
            this.flushOutbox();
            settle(true);
            this.cb.onReady?.();
            break;
          case "in":
            // the speech model's own transcript of the finished turn — more accurate than the ASR head
            this.userText = `${this.userText}${e.text ?? ""}`;
            this.cb.onUserText?.(this.userText.trim(), true);
            break;
          case "out":
            if (!this.agentTurnOpen) {
              this.agentTurnOpen = true;
              this.agentText = "";
              if (this.userText.trim()) this.cb.onUserText?.(this.userText.trim(), true);
              this.userText = "";
            }
            this.agentText += e.text ?? "";
            this.cb.onAgentText?.(this.agentText.trim());
            break;
          case "interrupted":
            this.flush();                                 // the user talked over AYRA: silence at once
            break;
          case "turn_complete":
            if (this.userText.trim()) this.cb.onUserText?.(this.userText.trim(), true);
            this.userText = "";
            this.agentTurnOpen = false;
            break;
          case "bridge":
            if (e.text) this.playBridge(e.text);
            break;
          case "tool":
            if (this.userText.trim()) this.cb.onUserText?.(this.userText.trim(), true);
            this.userText = "";
            this.cb.onThinking?.(e.request ?? "");
            break;
          case "tool_done":
            this.cb.onThinking?.(null);
            break;
          case "resumed":
            // the server swapped the upstream session behind this same socket: audio, mic and turns carry on as-is
            this.flushOutbox();
            break;
          case "reconnect":
            // the fallback: the server could not resume on its own. Reopen, asking it to reuse the kept context.
            if (action.kind === "reconnect") void this.reconnect(sessionId);
            else ws.close();                              // repeated failures: let onClosed fall back to classic voice
            break;
          case "error":
            this.cb.onError?.(e.message ?? "Voice connection problem.");
            break;
        }
      };
      ws.onerror = () => settle(false);
      ws.onclose = () => {
        clearTimeout(timer);
        settle(false);
        if (this.ws === ws) {
          this.ws = null;
          if (!this.closedByUs) this.cb.onClosed?.();
        }
      };
    });
  }

  private async reconnect(sessionId: string) {
    this.ready = false;
    const old = this.ws;
    this.ws = null;
    old?.close();
    const pending = this.connect(sessionId, true);
    const current = (): WebSocket | null => this.ws;      // read through a function: TS narrowed this.ws to null above
    const fresh = current();                              // set synchronously by connect()
    const ok = await pending;
    // The new socket opened but never became ready (8 s timeout or an error): close it so its onclose hands over to
    // classic voice instead of leaving the mic queueing into a dead link with "Reconnecting voice…" on screen.
    if (!ok && !this.closedByUs && fresh !== null && current() === fresh) fresh.close();
  }

  /**
   * Route live-voice playback to a speaker ("" or "default" = system default). Remembered for the next session too.
   * Resolves false when the browser has no AudioContext.setSinkId or the device can't be used.
   */
  async setSinkId(deviceId: string): Promise<boolean> {
    this.sinkId = !deviceId || deviceId === "default" ? "" : deviceId;
    if (!this.playCtx) return liveSinkSupported();
    return applySinkId(this.playCtx, this.sinkId);
  }

  private sendCtl(t: "activity_start" | "activity_end") {
    this.out(JSON.stringify({ t }));
  }

  /** Send now if the voice model is ready, otherwise queue in order (≈16 s max) and flush on "ready". */
  private outbox: (ArrayBuffer | string)[] = [];
  private ready = false;

  private out(item: ArrayBuffer | string) {
    if (this.ready && this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(item);
      return;
    }
    this.outbox.push(item);
    if (this.outbox.length > 400) {
      const i = this.outbox.findIndex((x) => typeof x !== "string");   // drop the oldest audio, keep turn markers
      if (i >= 0) this.outbox.splice(i, 1);
    }
  }

  private flushOutbox() {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    for (const item of this.outbox) this.ws.send(item);
    this.outbox = [];
  }

  /** whether the newest ASR result is still an unfinished (interim) phrase */
  private heardLive = false;

  /** The ASR head: streaming words for captions and the end-of-turn judge. It never decides anything itself. */
  private startAsrHead() {
    const Ctor = getCtor();
    if (!Ctor) return;
    this.recWanted = true;
    const begin = () => {
      if (!this.recWanted) return;
      const rec = new Ctor();
      rec.lang = recognitionLang();
      rec.continuous = true;
      rec.interimResults = true;
      rec.maxAlternatives = 1;
      this.heardOffset = this.heard.length;
      rec.onresult = (e) => {
        let live = false;
        for (let i = e.resultIndex; i < e.results.length; i++) {
          const r = e.results[i]!;
          this.heard[this.heardOffset + i] = (r[0]?.transcript ?? "").trim();
          live = !r.isFinal;
        }
        this.heardLive = live;
        if (this.turns?.inTurn) this.cb.onUserText?.(this.turnWords(), false);
      };
      rec.onerror = () => undefined;
      rec.onend = () => {
        this.rec = null;
        if (this.recWanted) setTimeout(begin, 150);     // the recogniser stops after silence: keep it running
      };
      try {
        rec.start();
        this.rec = rec;
      } catch {
        /* recogniser busy: captions come from the speech model after the turn */
      }
    };
    begin();
  }

  private stopAsrHead() {
    this.recWanted = false;
    try {
      this.rec?.abort();
    } catch {
      /* already stopped */
    }
    this.rec = null;
  }

  /** Mic frames → 40 ms PCM16 packets. */
  private capture(frame: Float32Array) {
    if (this.muted || !this.micCtx) return;
    this.pending.push(frame);
    this.pendingLen += frame.length;
    if (this.pendingLen < 640) return;
    const pcm = new Int16Array(this.pendingLen);
    let o = 0;
    for (const f of this.pending) {
      for (let i = 0; i < f.length; i++) {
        const v = Math.max(-1, Math.min(1, f[i]!));
        pcm[o++] = v < 0 ? v * 0x8000 : v * 0x7fff;
      }
    }
    this.pending = [];
    this.pendingLen = 0;
    this.out(pcm.buffer);
  }

  /** 24 kHz PCM16 chunk → scheduled right after the previous one (no gaps, no overlap). */
  private play(buf: ArrayBuffer) {
    const ctx = this.playCtx;
    if (!ctx || !this.outGain) return;
    const pcm = new Int16Array(buf);
    if (!pcm.length) return;
    const audio = ctx.createBuffer(1, pcm.length, 24000);
    const ch = audio.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i]! / 0x8000;
    this.schedule(audio);
  }

  private schedule(audio: AudioBuffer) {
    const ctx = this.playCtx!;
    const src = ctx.createBufferSource();
    src.buffer = audio;
    src.connect(this.outGain!);
    const at = Math.max(ctx.currentTime + 0.03, this.nextTime);
    src.start(at);
    this.nextTime = at + audio.duration;
    this.sources.add(src);
    if (this.sources.size === 1) this.cb.onSpeaking?.(true);
    src.onended = () => {
      this.sources.delete(src);
      if (!this.sources.size) this.cb.onSpeaking?.(false);
    };
  }

  /** Stop everything AYRA was saying, immediately. */
  flush() {
    for (const s of this.sources) {
      try {
        s.onended = null;
        s.stop();
      } catch {
        /* already stopped */
      }
    }
    this.sources.clear();
    this.nextTime = 0;
    this.agentTurnOpen = false;
    this.cb.onSpeaking?.(false);
  }

  private async loadBridges() {
    const ctx = this.playCtx;
    if (!ctx) return;
    for (const text of ["One moment.", "Let me check that.", "Sure, on it.", "Give me a second.", "Okay, working on it."]) {
      try {
        const r = await fetch(`${API_BASE}/v1/tts`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text, voice: `gemini:${this.voice}`, rate: 1 }),
        });
        if (r.ok) this.bridges.set(text, await ctx.decodeAudioData(await r.arrayBuffer()));
      } catch {
        /* no bridge audio: the model's own reply still comes */
      }
    }
  }

  private playBridge(text: string) {
    if (this.sources.size || this.turns?.inTurn) return;   // already talking, or the user has the floor
    const b = this.bridges.get(text) ?? [...this.bridges.values()][0];
    if (b) this.schedule(b);
  }

  setMuted(on: boolean) {
    this.muted = on;
    if (on) {
      this.pending = [];
      this.pendingLen = 0;
      if (this.turns?.inTurn) this.sendCtl("activity_end");
      this.turns?.reset();
      this.turns?.stop();
    } else this.turns?.start();
  }

  /** A typed message into the same live conversation. */
  sendText(text: string) {
    this.out(JSON.stringify({ t: "text", text }));
  }

  setVolume(v: number) {
    if (this.outGain) this.outGain.gain.value = Math.max(0, Math.min(2, v));
  }

  private loopLevels() {
    const a = new Float32Array(512);
    const level = (an: AnalyserNode | null): number => {
      if (!an) return 0;
      an.getFloatTimeDomainData(a);
      let sum = 0;
      for (let i = 0; i < a.length; i++) sum += a[i]! * a[i]!;
      const rms = Math.sqrt(sum / a.length);
      return Math.min(1, Math.max(0, (Math.log10(rms + 1e-4) + 2.6) / 2));
    };
    const tick = () => {
      this.raf = requestAnimationFrame(tick);
      inputLevel.current = this.muted ? 0 : level(this.inAnalyser);
      outputLevel.current = this.sources.size ? level(this.outAnalyser) : 0;
    };
    this.raf = requestAnimationFrame(tick);
  }

  stop() {
    this.closedByUs = true;
    this.ready = false;
    this.outbox = [];
    this.turns?.stop();
    this.turns = null;
    this.stopAsrHead();
    neuralVad.stop();
    this.heard = [];
    this.turnBase = 0;
    cancelAnimationFrame(this.raf);
    this.flush();
    try {
      this.ws?.send(JSON.stringify({ t: "end" }));
    } catch {
      /* closing anyway */
    }
    this.ws?.close();
    this.ws = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    void this.micCtx?.close().catch(() => undefined);
    void this.playCtx?.close().catch(() => undefined);
    this.micCtx = null;
    this.playCtx = null;
    this.outGain = null;
    this.inAnalyser = null;
    this.outAnalyser = null;
    this.userText = "";
    this.agentText = "";
    inputLevel.current = 0;
    outputLevel.current = 0;
  }
}

export const liveVoice = new LiveVoice();

// Follow the speaker picked in Settings while a live conversation is running.
useAudioPrefs.subscribe((s, prev) => {
  if (s.speakerDevice?.id !== prev.speakerDevice?.id) void liveVoice.setSinkId(s.speakerDevice?.id ?? "");
});
