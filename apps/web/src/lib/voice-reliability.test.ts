/**
 * Voice reliability: TTS queue / speech policy / dedupe / stop logic.
 * Browser audio is faked: AudioContext (sources are recorded, never audible), fetch (/v1/tts, controllable),
 * speechSynthesis, and the session connection (events are injected through its listener).
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { SessionEvent } from "../contracts/events";

/* ---------------- fakes ---------------- */

const h = vi.hoisted(() => ({
  listeners: [] as ((e: unknown, meta: { replay: boolean }) => void)[],
  sent: [] as { t: string; heardText?: string }[],
  wsOpen: true,
  submitText: null as unknown as import("vitest").Mock<(...a: unknown[]) => Promise<{ turnId: string }>>,
  voiceIntent: (async () => {
    throw new Error("offline");
  }) as (text: string, state: string) => Promise<{ intent: string; confidence: number }>,
}));

vi.mock("./connection", () => ({
  connection: {
    id: "s1",
    onEvent: (fn: (e: unknown, meta: { replay: boolean }) => void) => {
      h.listeners.push(fn);
      return () => undefined;
    },
    send: (m: { t: string }) => {
      h.sent.push(m);
      return h.wsOpen;
    },
    whenReady: async () => "s1",
  },
}));

vi.mock("./api", async () => {
  const { vi: v } = await import("vitest");
  h.submitText = v.fn(async () => ({ turnId: "t-default" }));
  return {
    API_BASE: "",
    api: {
      submitText: (...a: unknown[]) => h.submitText(...a),
      interrupt: v.fn(async () => ({ ok: true })),
      voiceIntent: (text: string, state: string) => h.voiceIntent(text, state),
    },
    transcribe: v.fn(),
    ApiError: class ApiError extends Error {
      status = 0;
    },
  };
});

interface FakeSource {
  text: string;
  started: boolean;
  stopped: boolean;
  onended: (() => void) | null;
}

const audio = {
  sources: [] as FakeSource[],
  ctxState: "running" as "running" | "suspended",
  resumeGate: null as Promise<void> | null,
  currentTime: 0,
};

class FakeAudioContext {
  get state() {
    return audio.ctxState;
  }
  get currentTime() {
    return audio.currentTime;
  }
  destination = {};
  createAnalyser() {
    return { fftSize: 1024, smoothingTimeConstant: 0, connect() {}, getFloatTimeDomainData() {} };
  }
  createBufferSource() {
    const s: FakeSource & { buffer: { text: string; duration: number } | null; connect(): void; start(): void; stop(): void } = {
      text: "",
      started: false,
      stopped: false,
      onended: null,
      buffer: null,
      connect() {},
      start() {
        s.text = s.buffer!.text;
        s.started = true;
        audio.sources.push(s);
      },
      stop() {
        s.stopped = true;
      },
    };
    return s;
  }
  createOscillator() {
    return { frequency: { value: 0 }, connect: (g: unknown) => g, start() {}, stop() {} };
  }
  createGain() {
    const g = { gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect: () => g };
    return g;
  }
  decodeAudioData(bytes: ArrayBuffer) {
    return Promise.resolve({ text: new TextDecoder().decode(bytes), duration: 2 });
  }
  resume() {
    const gate = audio.resumeGate ?? Promise.resolve();
    return gate.then(() => {
      audio.ctxState = "running";
    });
  }
  close() {
    return Promise.resolve();
  }
}

interface FetchCall {
  text: string;
  signal: AbortSignal;
  resolve: () => void;
  aborted: boolean;
}
const net = { calls: [] as FetchCall[], auto: true };

function fakeFetch(_url: string, init: { body: string; signal: AbortSignal }) {
  const text = (JSON.parse(init.body) as { text: string }).text;
  return new Promise((resolve, reject) => {
    const call: FetchCall = {
      text,
      signal: init.signal,
      aborted: false,
      resolve: () => resolve({ ok: true, arrayBuffer: async () => new TextEncoder().encode(text).buffer }),
    };
    init.signal.addEventListener("abort", () => {
      call.aborted = true;
      reject(new DOMException("aborted", "AbortError"));
    });
    net.calls.push(call);
    if (net.auto) call.resolve();
  });
}

