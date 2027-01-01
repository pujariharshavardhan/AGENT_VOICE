/**
 * Session state = a pure, typed reducer over the SessionEvent stream (§7.7),
 * plus a handful of local actions for things only the client knows
 * (optimistic user turns, live browser ASR partials, client-measured first audio).
 *
 * Rules:
 *  - Server events are applied at most once (deduplicated by `seq`).
 *  - Nothing here touches the DOM, audio or network — it is unit-tested in isolation.
 */
import type { AgentState, Artifact, Card, ModelTier, RiskTier, SessionEvent, Source } from "../contracts/events";

type EventOf<T extends SessionEvent["t"]> = Extract<SessionEvent, { t: T }>;

export interface ToolCall {
  callId: string;
  turnId: string | null;
  tool: string;
  args: Record<string, unknown>;
  riskTier: RiskTier;
  human: string;
  status: "running" | "ok" | "failed";
  summary: string | null;
  ms: number | null;
  startedTs: string;
  /** ts of tool.end, for the "undo for Ns" window */
  endedTs: string | null;
  /** did the effect demonstrably happen? "unknown" = requested but not confirmed (shown as an amber chip) */
  verified?: ToolVerified;
  /** several candidates matched — offered as quick-reply chips */
  choices?: ToolChoice[];
}

export type ToolVerified = "yes" | "no" | "unknown";
export interface ToolChoice {
  label: string;
  value?: string;
  [k: string]: unknown;
}

/** Reads the optional verified/choices fields off a tool.end event (additive to the v1 contract). */
export function toolOutcomeExtras(e: unknown): { verified?: ToolVerified; choices?: ToolChoice[] } {
  const raw = (e ?? {}) as { verified?: unknown; choices?: unknown };
  const out: { verified?: ToolVerified; choices?: ToolChoice[] } = {};
  if (raw.verified === "yes" || raw.verified === "no" || raw.verified === "unknown") out.verified = raw.verified;
  if (Array.isArray(raw.choices)) {
    const list = raw.choices
      .map((c): ToolChoice | null => {
        if (typeof c === "string") return c.trim() ? { label: c.trim() } : null;
        if (c && typeof c === "object") {
          const o = c as Record<string, unknown>;
          const label = [o.label, o.name, o.title, o.value].find((v) => typeof v === "string" && v.trim());
          return label ? { ...o, label: String(label).trim() } : null;
        }
        return null;
      })
      .filter((c): c is ToolChoice => c !== null)
      .slice(0, 8);
    if (list.length) out.choices = list;
  }
  return out;
}

export interface ApprovalCard {
  approvalId: string;
  turnId: string | null;
  tool: string;
  riskTier: RiskTier;
  effect: string;
  payload: Record<string, unknown>;
  reversible: boolean;
  expiresAt: string;
  /** tier 3: confirm by tap/typing only, never by voice */
  uiOnly: boolean;
  status: "pending" | "approve" | "reject" | "expired";
  ts: string;
}

export type ContextItem = EventOf<"context">["items"][number];
export type Telemetry = Omit<EventOf<"telemetry">, keyof import("../contracts/events").Envelope | "t">;

export interface MemoryNote {
  seq: number;
  turnId: string | null;
  op: "write" | "update" | "forget";
  summary: string;
  confidence: number;
  memoryId?: string;
  kind?: string;
  ts: string;
}

export interface Turn {
  turnId: string;
  userText: string;
  modality: "voice" | "text";
  ack: string | null;
  answer: string;
  answerDone: boolean;
  grounded: boolean | null;
  ended: boolean;
  ok: boolean | null;
  interrupted: boolean;
  citations: Source[];
  context: ContextItem[];
  route: { tier: ModelTier; reason: string; features: Record<string, number> } | null;
  telemetry: Telemetry | null;
  clientFirstAudioMs: number | null;
  toolCallIds: string[];
  memory: MemoryNote[];
  /** v1.4: the specialist agent that handled this turn */
  agent: { agentId: string; name: string; icon: string; reason: string } | null;
  /** rich result cards (v1.3) attached to this turn, in arrival order */
  cards: { key: string; card: Card }[];
  endpointing: EventOf<"endpointing">["hint"] | null;
  startedTs: string;
}

