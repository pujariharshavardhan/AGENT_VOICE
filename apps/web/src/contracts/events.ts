/**
 * ARIA Session Contract — v1.4  (Blueprint §8.2, Appendix B.1)
 *
 * SOURCE OF TRUTH for the event stream between the orchestrator and every surface.
 * Rules (§8.2):
 *   1. Every server event carries sessionId, turnId (nullable outside a turn) and a monotonic `seq`
 *      so clients can detect gaps and resync (GET /v1/sessions/{id}/events?after=seq).
 *   2. Events are ADDITIVE ONLY. New event type = minor version. Changing one = major version.
 *   3. The UI renders exclusively from this stream + the REST read models below.
 *
 * Python mirror: services/orchestrator/aria/contracts/events.py
 */

export type AgentState = "idle" | "listening" | "thinking" | "acting" | "speaking" | "attention";
export type RiskTier = 0 | 1 | 2 | 3;
export type ModelTier = "T0" | "T1" | "T2" | "T3";

export interface Envelope {
  sessionId: string;
  turnId: string | null;
  seq: number;          // monotonic per session, starts at 1
  ts: string;           // ISO-8601 server time
}

export interface Source { id: string; title: string; locator: string; uri: string; snippet?: string }

/* ---------- Server -> client (core contract, §8.2) ---------- */
export type CoreEvent =
  | { t: "state"; state: AgentState }
  | { t: "asr.partial"; text: string; stable: boolean; confidence: number }
  | { t: "asr.final"; text: string; speakerId: string | null; ms: number }
  | { t: "llm.token"; turnId: string; delta: string }
  | { t: "tool.start"; callId: string; tool: string; args: Record<string, unknown>; riskTier: RiskTier; human: string }
  | { t: "tool.end"; callId: string; ok: boolean; summary: string; ms: number;
      verified?: "yes" | "no" | "unknown";                                 // did the effect actually happen?
      choices?: Array<{ label: string; value?: string; [k: string]: unknown }> }   // ambiguity → quick-reply chips
  | { t: "approval"; approvalId: string; effect: string; payload: Record<string, unknown>;
      reversible: boolean; expiresAt: string; tool: string; riskTier: RiskTier;
      uiOnly?: boolean }   // tier 3: must be typed or tapped, never voice-only (§5.5)
  | { t: "citation"; turnId: string; sources: Source[] }
  | { t: "memory"; op: "write" | "update" | "forget"; summary: string; confidence: number; memoryId?: string; kind?: string }
  | { t: "telemetry"; firstAudioMs: number | null; serverFirstTokenMs: number; tier: ModelTier;
      tokensIn: number; tokensOut: number; toolCalls: number; stepBudget: number; provider: string; model: string }
  | { t: "error"; code: string; message: string; recoverable: boolean;
      // code "inference_failover": the main model was unavailable and a fallback answered (recoverable)
      from?: string; to?: string; reason?: "quota" | "unavailable" | "gone" | "auth" | "other" };

/* ---------- Server -> client (additive, v1.1) ---------- */
export type ExtEvent =
  | { t: "turn.start"; turnId: string; text: string; modality: "voice" | "text" }
  | { t: "ack"; turnId: string; text: string }                        // acknowledge-then-answer (§4.1)
  | { t: "llm.done"; turnId: string; text: string; grounded: boolean }
  | { t: "turn.end"; turnId: string; ok: boolean; interrupted: boolean }
  | { t: "approval.resolved"; approvalId: string; decision: "approve" | "reject" | "expired"; }
  | { t: "context"; turnId: string; items: { kind: "memory.semantic" | "memory.episodic" | "document" | "transcript" | "working"; label: string; detail: string }[] }
  | { t: "route"; turnId: string; tier: ModelTier; reason: string; features: Record<string, number> }
  | { t: "security"; kind: "injection" | "policy_block" | "pii" | "budget"; detail: string; quote?: string }
  | { t: "task"; taskId: string; title: string; status: "queued" | "running" | "waiting" | "done" | "failed" | "cancelled";
      step: number; total: number; specialist: string; note?: string; stage?: string }
  | { t: "proactive"; watcherId: string; text: string; channel: "speak" | "notify" | "brief";
      source?: "watcher" | "reminder" | "timer" }   // v1.2: reminders/timers fire through the same interruption policy
  | { t: "endpointing"; turnId: string; hint: "yes_no" | "open" | "digits" | "default"; silenceMs: number }
  /* v1.2 additive */
  | { t: "artefact"; taskId: string | null; title: string; kind: "chart" | "table";
      chart: { type: "bar-horizontal"; title: string; x: string; y: string; data: { key: string; count: number; share: number }[] } | null;
      table: Record<string, unknown>[] }
  | { t: "brief"; spoken: string; sections: { title: string; lines: string[] }[] }   // morning brief (§5.6 channel "brief")
  /* v1.3 additive: rich results rendered in the conversation (web, knowledge, media, generation) */
  | { t: "card"; turnId: string | null; card: Card }
  /* v1.4 additive: multi-agent, canvas artifacts, secure secret entry */
  | { t: "agent"; turnId: string; agentId: string; name: string; icon: string; reason: string }   // who handles this turn
  | { t: "artifact"; turnId: string | null; artifact: Artifact; streamKey?: string }            // code/doc → canvas
    // streamKey "<turnId>:<n>": the saved form of the n-th titled block streamed live in that turn's answer
  | { t: "secret.request"; requestId: string; label: string; purpose: string; site?: string; expiresAt: string }
  | { t: "secret.resolved"; requestId: string; status: "provided" | "cancelled" | "expired" }
  | { t: "ui"; action: "new_chat" }                                   // v1.4.1: app navigation by voice/text
  | { t: "ui"; action: "ptt"; held: boolean }                         // global hotkey (fallback form of "ptt")
  | { t: "ptt"; held: boolean };                                      // v1.5: global push-to-talk hotkey edge