const winListeners = new Map<string, ((e: unknown) => void)[]>();
const speechSynth = { cancel: vi.fn(), speak: vi.fn(), getVoices: () => [], pause() {}, resume() {}, speaking: false, paused: false };

vi.stubGlobal("window", {
  AudioContext: FakeAudioContext,
  speechSynthesis: speechSynth,
  addEventListener: (t: string, fn: (e: unknown) => void) => winListeners.set(t, [...(winListeners.get(t) ?? []), fn]),
  matchMedia: () => ({ matches: true, addEventListener() {} }),
  location: { hash: "" },
});
vi.stubGlobal("document", {
  visibilityState: "visible",
  addEventListener: (t: string, fn: (e: unknown) => void) => winListeners.set(`doc:${t}`, [...(winListeners.get(`doc:${t}`) ?? []), fn]),
  documentElement: { dataset: {} },
  querySelector: () => null,
});
vi.stubGlobal("history", { replaceState() {} });
vi.stubGlobal("fetch", fakeFetch);
vi.stubGlobal("requestAnimationFrame", () => 0);
vi.stubGlobal("cancelAnimationFrame", () => undefined);

/** let promise chains (fetch → decode → play) settle */
const flush = async (n = 12) => {
  for (let i = 0; i < n; i++) await Promise.resolve();
};

const played = () => audio.sources.map((s) => s.text);
const endCurrent = async () => {
  const s = audio.sources.find((x) => x.started && !x.stopped && x.onended);
  if (!s) return;
  s.stopped = true; // played to the end
  s.onended?.();
  await flush();
};

/* ---------------- modules under test (imported after the globals exist) ---------------- */

type TtsMod = typeof import("./tts");
type VoiceMod = typeof import("./voice");
type QMod = typeof import("./ttsQueue");
let Tts: TtsMod["Tts"];
let voiceMod: VoiceMod;
let Q: QMod;
let useUi: typeof import("../store/ui")["useUi"];
let setUi: typeof import("../store/ui")["setUi"];

beforeAll(async () => {
  ({ Tts } = await import("./tts"));
  Q = await import("./ttsQueue");
  ({ useUi, setUi } = await import("../store/ui"));
  voiceMod = await import("./voice");
  voiceMod.voice.init();
  setUi({ helpOpen: false });
});

beforeEach(() => {
  audio.sources = [];
  audio.ctxState = "running";
  audio.resumeGate = null;
  audio.currentTime = 0;
  net.calls = [];
  net.auto = true;
  h.sent.length = 0;
  speechSynth.cancel.mockClear();
});

afterEach(() => {
  voiceMod?.voice.stopSpeaking();
  setUi({ voiceMode: false, handsFree: false, speakReplies: true, ttsEngine: "auto" });
  voiceMod?.useVoice.setState({ readAloudTyped: false, micDenied: false });
});

function makeTts() {
  const speaking: boolean[] = [];
  const tts = new Tts({ onSpeakingChange: (v) => speaking.push(v), onFirstAudio: () => undefined });
  return { tts, speaking };
}

let seq = 1000;
function emit(e: Record<string, unknown>, replay = false) {
  const evt = { sessionId: "s1", seq: ++seq, ts: new Date().toISOString(), turnId: (e.turnId as string) ?? null, ...e } as unknown as SessionEvent;
  for (const l of h.listeners) l(evt, { replay });
}

/* ================= Tts engine ================= */

