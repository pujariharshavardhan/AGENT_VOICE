import { useState } from "react";
import { Clock, Play, X } from "lucide-react";
import { API_BASE } from "../lib/api";
import { useNow, usePoll } from "../lib/hooks";
import { formatRunAt, untilLabel, type Repeat } from "../lib/scheduleFormat";
import { cx } from "./ui";

/** One row of GET /v1/scheduled-tasks (alias of /v1/tasks/scheduled). */
export interface ScheduledTask {
  id: string;
  kind: string;
  goal: string;
  runAt: string;
  localRunAt?: string | null;
  repeat: Repeat;
  status: string;
  lastTaskId?: string | null;
  lastError?: string | null;
}

/** Own fetch helper: this panel ships before the shared api.ts gains scheduled-task calls. */
async function call<T>(method: string, path: string): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/v1/scheduled-tasks${path}`, { method });
  } catch {
    throw new Error("Cannot reach AYRA core");
  }
  const text = await res.text();
  let data: unknown;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : res.statusText;
    throw new Error(`${res.status} ${detail}`);
  }
  return data as T;
}

export const scheduledApi = {
  list: () => call<ScheduledTask[]>("GET", ""),
  cancel: (id: string) => call<{ ok: boolean }>("DELETE", `/${encodeURIComponent(id)}`),
  runNow: (id: string) => call<{ ok: boolean; taskId: string }>("POST", `/${encodeURIComponent(id)}/run-now`),
};

/** Background tasks queued to start later ("research AI news every morning at 7"), soonest first. */
export function ScheduledTasks({ className }: { className?: string }) {
  const poll = usePoll(() => scheduledApi.list(), 15_000);
  const now = useNow(30_000);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const items = [...(poll.data ?? [])].filter((t) => t.status === "scheduled").sort((a, b) => a.runAt.localeCompare(b.runAt));

  async function act(t: ScheduledTask, what: "run" | "cancel") {
    setBusy(t.id);
    setErr(null);
    try {
      if (what === "run") await scheduledApi.runNow(t.id);
      else {
        poll.mutate((p) => (p ?? []).filter((x) => x.id !== t.id));
        await scheduledApi.cancel(t.id);
      }
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(null);
      void poll.refresh();
    }
  }

  if (poll.error && !poll.data) return null; // endpoint not wired yet: stay quiet
  if (poll.data && items.length === 0) return null;
  const nowDate = new Date(now);
  return (
    <section aria-labelledby="scheduled-tasks-h" className={className}>
      <h2 id="scheduled-tasks-h" className="label-caps mb-2">
        Scheduled tasks
      </h2>
      {err && (
        <p role="alert" className="text-caption text-danger">
          {err}
        </p>
      )}
      <ul className="space-y-1.5">
        {items.slice(0, 6).map((t) => {
          const due = Date.parse(t.runAt);
          return (
            <li key={t.id} className="group flex items-center gap-2">
              <span
                className="tnum inline-flex shrink-0 items-center gap-1 rounded-control bg-raised px-1.5 py-0.5 text-caption text-accent"
                title={Number.isNaN(due) ? undefined : untilLabel(due - now)}
              >
                <Clock size={12} aria-hidden />
                {formatRunAt(t.runAt, nowDate, t.repeat)}
              </span>
              <span className="min-w-0 flex-1 truncate text-body text-ink" title={t.goal}>
                {t.goal}
              </span>
              <button
                type="button"
                disabled={busy === t.id}
                onClick={() => void act(t, "run")}
                aria-label={`Start now: ${t.goal}`}
                title="Start now"
                className={cx(
                  "inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-control text-muted hover:bg-raised hover:text-ink",
                  busy === t.id && "opacity-50",
                )}
              >
                <Play size={14} aria-hidden />
              </button>
              <button
                type="button"
                disabled={busy === t.id}
                onClick={() => void act(t, "cancel")}
                aria-label={`Cancel scheduled task: ${t.goal}`}
                title="Cancel"
                className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-control text-muted hover:bg-raised hover:text-ink"
              >
                <X size={14} aria-hidden />
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
