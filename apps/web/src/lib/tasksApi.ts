import { API_BASE } from "./api";

/** Background agent-loop task controls: wrap up, steer, report — plus a defensive reader for the `loop` block
 * the orchestrator adds to model-driven tasks (budget, usage, activity feed). */

export type LoopEventKind = "progress" | "tool" | "state";
export interface LoopEvent {
  ts: string;
  kind: LoopEventKind;
  text: string;
}
export interface LoopBudget {
  minutes: number;
  rounds: number;
}
export interface LoopView {
  agent: string | null;
  budget: LoopBudget | null;
  used: LoopBudget;
  events: LoopEvent[];
  steerPending: number;
  wrapUp: boolean;
  reportPath: string | null;
}

export class TaskControlError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "TaskControlError";
  }
}

const enc = encodeURIComponent;

async function call(method: string, path: string, body?: unknown): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new TaskControlError(0, "Cannot reach AYRA core");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = (await res.json()) as { detail?: unknown };
      if (data && typeof data.detail === "string") detail = data.detail;
    } catch {
      /* not JSON */
    }
    throw new TaskControlError(res.status, detail || `HTTP ${res.status}`);
  }
  return res;
}

/** Ask a running background task to stop and write up what it has. */
export async function finishTask(id: string): Promise<void> {
  await call("POST", `/v1/tasks/${enc(id)}/finish`);
}

/** Add an instruction; the task reads it at the start of its next round. */
export async function steerTask(id: string, note: string): Promise<void> {
  const text = note.trim();
  if (!text) throw new TaskControlError(422, "Write an instruction first");
  await call("POST", `/v1/tasks/${enc(id)}/steer`, { note: text.slice(0, 1000) });
}

export function reportUrl(id: string): string {
  return `${API_BASE}/v1/tasks/${enc(id)}/report`;
}

/** The finished task's Markdown report. */
export async function fetchReport(id: string): Promise<string> {
  const res = await call("GET", `/v1/tasks/${enc(id)}/report`);
  return res.text();
}

export function reportFileName(path: string | null | undefined, id: string): string {
  const base = (path ?? "").split(/[\\/]/).pop() ?? "";
  return /\.md$/i.test(base) ? base : `task-${id}.md`;
}

/** Download the report as a .md file (browser only). */
export async function downloadReport(id: string, path?: string | null): Promise<void> {
  const text = await fetchReport(id);
  const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = reportFileName(path, id);
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const KINDS: LoopEventKind[] = ["progress", "tool", "state"];

/** Read the `loop` block of a task payload; null for fixed-plan tasks or anything malformed. */
export function readLoop(task: unknown): LoopView | null {
  if (!task || typeof task !== "object") return null;
  const loop = (task as { loop?: unknown }).loop;
  if (!loop || typeof loop !== "object") return null;
  const l = loop as Record<string, unknown>;
  const b = l.budget as Record<string, unknown> | null | undefined;
  const u = (l.used ?? {}) as Record<string, unknown>;
  const events = Array.isArray(l.events)
    ? l.events
        .filter((e): e is Record<string, unknown> => !!e && typeof e === "object")
        .map((e) => ({
          ts: typeof e.ts === "string" ? e.ts : "",
          kind: (KINDS.includes(e.kind as LoopEventKind) ? e.kind : "state") as LoopEventKind,
          text: typeof e.text === "string" ? e.text : "",
        }))
        .filter((e) => e.text)
    : [];
  return {
    agent: typeof l.agent === "string" ? l.agent : null,
    budget: b && typeof b === "object" ? { minutes: num(b.minutes), rounds: num(b.rounds) } : null,
    used: { minutes: num(u.minutes), rounds: num(u.rounds) },
    events,
    steerPending: num(l.steerPending),
    wrapUp: l.wrapUp === true,
    reportPath: typeof l.reportPath === "string" ? l.reportPath : null,
  };
}

/** 0..1 share of a budget used, clamped (0 when there is no limit). */
export function budgetShare(used: number, limit: number): number {
  if (!(limit > 0)) return 0;
  return Math.max(0, Math.min(1, used / limit));
}
