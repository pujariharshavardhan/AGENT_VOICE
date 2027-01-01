/** Routines — things AYRA does on its own on a schedule, at startup or when you've been idle (GET/POST/PATCH/DELETE
 *  /v1/routines, POST /v1/routines/{id}/run). Lives in Skills → Automations. */
import { useMemo, useState, type FormEvent } from "react";
import { Pencil, Play, Trash2 } from "lucide-react";
import { API_BASE, ApiError } from "../lib/api";
import { fmtDateTime, truncate } from "../lib/format";
import { usePoll } from "../lib/hooks";
import {
  DAY_KEYS,
  DAY_SHORT,
  DEFAULT_PICKER,
  describeTrigger,
  pickerToTrigger,
  triggerToPicker,
  type DayKey,
  type PickerMode,
  type PickerState,
  type RoutineTrigger,
} from "../lib/routineRule";
import { Badge, Button, Empty, ErrorNote, Panel, Switch, cx } from "./ui";

export type RoutineKind = "say" | "ask" | "task";
export type RoutineDelivery = "speak" | "notify" | "brief";

export interface Routine {
  id: string;
  name: string;
  kind: RoutineKind;
  text: string;
  agent: string | null;
  deliver: RoutineDelivery;
  trigger: RoutineTrigger;
  schedule: string;
  enabled: boolean;
  quiet: boolean;
  system: boolean;
  nextAt: string | null;
  lastRunAt: string | null;
  lastResult: string;
  runCount: number;
}

interface RoutineBody {
  name?: string;
  kind?: RoutineKind;
  text?: string;
  deliver?: RoutineDelivery;
  quiet?: boolean;
  enabled?: boolean;
  trigger?: RoutineTrigger;
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "Cannot reach AYRA core");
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
    throw new ApiError(res.status, `${res.status} ${detail}`, data);
  }
  return data as T;
}

export const routinesApi = {
  list: () => call<Routine[]>("GET", "/v1/routines"),
  create: (b: RoutineBody) => call<Routine>("POST", "/v1/routines", b),
  patch: (id: string, b: RoutineBody) => call<Routine>("PATCH", `/v1/routines/${encodeURIComponent(id)}`, b),
  remove: (id: string) => call<{ ok: boolean }>("DELETE", `/v1/routines/${encodeURIComponent(id)}`),
  run: (id: string) => call<{ ok: boolean; result: string }>("POST", `/v1/routines/${encodeURIComponent(id)}/run`),
};

const KIND_LABEL: Record<RoutineKind, string> = { ask: "ask AYRA", say: "say a line", task: "background task" };
const MODES: { id: PickerMode; label: string }[] = [
  { id: "weekdays", label: "Weekdays" },
  { id: "daily", label: "Every day" },
  { id: "weekends", label: "Weekends" },
  { id: "weekly", label: "Chosen days" },
  { id: "interval", label: "Every few hours" },
  { id: "startup", label: "When AYRA starts" },
  { id: "idle", label: "When I'm idle" },
];

const field = "h-10 rounded-control border border-line bg-bg px-3 text-body text-ink placeholder:text-muted focus:border-focus";

