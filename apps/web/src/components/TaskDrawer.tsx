import { useEffect, useState, type FormEvent } from "react";
import { Check, ChevronDown, ChevronRight, Circle, Download, Flag, Loader2, Send, Square, X } from "lucide-react";
import type { Task, TaskStep } from "../contracts/rest";
import { api } from "../lib/api";
import { readTaskResult } from "../lib/artefact";
import { budgetShare, downloadReport, finishTask, readLoop, steerTask, type LoopView } from "../lib/tasksApi";
import { fmtDateTime, fmtDuration } from "../lib/format";
import { useNow } from "../lib/hooks";
import { setUi, useUi } from "../store/ui";
import { useSession } from "../store/session";
import { Drawer } from "./Drawer";
import { ChartWithTable } from "./ArtefactCard";
import { ResearchReport } from "./ResearchReport";
import { readResearchResult } from "../lib/citations";
import { Badge, Button, Empty, ErrorNote, cx, type Tone } from "./ui";

const STATUS_TONE: Record<string, Tone> = { running: "think", waiting: "warn", queued: "muted", done: "ok", failed: "danger", cancelled: "muted" };

function StepIcon({ status }: { status: string }) {
  if (status === "done" || status === "ok") return <Check size={14} className="text-accent-alt" aria-hidden />;
  if (status === "failed") return <X size={14} className="text-danger" aria-hidden />;
  if (status === "running") return <Loader2 size={14} className="animate-spin text-think motion-reduce:animate-none" aria-hidden />;
  return <Circle size={11} className="text-muted" aria-hidden />;
}

function stepDuration(s: TaskStep, now: number): string | null {
  if (!s.startedAt) return null;
  const end = s.endedAt ? Date.parse(s.endedAt) : now;
  return fmtDuration(end - Date.parse(s.startedAt));
}

function BudgetBar({ label, used, limit, unit }: { label: string; used: number; limit: number; unit: string }) {
  const share = budgetShare(used, limit);
  const shown = unit === "min" ? used.toFixed(1) : String(Math.round(used));
  return (
    <div className="min-w-0 flex-1">
      <div className="mb-1 flex items-baseline justify-between text-caption text-muted">
        <span>{label}</span>
        <span className="tnum">
          {shown} / {limit} {unit}
        </span>
      </div>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-raised"
        role="progressbar"
        aria-label={`${label} used`}
        aria-valuemin={0}
        aria-valuemax={limit}
        aria-valuenow={Math.min(used, limit)}
      >
        <div
          className={cx("h-full rounded-full transition-[width] duration-300", share >= 0.9 ? "bg-attention" : "bg-accent")}
          style={{ width: `${Math.round(share * 100)}%` }}
        />
      </div>
    </div>
  );
}

const EVENT_TONE: Record<string, string> = { progress: "text-ink", tool: "text-muted", state: "text-think" };

/** Agent-loop controls: wrap up, steer, budget, activity feed and the report download. */
function LoopPanel({ taskId, loop, active }: { taskId: string; loop: LoopView; active: boolean }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"finish" | "steer" | "report" | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [showFeed, setShowFeed] = useState(true);

  const run = async (kind: "finish" | "steer" | "report", fn: () => Promise<void>, ok?: string) => {
    setBusy(kind);
    setMsg(null);
    try {
      await fn();
      if (ok) setMsg(ok);
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!note.trim()) return;
    void run("steer", async () => {
      await steerTask(taskId, note);
      setNote("");
    }, "Instruction sent — it applies from the next round.");
  };
  const events = [...loop.events].reverse();

  return (
    <section className="space-y-3">
      {loop.budget && (
        <div className="flex gap-4">
          <BudgetBar label="Time" used={loop.used.minutes} limit={loop.budget.minutes} unit="min" />
          <BudgetBar label="Rounds" used={loop.used.rounds} limit={loop.budget.rounds} unit="rounds" />
        </div>
      )}
      {active && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              disabled={busy !== null || loop.wrapUp}
              onClick={() => void run("finish", () => finishTask(taskId), "Wrapping up — the final result is on its way.")}
            >
              <Flag size={11} aria-hidden /> {loop.wrapUp ? "Wrapping up…" : busy === "finish" ? "Asking…" : "Wrap up now"}
            </Button>
            {loop.steerPending > 0 && <span className="text-caption text-muted">{loop.steerPending} instruction(s) queued</span>}
          </div>
          <form className="flex gap-2" onSubmit={submit}>
            <label htmlFor={`steer-${taskId}`} className="sr-only">
              Add instruction
            </label>
            <input
              id={`steer-${taskId}`}
              value={note}
              maxLength={1000}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Add instruction (e.g. focus on 2026 figures)"
              className="h-8 min-w-0 flex-1 rounded-control border border-line bg-panel px-2.5 text-caption text-ink placeholder:text-muted focus:outline-none focus:ring-1 focus:ring-accent"
            />
            <Button size="sm" type="submit" disabled={busy !== null || !note.trim()}>
              <Send size={11} aria-hidden /> {busy === "steer" ? "Sending…" : "Add instruction"}
            </Button>
          </form>
        </div>
      )}
      {loop.reportPath && (
        <Button size="sm" disabled={busy !== null} onClick={() => void run("report", () => downloadReport(taskId, loop.reportPath))}>
          <Download size={11} aria-hidden /> {busy === "report" ? "Preparing…" : "Download .md"}
        </Button>
      )}
      {msg && (
        <p className="text-caption text-muted" role="status">
          {msg}
        </p>
      )}
      <div>
        <button
          type="button"
          className="label-caps flex items-center gap-1 text-muted hover:text-ink"
          aria-expanded={showFeed}
          onClick={() => setShowFeed((v) => !v)}
        >
          {showFeed ? <ChevronDown size={12} aria-hidden /> : <ChevronRight size={12} aria-hidden />} Activity ({loop.events.length})
        </button>
        {showFeed &&
          (events.length === 0 ? (
            <p className="mt-1 text-caption text-muted">No activity yet.</p>
          ) : (
            <ul className="mt-2 max-h-56 space-y-1 overflow-y-auto pr-1">
              {events.map((e, i) => (
                <li key={`${e.ts}-${i}`} className="flex gap-2 text-caption">
                  <span className="tnum shrink-0 text-muted">{e.ts ? new Date(e.ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : ""}</span>
                  <span className={cx("min-w-0 break-words", EVENT_TONE[e.kind] ?? "text-muted")}>{e.text}</span>
                </li>
              ))}
            </ul>
          ))}
      </div>
    </section>
  );
}

