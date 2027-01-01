import type { Artifact, SessionEvent } from "../contracts/events";
import type {
  Ambient,
  Approval,
  ApprovalDecisionResponse,
  AuditRecord,
  Corpus,
  CreateSessionResponse,
  CreateWatcherRequest,
  Latency,
  Memory,
  MemoryGraph,
  MemoryList,
  Skill,
  SubmitTextResponse,
  SystemStatus,
  Task,
  ToolActivity,
  Trace,
  UndoResponse,
  Brief,
  AgentInfo,
  UploadResult,
  Providers,
  ProviderSlotName,
  PresetsResponse,
  ProviderTestResult,
  PutProvider,
  Me,
  Preferences,
  Usage,
  SttResponse,
  Note,
  NoteKind,
  PastTurn,
  SessionSummary,
  UploadedDocument,
  Watcher,
} from "../contracts/rest";

export interface TtsVoice {
  id: string;
  name: string;
  lang: string;
  engine: string;
  gender: string;
}
export interface TtsVoices {
  voices: TtsVoice[];
  default: string;
}

/** Resolve server-relative media paths (/v1/media/...) against VITE_API_BASE; pass absolute URLs through. */
export function mediaUrl(u: string | null | undefined): string | null {
  if (!u) return null;
  if (/^(https?:|data:|blob:)/i.test(u)) return u;
  return API_BASE + (u.startsWith("/") ? u : `/${u}`);
}

/** Open a URL in Chrome on the AYRA host; fall back to a new tab here. */
export async function openInChrome(url: string): Promise<"host" | "tab"> {
  try {
    const r = await api.openOnHost(url);
    if (r && r.ok !== false) return "host";
  } catch {
    /* fall through */
  }
  window.open(url, "_blank", "noopener,noreferrer");
  return "tab";
}

export type DevEventType = "calendar.changed" | "ticket.created" | "mail.received" | "price.changed";
export const DEV_EVENT_TYPES: DevEventType[] = ["calendar.changed", "ticket.created", "mail.received", "price.changed"];

/** Empty in dev (Vite proxies /v1); set VITE_API_BASE when the orchestrator is on another origin. */
export const API_BASE: string = (import.meta.env.VITE_API_BASE as string | undefined)?.replace(/\/$/, "") ?? "";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly body?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** true when the failure means "the core is unreachable" rather than "the core said no". */
export function isUnreachable(err: unknown): boolean {
  if (err instanceof ApiError) return err.status === 0 || err.status === 502 || err.status === 503 || err.status === 504;
  return true;
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "Cannot reach AYRA core");
  }
  const text = await res.text();
  let data: unknown = undefined;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) {
    if (res.status === 502 || res.status === 504) throw new ApiError(res.status, "Cannot reach AYRA core", data);
    const detail =
      data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : res.statusText;
    throw new ApiError(res.status, `${res.status} ${detail}`, data);
  }
  return data as T;
}

/** Lists are specified as bare arrays except /v1/memory ({items}); accept either defensively. */
function asList<T>(data: T[] | { items: T[] } | null | undefined): T[] {
  if (!data) return [];
  return Array.isArray(data) ? data : Array.isArray(data.items) ? data.items : [];
}

const enc = encodeURIComponent;

function qs(params: Record<string, string | number | undefined | null>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
}

