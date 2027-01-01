/** Screen 3 · Command Deck — what AYRA is doing, has done and is watching. */
import { useMemo, useState } from "react";
import { Check, Circle, Loader2, Square, X } from "lucide-react";
import type { Memory, Task, ToolActivity, ToolActivityStatus, Watcher } from "../contracts/rest";
import { api } from "../lib/api";
import { fmtDuration, fmtMs, fmtNum, fmtTime, isToday, truncate } from "../lib/format";
import { useNow, usePoll } from "../lib/hooks";
import { useSession } from "../store/session";
import { setUi, useUi } from "../store/ui";
import { Badge, Button, Empty, ErrorNote, Panel, RiskBadge, Switch, cx, type Tone } from "../components/ui";
import { HBar, Sparkline } from "../components/charts";
import { UndoButton, undoWindowSeconds } from "../components/ToolCard";
import { HostMetricsPanel } from "../components/HostMetricsPanel";
import { ScheduledTasks } from "../components/ScheduledTasks";
import { WatcherTopicBadge } from "../components/WatcherTopicBadge";

const ACTIVE = new Set(["queued", "running", "waiting"]);

function StepTimeline({ task }: { task: Task }) {
  if (!task.steps?.length) {
    return (
      <div className="mt-2 flex gap-1" aria-label={`step ${task.step} of ${task.total}`}>
        {Array.from({ length: Math.max(1, task.total) }, (_, i) => (
          <span key={i} className={cx("h-1.5 flex-1 rounded-full", i < task.step ? "bg-accent-alt" : i === task.step ? "bg-think" : "bg-raised")} />
        ))}
      </div>
    );
  }
  return (
    <ol className="mt-2 space-y-1">
      {task.steps.map((s, i) => {
        const st = s.status;
        const icon =
          st === "done" || st === "ok" ? (
            <Check size={12} className="text-accent-alt" aria-hidden />
          ) : st === "failed" ? (
            <X size={12} className="text-danger" aria-hidden />
          ) : st === "running" ? (
            <Loader2 size={12} className="animate-spin text-think motion-reduce:animate-none" aria-hidden />
          ) : (
            <Circle size={10} className="text-muted" aria-hidden />
          );
        return (
          <li key={i} className="flex items-start gap-2 text-caption">
            <span className="mt-0.5 w-3 shrink-0">{icon}</span>
            <span className={cx(st === "failed" ? "text-danger" : st === "pending" || st === "queued" ? "text-muted" : "text-ink")}>
              {s.name}
              <span className="text-muted"> · {st}</span>
              {s.note && <span className={st === "failed" ? "text-danger" : "text-muted"}> — {s.note}</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function TasksPanel() {
  const poll = usePoll(() => api.tasks(), 5000);
  const live = useSession((s) => s.tasks);
  const now = useNow(1000);
  const [stopping, setStopping] = useState<string | null>(null);
  const [showDone, setShowDone] = useState(true);

  const tasks = useMemo(() => {
    const byId = new Map<string, Task>();
    for (const t of poll.data ?? []) byId.set(t.id, t);
    for (const l of Object.values(live)) {
      const prev = byId.get(l.taskId);
      byId.set(l.taskId, {
        id: l.taskId,
        title: l.title,
        goal: prev?.goal ?? "",
        status: l.status,
        step: l.step,
        total: l.total,
        specialist: l.specialist,
        steps: prev?.steps ?? [],
        createdAt: prev?.createdAt ?? l.ts,
        updatedAt: l.ts > (prev?.updatedAt ?? "") ? l.ts : (prev?.updatedAt ?? l.ts),
        result: prev?.result ?? null,
      });
    }
    return [...byId.values()].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
  }, [poll.data, live]);

  const active = tasks.filter((t) => ACTIVE.has(t.status));
  const recent = tasks.filter((t) => !ACTIVE.has(t.status)).slice(0, 5);
  const running = active.filter((t) => t.status === "running").length;
  const waiting = active.filter((t) => t.status === "waiting").length;

  async function stop(id: string) {
    setStopping(id);
    try {
      await api.cancelTask(id);
      await poll.refresh();
    } finally {
      setStopping(null);
    }
  }

  return (
    <Panel id="tasks" title="Active tasks" meta={`${running} running · ${waiting} waiting`} className="lg:col-span-7">
      {poll.error && !poll.data && <ErrorNote>Tasks unavailable: {poll.error}</ErrorNote>}
      {active.length === 0 && <Empty>No active tasks.</Empty>}
      <ul className="divide-y divide-line">
        {active.map((t) => (
          <li key={t.id} className="py-3">
            <div className="flex items-start gap-3">
              <div className="min-w-0 flex-1">
                <button
                  type="button"
                  onClick={() => setUi({ openTaskId: t.id })}
                  className="block max-w-full truncate text-left text-body font-medium text-ink underline-offset-4 hover:text-accent hover:underline"
                >
                  {t.title}
                </button>
                <p className="text-caption text-muted">
                  <StatusText status={t.status} /> · step {t.step} of {t.total} · {t.specialist} specialist
                </p>
              </div>
              <span className="tnum shrink-0 text-caption text-muted">{fmtDuration(now - Date.parse(t.createdAt))}</span>
              <Button size="sm" variant="danger" onClick={() => stop(t.id)} disabled={stopping === t.id} aria-label={`Stop task ${t.title}`}>
                <Square size={11} aria-hidden /> {stopping === t.id ? "Stopping…" : "Stop"}
              </Button>
            </div>
            <StepTimeline task={t} />
          </li>
        ))}
      </ul>
      {recent.length > 0 && (
        <div className="mt-2 border-t border-line pt-2">
          <button type="button" className="text-caption text-muted hover:text-ink" aria-expanded={showDone} onClick={() => setShowDone((v) => !v)}>
            {showDone ? "Hide" : "Show"} recently finished ({recent.length})
          </button>
          {showDone && (
            <ul className="mt-2 space-y-1">
              {recent.map((t) => (
                <li key={t.id} className="flex justify-between gap-3 text-caption">
                  <button type="button" onClick={() => setUi({ openTaskId: t.id })} className="truncate text-left text-ink hover:text-accent hover:underline">
                    {t.title}
                  </button>
                  <StatusText status={t.status} />
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Panel>
  );
}

function StatusText({ status }: { status: string }) {
  const tone: Record<string, string> = {
    running: "text-think",
    waiting: "text-attention",
    queued: "text-muted",
    done: "text-accent-alt",
    failed: "text-danger",
    cancelled: "text-muted",
  };
  return <span className={tone[status] ?? "text-muted"}>{status}</span>;
}

function LatencyPanel() {
  const poll = usePoll(() => api.latency(60), 5000);
  const d = poll.data;
  const budget = d?.budgetMs ?? 800;
  const within = d?.p50 !== null && d?.p50 !== undefined ? d.p50 <= budget : null;
  return (
    <Panel id="latency" title="Response latency" meta="last 60 min · end of speech → first audio" className="lg:col-span-5">
      {poll.error && !d && <ErrorNote>Latency unavailable: {poll.error}</ErrorNote>}
      <div className="flex flex-wrap items-end gap-6">
        <div>
          <p className="tnum text-display text-ink">{d?.p50 != null ? Math.round(d.p50).toLocaleString() : "—"}</p>
          <p className="text-caption text-muted">ms p50</p>
        </div>
        <div>
          <p className="tnum text-title text-ink">{fmtMs(d?.p95)}</p>
          <p className="text-caption text-muted">p95</p>
        </div>
        <div className="ml-auto text-right">
          {within === null ? (
            <Badge>no data</Badge>
          ) : within ? (
            <Badge tone="ok">✓ within budget</Badge>
          ) : (
            <Badge tone="warn">over budget</Badge>
          )}
          <p className="tnum mt-1 text-caption text-muted">{budget} ms threshold</p>
        </div>
      </div>
      <div className="mt-3">
        <Sparkline points={d?.points ?? []} threshold={budget} label="Latency trend" />
        <p className="mt-1 flex items-center gap-3 text-[11px] text-muted">
          <span className="inline-flex items-center gap-1">
            <span className="h-0.5 w-4 bg-accent" aria-hidden /> latency
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="h-0 w-4 border-t border-dashed border-dim" aria-hidden /> {budget} ms threshold
          </span>
        </p>
      </div>
    </Panel>
  );
}

function InferencePanel() {
  const s = useUi((x) => x.systemStatus);
  const err = useUi((x) => x.systemStatusError);
  return (
    <Panel id="inference" title="Inference" meta={s ? (s.inference.gpu ?? "no GPU · local engine") : undefined} className="lg:col-span-5">
      {!s && <ErrorNote>{err ? "System status unavailable." : "Loading…"}</ErrorNote>}
      {s && (
        <>
          <dl className="divide-y divide-line">
            <Row k="Provider" v={`${s.inference.provider} · ${s.inference.reachable ? "reachable" : "unreachable"}`} warn={!s.inference.reachable} />
            {(["T0", "T1", "T2"] as const).map((t) => (
              <Row key={t} k={`${t} model`} v={s.inference.models[t] ?? "—"} mono />
            ))}
            <Row k="Voice" v={`ASR ${s.voice.asr} · TTS ${s.voice.tts} · ${s.voice.mode}`} />
            <Row k="Version" v={s.version} mono />
          </dl>
          <div className="mt-3">
            <HBar label="Skills enabled / connected" value={s.skills.enabled} max={Math.max(1, s.skills.connected)} display={`${s.skills.enabled} / ${s.skills.connected}`} />
          </div>
          <p className="mt-2 text-[11px] text-muted">GPU utilisation and KV-cache headroom appear here when the inference cluster reports them.</p>
        </>
      )}
    </Panel>
  );
}

function Row({ k, v, warn, mono }: { k: string; v: string; warn?: boolean; mono?: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1.5">
      <dt className="shrink-0 text-caption text-muted">{k}</dt>
      <dd className={cx("truncate text-right text-caption", warn ? "text-attention" : "text-ink", mono && "font-mono")} title={v}>
        {v}
      </dd>
    </div>
  );
}

const ACT_TONE: Record<ToolActivityStatus, [Tone, string]> = {
  ok: ["ok", "ok"],
  failed: ["danger", "failed"],
  blocked: ["danger", "blocked"],
  awaiting_approval: ["warn", "awaiting approval"],
  rejected: ["muted", "rejected"],
  running: ["think", "running"],
};

function ToolActivityPanel() {
  const poll = usePoll(() => api.toolActivity(30), 5000);
  const tools = useSession((s) => s.tools);
  const rows = useMemo(() => {
    const map = new Map<string, ToolActivity>();
    for (const r of poll.data ?? []) map.set(r.callId, r);
    for (const c of Object.values(tools)) {
      const prev = map.get(c.callId);
      map.set(c.callId, {
        callId: c.callId,
        tool: c.tool,
        summary: c.summary ?? c.human ?? prev?.summary ?? "",
        riskTier: c.riskTier,
        status: c.status === "running" ? (prev?.status ?? "running") : c.status === "ok" && /awaiting your confirmation/i.test(c.summary ?? "") ? "awaiting_approval" : c.status === "ok" ? "ok" : (prev?.status ?? "failed"),
        ts: prev?.ts ?? c.startedTs,
        ms: c.ms ?? prev?.ms ?? null,
        undoable: prev?.undoable ?? (c.status === "ok" && undoWindowSeconds(c.summary) !== null),
      });
    }
    return [...map.values()].sort((a, b) => b.ts.localeCompare(a.ts)).slice(0, 30);
  }, [poll.data, tools]);

  return (
    <Panel id="tools" title="Tool activity" meta="live" className="lg:col-span-7">
      {poll.error && !poll.data && <ErrorNote>Activity unavailable: {poll.error}</ErrorNote>}
      {rows.length === 0 && <Empty>No tool calls yet.</Empty>}
      <ul className="scroll-thin max-h-[340px] divide-y divide-line overflow-y-auto">
        {rows.map((r) => {
          const [tone, label] = ACT_TONE[r.status] ?? ["muted", r.status];
          return (
            <li key={r.callId} className={cx("flex flex-wrap items-center gap-x-3 gap-y-1 py-2", r.status === "blocked" && "bg-danger/5")}>
              <span className="w-36 shrink-0 truncate font-mono text-[12px] text-ink" title={r.tool}>
                {r.tool}
              </span>
              <span className="min-w-0 flex-1 truncate text-caption text-muted" title={r.summary}>
                {truncate(r.summary, 80)}
              </span>
              <Badge tone={tone}>{label}</Badge>
              <RiskBadge tier={r.riskTier} compact />
              {r.undoable && <UndoButton callId={r.callId} deadline={null} onDone={() => void poll.refresh()} />}
              <span className="tnum w-16 shrink-0 text-right text-caption text-muted">{fmtTime(r.ts, true)}</span>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

function MemoryTodayPanel() {
  const poll = usePoll(() => api.memory(), 5000);
  const [busy, setBusy] = useState<string | null>(null);
  const today = (poll.data ?? []).filter((m) => isToday(m.createdAt)).sort((a, b) => b.createdAt.localeCompare(a.createdAt));
  const review = today.filter((m) => m.status === "review").length;

  async function act(m: Memory, op: "keep" | "review" | "delete") {
    setBusy(m.id);
    try {
      if (op === "delete") {
        await api.deleteMemory(m.id);
        poll.mutate((p) => (p ?? []).filter((x) => x.id !== m.id));
      } else {
        const status = op === "keep" ? "kept" : "review";
        await api.patchMemory(m.id, { status });
        poll.mutate((p) => (p ?? []).map((x) => (x.id === m.id ? { ...x, status } : x)));
      }
    } finally {
      setBusy(null);
    }
  }

  return (
    <Panel id="memtoday" title="Memory · written today" meta={`${today.length} facts · ${review} awaiting review`} className="lg:col-span-7">
      {poll.error && !poll.data && <ErrorNote>Memory unavailable: {poll.error}</ErrorNote>}
      {today.length === 0 && <Empty>Nothing written today.</Empty>}
      <ul className="divide-y divide-line">
        {today.slice(0, 8).map((m) => (
          <li key={m.id} className="flex flex-wrap items-center gap-3 py-2.5">
            <div className="min-w-0 flex-1">
              <p className="text-body text-ink">“{m.content}”</p>
              <p className="text-caption text-muted">
                {m.kind} · {m.confirmed ? "confirmed by you" : `from turn ${fmtTime(m.createdAt)}`} · confidence {m.confidence.toFixed(2)}
                {m.sensitive && <span className="text-attention"> · sensitive</span>}
              </p>
            </div>
            <Badge tone={m.status === "review" ? "warn" : "ok"}>{m.status}</Badge>
            <div className="flex gap-1">
              {m.status === "review" ? (
                <Button size="sm" onClick={() => act(m, "keep")} disabled={busy === m.id}>
                  Keep
                </Button>
              ) : (
                <Button size="sm" variant="ghost" onClick={() => act(m, "review")} disabled={busy === m.id}>
                  Review
                </Button>
              )}
              <Button size="sm" variant="danger" onClick={() => act(m, "delete")} disabled={busy === m.id} aria-label={`Delete memory: ${m.content}`}>
                Delete
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

const CHANNEL_LABEL = { speak: "speak aloud", notify: "notify quietly", brief: "morning brief" } as const;

export function WatchersList({ compact = false }: { compact?: boolean }) {
  const poll = usePoll(() => api.watchers(), 5000);
  const [err, setErr] = useState<string | null>(null);
  async function toggle(w: Watcher, enabled: boolean) {
    poll.mutate((p) => (p ?? []).map((x) => (x.id === w.id ? { ...x, enabled } : x)));
    try {
      setErr(null);
      await api.patchWatcher(w.id, { enabled });
    } catch (e) {
      setErr((e as Error).message);
      void poll.refresh();
    }
  }
  async function remove(w: Watcher) {
    try {
      await api.deleteWatcher(w.id);
      poll.mutate((p) => (p ?? []).filter((x) => x.id !== w.id));
    } catch (e) {
      setErr((e as Error).message);
    }
  }
  const list = poll.data ?? [];
  return (
    <>
      {poll.error && !poll.data && <ErrorNote>Watchers unavailable: {poll.error}</ErrorNote>}
      {err && <ErrorNote>{err}</ErrorNote>}
      {list.length === 0 && poll.data && <Empty>No watchers yet.</Empty>}
      <ul className="divide-y divide-line">
        {list.map((w) => (
          <li key={w.id} className="flex flex-wrap items-center gap-3 py-2">
            <div className="min-w-0 flex-1">
              <p className="text-body text-ink">{w.description}</p>
              <WatcherTopicBadge watcher={w} compact={compact} />
              <p className="text-caption text-muted">
                {CHANNEL_LABEL[w.channel] ?? w.channel}
                {!compact && (
                  <>
                    {" "}
                    · on <span className="font-mono">{w.trigger.event}</span> · fired {fmtNum(w.firedCount)}×
                    {w.lastFiredAt && <> · last {fmtTime(w.lastFiredAt)}</>}
                  </>
                )}
              </p>
            </div>
            <Switch checked={w.enabled} onChange={(v) => void toggle(w, v)} label={`Watcher: ${w.description}`} />
            {!compact && (
              <Button size="sm" variant="ghost" onClick={() => void remove(w)} aria-label={`Delete watcher ${w.description}`}>
                Delete
              </Button>
            )}
          </li>
        ))}
      </ul>
    </>
  );
}

export default function DeckScreen() {
  return (
    <div className="scroll-thin h-full overflow-y-auto p-4 md:p-6">
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <TasksPanel />
        <LatencyPanel />
        <ToolActivityPanel />
        <InferencePanel />
        <MemoryTodayPanel />
        <Panel id="watchers" title="Watchers" className="lg:col-span-5">
          <WatchersList compact />
          <ScheduledTasks className="mt-4" />
        </Panel>
        <HostMetricsPanel className="lg:col-span-12" />
      </div>
    </div>
  );
}
