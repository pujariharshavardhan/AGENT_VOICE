/**
 * Session connection: POST /v1/sessions → one WebSocket for events.
 *  - tracks `seq`; on a gap or a reconnect, resyncs with GET /events?after=seq
 *  - auto-reconnects with capped exponential backoff + jitter
 *  - never leaves the UI blank: status is always published to the UI store
 */
import type { ClientMessage, SessionEvent } from "../contracts/events";
import { api, ApiError, isUnreachable, resolveWsUrl } from "./api";
import { dispatch, dispatchMany, useSession } from "../store/session";
import { setUi } from "../store/ui";

type Listener = (e: SessionEvent, meta: { replay: boolean }) => void;

const BACKOFF_MS = [500, 1000, 2000, 4000, 8000, 15000];
const PING_MS = 20_000;
/** a push-to-talk edge older than this is not acted on (the key has long since moved) */
const PTT_STALE_MS = 10_000;

class SessionConnection {
  private ws: WebSocket | null = null;
  private sessionId: string | null = null;
  private wsUrl: string | null = null;
  private attempt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private ping: ReturnType<typeof setInterval> | null = null;
  private listeners = new Set<Listener>();
  private started = false;
  private resyncing = false;
  private stopped = false;

  get id(): string | null {
    return this.sessionId;
  }

  get isOpen(): boolean {
    return this.ws?.readyState === WebSocket.OPEN;
  }

