/*
 * Init script injected before any app code. Records everything ARIA "says" and every mic grab,
 * so specs can assert on audio behaviour without speakers or a human.
 *
 *  window.__qa.spoken      [{engine:"server"|"browser", text, t}]  — a clause actually STARTED playing
 *  window.__qa.ttsRequests [{text, t}]                               — POST /v1/tts synthesis requests
 *  window.__qa.playing()   number of clauses currently audible
 *  window.__qa.micLive()   true while any getUserMedia track is live
 *  window.__qa.asrRunning()true while a (fake) SpeechRecognition session is running
 *  window.__qa.say(text, {final})  inject a recognition result into the running recogniser
 *  window.__qa.sockets     every WebSocket the app opened (to simulate drops)
 *
 * Browser speechSynthesis is replaced by a timed fake (40 ms/char) because headless Chrome has no voices;
 * server TTS (Piper via /v1/tts → Web Audio) is REAL — we only observe it.
 */
(() => {
  if (window.__qa) return;
  const now = () => performance.now();
  const qa = {
    spoken: [],
    ttsRequests: [],
    audioStops: [],
    asr: [],
    recs: [],
    streams: [],
    sockets: [],
    alerts: [],
    _playing: new Set(),
  };
  window.__qa = qa;
  qa.playing = () => qa._playing.size + (fakeSynth._cur ? 1 : 0);
  qa.micLive = () => qa.streams.some((s) => s.getTracks().some((t) => t.readyState === "live"));
  qa.asrRunning = () => qa.recs.some((r) => r._running);
  qa.mark = () => now();
  qa.spokenSince = (t) => qa.spoken.filter((s) => s.t >= t);

  // XSS canary: any alert()/confirm() call is recorded (and never blocks)
  window.alert = (m) => qa.alerts.push(String(m));
  window.__xss = (m) => qa.alerts.push("xss:" + String(m));

  /* ---------------- browser speechSynthesis (fake, timed) ---------------- */
  class FakeUtterance extends EventTarget {
    constructor(text) {
      super();
      this.text = text ?? "";
      this.voice = null;
      this.lang = "en-GB";
      this.rate = 1;
      this.pitch = 1;
      this.volume = 1;
      this.onstart = this.onend = this.onerror = this.onboundary = this.onpause = this.onresume = this.onmark = null;
    }
  }
  const voices = [{ name: "QA Voice (en-GB)", lang: "en-GB", voiceURI: "qa-voice", localService: true, default: true }];
  const fakeSynth = {
    speaking: false,
    pending: false,
    paused: false,
    onvoiceschanged: null,
    _q: [],
    _cur: null,
    _timer: null,
    getVoices: () => voices,
    speak(u) {
      this._q.push(u);
      this.pending = this._q.length > 0;
      if (!this._cur) this._next();
    },
    _next() {
      const u = this._q.shift() ?? null;
      this._cur = u;
      this.speaking = !!u;
      this.pending = this._q.length > 0;
      if (!u) return;
      setTimeout(() => {
        if (this._cur !== u) return;
        qa.spoken.push({ engine: "browser", text: u.text, t: now() });
        u.onstart?.(new Event("start"));
        this._timer = setTimeout(() => {
          if (this._cur !== u) return;
          u.onend?.(new Event("end"));
          this._next();
        }, Math.max(300, u.text.length * 40));
      }, 5);
    },
    cancel() {
      const cur = this._cur;
      this._q = [];
      this._cur = null;
      this.speaking = this.pending = false;
      clearTimeout(this._timer);
      if (cur) qa.audioStops.push({ engine: "browser", text: cur.text, t: now() });
    },
    pause() {},
    resume() {},
    addEventListener() {},
    removeEventListener() {},
  };
  try {
    Object.defineProperty(window, "speechSynthesis", { value: fakeSynth, configurable: true });
    Object.defineProperty(window, "SpeechSynthesisUtterance", { value: FakeUtterance, configurable: true, writable: true });
  } catch (e) {
    console.warn("qa: could not stub speechSynthesis", e);
  }

  /* ---------------- server TTS → Web Audio (real, observed) ---------------- */
  const abText = new WeakMap();
  const bufText = new WeakMap();
  const origFetch = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (/\/v1\/tts(\?|$)/.test(url) && (init?.method ?? "GET").toUpperCase() === "POST") {
      let text = "";
      try {
        text = JSON.parse(String(init.body)).text ?? "";
      } catch {
        /* ignore */
      }
      qa.ttsRequests.push({ text, t: now() });
      const res = await origFetch(input, init);
      const origAb = res.arrayBuffer.bind(res);
      res.arrayBuffer = async () => {
        const ab = await origAb();
        abText.set(ab, text);
        return ab;
      };
      return res;
    }
    return origFetch(input, init);
  };
  const BAC = window.BaseAudioContext ?? window.AudioContext;
  const origDecode = BAC.prototype.decodeAudioData;
  BAC.prototype.decodeAudioData = function (ab, ...rest) {
    const text = abText.get(ab);
    const p = origDecode.call(this, ab, ...rest);
    return p.then((buf) => {
      if (text !== undefined) bufText.set(buf, text);
      return buf;
    });
  };
  const SrcProto = window.AudioBufferSourceNode.prototype;
  const origStart = SrcProto.start;
  const origStop = SrcProto.stop;
  SrcProto.start = function (...a) {
    const text = this.buffer ? bufText.get(this.buffer) : undefined;
    if (text !== undefined) {
      qa.spoken.push({ engine: "server", text, t: now() });
      qa._playing.add(this);
      this.addEventListener("ended", () => qa._playing.delete(this));
    }
    return origStart.apply(this, a);
  };
  SrcProto.stop = function (...a) {
    if (qa._playing.has(this)) {
      qa._playing.delete(this);
      qa.audioStops.push({ engine: "server", text: bufText.get(this.buffer), t: now() });
    }
    return origStop.apply(this, a);
  };

  /* ---------------- microphone ---------------- */
  const md = navigator.mediaDevices;
  if (md?.getUserMedia) {
    const origGum = md.getUserMedia.bind(md);
    md.getUserMedia = async (c) => {
      const s = await origGum(c);
      qa.streams.push(s);
      return s;
    };
  }

  /* ---------------- speech recognition (fake, scriptable) ---------------- */
  class FakeRecognition extends EventTarget {
    constructor() {
      super();
      this.lang = "en-US";
      this.continuous = false;
      this.interimResults = false;
      this.maxAlternatives = 1;
      this._running = false;
      this.onstart = this.onend = this.onresult = this.onerror = this.onspeechstart = this.onspeechend = null;
      qa.recs.push(this);
    }
    start() {
      if (this._running) throw new DOMException("recognition has already started", "InvalidStateError");
      this._running = true;
      qa.asr.push({ op: "start", continuous: this.continuous, t: now() });
      setTimeout(() => this.onstart?.(new Event("start")), 0);
    }
    stop() {
      if (!this._running) return;
      this._running = false;
      qa.asr.push({ op: "stop", t: now() });
      setTimeout(() => this.onend?.(new Event("end")), 20);
    }
    abort() {
      if (!this._running) return;
      this._running = false;
      qa.asr.push({ op: "abort", t: now() });
      setTimeout(() => this.onend?.(new Event("end")), 0);
    }
  }
  window.SpeechRecognition = FakeRecognition;
  window.webkitSpeechRecognition = FakeRecognition;
  qa.say = (text, opts = {}) => {
    const rec = [...qa.recs].reverse().find((r) => r._running);
    if (!rec) return false;
    const final = opts.final !== false;
    rec.onspeechstart?.(new Event("speechstart"));
    const alt = { transcript: text, confidence: 0.95 };
    const result = Object.assign([alt], { isFinal: final, length: 1 });
    rec.onresult?.({ resultIndex: 0, results: { length: 1, 0: result } });
    return true;
  };

  /* ---------------- WebSocket tracking ---------------- */
  const OrigWS = window.WebSocket;
  class TrackedWS extends OrigWS {
    constructor(...a) {
      super(...a);
      qa.sockets.push(this);
    }
  }
  window.WebSocket = TrackedWS;
})();