export interface LiveTask {
  taskId: string;
  title: string;
  status: EventOf<"task">["status"];
  step: number;
  total: number;
  specialist: string;
  note?: string;
  ts: string;
}

export type TimelineItem =
  | { kind: "user"; key: string; turnId: string | null; text: string; ts: string; pending: boolean; failed?: string; attachments?: Attachment[] }
  | { kind: "ack"; key: string; turnId: string; text: string; ts: string }
  | { kind: "answer"; key: string; turnId: string; ts: string }
  | { kind: "tool"; key: string; callId: string; ts: string }
  | { kind: "approval"; key: string; approvalId: string; ts: string }
  | { kind: "security"; key: string; turnId: string | null; secKind: EventOf<"security">["kind"]; detail: string; quote?: string; ts: string }
  | {
      kind: "proactive";
      key: string;
      watcherId: string;
      text: string;
      channel: EventOf<"proactive">["channel"];
      source: NonNullable<EventOf<"proactive">["source"]>;
      ts: string;
    }
  | {
      kind: "artefact";
      key: string;
      turnId: string | null;
      taskId: string | null;
      title: string;
      artKind: EventOf<"artefact">["kind"];
      chart: EventOf<"artefact">["chart"];
      table: Record<string, unknown>[];
      ts: string;
    }
  | { kind: "brief"; key: string; turnId: string | null; spoken: string; sections: EventOf<"brief">["sections"]; ts: string }
  /** an artifact chip (reopens the canvas) */
  | { kind: "artifact"; key: string; turnId: string | null; artifactId: string; ts: string }
  /** a card with no turn (AYRA-initiated) */
  | { kind: "card"; key: string; card: Card; ts: string }
  | { kind: "error"; key: string; turnId: string | null; code: string; message: string; recoverable: boolean; ts: string };

export interface SessionState {
  sessionId: string | null;
  lastSeq: number;
  serverState: AgentState;
  /** Live (unconfirmed) user speech, from the browser ASR or the server echo. */
  partial: { text: string; stable: boolean } | null;
  turns: Record<string, Turn>;
  turnOrder: string[];
  timeline: TimelineItem[];
  tools: Record<string, ToolCall>;
  approvals: Record<string, ApprovalCard>;
  tasks: Record<string, LiveTask>;
  memoryNotes: MemoryNote[];
  lastError: { code: string; message: string; recoverable: boolean } | null;
  /** Turn currently being answered (last turn.start without turn.end). */
  activeTurnId: string | null;
  /** latest artefact per task (for the Deck task drawer) */
  artefactsByTask: Record<string, string>;
  /** v1.4 canvas artifacts: every version, oldest first */
  artifacts: Record<string, ArtifactEntry>;
  /** live-streamed artifact blocks → the saved artifact id ("<turnId>:<n>" → "art_…") */
  streamedArtifacts: Record<string, string>;
  /** v1.4 pending secure-input request (the value itself never enters state) */
  secretRequest: SecretRequest | null;
  /** most recent card anywhere, for the Ambient "Now showing" panel */
  latestCard: { key: string; card: Card; turnId: string | null; ts: string } | null;
}

export type LocalAction =
  | { t: "local/reset"; sessionId: string | null }
  | { t: "local/partial"; text: string | null }
  | { t: "local/userSubmit"; localId: string; text: string; ts: string; attachments?: Attachment[] }
  | { t: "local/artifactVersion"; artifact: Artifact }
  /** a live draft being streamed: replaces its single version in place */
  | { t: "local/artifactDraft"; artifact: Artifact; turnId: string }
  | { t: "local/secretClosed"; requestId: string }
  | { t: "local/userSubmitAck"; localId: string; turnId: string }
  | { t: "local/userSubmitFailed"; localId: string; reason: string }
  | { t: "local/firstAudio"; turnId: string; ms: number };

export type SessionAction = SessionEvent | LocalAction;