function SchedulePicker({ value, onChange }: { value: PickerState; onChange: (p: PickerState) => void }) {
  const set = (p: Partial<PickerState>) => onChange({ ...value, ...p });
  const timed = value.mode === "daily" || value.mode === "weekdays" || value.mode === "weekends" || value.mode === "weekly";
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-caption text-muted">
          Runs
          <select value={value.mode} onChange={(e) => set({ mode: e.target.value as PickerMode })} className={cx(field, "px-2")}>
            {MODES.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </select>
        </label>
        {timed && (
          <label className="flex flex-col gap-1 text-caption text-muted">
            At
            <input type="time" value={value.time} onChange={(e) => set({ time: e.target.value })} className={field} required />
          </label>
        )}
        {value.mode === "interval" && (
          <label className="flex flex-col gap-1 text-caption text-muted">
            Every (minutes)
            <input
              type="number"
              min={5}
              step={5}
              value={value.everyMinutes}
              onChange={(e) => set({ everyMinutes: Number(e.target.value) })}
              className={cx(field, "w-28")}
            />
          </label>
        )}
        {value.mode === "idle" && (
          <label className="flex flex-col gap-1 text-caption text-muted">
            After idle (minutes)
            <input
              type="number"
              min={5}
              step={5}
              value={value.idleMinutes}
              onChange={(e) => set({ idleMinutes: Number(e.target.value) })}
              className={cx(field, "w-28")}
            />
          </label>
        )}
      </div>
      {value.mode === "weekly" && (
        <div className="flex flex-wrap gap-1" role="group" aria-label="Days">
          {DAY_KEYS.map((d: DayKey) => {
            const on = value.days.includes(d);
            return (
              <button
                key={d}
                type="button"
                aria-pressed={on}
                onClick={() => set({ days: on ? value.days.filter((x) => x !== d) : [...value.days, d] })}
                className={cx(
                  "h-8 min-w-11 rounded-control border px-2 text-caption",
                  on ? "border-ink bg-ink text-bg" : "border-line bg-panel text-ink hover:bg-raised",
                )}
              >
                {DAY_SHORT[d]}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function RoutineForm({ editing, onDone }: { editing: Routine | null; onDone: () => void }) {
  const [name, setName] = useState(editing?.name ?? "");
  const [text, setText] = useState(editing?.text ?? "");
  const [kind, setKind] = useState<RoutineKind>(editing?.kind ?? "ask");
  const [deliver, setDeliver] = useState<RoutineDelivery>(editing?.deliver ?? "speak");
  const [quiet, setQuiet] = useState(editing?.quiet ?? true);
  const [picker, setPickerState] = useState<PickerState>(editing ? triggerToPicker(editing.trigger) : { ...DEFAULT_PICKER });
  // Monthly or windowed rules (set by voice) can't be shown in the picker: keep the server's schedule unless the
  // user actually changes it here.
  const [scheduleTouched, setScheduleTouched] = useState(false);
  const setPicker = (p: PickerState) => {
    setPickerState(p);
    setScheduleTouched(true);
  };
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const preview = useMemo(() => {
    try {
      return { trigger: pickerToTrigger(picker), error: null as string | null };
    } catch (e) {
      return { trigger: null, error: (e as Error).message };
    }
  }, [picker]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!text.trim() || !preview.trigger) return;
    setBusy(true);
    setMsg(null);
    const body: RoutineBody = { name: name.trim() || undefined, text: text.trim(), kind, deliver, quiet };
    if (!editing || scheduleTouched) body.trigger = preview.trigger;
    try {
      if (editing) await routinesApi.patch(editing.id, body);
      else await routinesApi.create(body);
      setMsg({ ok: true, text: editing ? "Routine updated." : "Routine created." });
      if (!editing) {
        setName("");
        setText("");
      }
      onDone();
    } catch (err) {
      setMsg({ ok: false, text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="grid gap-3 md:grid-cols-2" onSubmit={(e) => void submit(e)}>
      <label className="flex flex-col gap-1 text-caption text-muted md:col-span-2">
        {kind === "say" ? "What should AYRA say?" : kind === "task" ? "What should the background task research?" : "What should AYRA do?"}
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={kind === "say" ? "Time to stretch and drink some water" : "Tell me the weather and my first meeting"}
          required
          maxLength={1000}
          className={field}
        />
      </label>
      <label className="flex flex-col gap-1 text-caption text-muted">
        Name (optional)
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Morning check" maxLength={120} className={field} />
      </label>
      <label className="flex flex-col gap-1 text-caption text-muted">
        Type
        <select value={kind} onChange={(e) => setKind(e.target.value as RoutineKind)} className={cx(field, "px-2")}>
          <option value="ask">Ask AYRA (uses tools, normal approvals)</option>
          <option value="say">Say a fixed line</option>
          <option value="task">Start a background task</option>
        </select>
      </label>
      <div className="md:col-span-2">
        <SchedulePicker value={picker} onChange={setPicker} />
        <p className={cx("mt-1 text-caption", preview.error ? "text-danger" : "text-muted")} aria-live="polite">
          {preview.error ?? (editing && !scheduleTouched ? editing.schedule || describeTrigger(preview.trigger) : describeTrigger(preview.trigger))}
        </p>
      </div>
      <label className="flex flex-col gap-1 text-caption text-muted">
        Deliver by
        <select value={deliver} onChange={(e) => setDeliver(e.target.value as RoutineDelivery)} className={cx(field, "px-2")}>
          <option value="speak">speak aloud</option>
          <option value="notify">notify quietly</option>
          <option value="brief">add to the brief</option>
        </select>
      </label>
      <label className="flex items-center gap-2 self-end pb-2 text-caption text-muted">
        <input type="checkbox" checked={quiet} onChange={(e) => setQuiet(e.target.checked)} />
        Respect quiet hours
      </label>
      <div className="flex items-center gap-3 md:col-span-2">
        <Button type="submit" variant="primary" disabled={busy || !text.trim() || !preview.trigger}>
          {editing ? "Save changes" : "Create routine"}
        </Button>
        {editing && (
          <Button variant="ghost" onClick={onDone}>
            Cancel
          </Button>
        )}
        {msg && (
          <span role="status" className={cx("text-caption", msg.ok ? "text-accent-alt" : "text-danger")}>
            {msg.text}
          </span>
        )}
      </div>
    </form>
  );
}

export default function RoutinesPanel() {
  const poll = usePoll(() => routinesApi.list(), 15000);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [editing, setEditing] = useState<Routine | null>(null);
  const items = poll.data ?? [];

  async function act(label: string, fn: () => Promise<unknown>) {
    setErr(null);
    try {
      await fn();
    } catch (e) {
      setErr(`${label}: ${(e as Error).message}`);
    }
    void poll.refresh();
  }

  function toggle(r: Routine, enabled: boolean) {
    poll.mutate((list) => (list ?? []).map((x) => (x.id === r.id ? { ...x, enabled } : x)));
    void act(`Could not ${enabled ? "resume" : "pause"} ${r.name}`, () => routinesApi.patch(r.id, { enabled }));
  }

  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Panel
        title="Routines"
        meta={poll.data ? `${items.length} routine${items.length === 1 ? "" : "s"} · say “every weekday at 8, tell me the weather”` : undefined}
        className="lg:col-span-2"
      >
        {poll.error && !poll.data && <ErrorNote>Routines unavailable: {poll.error}</ErrorNote>}
        {err && <ErrorNote>{err}</ErrorNote>}
        {note && (
          <p role="status" className="mb-2 text-caption text-muted">
            {note}
          </p>
        )}
        {poll.data && items.length === 0 && <Empty>No routines yet — create one below or just ask AYRA.</Empty>}
        {items.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-left text-body">
              <thead>
                <tr className="text-caption text-muted">
                  <th className="py-2 font-medium">Routine</th>
                  <th className="py-2 font-medium">Schedule</th>
                  <th className="py-2 font-medium">Next run</th>
                  <th className="py-2 font-medium">Last result</th>
                  <th className="py-2 font-medium">Enabled</th>
                  <th className="py-2 font-medium">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {items.map((r) => (
                  <tr key={r.id} className={cx(!r.enabled && "opacity-70")}>
                    <td className="py-2 pr-3 align-top">
                      <span className="text-ink">{r.name}</span>
                      <span className="ml-2">
                        <Badge>{KIND_LABEL[r.kind] ?? r.kind}</Badge>
                      </span>
                      {r.system && (
                        <span className="ml-1">
                          <Badge>built-in</Badge>
                        </span>
                      )}
                      <span className="block max-w-[300px] truncate text-caption text-muted" title={r.text}>
                        {r.text}
                      </span>
                    </td>
                    <td className="py-2 pr-3 align-top text-caption text-ink">
                      {r.schedule || describeTrigger(r.trigger)}
                      {r.quiet && <span className="block text-muted">quiet hours respected</span>}
                    </td>
                    <td className="tnum py-2 pr-3 align-top text-caption text-muted">{r.enabled && r.nextAt ? fmtDateTime(r.nextAt) : "—"}</td>
                    <td className="py-2 pr-3 align-top text-caption text-muted" title={r.lastResult}>
                      {r.lastResult ? truncate(r.lastResult, 60) : r.runCount ? "ran" : "not run yet"}
                    </td>
                    <td className="py-1 align-top">
                      <Switch checked={r.enabled} onChange={(v) => toggle(r, v)} label={`Enable ${r.name}`} />
                    </td>
                    <td className="py-1 align-top">
                      <div className="flex gap-1">
                        <Button
                          size="sm"
                          onClick={() =>
                            void act(`Could not run ${r.name}`, async () => {
                              await routinesApi.run(r.id);
                              setNote(`Running “${r.name}” now.`);
                            })
                          }
                        >
                          <Play size={12} aria-hidden /> Run now
                        </Button>
                        <Button size="sm" variant="ghost" aria-label={`Edit ${r.name}`} onClick={() => setEditing(r)}>
                          <Pencil size={12} aria-hidden />
                        </Button>
                        {!r.system && (
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={`Delete ${r.name}`}
                            onClick={() => {
                              if (window.confirm(`Delete the routine “${r.name}”?`)) void act(`Could not delete ${r.name}`, () => routinesApi.remove(r.id));
                            }}
                          >
                            <Trash2 size={12} aria-hidden />
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      <Panel title={editing ? `Edit routine · ${editing.name}` : "New routine"} className="lg:col-span-2">
        <RoutineForm
          key={editing?.id ?? "new"}
          editing={editing}
          onDone={() => {
            setEditing(null);
            void poll.refresh();
          }}
        />
      </Panel>
    </div>
  );
}