export interface Artifact {
  id: string; version: number; kind: "code" | "document" | "html" | "markdown";
  title: string; language?: string;            // e.g. "python", "typescript", "html"
  content: string; runnable?: boolean;         // runnable → UI shows "Run" (POST /v1/artifacts/{id}/run)
  streaming?: boolean;                         // client-side draft still being written (never sent by the server)
}

export interface Link { title: string; url: string }
export type Card =
  | { kind: "entity"; title: string; subtitle?: string; description: string; image?: string | null;
      facts: { label: string; value: string }[]; source: Link }                      // "Narendra Modi with photo"
  | { kind: "web"; query: string; results: { title: string; url: string; snippet: string; site: string }[] }
  | { kind: "page"; title: string; url: string; site: string; summary: string; paragraphs: string[];
      image?: string | null; quarantined?: boolean }                                 // reader view of a fetched page
  | { kind: "image"; prompt: string; url: string; width: number; height: number; provider: string }
  | { kind: "images"; query: string; items: { url: string; thumb: string; title: string; source: string }[] }
  | { kind: "weather"; place: string; country?: string;
      current: { tempC: number; feelsC: number; condition: string; windKph: number; humidity: number; icon: string };
      daily: { date: string; minC: number; maxC: number; condition: string; icon: string }[] }
  | { kind: "news"; query: string; items: { title: string; url: string; source: string; published: string }[] }
  | { kind: "video"; query: string; items: { title: string; url: string; thumbnail: string; channel: string; duration?: string }[];
      playing?: string | null }
  | { kind: "definition"; word: string; phonetic?: string;
      meanings: { partOfSpeech: string; definitions: string[]; example?: string }[] }
  | { kind: "conversion"; from: string; to: string; amount: number; result: number; rate: number; asOf: string }
  | { kind: "action"; title: string; detail: string; url?: string; icon: "browser" | "app" | "map" | "mail" | "music" | "system";
      undo?: { journalId: string; endpoint?: string };   // v1.5: file changes that can be undone
      diff?: string;                                     // v1.5: files.patch — the applied unified diff
      items?: unknown[] }
  | { kind: "code_run"; language: string; stdout: string; stderr: string; exitCode: number; ms: number;
      images: string[]; artifactId?: string }                                       // sandboxed execution result
  | { kind: "browser"; url: string; title: string; screenshot?: string | null;
      status: "running" | "done" | "failed" | "needs_input";
      steps: { action: string; detail: string; ok: boolean }[]; summary?: string }    // live browser-agent run
  /* v1.5 additive */
  | { kind: "memory_overview"; total: number;
      categories: { name: string; count: number;
        top: { id: string; content: string; kind?: string; createdAt?: string | null; confidence?: number; category?: string }[] }[] }
  | { kind: "video_summary"; videoId: string; url: string; title: string; channel?: string; thumbnail?: string | null;
      duration?: string | null; views?: number | null; published?: string | null; language?: string; autoCaptions?: boolean;
      coverage?: "full" | "sampled"; points: { start: number; title?: string; text?: string }[];
      pointsSource?: "chapters" | "transcript" | "summary" };

export type SessionEvent = Envelope & (CoreEvent | ExtEvent);