export const initialSessionState = (sessionId: string | null = null): SessionState => ({
  sessionId,
  lastSeq: 0,
  serverState: "idle",
  partial: null,
  turns: {},
  turnOrder: [],
  timeline: [],
  tools: {},
  approvals: {},
  tasks: {},
  memoryNotes: [],
  lastError: null,
  activeTurnId: null,
  artefactsByTask: {},
  latestCard: null,
  artifacts: {},
  streamedArtifacts: {},
  secretRequest: null,
});

function isLocal(a: SessionAction): a is LocalAction {
  return a.t.startsWith("local/");
}

function newTurn(turnId: string, ts: string, userText = "", modality: "voice" | "text" = "text"): Turn {
  return {
    turnId,
    userText,
    modality,
    ack: null,
    answer: "",
    answerDone: false,
    grounded: null,
    ended: false,
    ok: null,
    interrupted: false,
    citations: [],
    context: [],
    route: null,
    telemetry: null,
    clientFirstAudioMs: null,
    toolCallIds: [],
    memory: [],
    cards: [],
    agent: null,
    endpointing: null,
    startedTs: ts,
  };
}

/** Returns state with `turnId` guaranteed to exist (events may arrive before turn.start after a resync). */
function ensureTurn(s: SessionState, turnId: string, ts: string): SessionState {
  if (s.turns[turnId]) return s;
  return {
    ...s,
    turns: { ...s.turns, [turnId]: newTurn(turnId, ts) },
    turnOrder: [...s.turnOrder, turnId],
  };
}

function patchTurn(s: SessionState, turnId: string, ts: string, patch: (t: Turn) => Partial<Turn>): SessionState {
  const s2 = ensureTurn(s, turnId, ts);
  const t = s2.turns[turnId]!;
  return { ...s2, turns: { ...s2.turns, [turnId]: { ...t, ...patch(t) } } };
}

function hasItem(s: SessionState, key: string): boolean {
  return s.timeline.some((i) => i.key === key);
}

function pushItem(s: SessionState, item: TimelineItem): SessionState {
  if (hasItem(s, item.key)) return s;
  return { ...s, timeline: [...s.timeline, item] };
}

function ensureAnswerItem(s: SessionState, turnId: string, ts: string): SessionState {
  return pushItem(s, { kind: "answer", key: `answer:${turnId}`, turnId, ts });
}

function reduceLocal(s: SessionState, a: LocalAction): SessionState {
  switch (a.t) {
    case "local/reset":
      return initialSessionState(a.sessionId);
    case "local/partial":
      return { ...s, partial: a.text ? { text: a.text, stable: false } : null };
    case "local/userSubmit":
      return pushItem(
        { ...s, partial: null },
        { kind: "user", key: `user:${a.localId}`, turnId: null, text: a.text, ts: a.ts, pending: true, attachments: a.attachments },
      );
    case "local/userSubmitAck": {
      // If turn.start already arrived and created its own user item, drop the optimistic one.
      const already = s.timeline.some((i) => i.kind === "user" && i.turnId === a.turnId && i.key !== `user:${a.localId}`);
      return {
        ...s,
        timeline: already
          ? s.timeline.filter((i) => i.key !== `user:${a.localId}`)
          : s.timeline.map((i) =>
              i.key === `user:${a.localId}` && i.kind === "user" ? { ...i, turnId: a.turnId, pending: false } : i,
            ),
      };
    }
    case "local/userSubmitFailed":
      return {
        ...s,
        timeline: s.timeline.map((i) =>
          i.key === `user:${a.localId}` && i.kind === "user" ? { ...i, pending: false, failed: a.reason } : i,
        ),
      };
    case "local/artifactVersion":
      return addArtifactVersion(s, a.artifact, null);
    case "local/artifactDraft": {
      const prev = s.artifacts[a.artifact.id]?.versions[0];
      if (prev && prev.content === a.artifact.content && prev.streaming === a.artifact.streaming) return s;
      return { ...s, artifacts: { ...s.artifacts, [a.artifact.id]: { id: a.artifact.id, turnId: a.turnId, versions: [a.artifact] } } };
    }
    case "local/secretClosed":
      return s.secretRequest?.requestId === a.requestId ? { ...s, secretRequest: null } : s;
    case "local/firstAudio":
      return s.turns[a.turnId] ? patchTurn(s, a.turnId, "", () => ({ clientFirstAudioMs: a.ms })) : s;
  }
}