describe("Tts: dedupe", () => {
  it("llm.done after tokens does not re-speak what the tokens already queued", async () => {
    const { tts } = makeTts();
    tts.pushToken("a1", "Hello there. ");
    tts.pushToken("a1", "The weather today is sunny and warm, with a light breeze. ");
    tts.finish("a1", "Hello there. The weather today is sunny and warm, with a light breeze. Enjoy it.");
    await flush();
    for (let i = 0; i < 4; i++) await endCurrent();
    // only the tail the tokens never carried is added
    expect(played()).toEqual(["Hello there.", "The weather today is sunny and warm, with a light breeze.", "Enjoy it."]);
    expect(net.calls.map((c) => c.text)).toEqual(played());
  });

  it("llm.done with a trailing-space mismatch (AYRA say() follow-ups) adds nothing", async () => {
    const { tts } = makeTts();
    tts.pushToken("a2", "Done. ");
    tts.pushToken("a2", "I sent the email. ");
    tts.finish("a2", "Done. I sent the email.");
    await flush();
    await endCurrent();
    await endCurrent();
    expect(played()).toEqual(["Done.", "I sent the email."]);
  });

  it("an ack identical to the first clause is spoken once", async () => {
    const { tts } = makeTts();
    tts.speakNow("Let me check that.", "a3");
    tts.pushToken("a3", "Let me check that. ");
    tts.finish("a3", "Let me check that. It is 42.");
    await flush();
    await endCurrent();
    await endCurrent();
    await endCurrent();
    expect(played()).toEqual(["Let me check that.", "It is 42."]);
  });

  it("a second llm.done (or a replayed one) for a finished turn is ignored", async () => {
    const { tts } = makeTts();
    tts.finish("a4", "Only once.");
    await flush();
    await endCurrent();
    tts.finish("a4", "Only once.");
    tts.pushToken("a4", "Only once. ");
    await flush();
    expect(played()).toEqual(["Only once."]);
    expect(net.calls).toHaveLength(1);
  });
});

describe("Tts: stop", () => {
  it("isActive is true while the first clause is still being synthesised (not yet speaking)", async () => {
    net.auto = false;
    const { tts } = makeTts();
    tts.pushToken("b1", "First clause. ");
    await flush();
    expect(tts.isSpeaking).toBe(false);
    expect(tts.isActive).toBe(true);
  });

  it("cancel aborts the pending /v1/tts fetch of the head clause and every prefetch", async () => {
    net.auto = false;
    const { tts } = makeTts();
    tts.pushToken("b2", "One. ");
    tts.pushToken("b2", "Two is a longer clause that keeps going for a while. ");
    tts.pushToken("b2", "Three is another longer clause that keeps going too. ");
    await flush();
    expect(net.calls.length).toBeGreaterThanOrEqual(2);
    tts.cancel();
    expect(net.calls.every((c) => c.aborted)).toBe(true);
    for (const c of net.calls) c.resolve();
    await flush();
    expect(played()).toEqual([]);
    expect(tts.isActive).toBe(false);
  });

  it("tokens and llm.done arriving after cancel are never spoken", async () => {
    const { tts } = makeTts();
    tts.pushToken("b3", "Before stop. ");
    await flush();
    expect(played()).toEqual(["Before stop."]);
    tts.cancel();
    expect(audio.sources[0]!.stopped).toBe(true);
    tts.pushToken("b3", "After stop, still streaming. ");
    tts.finish("b3", "Before stop. After stop, still streaming. The end.");
    tts.speakNow("ack after stop", "b3");
    await flush();
    expect(played()).toEqual(["Before stop."]);
    expect(net.calls).toHaveLength(1);
  });

  it("cancel while the AudioContext is resuming does not start playback", async () => {
    audio.ctxState = "suspended";
    let open!: () => void;
    audio.resumeGate = new Promise<void>((r) => (open = r));
    const { tts } = makeTts();
    tts.pushToken("b4", "Resume race. ");
    await flush();
    tts.cancel();
    open();
    await flush();
    expect(played()).toEqual([]);
  });

  it("cancel cancels browser speech too", () => {
    const { tts } = makeTts();
    tts.cancel();
    expect(speechSynth.cancel).toHaveBeenCalled();
  });

  it("dropTurn stops that turn's audio and aborts its fetches, other turns continue", async () => {
    net.auto = false;
    const { tts } = makeTts();
    tts.speakNow("Other turn speech.", "c2");
    tts.pushToken("c1", "Dropped turn clause. ");
    await flush();
    net.calls[0]!.resolve();
    await flush();
    expect(played()).toEqual(["Other turn speech."]);
    tts.dropTurn("c1");
    expect(net.calls[1]!.aborted).toBe(true);
    await endCurrent();
    tts.pushToken("c1", "More for the dropped turn. ");
    await flush();
    expect(played()).toEqual(["Other turn speech."]);
  });
});