  onEvent(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  start(): void {
    if (this.started) return;
    this.started = true;
    this.stopped = false;
    void this.boot();
  }

  stop(): void {
    this.stopped = true;
    this.started = false;
    this.clearTimers();
    this.ws?.close();
    this.ws = null;
  }

  /** Resolves with the session id once one exists (or null after `ms`). */
  whenReady(ms = 5000): Promise<string | null> {
    if (this.sessionId) return Promise.resolve(this.sessionId);
    return new Promise((resolve) => {
      const t0 = Date.now();
      const iv = setInterval(() => {
        if (this.sessionId || Date.now() - t0 > ms) {
          clearInterval(iv);
          resolve(this.sessionId);
        }
      }, 100);
    });
  }

  /** "New chat": drop the current session and start a fresh one. */
  newSession(): void {
    this.clearTimers();
    const ws = this.ws;
    this.ws = null;
    ws?.close();
    this.sessionId = null;
    this.wsUrl = null;
    this.attempt = 0;
    this.stopped = false;
    this.started = true;
    dispatch({ t: "local/reset", sessionId: null });
    void this.boot();
  }

  /** Skip the backoff wait and try again now. */
  retryNow(): void {
    this.clearTimers();
    this.attempt = 0;
    if (!this.sessionId) void this.boot();
    else this.openSocket();
  }

  send(msg: ClientMessage): boolean {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg));
      return true;
    }
    return false;
  }

  private clearTimers() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    if (this.ping) clearInterval(this.ping);
    this.ping = null;
  }

  private scheduleRetry(fn: () => void, detail: string) {
    const base = BACKOFF_MS[Math.min(this.attempt, BACKOFF_MS.length - 1)]!;
    const delay = Math.round(base * (0.8 + Math.random() * 0.4));
    this.attempt++;
    setUi({ nextRetryAt: Date.now() + delay, connectionDetail: detail });
    this.timer = setTimeout(fn, delay);
  }

  private async boot() {
    if (this.stopped) return;
    setUi({ connection: this.attempt === 0 ? "connecting" : "offline" });
    try {
      const s = await api.createSession();
      this.sessionId = s.sessionId;
      this.wsUrl = s.wsUrl;
      this.attempt = 0;
      dispatch({ t: "local/reset", sessionId: s.sessionId });
      setUi({ user: s.user, connectionDetail: null, nextRetryAt: null });
      this.openSocket();
    } catch (e) {
      setUi({ connection: "offline" });
      const detail = isUnreachable(e) ? "Cannot reach AYRA core" : `Core error: ${(e as Error).message}`;
      this.scheduleRetry(() => void this.boot(), detail);
    }
  }

  private openSocket() {
    if (this.stopped || !this.wsUrl) return;
    this.ws?.close();
    let ws: WebSocket;
    try {
      ws = new WebSocket(resolveWsUrl(this.wsUrl));
    } catch {
      this.onSocketLost();
      return;
    }
    this.ws = ws;
    setUi({ connection: this.attempt === 0 ? "connecting" : "reconnecting" });

    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.attempt = 0;
      setUi({ connection: "open", connectionDetail: null, nextRetryAt: null });
      this.ping = setInterval(() => this.send({ t: "ping" }), PING_MS);
      // Anything we missed while disconnected.
      if (useSession.getState().lastSeq > 0) void this.resync();
    };
    ws.onmessage = (m) => {
      if (this.ws !== ws) return;
      let evt: SessionEvent;
      try {
        evt = JSON.parse(typeof m.data === "string" ? m.data : "") as SessionEvent;
      } catch {
        return;
      }
      if (!evt || typeof evt !== "object" || typeof evt.t !== "string") return;
      this.ingest(evt);
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.onSocketLost();
    };
    ws.onerror = () => {
      /* onclose follows */
    };
  }

  private onSocketLost() {
    if (this.ping) clearInterval(this.ping);
    this.ping = null;
    this.ws = null;
    if (this.stopped) return;
    setUi({ connection: this.attempt >= 2 ? "offline" : "reconnecting" });
    this.scheduleRetry(() => this.openSocket(), "Connection lost");
  }

  private ingest(evt: SessionEvent) {
    const lastSeq = useSession.getState().lastSeq;
    if (typeof evt.seq === "number" && evt.seq <= lastSeq) return; // duplicate
    if (typeof evt.seq === "number" && lastSeq > 0 && evt.seq > lastSeq + 1 && !this.resyncing) {
      // Gap: fetch what we missed, then apply this one (the reducer dedupes by seq).
      void this.resync().then(() => this.apply(evt, false));
      return;
    }
    this.apply(evt, false);
  }

  private apply(evt: SessionEvent, replay: boolean) {
    const before = useSession.getState().lastSeq;
    dispatch(evt);
    if (useSession.getState().lastSeq === before) return; // not applied
    if (!replay) this.handlePtt(evt);
    for (const l of this.listeners) {
      try {
        l(evt, { replay });
      } catch (err) {
        console.error("[aria] event listener failed", err);
      }
    }
  }

  /**
   * Global push-to-talk shortcut held/released on the AYRA host ('ptt' {held}; sent as ui {action:'ptt'} until
   * the event type is registered server-side). Live events only — history is never replayed into the mic — and
   * a stale edge (delivered long after the key moved) is ignored.
   */
  private handlePtt(evt: SessionEvent) {
    const e = evt as unknown as { t: string; action?: string; held?: unknown; ts?: string };
    if (!(e.t === "ptt" || (e.t === "ui" && e.action === "ptt")) || typeof e.held !== "boolean") return;
    const sentAt = e.ts ? Date.parse(e.ts) : NaN;
    if (Number.isFinite(sentAt) && Date.now() - sentAt > PTT_STALE_MS) return;
    const held = e.held;
    // lazy: voice.ts imports this module, so load it on demand rather than at module evaluation
    void import("./voice").then(({ voice }) => voice.hotkeyPtt(held)).catch(() => undefined);
  }

  private async resync() {
    if (!this.sessionId || this.resyncing) return;
    this.resyncing = true;
    try {
      const after = useSession.getState().lastSeq;
      const events = await api.resync(this.sessionId, after);
      events.sort((a, b) => a.seq - b.seq);
      const fresh = events.filter((e) => e.seq > after);
      dispatchMany(fresh);
      for (const e of fresh) for (const l of this.listeners) l(e, { replay: true });
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        // Session is gone on the server (restart). Start a fresh one.
        this.sessionId = null;
        this.wsUrl = null;
        this.ws?.close();
        this.ws = null;
        this.attempt = 0;
        void this.boot();
      }
    } finally {
      this.resyncing = false;
    }
  }
}

export const connection = new SessionConnection();