export const api = {
  health: (signal?: AbortSignal) => request<unknown>("GET", "/healthz", undefined, signal),

  createSession: () => request<CreateSessionResponse>("POST", "/v1/sessions", { surface: "web" }),
  resync: async (sessionId: string, after: number) =>
    asList(await request<SessionEvent[] | { items: SessionEvent[] }>("GET", `/v1/sessions/${enc(sessionId)}/events${qs({ after })}`)),
  submitText: (sessionId: string, text: string, modality: "voice" | "text", extra: { attachments?: string[]; agentId?: string; bridge?: string } = {}) =>
    request<SubmitTextResponse>("POST", `/v1/sessions/${enc(sessionId)}/text`, {
      text,
      modality,
      ...(extra.attachments?.length ? { attachments: extra.attachments } : {}),
      ...(extra.agentId ? { agentId: extra.agentId } : {}),
      ...(extra.bridge ? { bridge: extra.bridge } : {}),
    }),
  patchSession: (id: string, title: string) => request<{ ok: boolean }>("PATCH", `/v1/sessions/${enc(id)}`, { title }),
  deleteSession: (id: string) => request<{ ok: boolean }>("DELETE", `/v1/sessions/${enc(id)}`),
  agents: async () => asList(await request<AgentInfo[] | { items: AgentInfo[] }>("GET", "/v1/agents")),
  artifact: (id: string) => request<Artifact>("GET", `/v1/artifacts/${enc(id)}`),
  putArtifact: (id: string, content: string) => request<Artifact>("PUT", `/v1/artifacts/${enc(id)}`, { content }),
  runArtifact: (id: string) => request<{ approvalId: string }>("POST", `/v1/artifacts/${enc(id)}/run`),
  submitSecret: (requestId: string, value: string) => request<{ ok: boolean }>("POST", `/v1/secrets/${enc(requestId)}`, { value }),
  cancelSecret: (requestId: string) => request<{ ok: boolean }>("POST", `/v1/secrets/${enc(requestId)}`, { cancel: true }),
  interrupt: (sessionId: string, heardText: string) =>
    request<{ ok: boolean }>("POST", `/v1/sessions/${enc(sessionId)}/interrupt`, { heardText }),

  approvals: async (status = "pending") => asList(await request<Approval[] | { items: Approval[] }>("GET", `/v1/approvals${qs({ status })}`)),
  decide: (id: string, decision: "approve" | "reject", note?: string) =>
    request<ApprovalDecisionResponse>("POST", `/v1/approvals/${enc(id)}`, note ? { decision, note } : { decision }),

  trace: (turnId: string) => request<Trace>("GET", `/v1/turns/${enc(turnId)}/trace`),

  memory: async (q: { subject?: string; type?: string; q?: string } = {}) =>
    asList(await request<MemoryList | Memory[]>("GET", `/v1/memory${qs(q)}`)),
  patchMemory: (id: string, patch: { status?: "kept" | "review"; content?: string }) =>
    request<Memory>("PATCH", `/v1/memory/${enc(id)}`, patch),
  deleteMemory: (id: string) => request<{ ok: boolean }>("DELETE", `/v1/memory/${enc(id)}`),
  forget: (subject: string) => request<{ ok: boolean; tombstone: unknown }>("POST", "/v1/memory/forget", { subject }),
  graph: (at?: string) => request<MemoryGraph>("GET", `/v1/memory/graph${qs({ at })}`),
  corpora: async () => asList(await request<Corpus[] | { items: Corpus[] }>("GET", "/v1/knowledge/corpora")),

  skills: async () => asList(await request<Skill[] | { items: Skill[] }>("GET", "/v1/skills")),
  patchSkill: (name: string, patch: { enabled?: boolean; alwaysConfirm?: boolean }) =>
    request<Skill>("PATCH", `/v1/skills/${enc(name)}`, patch),

  tasks: async () => asList(await request<Task[] | { items: Task[] }>("GET", "/v1/tasks")),
  cancelTask: (id: string) => request<unknown>("POST", `/v1/tasks/${enc(id)}/cancel`),

  watchers: async () => asList(await request<Watcher[] | { items: Watcher[] }>("GET", "/v1/watchers")),
  createWatcher: (body: CreateWatcherRequest) => request<Watcher>("POST", "/v1/watchers", body),
  patchWatcher: (id: string, patch: Partial<Pick<Watcher, "enabled" | "channel" | "description">>) =>
    request<Watcher>("PATCH", `/v1/watchers/${enc(id)}`, patch),
  deleteWatcher: (id: string) => request<unknown>("DELETE", `/v1/watchers/${enc(id)}`),

  toolActivity: async (limit = 30) =>
    asList(await request<ToolActivity[] | { items: ToolActivity[] }>("GET", `/v1/tools/activity${qs({ limit })}`)),
  undoTool: (callId: string) => request<UndoResponse>("POST", `/v1/tools/${enc(callId)}/undo`),
  audit: async (limit = 100) => asList(await request<AuditRecord[] | { items: AuditRecord[] }>("GET", `/v1/audit${qs({ limit })}`)),
  latency: (minutes = 60) => request<Latency>("GET", `/v1/metrics/latency${qs({ minutes })}`),
  systemStatus: () => request<SystemStatus>("GET", "/v1/system/status"),
  ambient: () => request<Ambient>("GET", "/v1/ambient"),

  task: (id: string) => request<Task>("GET", `/v1/tasks/${enc(id)}`),
  brief: () => request<Brief>("GET", "/v1/brief"),
  notes: async (kind?: NoteKind) => asList(await request<Note[] | { items: Note[] }>("GET", `/v1/notes${qs({ kind })}`)),
  deleteNote: (id: string) => request<{ ok: boolean }>("DELETE", `/v1/notes/${enc(id)}`),
  sessions: async () => asList(await request<SessionSummary[] | { items: SessionSummary[] }>("GET", "/v1/sessions")),
  sessionTurns: async (id: string) => asList(await request<PastTurn[] | { items: PastTurn[] }>("GET", `/v1/sessions/${enc(id)}/turns`)),
  deleteDocument: (id: string) => request<{ ok: boolean }>("DELETE", `/v1/knowledge/documents/${enc(id)}`),

  openOnHost: (url: string) => request<{ ok: boolean }>("POST", "/v1/actions/open", { url }),
  ttsVoices: () => request<TtsVoices>("GET", "/v1/tts/voices"),
  providers: () => request<Providers>("GET", "/v1/providers"),
  /** Duplex voice: what did the user mean by what they said while AYRA was talking / paused? */
  voiceIntent: (text: string, state: "speaking" | "paused" | "idle", lastReply?: string) =>
    request<{ intent: string; confidence: number; route?: { tool: string; args: Record<string, unknown> } }>("POST", "/v1/voice/intent", { text, state, ...(lastReply ? { last_reply: lastReply } : {}) }),
  /** Semantic end-of-turn: has the speaker finished their thought, or paused mid-sentence? */
  voiceTurn: (text: string, lastReply?: string) =>
    request<{ complete: boolean; bridge?: string }>("POST", "/v1/voice/turn", { text, ...(lastReply ? { last_reply: lastReply } : {}) }),
  putProvider: (slot: ProviderSlotName, body: PutProvider) => request<unknown>("PUT", `/v1/providers/${enc(slot)}`, body),
  me: () => request<Me>("GET", "/v1/me"),
  patchMe: (patch: Partial<Omit<Me, "id">>) => request<Me>("PATCH", "/v1/me", patch),
  preferences: () => request<Preferences>("GET", "/v1/me/preferences"),
  patchPreferences: (patch: Partial<Preferences>) => request<Preferences>("PATCH", "/v1/me/preferences", patch),
  exportData: () => request<unknown>("GET", "/v1/me/export"),
  usage: (days = 30) => request<Usage>("GET", `/v1/usage${qs({ days })}`),
  readyz: () => request<unknown>("GET", "/readyz"),

  /* ---------- v1.5: host, files, providers, voice ---------- */
  systemMetrics: () => request<{ available: boolean; current: unknown; history: unknown[] }>("GET", "/v1/system/metrics"),
  undoFileChange: (id: string, force = false) =>
    request<FileUndoResponse>("POST", `/v1/files/undo/${enc(id)}${force ? "?force=1" : ""}`),
  fileJournal: (today = true) => request<{ items: FileJournalEntry[] }>("GET", `/v1/files/journal${today ? "?today=1" : ""}`),
  providerPresets: () => request<PresetsResponse>("GET", "/v1/providers/presets"),
  testLlmProvider: (body: PutProvider & { capabilities?: boolean }) =>
    request<ProviderTestResult>("POST", "/v1/providers/llm/test", body),
  voiceLatency: (n = 100) => request<unknown>("GET", `/v1/voice/latency${qs({ n })}`),
  voiceHotkey: () => request<{ enabled: boolean; chord: string; scope: string }>("GET", "/v1/voice/hotkey"),
  putVoiceHotkey: (body: { enabled: boolean; chord: string }) =>
    request<{ enabled: boolean; chord: string; scope: string }>("PUT", "/v1/voice/hotkey", body),
  workspaceBrief: (path?: string, session?: string) => request<unknown>("GET", `/v1/workspace/brief${qs({ path, session })}`),
  reminders: async (includeMissed = false) =>
    asList(await request<Note[] | { items: Note[] }>("GET", `/v1/reminders${includeMissed ? "?include_missed=1" : ""}`)),
  snoozeNote: (id: string, minutes = 10) => request<unknown>("POST", `/v1/notes/${enc(id)}/snooze`, { minutes }),

  /** DEV ONLY: simulate a domain event so watchers can fire. */
  devEvent: (type: DevEventType, payload?: Record<string, unknown>) =>
    request<unknown>("POST", "/v1/dev/events", payload ? { type, payload } : { type }),
};

