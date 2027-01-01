/** Pure formatting for the provider failover ladder (GET /v1/providers → `ladder`, or `inference.ladder` on
 *  /v1/status). Each rung is {id, model, state, restingFor, reason?}; restingFor is seconds, or null while a
 *  rung is rested "until the key changes" (auth failures). */

export type LadderState = "ok" | "resting";

export interface LadderRung {
  id: string;
  model: string;
  state: LadderState;
  restingFor: number | null;
  kind?: string;
  reason?: string | null;
}

export type ChipTone = "ok" | "warn" | "danger" | "muted";

const NAMES: Record<string, string> = {
  "anthropic:primary": "Claude",
  "anthropic:fast": "Claude (fast)",
  "anthropic:fallback": "Claude",
  "openai-compatible": "OpenAI-compatible",
  local: "Local engine",
};

const REASONS: Record<string, string> = {
  quota: "rate limited",
  unavailable: "overloaded or unreachable",
  gone: "model not available",
  auth: "key rejected",
  other: "failed",
};

/** "45s", "3m", "1h 5m", "6h". Rounds up so a rung never reads "0s" while it still rests. */
export function formatRest(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "";
  const s = Math.max(0, Math.ceil(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.ceil(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm ? `${h}h ${rm}m` : `${h}h`;
}

export function rungName(r: Pick<LadderRung, "id">): string {
  return NAMES[r.id] ?? r.id;
}

/** Short chip text: "ok", "resting 3m", "check key". */
export function chipLabel(r: LadderRung): string {
  if (r.state !== "resting") return "ok";
  if (r.reason === "auth" || r.restingFor == null) return "check key";
  const t = formatRest(r.restingFor);
  return t ? `resting ${t}` : "resting";
}

export function chipTone(r: LadderRung): ChipTone {
  if (r.state !== "resting") return "ok";
  if (r.reason === "auth" || r.reason === "gone") return "danger";
  return "warn";
}

/** Tooltip / screen-reader sentence. */
export function chipTitle(r: LadderRung): string {
  const name = rungName(r);
  const model = r.model && !r.model.startsWith("(") ? ` · ${r.model}` : "";
  if (r.state !== "resting") return `${name}${model}: ready`;
  const why = REASONS[r.reason ?? ""] ?? "unavailable";
  if (r.reason === "auth" || r.restingFor == null) return `${name}${model}: ${why} — rested until the key is changed`;
  return `${name}${model}: ${why} — resting for ${formatRest(r.restingFor)}`;
}

function isRung(v: unknown): v is LadderRung {
  if (!v || typeof v !== "object") return false;
  const o = v as Record<string, unknown>;
  return typeof o.id === "string" && (o.state === "ok" || o.state === "resting");
}

/** Finds the ladder in a /v1/providers or /v1/status payload, tolerating where it is mounted. */
export function extractLadder(data: unknown): LadderRung[] {
  if (!data || typeof data !== "object") return [];
  const o = data as Record<string, unknown>;
  const pick = (v: unknown) => (Array.isArray(v) ? v.filter(isRung) : null);
  const inner = (k: string) => (o[k] && typeof o[k] === "object" ? (o[k] as Record<string, unknown>).ladder : undefined);
  const raw = pick(o.ladder) ?? pick(inner("llm")) ?? pick(inner("inference")) ?? [];
  return raw.map((r) => ({
    id: r.id,
    model: typeof r.model === "string" ? r.model : "",
    state: r.state,
    restingFor: typeof r.restingFor === "number" && Number.isFinite(r.restingFor) ? r.restingFor : null,
    kind: typeof r.kind === "string" ? r.kind : undefined,
    reason: typeof r.reason === "string" ? r.reason : null,
  }));
}

/** One-line summary for the card description. */
export function ladderSummary(rungs: LadderRung[]): string {
  if (!rungs.length) return "No AI model connected — AYRA answers with its local engine.";
  const first = rungs.findIndex((r) => r.state === "ok");
  if (first === -1) return "Every model is resting right now. AYRA will retry automatically.";
  if (first === 0) return `Answering with ${rungName(rungs[0])}. If it fails, AYRA moves down the ladder.`;
  return `${rungName(rungs[0])} is resting — answering with ${rungName(rungs[first])} for now.`;
}