const TURN_SCOPED = new Set<string>(["ack", "llm.token", "llm.done", "turn.end", "citation", "context", "route", "endpointing", "turn.start"]);

function reduceEvent(s0: SessionState, e: SessionEvent): SessionState {
  // At-most-once application, by seq.
  if (e.seq <= s0.lastSeq) return s0;
  const s: SessionState = { ...s0, lastSeq: Number.isFinite(e.seq) ? e.seq : s0.lastSeq };
  const ts = e.ts;
  const turnId = e.turnId;
  // Turn-scoped events without a turnId cannot be placed; keep seq, drop the payload.
  if (TURN_SCOPED.has(e.t) && !turnId) return s;

  switch (e.t) {
    case "state":
      return { ...s, serverState: e.state };

    case "asr.partial":
      return { ...s, partial: { text: e.text, stable: e.stable } };

    case "asr.final":
      // The authoritative user line is created by turn.start; a final just clears the partial.
      return { ...s, partial: null };

    case "turn.start": {
      let n = ensureTurn(s, e.turnId, ts);
      n = patchTurn(n, e.turnId, ts, () => ({ userText: e.text, modality: e.modality, startedTs: ts }));
      n = { ...n, activeTurnId: e.turnId, partial: null, lastError: null };
      // Attach to an optimistic (pending) user line with the same text instead of duplicating it.
      const optimistic = n.timeline.find(
        (i) => i.kind === "user" && (i.turnId === e.turnId || (i.turnId === null && i.pending && i.text.trim() === e.text.trim())),
      );
      if (optimistic && optimistic.kind === "user") {
        return {
          ...n,
          timeline: n.timeline.map((i) => (i === optimistic ? { ...optimistic, turnId: e.turnId, pending: false, text: e.text } : i)),
        };
      }
      return pushItem(n, { kind: "user", key: `user:${e.turnId}`, turnId: e.turnId, text: e.text, ts, pending: false });
    }

    case "ack": {
      const n = patchTurn(s, e.turnId, ts, () => ({ ack: e.text }));
      return pushItem(n, { kind: "ack", key: `ack:${e.turnId}`, turnId: e.turnId, text: e.text, ts });
    }

    case "llm.token": {
      const n = patchTurn(s, e.turnId, ts, (t) => (t.answerDone ? {} : { answer: t.answer + e.delta }));
      return ensureAnswerItem(n, e.turnId, ts);
    }

    case "llm.done": {
      const n = patchTurn(s, e.turnId, ts, () => ({ answer: e.text, answerDone: true, grounded: e.grounded }));
      return e.text ? ensureAnswerItem(n, e.turnId, ts) : n;
    }

    case "turn.end": {
      const n = patchTurn(s, e.turnId, ts, () => ({ ended: true, ok: e.ok, interrupted: e.interrupted }));
      return { ...n, activeTurnId: n.activeTurnId === e.turnId ? null : n.activeTurnId };
    }

    case "tool.start": {
      const call: ToolCall = {
        callId: e.callId,
        turnId,
        tool: e.tool,
        args: e.args,
        riskTier: e.riskTier,
        human: e.human,
        status: "running",
        summary: null,
        ms: null,
        startedTs: ts,
        endedTs: null,
      };
      let n: SessionState = { ...s, tools: { ...s.tools, [e.callId]: call } };
      if (turnId) n = patchTurn(n, turnId, ts, (t) => ({ toolCallIds: t.toolCallIds.includes(e.callId) ? t.toolCallIds : [...t.toolCallIds, e.callId] }));
      return pushItem(n, { kind: "tool", key: `tool:${e.callId}`, callId: e.callId, ts });
    }

    case "tool.end": {
      const prev = s.tools[e.callId];
      const extras = toolOutcomeExtras(e);
      const call: ToolCall = prev
        ? { ...prev, status: e.ok ? "ok" : "failed", summary: e.summary, ms: e.ms, endedTs: ts, ...extras }
        : {
            callId: e.callId,
            turnId,
            tool: "unknown",
            args: {},
            riskTier: 0,
            human: "",
            status: e.ok ? "ok" : "failed",
            summary: e.summary,
            ms: e.ms,
            startedTs: ts,
            endedTs: ts,
            ...extras,
          };
      const n: SessionState = { ...s, tools: { ...s.tools, [e.callId]: call } };
      return pushItem(n, { kind: "tool", key: `tool:${e.callId}`, callId: e.callId, ts });
    }

    case "approval": {
      const card: ApprovalCard = {
        approvalId: e.approvalId,
        turnId,
        tool: e.tool,
        riskTier: e.riskTier,
        effect: e.effect,
        payload: e.payload,
        reversible: e.reversible,
        expiresAt: e.expiresAt,
        uiOnly: e.uiOnly ?? e.riskTier >= 3,
        status: "pending",
        ts,
      };
      const n: SessionState = { ...s, approvals: { ...s.approvals, [e.approvalId]: card } };
      return pushItem(n, { kind: "approval", key: `approval:${e.approvalId}`, approvalId: e.approvalId, ts });
    }

    case "approval.resolved": {
      const prev = s.approvals[e.approvalId];
      if (!prev) return s;
      return { ...s, approvals: { ...s.approvals, [e.approvalId]: { ...prev, status: e.decision } } };
    }

    case "citation": {
      const n = patchTurn(s, e.turnId, ts, (t) => {
        const seen = new Set(t.citations.map((c) => c.id));
        return { citations: [...t.citations, ...e.sources.filter((c) => !seen.has(c.id))] };
      });
      return n;
    }

    case "memory": {
      const note: MemoryNote = {
        seq: e.seq,
        turnId,
        op: e.op,
        summary: e.summary,
        confidence: e.confidence,
        memoryId: e.memoryId,
        kind: e.kind,
        ts,
      };
      let n: SessionState = { ...s, memoryNotes: [...s.memoryNotes, note].slice(-50) };
      if (turnId) n = patchTurn(n, turnId, ts, (t) => ({ memory: [...t.memory, note] }));
      return n;
    }

    case "telemetry": {
      if (!turnId) return s;
      const { t: _t, sessionId: _s, turnId: _tu, seq: _q, ts: _ts, ...rest } = e;
      return patchTurn(s, turnId, ts, () => ({ telemetry: rest }));
    }

    case "context":
      return patchTurn(s, e.turnId, ts, () => ({ context: e.items }));

    case "route":
      return patchTurn(s, e.turnId, ts, () => ({ route: { tier: e.tier, reason: e.reason, features: e.features } }));

    case "endpointing":
      return patchTurn(s, e.turnId, ts, () => ({ endpointing: e.hint }));

    case "security":
      return pushItem(s, {
        kind: "security",
        key: `security:${e.seq}`,
        turnId,
        secKind: e.kind,
        detail: e.detail,
        quote: e.quote,
        ts,
      });

    case "task": {
      const task: LiveTask = {
        taskId: e.taskId,
        title: e.title,
        status: e.status,
        step: e.step,
        total: e.total,
        specialist: e.specialist,
        note: e.note,
        ts,
      };
      return { ...s, tasks: { ...s.tasks, [e.taskId]: task } };
    }

    case "proactive":
      return pushItem(s, {
        kind: "proactive",
        key: `proactive:${e.seq}`,
        watcherId: e.watcherId,
        text: e.text,
        channel: e.channel,
        source: e.source ?? "watcher",
        ts,
      });

    case "artefact": {
      const key = `artefact:${e.seq}`;
      const n = pushItem(s, {
        kind: "artefact",
        key,
        turnId,
        taskId: e.taskId ?? null,
        title: e.title,
        artKind: e.kind,
        chart: e.chart ?? null,
        table: Array.isArray(e.table) ? e.table : [],
        ts,
      });
      return e.taskId ? { ...n, artefactsByTask: { ...n.artefactsByTask, [e.taskId]: key } } : n;
    }

    case "agent":
      return patchTurn(s, e.turnId, ts, () => ({ agent: { agentId: e.agentId, name: e.name, icon: e.icon, reason: e.reason } }));

    case "artifact": {
      const art = e.artifact;
      if (!art || typeof art.id !== "string") return s;
      const known = !!s.artifacts[art.id];
      const n = addArtifactVersion(s, art, turnId);
      if (e.streamKey) {
        // the saved form of a block the user watched being written: its card is already in the answer — no chip
        return { ...n, streamedArtifacts: { ...n.streamedArtifacts, [e.streamKey]: art.id } };
      }
      // one chip per artifact; later versions update the same chip
      return known ? n : pushItem(n, { kind: "artifact", key: `artifact:${art.id}`, turnId, artifactId: art.id, ts });
    }

    case "secret.request":
      return { ...s, secretRequest: { requestId: e.requestId, label: e.label, purpose: e.purpose, site: e.site, expiresAt: e.expiresAt } };

    case "secret.resolved":
      return s.secretRequest?.requestId === e.requestId ? { ...s, secretRequest: null } : s;

    case "card": {
      const card = e.card;
      if (!card || typeof card !== "object" || typeof (card as { kind?: unknown }).kind !== "string") return s;
      const key = `card:${e.seq}`;
      // an action chip doesn't displace a richer card from the same turn on the "Now showing" panel
      const keepRicher = card.kind === "action" && turnId !== null && s.latestCard?.turnId === turnId && s.latestCard.card.kind !== "action";
      const latestCard = keepRicher ? s.latestCard : { key, card, turnId, ts };
      if (turnId) {
        let n = patchTurn(s, turnId, ts, (t) => ({ cards: [...t.cards, { key, card }] }));
        n = ensureAnswerItem(n, turnId, ts);
        return { ...n, latestCard };
      }
      return { ...pushItem(s, { kind: "card", key, card, ts }), latestCard };
    }

    case "brief":
      return pushItem(s, {
        kind: "brief",
        key: `brief:${e.seq}`,
        turnId,
        spoken: e.spoken,
        sections: Array.isArray(e.sections) ? e.sections : [],
        ts,
      });

    case "error":
      return pushItem(
        { ...s, lastError: { code: e.code, message: e.message, recoverable: e.recoverable } },
        { kind: "error", key: `error:${e.seq}`, turnId, code: e.code, message: e.message, recoverable: e.recoverable, ts },
      );

    default:
      // Additive contract: unknown (newer) event types are ignored, never fatal.
      return s;
  }
}

