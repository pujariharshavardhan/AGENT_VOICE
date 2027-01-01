/**
 * REST read models (base /v1). Mirrors the shapes listed in contracts/session-events.ts
 * (Appendix B.1) as provided by the orchestrator. JSON is camelCase.
 * Keep in sync with services/orchestrator — do not invent fields here.
 */
import type { ModelTier, RiskTier, SessionEvent } from "./events";

export interface CreateSessionRequest {
  userId?: string;
  surface?: string;
}
export interface CreateSessionResponse {
  sessionId: string;
  wsUrl: string;
  rtcToken: string | null;
  user: { id: string; name: string };
}
export type ResyncResponse = SessionEvent[];

export interface SubmitTextResponse {
  turnId: string;
}

export type ApprovalStatus = "pending" | "approved" | "rejected" | "expired";
export interface Approval {
  id: string;
  sessionId: string;
  turnId: string | null;
  tool: string;
  riskTier: RiskTier;
  effect: string;
  payload: Record<string, unknown>;
  reversible: boolean;
  status: ApprovalStatus;
  expiresAt: string;
  createdAt: string;
}
export interface ApprovalDecisionResponse {
  ok: boolean;
  status: ApprovalStatus;
}

export type MemoryKind = "semantic" | "episodic" | "procedural";
export interface Memory {
  id: string;
  subject: string;
  kind: MemoryKind;
  content: string;
  confidence: number;
  status: "kept" | "review";
  sourceTurn: string | null;
  createdAt: string;
  validFrom: string;
  validTo: string | null;
  confirmed: boolean;
  sensitive: boolean;
  category?: "identity" | "preferences" | "projects" | "people" | "wishes" | "notes" | "other";
  attrs?: Record<string, unknown>;
}
export interface MemoryList {
  items: Memory[];
}