describe("Tts: barge-in heard text", () => {
  it("reports completed clauses plus the current one cut at a word boundary by playback position", async () => {
    const { tts } = makeTts();
    tts.pushToken("d1", "First part. ");
    tts.pushToken("d1", "The penalty is capped at eight percent of the total, ");
    await flush();
    await endCurrent(); // clause 1 played fully
    expect(played()).toHaveLength(2);
    audio.currentTime = 1; // 1 s of a 2 s clause → about half
    const heard = tts.cancel();
    expect(heard.startsWith("First part. The penalty is capped")).toBe(true);
    expect(heard).not.toContain("total");
  });

  it("reports nothing that was only queued", async () => {
    net.auto = false;
    const { tts } = makeTts();
    tts.pushToken("d2", "Never played. ");
    await flush();
    expect(tts.cancel()).toBe("");
  });
});

/* ================= pure helpers ================= */

describe("speech policy", () => {
  const base = { speakReplies: true, voiceMode: false, handsFree: false, readAloudTyped: false };
  it("typed turns are silent by default and spoken with Read aloud", () => {
    expect(Q.speechAllowed({ ...base, origin: "text" })).toBe(false);
    expect(Q.speechAllowed({ ...base, origin: "text", readAloudTyped: true })).toBe(true);
  });
  it("voice turns and voice mode speak; replays and the master switch never", () => {
    expect(Q.speechAllowed({ ...base, origin: "voice" })).toBe(true);
    expect(Q.speechAllowed({ ...base, origin: "aria", voiceMode: true })).toBe(true);
    expect(Q.speechAllowed({ ...base, origin: "replay", voiceMode: true })).toBe(false);
    expect(Q.speechAllowed({ ...base, origin: "voice", speakReplies: false })).toBe(false);
  });
  it("AYRA-initiated speech needs voice mode, hands-free or Read aloud", () => {
    expect(Q.speechAllowed({ ...base, origin: "aria" })).toBe(false);
    expect(Q.speechAllowed({ ...base, origin: "aria", handsFree: true })).toBe(true);
    expect(Q.speechAllowed({ ...base, origin: "aria", readAloudTyped: true })).toBe(true);
  });
});

describe("echo guard", () => {
  it("matches what AYRA is saying, fuzzily", () => {
    const spoken = ["The weather in London is cloudy with light rain,", "highs of fourteen degrees."];
    expect(Q.isLikelyEcho("weather in london is cloudy", spoken)).toBe(true);
    expect(Q.isLikelyEcho("the weathers in London cloudy light rains", spoken)).toBe(true);
    expect(Q.isLikelyEcho("stop that and open youtube", spoken)).toBe(false);
    expect(Q.isLikelyEcho("stop", spoken)).toBe(false);
    expect(Q.isLikelyEcho("anything", [])).toBe(false);
  });
});

describe("hands-free restart backoff", () => {
  it("backs off on quick failures and gives up after the cap", async () => {
    const { RestartBackoff } = await import("./asr");
    const b = new RestartBackoff(4, [0, 100, 200, 400], 4000);
    expect(b.next(10_000, false)).toBe(0); // healthy long session
    expect(b.next(50, false)).toBe(100);
    expect(b.next(50, false)).toBe(200);
    expect(b.next(50, false)).toBe(400);
    expect(b.next(50, false)).toBeNull(); // runaway loop stopped
    b.reset();
    expect(b.next(50, true)).toBe(0); // results reset it
  });
});