/* ---------- Client -> server over the same WebSocket ---------- */
export type ClientMessage =
  | { t: "asr.partial"; text: string }                     // live partial → speculative prefill / UI echo
  | { t: "asr.final"; text: string; endOfSpeechAt: number; tone?: string; bridge?: string } // epoch ms; tone = voice-tone hint; bridge = what the front model already said
  | { t: "interrupt"; heardText: string }                   // barge-in: truncate to what user heard
  | { t: "metric"; turnId: string; firstAudioMs: number;   // client-measured headline latency (§11.1)
      marks?: Partial<Record<string, number>>; stages?: Partial<Record<string, number>> }   // per-stage voice trace
  | { t: "ping" };

/* ---------- REST (Appendix B.1, base /v1) ----------
POST   /v1/sessions                 {userId?, surface?}            → {sessionId, wsUrl, rtcToken, user:{id,name}}
WS     /v1/sessions/{id}/events     ← SessionEvent stream; → ClientMessage
GET    /v1/sessions/{id}/events?after=seq                         → SessionEvent[] (resync)
POST   /v1/sessions/{id}/text       {text, modality?:"voice"|"text"} → {turnId}
POST   /v1/sessions/{id}/interrupt  {heardText?}                   → {ok}
POST   /v1/approvals/{id}           {decision:"approve"|"reject", note?} → {ok, status}
GET    /v1/approvals?status=pending                                → Approval[]
GET    /v1/turns/{id}/trace                                        → {turnId, spans: Span[]}
GET    /v1/memory?subject=&type=&q=                                → {items: Memory[]}
PATCH  /v1/memory/{id}              {status?: "kept"|"review", content?}
DELETE /v1/memory/{id}                                             → {ok}
POST   /v1/memory/forget            {subject}                      → {ok, tombstone}
GET    /v1/memory/graph?at=ISO                                     → {nodes, edges}
GET    /v1/knowledge/corpora                                       → Corpus[]
GET    /v1/skills                                                  → Skill[]
PATCH  /v1/skills/{name}            {enabled?, alwaysConfirm?}
POST   /v1/tasks                    {title, goal}                  → Task
GET    /v1/tasks  |  GET /v1/tasks/{id}  |  POST /v1/tasks/{id}/cancel
GET    /v1/watchers | POST /v1/watchers | PATCH /v1/watchers/{id} | DELETE /v1/watchers/{id}
GET    /v1/tools/activity?limit=                                   → ToolActivity[]
GET    /v1/audit?limit=                                            → AuditRecord[]
GET    /v1/metrics/latency?minutes=60                              → {p50, p95, budgetMs, points:[{ts, ms}]}
GET    /v1/system/status                                           → SystemStatus
GET    /v1/ambient                                                 → {next: {title, at, where}|null, suggestions: string[]}
GET    /v1/brief                                                   → Brief  (v1.2)
POST   /v1/knowledge/documents      multipart: file (.md .txt .pdf), corpus?, acl? (comma list) → {docId,title,corpus,chunks,quarantined}
DELETE /v1/knowledge/documents/{id}                               → {ok}
GET    /v1/notes?kind=reminder|timer|note                         → Note[] {id,text,kind,dueAt,firedAt,createdAt}
DELETE /v1/notes/{id}                                             → {ok}
GET    /v1/sessions                                               → {id,surface,createdAt,lastActiveAt,turns,preview}[]
GET    /v1/sessions/{id}/turns                                    → {id,text,reply,tier,createdAt,firstAudioMs,interrupted,ok}[]
GET    /v1/media/{name}                                           → generated/cached image bytes (v1.3)
GET    /v1/tts/voices                                             → {voices:[{id,name,lang,engine,gender}], default}  (v1.3)
POST   /v1/tts                      {text, voice?, rate?}          → audio/wav  (server neural TTS, normalised pronunciation)
POST   /v1/actions/open             {url}                          → {ok}  (opens the URL in Chrome on the ARIA host; audited)
--- v1.4 ---
GET    /v1/agents                                                 → Agent[] {id,name,icon,domain,description,examples,tools}
POST   /v1/sessions/{id}/text       {text, modality?, attachments?: string[] (upload ids), agentId?: string} → {turnId}
POST   /v1/uploads                  multipart file (image/* or document) → {id, kind:"image"|"document", name, url, size}
GET    /v1/artifacts/{id}                                         → Artifact (latest version)
PUT    /v1/artifacts/{id}           {content}                     → Artifact (user edit in the canvas → new version)
POST   /v1/artifacts/{id}/run                                     → {approvalId}  (tier 2: confirm, then a code_run card arrives)
POST   /v1/secrets/{requestId}      {value} | {cancel: true}      → {ok}  (value never echoed, logged, traced or remembered)
PATCH  /v1/sessions/{id}            {title}                       → {ok}      DELETE /v1/sessions/{id} → {ok}
GET    /healthz | /readyz
*/