export interface GraphNode {
  id: string;
  label: string;
  type: string;
}
export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  relation: string;
  validFrom: string;
  validTo: string | null;
}
export interface MemoryGraph {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface Corpus {
  id: string;
  name: string;
  owner: string;
  acl: string[];
  docs: number;
  chunks: number;
  updatedAt: string;
}

export interface Skill {
  name: string;
  version: string;
  server: string;
  owner: string;
  riskTier: RiskTier;
  scopes: string[];
  description: string;
  enabled: boolean;
  alwaysConfirm: boolean;
  latencyHintMs: number;
  compensate: string | null;
  idempotency: string;
  usage: { calls: number; failures: number };
  inputSchema: Record<string, unknown>;
}

export type TaskStatus = "queued" | "running" | "waiting" | "done" | "failed" | "cancelled";
export interface TaskStep {
  name: string;
  status: string;
  note: string | null;
  startedAt: string | null;
  endedAt: string | null;
}
export interface Task {
  id: string;
  title: string;
  goal: string;
  status: TaskStatus;
  step: number;
  total: number;
  specialist: string;
  steps: TaskStep[];
  createdAt: string;
  updatedAt: string;
  result: unknown | null;
  /** model-driven background tasks (kind "agent" / "research_web") */
  loop?: {
    agent: string | null;
    budget: { minutes: number; rounds: number } | null;
    used: { minutes: number; rounds: number };
    events: { ts: string; kind: "progress" | "tool" | "state"; text: string }[];
    steerPending: number;
    wrapUp: boolean;
    reportPath: string | null;
  };
}

export type WatcherChannel = "speak" | "notify" | "brief";
export interface Watcher {
  id: string;
  subject: string;
  description: string;
  trigger: { event: string; match: unknown };
  channel: WatcherChannel;
  enabled: boolean;
  firedCount: number;
  lastFiredAt: string | null;
  topic?: string | null;
  lastHeadline?: { title: string; source?: string | null; url?: string | null; at?: string | null; checkedAt?: string | null } | null;
}
export interface CreateWatcherRequest {
  description: string;
  trigger: { event: string; match: unknown };
  channel: WatcherChannel;
}

export type ToolActivityStatus = "ok" | "failed" | "blocked" | "awaiting_approval" | "rejected" | "running";
export interface ToolActivity {
  callId: string;
  tool: string;
  summary: string;
  riskTier: RiskTier;
  status: ToolActivityStatus;
  ts: string;
  ms: number | null;
  /** reversible call still inside its undo window → POST /v1/tools/{callId}/undo */
  undoable: boolean;
}

export interface UndoResponse {
  ok: boolean;
  summary: string;
}

export interface AuditRecord {
  id: string;
  ts: string;
  actor: string;
  agent: string;
  tool: string;
  args: Record<string, unknown>;
  decision: string;
  approvedBy: string | null;
  ok: boolean | null;
  traceId: string;
  hash: string;
  prevHash: string;
}

export interface SystemStatus {
  version: string;
  voice: { asr: string; tts: string; mode: string };
  inference: {
    provider: string;
    reachable: boolean;
    models: Partial<Record<Exclude<ModelTier, "T3">, string>>;
    gpu: string | null;
  };
  memory: { facts: number; episodes: number; chunks: number };
  skills: { connected: number; enabled: number };
  approvalsPending: number;
  watchersActive: number;
  latency: { p50: number | null; p95: number | null };
}

export interface Latency {
  p50: number | null;
  p95: number | null;
  budgetMs: number;
  points: { ts: string; ms: number }[];
}

export interface Ambient {
  next: { title: string; at: string; where: string } | null;
  suggestions: string[];
}

export interface TraceSpan {
  name: string;
  startMs: number;
  durationMs: number;
  attrs: Record<string, unknown>;
}
export interface Trace {
  turnId: string;
  spans: TraceSpan[];
}

/* ---------- v1.2 ---------- */

export interface BriefSection {
  title: string;
  lines: string[];
}
export interface Brief {
  greeting: string;
  date: string;
  spoken: string;
  sections: BriefSection[];
  calendar: { title: string; at: string; where: string }[];
  reminders: { id: string; text: string; dueAt: string | null }[];
  approvals: Approval[];
  tasks: Task[];
  brief: { text: string; at: string }[];
  review: Memory[];
}

export interface UploadedDocument {
  docId: string;
  title: string;
  corpus: string;
  chunks: number;
  quarantined: number;
}

export type NoteKind = "reminder" | "timer" | "note";
export interface Note {
  id: string;
  text: string;
  kind: NoteKind;
  dueAt: string | null;
  firedAt: string | null;
  createdAt: string;
  seriesId?: string;
  repeat?: string;
  rule?: Record<string, unknown>;
}

export interface SessionSummary {
  id: string;
  surface: string;
  createdAt: string;
  lastActiveAt: string;
  turns: number;
  preview: string;
}

export interface PastTurn {
  id: string;
  text: string;
  reply: string;
  tier: string | null;
  createdAt: string;
  firstAudioMs: number | null;
  interrupted: boolean;
  ok: boolean | null;
}

/** Shape of chart/table carried by `artefact` events and (by convention) task.result. */
export interface ArtefactChart {
  type: "bar-horizontal";
  title: string;
  x: string;
  y: string;
  data: { key: string; count: number; share: number }[];
}

/* ---------- round 4 ---------- */
export interface ProviderSlot {
  provider: string;
  configured: boolean;
  model?: string;
  voice?: string;
  baseUrl?: string;
  /** e.g. "••••a1b2" — never the key */
  keyHint?: string | null;
  /** self-hosted gateway engines in fallback order, e.g. ["Qwen3-ASR", "Nemotron STT"] */
  engines?: string[];
  /** gateway slots: can the gateway be reached right now? (false → the browser uses its own speech) */
  reachable?: boolean;
  /** OpenAI-compatible preset id (ollama, groq, …) */
  preset?: string | null;
  /** last Test-connection result for this endpoint + model */
  caps?: { vision: boolean | null; tools: boolean | null; ok: boolean; checkedAt: number } | null;
}
export interface GatewayStatus {
  configured: boolean;
  reachable: boolean;
  stt: string[];
  tts: string[];
  streamingStt: boolean;
}
export interface Providers {
  llm: ProviderSlot & { model: string };
  stt: ProviderSlot;
  tts: ProviderSlot & { voice: string };
  image: ProviderSlot;
  gateway?: GatewayStatus;
}
export type ProviderSlotName = "llm" | "stt" | "tts" | "image";
export interface PutProvider {
  provider: string;
  apiKey?: string;
  model?: string;
  voice?: string;
  baseUrl?: string;
  preset?: string;
}
export type { LlmPreset, PresetsResponse, ProviderTestResult } from "../lib/providerPresets";

export interface Me {
  id: string;
  name: string;
  email: string;
  timezone: string;
}

export interface Preferences {
  allowWeb?: boolean;
  allowOpenApps?: boolean;
  saveMemories?: boolean;
  nickname?: string;
  occupation?: string;
  about?: string;
  instructions?: string;
  style?: "concise" | "balanced" | "detailed";
  assistantName?: string;
  proactive?: boolean;
  dailyCap?: number;
  quietFrom?: string;
  quietTo?: string;
  language?: string;
  // backend keys (aria/preferences.py)
  proactiveEnabled?: boolean;
  proactiveDailyCap?: number;
  quietHoursFrom?: string;
  quietHoursTo?: string;
  autoBrief?: "off" | "first_connect_of_day";
  briefNewsTopic?: string;
  briefIncludeNews?: boolean;
  briefLastSession?: boolean;
  lastAutoBriefDate?: string;
  sessionRecap?: boolean;
  checkinEnabled?: boolean;
  checkinIdleMinutes?: number;
  checkinCooldownMinutes?: number;
  hostAlertsEnabled?: boolean;
  hostCpuAlertPct?: number;
  hostRamAlertPct?: number;
  batteryLowPct?: number;
  hostDiskAlertPct?: number;
  clipboardActions?: boolean;
  [k: string]: unknown;
}

export interface Usage {
  turns: number;
  voiceTurns: number;
  textTurns: number;
  tokensIn: number;
  tokensOut: number;
  toolCalls: number;
  topTools: { tool: string; count: number }[];
  latency: { p50: number | null; p95: number | null };
  perDay: { date: string; turns: number; tokens: number }[];
  providers: { llm?: string; stt?: string; tts?: string; image?: string };
}
export interface SttResponse {
  text: string;
  provider: string;
  ms: number;
}

/* ---------- v1.4 ---------- */
export interface AgentInfo {
  id: string;
  name: string;
  icon: string;
  domain: string;
  description: string;
  examples: string[];
  tools: string[];
}
export interface UploadResult {
  id: string;
  kind: "image" | "document";
  name: string;
  url: string;
  size: number;
}