/** Deck → task detail: step timeline (failed steps stay visible), specialist, durations, result + chart. */
export function TaskDrawer() {
  const id = useUi((s) => s.openTaskId);
  const live = useSession((s) => (id ? s.tasks[id] : undefined));
  const artefactKey = useSession((s) => (id ? s.artefactsByTask[id] : undefined));
  const artefact = useSession((s) => (artefactKey ? s.timeline.find((i) => i.key === artefactKey) : undefined));
  const [task, setTask] = useState<Task | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const now = useNow(1000);

  useEffect(() => {
    if (!id) return;
    let alive = true;
    setTask(null);
    setErr(null);
    const load = () =>
      api
        .task(id)
        .then((t) => alive && setTask(t))
        .catch((e: Error) => alive && setErr(e.message));
    void load();
    const iv = setInterval(load, 4000);
    return () => {
      alive = false;
      clearInterval(iv);
    };
  }, [id, live?.status, live?.step]);

  const close = () => setUi({ openTaskId: null });
  const status = live?.status ?? task?.status;
  const active = status === "running" || status === "waiting" || status === "queued";
  const result = readTaskResult(task?.result);
  const loop = readLoop(task);
  const chart = result.chart ?? (artefact?.kind === "artefact" ? artefact.chart : null);
  const table = result.table.length ? result.table : artefact?.kind === "artefact" ? artefact.table : [];

  return (
    <Drawer open={id !== null} onClose={close} title={task?.title ?? live?.title ?? "Task"} width="max-w-[640px]">
      {err && !task && <ErrorNote>Task unavailable: {err}</ErrorNote>}
      {!task && !err && <Empty>Loading…</Empty>}
      {task && (
        <div className="space-y-6">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={STATUS_TONE[status ?? ""] ?? "muted"}>{status}</Badge>
            <span className="text-caption text-muted">
              step {live?.step ?? task.step} of {live?.total ?? task.total} · {task.specialist} specialist · started {fmtDateTime(task.createdAt)}
            </span>
            {active && (
              <Button
                size="sm"
                variant="danger"
                className="ml-auto"
                disabled={stopping}
                onClick={async () => {
                  setStopping(true);
                  try {
                    await api.cancelTask(task.id);
                  } finally {
                    setStopping(false);
                  }
                }}
              >
                <Square size={11} aria-hidden /> {stopping ? "Stopping…" : "Stop task"}
              </Button>
            )}
          </div>
          {loop && <LoopPanel taskId={task.id} loop={loop} active={active} />}
          {task.goal && (
            <section>
              <h3 className="label-caps mb-1">Goal</h3>
              <p className="text-body text-ink">{task.goal}</p>
            </section>
          )}
          <section>
            <h3 className="label-caps mb-2">Plan</h3>
            {task.steps.length === 0 ? (
              <Empty>No step plan reported.</Empty>
            ) : (
              <ol className="relative space-y-0">
                {task.steps.map((s, i) => {
                  const dur = stepDuration(s, now);
                  const specialist = (s as TaskStep & { specialist?: string }).specialist ?? task.specialist;
                  return (
                    <li key={i} className="relative flex gap-3 pb-4 last:pb-0">
                      {i < task.steps.length - 1 && <span aria-hidden className="absolute left-[9px] top-6 h-[calc(100%-16px)] w-px bg-line" />}
                      <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line bg-panel">
                        <StepIcon status={s.status} />
                      </span>
                      <div className="min-w-0 flex-1">
                        <p className={cx("text-body", s.status === "failed" ? "text-danger" : s.status === "pending" || s.status === "queued" ? "text-muted" : "text-ink")}>
                          {i + 1}. {s.name}
                        </p>
                        <p className="text-caption text-muted">
                          {s.status} · {specialist}
                          {dur && <span className="tnum"> · {dur}</span>}
                        </p>
                        {s.note && <p className={cx("mt-0.5 text-caption", s.status === "failed" ? "text-danger" : "text-muted")}>{s.note}</p>}
                      </div>
                    </li>
                  );
                })}
              </ol>
            )}
          </section>
          {(result.summary || chart || table.length > 0) && (
            <section>
              <h3 className="label-caps mb-2">Result</h3>
              {readResearchResult(task.result) ? (
                <ResearchReport result={task.result} className="mb-4" />
              ) : (
                result.summary && <p className="mb-4 whitespace-pre-wrap text-body text-ink">{result.summary}</p>
              )}
              {(chart || table.length > 0) && (
                <div className="rounded-card border border-line p-4">
                  <ChartWithTable title={chart?.title ?? task.title} chart={chart} table={table} compact />
                </div>
              )}
            </section>
          )}
          {status === "failed" && !result.summary && <ErrorNote>The task failed — see the failed step above.</ErrorNote>}
        </div>
      )}
    </Drawer>
  );
}