export function sessionReducer(s: SessionState, a: SessionAction): SessionState {
  return isLocal(a) ? reduceLocal(s, a) : reduceEvent(s, a);
}

/* ---------- selectors ---------- */

export function inFlightToolCount(s: SessionState): number {
  let n = 0;
  for (const c of Object.values(s.tools)) if (c.status === "running") n++;
  return n;
}

export function pendingApprovals(s: SessionState): ApprovalCard[] {
  return Object.values(s.approvals).filter((a) => a.status === "pending");
}

export function latestTurn(s: SessionState): Turn | null {
  const id = s.turnOrder[s.turnOrder.length - 1];
  return id ? (s.turns[id] ?? null) : null;
}

export function cardsForTurn(s: SessionState, turnId: string): Card[] {
  return (s.turns[turnId]?.cards ?? []).map((c) => c.card);
}

/* ---------- v1.4 helpers ---------- */

export interface Attachment {
  id: string;
  kind: "image" | "document";
  name: string;
  url: string;
  size?: number;
}

export interface ArtifactEntry {
  id: string;
  turnId: string | null;
  /** every version we've seen, ascending by version number (deduplicated) */
  versions: Artifact[];
}

export interface SecretRequest {
  requestId: string;
  label: string;
  purpose: string;
  site?: string;
  expiresAt: string;
}

/** Insert/replace a version, keeping versions sorted and unique by number. */
export function addArtifactVersion(s: SessionState, art: Artifact, turnId: string | null): SessionState {
  const prev = s.artifacts[art.id];
  const others = (prev?.versions ?? []).filter((v) => v.version !== art.version);
  const versions = [...others, art].sort((a, b) => a.version - b.version);
  return {
    ...s,
    artifacts: { ...s.artifacts, [art.id]: { id: art.id, turnId: prev?.turnId ?? turnId, versions } },
  };
}

export function latestArtifact(entry: ArtifactEntry | undefined): Artifact | null {
  return entry && entry.versions.length ? entry.versions[entry.versions.length - 1]! : null;
}
