/**
 * Per-turn voice latency trace: where the time goes between "the user stopped talking" and "AYRA is audible".
 *
 * Stages are marked with performance.now() as they happen. The first three happen before the server has a turn id,
 * so they collect on a "pending" trace that is bound to the turn when turn.start arrives. Each stage keeps its FIRST
 * mark only (the first token, the first clause…). When playback starts the trace is complete: `finish()` returns the
 * marks and intervals, which voice.ts sends inside the existing {t:'metric'} message and posts to /v1/voice/latency.
 */
import { API_BASE } from "./api";

export const STAGES = [
  "speechEnd",
  "finalTranscript",
  "sent",
  "firstToken",
  "firstClauseQueued",
  "ttsRequest",
  "ttsBytes",
  "playbackStart",
] as const;
export type Stage = (typeof STAGES)[number];
export type Marks = Partial<Record<Stage, number>>;

export interface TraceSummary {
  /** stage → ms since the earliest mark */
  at: Partial<Record<Stage, number>>;
  /** stage → ms since the previous stage present in this turn (canonical order) */
  segments: Partial<Record<Stage, number>>;
  /** speechEnd → playbackStart, when both exist */
  totalMs: number | null;
}

const PENDING = "__pending__";
const MAX_TRACES = 40;
/** a pending trace older than this is stale (the request never got a turn) */
const PENDING_TTL_MS = 30_000;

const round1 = (n: number) => Math.round(n * 10) / 10;

/** Intervals from raw marks (pure). */
export function summarize(marks: Marks): TraceSummary {
  const present = STAGES.filter((s) => typeof marks[s] === "number" && Number.isFinite(marks[s]!));
  const at: TraceSummary["at"] = {};
  const segments: TraceSummary["segments"] = {};
  if (!present.length) return { at, segments, totalMs: null };
  const origin = Math.min(...present.map((s) => marks[s]!));
  let prev: number | null = null;
  for (const s of present) {
    const v = marks[s]!;
    at[s] = round1(v - origin);
    if (prev !== null) segments[s] = round1(Math.max(0, v - prev));
    prev = v;
  }
  const total = marks.speechEnd !== undefined && marks.playbackStart !== undefined ? round1(marks.playbackStart - marks.speechEnd) : null;
  return { at, segments, totalMs: total };
}

export class VoiceTrace {
  private traces = new Map<string, Marks>();
  private pendingAt = 0;
  private now: () => number;

  constructor(now: () => number = () => performance.now()) {
    this.now = now;
  }

  /** Begin a fresh pending trace (a new spoken request). Drops any unbound one. */
  begin(): void {
    this.traces.delete(PENDING);
    this.pendingAt = this.now();
    this.traces.set(PENDING, {});
  }

  /**
   * Mark a stage (first mark wins). Without a turn id the mark goes on the pending trace.
   * `at` lets a caller back-date a stage (e.g. the end of speech, which happened before the transcript).
   */
  mark(stage: Stage, turnId?: string | null, at?: number): void {
    const key = turnId || PENDING;
    let t = this.traces.get(key);
    if (!t) {
      // a turn this client didn't start (typed turn, another tab): only trace it when bound later
      if (key !== PENDING) return;
      this.begin();
      t = this.traces.get(PENDING)!;
    }
    if (t[stage] === undefined) t[stage] = at ?? this.now();
  }

  /** turn.start: the pending trace becomes this turn's trace. Returns false when there was nothing to bind. */
  bind(turnId: string): boolean {
    const p = this.traces.get(PENDING);
    if (!p || this.now() - this.pendingAt > PENDING_TTL_MS || this.traces.has(turnId)) return false;
    this.traces.delete(PENDING);
    this.traces.set(turnId, p);
    while (this.traces.size > MAX_TRACES) this.traces.delete(this.traces.keys().next().value as string);
    return true;
  }

  has(turnId: string): boolean {
    return this.traces.has(turnId);
  }

  marks(turnId?: string | null): Marks {
    return { ...(this.traces.get(turnId || PENDING) ?? {}) };
  }

  summary(turnId?: string | null): TraceSummary {
    return summarize(this.marks(turnId));
  }

  /** Complete a turn's trace and forget it. Null when the turn was not traced. */
  finish(turnId: string): { marks: Marks; summary: TraceSummary } | null {
    const t = this.traces.get(turnId);
    if (!t) return null;
    this.traces.delete(turnId);
    return { marks: { ...t }, summary: summarize(t) };
  }

  /** Abandon a turn (stopped, interrupted). */
  drop(turnId?: string | null): void {
    this.traces.delete(turnId || PENDING);
  }

  reset(): void {
    this.traces.clear();
  }
}

export const voiceTrace = new VoiceTrace();

/** Fire-and-forget POST /v1/voice/latency (telemetry must never disturb the conversation). */
export function postLatency(turnId: string, marks: Marks, engine = "classic"): void {
  if (Object.keys(marks).length < 2 || typeof fetch !== "function") return;
  void fetch(`${API_BASE}/v1/voice/latency`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ turnId, engine, marks }),
    keepalive: true,
  }).catch(() => undefined);
}

export interface StageStat {
  stage: Stage;
  n: number;
  p50: number | null;
  p95: number | null;
  segP50: number | null;
  segP95: number | null;
}
export interface LatencyReport {
  turns: number;
  stages: StageStat[];
  total: { n: number; p50: number | null; p95: number | null };
  window?: number;
  lastAt?: string | null;
}

export async function fetchLatency(n = 100): Promise<LatencyReport> {
  const res = await fetch(`${API_BASE}/v1/voice/latency?n=${encodeURIComponent(String(n))}`);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return (await res.json()) as LatencyReport;
}

export const STAGE_LABELS: Record<Stage, string> = {
  speechEnd: "You stopped talking",
  finalTranscript: "Transcript final",
  sent: "Sent to AYRA",
  firstToken: "First word of the answer",
  firstClauseQueued: "First phrase queued",
  ttsRequest: "Voice requested",
  ttsBytes: "Voice audio arrived",
  playbackStart: "AYRA audible",
};