describe("MicMeter", () => {
  it("releases the device when stop() runs while getUserMedia is still pending", async () => {
    const { MicMeter } = await import("./audio");
    const track = { stop: vi.fn() };
    let grant!: (s: unknown) => void;
    vi.stubGlobal("navigator", {
      mediaDevices: { getUserMedia: () => new Promise((r) => (grant = r)) },
    });
    const m = new MicMeter();
    const started = m.start().catch((e: Error) => e.name);
    m.stop();
    grant({ getTracks: () => [track], getAudioTracks: () => [track] });
    expect(await started).toBe("AbortError");
    expect(track.stop).toHaveBeenCalled();
    expect(m.active).toBe(false);
  });
});

/* ================= voice controller (policy + stop wiring) ================= */

describe("voice controller", () => {
  const voice = () => voiceMod.voice;

  it("typed turn is not spoken by default (text still streams to the transcript)", async () => {
    h.submitText.mockResolvedValueOnce({ turnId: "v1" });
    await voice().submitText("what's the weather", "text");
    emit({ t: "turn.start", turnId: "v1", text: "what's the weather", modality: "text" });
    emit({ t: "ack", turnId: "v1", text: "Let me check." });
    emit({ t: "llm.token", turnId: "v1", delta: "It is sunny. " });
    emit({ t: "llm.done", turnId: "v1", text: "It is sunny.", grounded: false });
    await flush();
    expect(net.calls).toHaveLength(0);
    expect(played()).toEqual([]);
  });

  it("typed turn is spoken when Read aloud is on", async () => {
    voice().setReadAloudTyped(true);
    h.submitText.mockResolvedValueOnce({ turnId: "v2" });
    await voice().submitText("tell me a fact", "text");
    emit({ t: "turn.start", turnId: "v2", text: "tell me a fact", modality: "text" });
    emit({ t: "llm.done", turnId: "v2", text: "Honey never spoils.", grounded: false });
    await flush();
    expect(played()).toEqual(["Honey never spoils."]);
  });

  it("voice (push-to-talk) turn is spoken outside voice mode", async () => {
    h.submitText.mockResolvedValueOnce({ turnId: "v3" });
    h.wsOpen = false; // REST path
    await voice().submitText("what time is it", "voice");
    h.wsOpen = true;
    emit({ t: "turn.start", turnId: "v3", text: "what time is it", modality: "voice" });
    emit({ t: "llm.done", turnId: "v3", text: "It is noon.", grounded: false });
    await flush();
    expect(played()).toEqual(["It is noon."]);
  });

  it("duplex: the user's voice makes AYRA yield; the intent model decides what it meant (no word lists)", async () => {
    setUi({ voiceMode: true });
    net.auto = false;
    h.submitText.mockResolvedValueOnce({ turnId: "vd" });
    await voice().submitText("tell me about Mars", "voice");
    emit({ t: "turn.start", turnId: "vd", text: "tell me about Mars", modality: "voice" });
    emit({ t: "llm.token", turnId: "vd", delta: "Mars is the fourth planet from the Sun. " });
    emit({ t: "llm.token", turnId: "vd", delta: "It has the tallest volcano in the solar system. " });
    await flush();
    net.calls[0]!.resolve();
    await flush();
    const v = voice() as unknown as {
      onPartial(t: string): void; onAsrFinal(t: string, at: number): void;
      asr: object; tts: { isPaused: boolean };
    };
    Object.defineProperty(v.asr, "currentMode", { get: () => "handsfree", configurable: true });
    const asked: string[] = [];
    h.voiceIntent = async (text) => {
      asked.push(text);                                       // a semantic model — here, any language/phrasing
      return { intent: /hmm|haan/.test(text) ? "backchannel" : /bas/.test(text) ? "stop" : "new_request", confidence: 0.9 };
    };
    const interrupts = () => h.sent.filter((m) => m.t === "interrupt").length;
    const before = interrupts();
    const settle = () => new Promise((r) => setTimeout(r, 650));

    v.onPartial("hmm haan");                                   // voice over AYRA → it yields at once
    expect(v.tts.isPaused).toBe(true);
    expect(audio.sources[0]!.stopped).toBe(false);
    v.onAsrFinal("hmm haan", Date.now());
    await settle();
    await flush();
    expect(asked).toEqual(["hmm haan"]);
    expect(v.tts.isPaused).toBe(false);                        // a listening signal → AYRA carries on
    expect(interrupts()).toBe(before);

    v.onPartial("bas karo yaar");                              // Hindi "that's enough" — no phrase list involved
    v.onAsrFinal("bas karo yaar", Date.now());
    await settle();
    await flush();
    expect(audio.sources[0]!.stopped).toBe(true);
    expect(interrupts()).toBe(before + 1);
    delete (v.asr as { currentMode?: unknown }).currentMode;
    h.voiceIntent = async () => {
      throw new Error("offline");
    };
    setUi({ voiceMode: false });
  });

  it("end call while tokens are still streaming → nothing further is played, server interrupted", async () => {
    setUi({ voiceMode: true });
    net.auto = false;
    h.submitText.mockResolvedValueOnce({ turnId: "v4" });
    await voice().submitText("explain black holes", "voice");
    emit({ t: "turn.start", turnId: "v4", text: "explain black holes", modality: "voice" });
    emit({ t: "llm.token", turnId: "v4", delta: "Black holes are regions of spacetime. " });
    emit({ t: "llm.token", turnId: "v4", delta: "Gravity there is so strong that nothing escapes, " });
    await flush();
    net.calls[0]!.resolve();
    await flush();
    expect(played()).toEqual(["Black holes are regions of spacetime."]);
    const sourcesBefore = audio.sources.length;

    voice().endVoiceMode(); // the End button
    expect(useUi.getState().voiceMode).toBe(false);
    expect(audio.sources[0]!.stopped).toBe(true);
    expect(net.calls.slice(1).every((c) => c.aborted)).toBe(true);
    expect(h.sent.filter((m) => m.t === "interrupt")).toHaveLength(1);
    expect(voiceMod.useVoice.getState().outputActive).toBe(false);

    // the server keeps streaming the in-flight turn
    emit({ t: "llm.token", turnId: "v4", delta: "not even light. It warps time. " });
    emit({ t: "llm.done", turnId: "v4", text: "Black holes are regions of spacetime. Gravity there is so strong that nothing escapes, not even light. It warps time.", grounded: false });
    emit({ t: "turn.end", turnId: "v4", ok: true, interrupted: true });
    for (const c of net.calls) c.resolve();
    await flush();
    expect(audio.sources.length).toBe(sourcesBefore);
    expect(net.calls.filter((c) => !c.aborted)).toHaveLength(1);
  });

  it("end call while still thinking (before turn.start / first token) → the late answer is never spoken", async () => {
    setUi({ voiceMode: true });
    let reply!: (v: { turnId: string }) => void;
    h.submitText.mockReturnValueOnce(new Promise((r) => (reply = r)));
    h.wsOpen = false;
    const pending = voice().submitText("long question", "voice");
    h.wsOpen = true;
    await flush();
    voice().endVoiceMode();
    reply({ turnId: "v5" });
    await pending;
    emit({ t: "turn.start", turnId: "v5", text: "long question", modality: "voice" });
    emit({ t: "ack", turnId: "v5", text: "One moment." });
    emit({ t: "llm.done", turnId: "v5", text: "Here is the long answer.", grounded: false });
    await flush();
    expect(played()).toEqual([]);
  });

  it("AYRA-initiated follow-ups after the call ended are not spoken in chat", async () => {
    setUi({ voiceMode: true });
    voice().endVoiceMode();
    // say(): fresh turnId, no turn.start
    emit({ t: "llm.token", turnId: "aria-1", delta: "Your email was sent. " });
    emit({ t: "llm.done", turnId: "aria-1", text: "Your email was sent.", grounded: false });
    emit({ t: "proactive", watcherId: "w1", text: "Heads up, rain soon.", channel: "speak" });
    await flush();
    expect(played()).toEqual([]);
  });

  it("AYRA-initiated follow-ups are spoken while voice mode is open", async () => {
    setUi({ voiceMode: true });
    emit({ t: "llm.token", turnId: "aria-2", delta: "Your task finished. " });
    emit({ t: "llm.done", turnId: "aria-2", text: "Your task finished.", grounded: false });
    await flush();
    expect(played()).toEqual(["Your task finished."]);
  });

  it("timers speak only under the policy", async () => {
    emit({ t: "proactive", watcherId: "tm", text: "Timer done.", channel: "speak", source: "timer" });
    await flush();
    expect(played()).toEqual([]);
    voice().setReadAloudTyped(true);
    emit({ t: "proactive", watcherId: "tm", text: "Timer done.", channel: "speak", source: "timer" });
    await flush();
    expect(played()).toEqual(["Timer done."]);
  });

  it("replayed history (resync after reconnect) is never spoken", async () => {
    setUi({ voiceMode: true });
    emit({ t: "turn.start", turnId: "r1", text: "old", modality: "voice" }, true);
    emit({ t: "llm.token", turnId: "r1", delta: "Old answer. " }, true);
    emit({ t: "llm.done", turnId: "r1", text: "Old answer.", grounded: false }, true);
    // live tail of the replayed turn
    emit({ t: "llm.token", turnId: "r1", delta: "Live continuation. " });
    await flush();
    expect(played()).toEqual([]);
  });

  it("global Stop silences queued items; a second Stop sends no second interrupt", async () => {
    net.auto = false;
    h.submitText.mockResolvedValueOnce({ turnId: "v6" });
    h.wsOpen = false;
    await voice().submitText("read me the news", "voice");
    h.wsOpen = true;
    emit({ t: "turn.start", turnId: "v6", text: "read me the news", modality: "voice" });
    emit({ t: "llm.token", turnId: "v6", delta: "Headline one. Headline two is a longer sentence than the first. " });
    await flush();
    expect(voiceMod.useVoice.getState().outputActive).toBe(true);
    voice().stopSpeaking();
    voice().stopSpeaking();
    expect(net.calls.every((c) => c.aborted)).toBe(true);
    expect(h.sent.filter((m) => m.t === "interrupt")).toHaveLength(1);
    emit({ t: "llm.token", turnId: "v6", delta: "Headline three. " });
    for (const c of net.calls) c.resolve();
    await flush();
    expect(played()).toEqual([]);
  });

  it("Esc silences speech", async () => {
    voice().setReadAloudTyped(true);
    h.submitText.mockResolvedValueOnce({ turnId: "v7" });
    await voice().submitText("hi", "text");
    emit({ t: "turn.start", turnId: "v7", text: "hi", modality: "text" });
    emit({ t: "llm.token", turnId: "v7", delta: "Hello! How can I help you today? " });
    await flush();
    expect(played()).toHaveLength(1);
    for (const fn of winListeners.get("keydown") ?? []) fn({ key: "Escape", defaultPrevented: false });
    expect(audio.sources[0]!.stopped).toBe(true);
    // a typed answer read aloud is silenced but not interrupted, so its text completes
    expect(h.sent.filter((m) => m.t === "interrupt")).toHaveLength(0);
  });

  it("turning off Speak replies silences current speech", async () => {
    setUi({ voiceMode: true });
    emit({ t: "llm.token", turnId: "aria-3", delta: "Something long is being said. " });
    await flush();
    expect(played()).toHaveLength(1);
    setUi({ speakReplies: false });
    expect(audio.sources[0]!.stopped).toBe(true);
  });

  it("closing voice mode leaves hands-free off unless it was on before", async () => {
    setUi({ handsFree: false });
    setUi({ voiceMode: true });
    setUi({ voiceMode: false });
    await flush();
    expect(useUi.getState().handsFree).toBe(false);
  });
});