export interface FileUndoResponse { status: string; id: string; op: string; message: string }
export interface FileJournalEntry {
  id: string; op: string; summary: string; reversible: boolean; undone: boolean; createdAt: string; payload: unknown;
}

/** Turn the wsUrl returned by POST /v1/sessions (usually a path) into an absolute ws(s):// URL. */
export function resolveWsUrl(wsUrl: string, loc: { protocol: string; host: string } = window.location): string {
  if (/^wss?:\/\//i.test(wsUrl)) return wsUrl;
  if (/^https?:\/\//i.test(wsUrl)) return wsUrl.replace(/^http/i, "ws");
  const base = API_BASE || `${loc.protocol}//${loc.host}`;
  const u = new URL(wsUrl, base);
  u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
  return u.toString();
}

/**
 * Multipart upload with progress (fetch has no upload progress, so XHR).
 * POST /v1/knowledge/documents  file, corpus?, acl? (comma list)
 */
export function uploadDocument(
  file: File,
  opts: { corpus?: string; acl?: string },
  onProgress: (fraction: number) => void,
): { promise: Promise<UploadedDocument>; abort: () => void } {
  const xhr = new XMLHttpRequest();
  const promise = new Promise<UploadedDocument>((resolve, reject) => {
    const fd = new FormData();
    fd.append("file", file);
    if (opts.corpus) fd.append("corpus", opts.corpus);
    if (opts.acl) fd.append("acl", opts.acl);
    xhr.open("POST", `${API_BASE}/v1/knowledge/documents`);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let data: unknown = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* non-JSON */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as UploadedDocument);
      else {
        const detail = data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : xhr.statusText;
        reject(new ApiError(xhr.status, xhr.status === 502 || xhr.status === 504 ? "Cannot reach AYRA core" : `${xhr.status} ${detail}`, data));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, "Cannot reach AYRA core"));
    xhr.onabort = () => reject(new ApiError(0, "Upload cancelled"));
    xhr.send(fd);
  });
  return { promise, abort: () => xhr.abort() };
}

/** POST /v1/stt (multipart). 503 = no STT provider configured. */
export async function transcribe(blob: Blob, language?: string): Promise<SttResponse> {
  const fd = new FormData();
  const ext = blob.type.includes("wav") ? "wav" : blob.type.includes("ogg") ? "ogg" : "webm";
  fd.append("file", blob, `speech.${ext}`);
  if (language) fd.append("language", language);
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/v1/stt`, { method: "POST", body: fd });
  } catch {
    throw new ApiError(0, "Cannot reach AYRA core");
  }
  const data: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : res.statusText;
    throw new ApiError(res.status, `${res.status} ${detail}`, data);
  }
  return data as SttResponse;
}

/** POST /v1/uploads (multipart) with progress. */
export function uploadFile(file: File, onProgress: (f: number) => void): { promise: Promise<UploadResult>; abort: () => void } {
  const xhr = new XMLHttpRequest();
  const promise = new Promise<UploadResult>((resolve, reject) => {
    const fd = new FormData();
    fd.append("file", file, file.name || "pasted.png");
    xhr.open("POST", `${API_BASE}/v1/uploads`);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let data: unknown = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as UploadResult);
      else reject(new ApiError(xhr.status, xhr.status === 404 ? "Uploads aren't available yet" : `Upload failed (${xhr.status})`, data));
    };
    xhr.onerror = () => reject(new ApiError(0, "Cannot reach AYRA core"));
    xhr.onabort = () => reject(new ApiError(0, "Upload cancelled"));
    xhr.send(fd);
  });
  return { promise, abort: () => xhr.abort() };
}
