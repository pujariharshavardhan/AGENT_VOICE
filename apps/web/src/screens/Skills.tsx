/** Screen 5 · Skills & Automations — what AYRA can do, what it watches, and the audit trail. */
import { Fragment, useMemo, useState } from "react";
import { FlaskConical, Link2, Link2Off } from "lucide-react";
import type { AuditRecord, Skill, WatcherChannel } from "../contracts/rest";
import { api, DEV_EVENT_TYPES, type DevEventType } from "../lib/api";
import { fmtDateTime, fmtMs, fmtNum } from "../lib/format";
import { usePoll } from "../lib/hooks";
import { setUi, useUi } from "../store/ui";
import { Badge, Button, Empty, ErrorNote, Panel, RiskBadge, Switch, Tabs, cx } from "../components/ui";
import { WatchersList } from "./Deck";
import RoutinesPanel from "../components/RoutinesPanel";

function SkillsTab() {
  const poll = usePoll(() => api.skills(), 10000);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  async function patch(s: Skill, p: { enabled?: boolean; alwaysConfirm?: boolean }) {
    poll.mutate((list) => (list ?? []).map((x) => (x.name === s.name ? { ...x, ...p } : x)));
    try {
      setErr(null);
      await api.patchSkill(s.name, p);
    } catch (e) {
      setErr(`Could not update ${s.name}: ${(e as Error).message}`);
      void poll.refresh();
    }
  }

  const skills = poll.data ?? [];
  return (
    <Panel title="Connected tools" meta={poll.data ? `${skills.length} tools · ${skills.filter((s) => s.enabled).length} enabled` : undefined}>
      {poll.error && !poll.data && <ErrorNote>Skills unavailable: {poll.error}</ErrorNote>}
      {err && <ErrorNote>{err}</ErrorNote>}
      {poll.data && skills.length === 0 && <Empty>No skills connected.</Empty>}
      {skills.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[860px] text-left text-body">
            <thead>
              <tr className="text-caption text-muted">
                <th className="py-2 font-medium">Tool</th>
                <th className="py-2 font-medium">Risk</th>
                <th className="py-2 font-medium">Scopes</th>
                <th className="py-2 text-right font-medium">Calls</th>
                <th className="py-2 pr-4 text-right font-medium">Failure rate</th>
                <th className="py-2 font-medium">Enabled</th>
                <th className="py-2 font-medium">Always confirm</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {skills.map((s) => {
                const rate = s.usage.calls ? s.usage.failures / s.usage.calls : 0;
                return (
                  <Fragment key={s.name}>
                    <tr className={cx(!s.enabled && "opacity-70")}>
                      <td className="py-2 pr-3 align-top">
                        <button
                          type="button"
                          aria-expanded={open === s.name}
                          onClick={() => setOpen((o) => (o === s.name ? null : s.name))}
                          className="text-left"
                        >
                          <span className="font-mono text-[13px] text-ink">{s.name}</span>
                          <span className="ml-2 font-mono text-[11px] text-muted">v{s.version}</span>
                          <span className="block max-w-[320px] truncate text-caption text-muted">{s.description}</span>
                        </button>
                      </td>
                      <td className="py-2 pr-3 align-top">
                        <RiskBadge tier={s.riskTier} />
                      </td>
                      <td className="py-2 pr-3 align-top">
                        <span className="flex max-w-[220px] flex-wrap gap-1">
                          {s.scopes.length ? s.scopes.map((sc) => <Badge key={sc}>{sc}</Badge>) : <span className="text-caption text-muted">none</span>}
                        </span>
                      </td>
                      <td className="tnum py-2 pr-3 text-right align-top">{fmtNum(s.usage.calls)}</td>
                      <td className={cx("tnum py-2 pr-4 text-right align-top", rate > 0.1 ? "text-attention" : "text-ink")}>
                        {s.usage.calls ? `${(rate * 100).toFixed(1)}%` : "—"}
                      </td>
                      <td className="py-1 align-top">
                        <Switch checked={s.enabled} onChange={(v) => void patch(s, { enabled: v })} label={`Enable ${s.name}`} />
                      </td>
                      <td className="py-1 align-top">
                        <Switch checked={s.alwaysConfirm} onChange={(v) => void patch(s, { alwaysConfirm: v })} label={`Always confirm ${s.name}`} />
                      </td>
                    </tr>
                    {open === s.name && (
                      <tr>
                        <td colSpan={7} className="pb-3">
                          <div className="grid gap-3 rounded-control bg-bg p-3 text-caption md:grid-cols-2">
                            <div className="space-y-1 text-muted">
                              <p>
                                server <span className="font-mono text-ink">{s.server}</span> · owner {s.owner}
                              </p>
                              <p>
                                latency hint {fmtMs(s.latencyHintMs)} · idempotency {s.idempotency}
                              </p>
                              <p>compensation: {s.compensate ?? "none (not undoable)"}</p>
                              <p>
                                {fmtNum(s.usage.failures)} failures of {fmtNum(s.usage.calls)} calls
                              </p>
                            </div>
                            <pre className="scroll-thin max-h-48 overflow-auto font-mono text-[11px] leading-4 text-muted">
                              {JSON.stringify(s.inputSchema, null, 2)}
                            </pre>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

function CreateWatcher() {
  const [description, setDescription] = useState("");
  const [event, setEvent] = useState<string>(DEV_EVENT_TYPES[1]!);
  const [match, setMatch] = useState("");
  const [channel, setChannel] = useState<WatcherChannel>("notify");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  function parseMatch(): unknown {
    const m = match.trim();
    if (!m) return {};
    try {
      return JSON.parse(m);
    } catch {
      return m; // free-text match
    }
  }

  return (
    <form
      className="grid gap-3 md:grid-cols-2"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!description.trim()) return;
        setBusy(true);
        setMsg(null);
        try {
          await api.createWatcher({ description: description.trim(), trigger: { event: event.trim(), match: parseMatch() }, channel });
          setMsg({ ok: true, text: "Watcher armed." });
          setDescription("");
          setMatch("");
        } catch (err) {
          setMsg({ ok: false, text: (err as Error).message });
        } finally {
          setBusy(false);
        }
      }}
    >
      <label className="flex flex-col gap-1 text-caption text-muted md:col-span-2">
        What should AYRA watch for?
        <input
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="P1 ticket on payments-api"
          required
          className="h-10 rounded-control border border-line bg-bg px-3 text-body text-ink placeholder:text-muted focus:border-focus"
        />
      </label>
      <label className="flex flex-col gap-1 text-caption text-muted">
        Trigger event
        <input
          value={event}
          onChange={(e) => setEvent(e.target.value)}
          list="watch-events"
          required
          className="h-10 rounded-control border border-line bg-bg px-3 font-mono text-[13px] text-ink focus:border-focus"
        />
        <datalist id="watch-events">
          {DEV_EVENT_TYPES.map((t) => (
            <option key={t} value={t} />
          ))}
        </datalist>
      </label>
      <label className="flex flex-col gap-1 text-caption text-muted">
        Notify by
        <select
          value={channel}
          onChange={(e) => setChannel(e.target.value as WatcherChannel)}
          className="h-10 rounded-control border border-line bg-bg px-2 text-body text-ink"
        >
          <option value="speak">speak aloud</option>
          <option value="notify">notify quietly</option>
          <option value="brief">morning brief</option>
        </select>
      </label>
      <label className="flex flex-col gap-1 text-caption text-muted md:col-span-2">
        Match (JSON object or text; optional)
        <input
          value={match}
          onChange={(e) => setMatch(e.target.value)}
          placeholder='{"priority":"P1","service":"payments-api"}'
          className="h-10 rounded-control border border-line bg-bg px-3 font-mono text-[13px] text-ink placeholder:text-muted focus:border-focus"
        />
      </label>
      <div className="flex items-center gap-3 md:col-span-2">
        <Button type="submit" variant="primary" disabled={busy || !description.trim()}>
          Arm watcher
        </Button>
        {msg && (
          <span role="status" className={cx("text-caption", msg.ok ? "text-accent-alt" : "text-danger")}>
            {msg.text}
          </span>
        )}
      </div>
    </form>
  );
}

function SimulateEvents() {
  const [payload, setPayload] = useState("");
  const [log, setLog] = useState<string | null>(null);
  const [busy, setBusy] = useState<DevEventType | null>(null);
  async function fire(type: DevEventType) {
    let body: Record<string, unknown> | undefined;
    if (payload.trim()) {
      try {
        const parsed: unknown = JSON.parse(payload);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("payload must be a JSON object");
        body = parsed as Record<string, unknown>;
      } catch (e) {
        setLog(`Invalid payload: ${(e as Error).message}`);
        return;
      }
    }
    setBusy(type);
    try {
      await api.devEvent(type, body);
      setLog(`Sent ${type} at ${new Date().toLocaleTimeString()} — matching watchers will fire.`);
    } catch (e) {
      setLog(`${type} failed: ${(e as Error).message}`);
    } finally {
      setBusy(null);
    }
  }
  return (
    <Panel
      title={
        <span className="inline-flex items-center gap-2">
          <FlaskConical size={13} aria-hidden /> Simulate event
        </span>
      }
      meta="DEV TOOL — injects a fake domain event via POST /v1/dev/events"
      className="border-dashed border-attention/50"
    >
      <div className="flex flex-wrap gap-2">
        {DEV_EVENT_TYPES.map((t) => (
          <Button key={t} size="sm" onClick={() => void fire(t)} disabled={busy !== null}>
            <span className="font-mono">{t}</span>
          </Button>
        ))}
      </div>
      <label className="mt-3 flex flex-col gap-1 text-caption text-muted">
        Payload (optional JSON object)
        <textarea
          value={payload}
          onChange={(e) => setPayload(e.target.value)}
          rows={2}
          placeholder='{"priority":"P1","service":"payments-api"}'
          className="rounded-control border border-line bg-bg p-2 font-mono text-[12px] text-ink placeholder:text-muted focus:border-focus"
        />
      </label>
      {log && (
        <p role="status" className="mt-2 text-caption text-muted">
          {log}
        </p>
      )}
    </Panel>
  );
}

function AutomationsTab() {
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Panel title="Watchers" className="lg:col-span-2">
        <WatchersList />
      </Panel>
      <Panel title="New watcher">
        <CreateWatcher />
      </Panel>
      <SimulateEvents />
      <div className="lg:col-span-2">
        <RoutinesPanel />
      </div>
    </div>
  );
}

/** Verifies prevHash linkage in whichever order the API returns records. */
function verifyChain(records: AuditRecord[]): { ok: boolean; breakAt: string | null } {
  if (records.length < 2) return { ok: true, breakAt: null };
  const asc = [...records].sort((a, b) => a.ts.localeCompare(b.ts));
  for (let i = 1; i < asc.length; i++) {
    if (asc[i]!.prevHash !== asc[i - 1]!.hash) return { ok: false, breakAt: asc[i]!.id };
  }
  return { ok: true, breakAt: null };
}

function AuditTab() {
  const poll = usePoll(() => api.audit(200), 10000);
  const records = useMemo(() => [...(poll.data ?? [])].sort((a, b) => b.ts.localeCompare(a.ts)), [poll.data]);
  const chain = useMemo(() => verifyChain(records), [records]);
  return (
    <Panel
      title="Audit log"
      meta="every tool decision, hash-chained"
      actions={
        records.length > 1 ? (
          chain.ok ? (
            <Badge tone="ok">
              <Link2 size={11} aria-hidden /> chain intact ({records.length} records shown)
            </Badge>
          ) : (
            <Badge tone="danger">
              <Link2Off size={11} aria-hidden /> chain break at {chain.breakAt}
            </Badge>
          )
        ) : undefined
      }
    >
      {poll.error && !poll.data && <ErrorNote>Audit log unavailable: {poll.error}</ErrorNote>}
      {poll.data && records.length === 0 && <Empty>No audit records yet.</Empty>}
      {records.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[900px] text-left text-caption">
            <thead>
              <tr className="text-muted">
                <th className="py-2 font-medium">Time</th>
                <th className="py-2 font-medium">Actor / agent</th>
                <th className="py-2 font-medium">Tool</th>
                <th className="py-2 font-medium">Decision</th>
                <th className="py-2 font-medium">Outcome</th>
                <th className="py-2 font-medium">Hash ← prev</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {records.map((r) => (
                <tr key={r.id} className={cx(chain.breakAt === r.id && "bg-danger/10")}>
                  <td className="tnum py-2 pr-3 text-muted">{fmtDateTime(r.ts)}</td>
                  <td className="py-2 pr-3 text-ink">
                    {r.actor}
                    <span className="text-muted"> / {r.agent}</span>
                  </td>
                  <td className="py-2 pr-3">
                    <span className="font-mono text-ink" title={JSON.stringify(r.args)}>
                      {r.tool}
                    </span>
                  </td>
                  <td className="py-2 pr-3">
                    <span className="text-ink">{r.decision}</span>
                    {r.approvedBy && <span className="text-muted"> · by {r.approvedBy}</span>}
                  </td>
                  <td className="py-2 pr-3">
                    {r.ok === null ? <span className="text-muted">—</span> : r.ok ? <span className="text-accent-alt">ok</span> : <span className="text-danger">failed</span>}
                  </td>
                  <td className="py-2 font-mono text-[11px] text-muted" title={`hash ${r.hash}\nprev ${r.prevHash}\ntrace ${r.traceId}`}>
                    <span className="text-ink">{r.hash.slice(0, 10)}</span> ← {r.prevHash.slice(0, 10)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

export default function SkillsScreen() {
  const tab = useUi((s) => s.skillsTab);
  return (
    <div className="scroll-thin h-full overflow-y-auto p-4 md:p-6">
      <div className="mx-auto flex max-w-[1200px] flex-col gap-4">
        <Tabs
          label="Skills views"
          value={tab}
          onChange={(v) => setUi({ skillsTab: v })}
          tabs={[
            { id: "skills", label: "Skills" },
            { id: "automations", label: "Automations" },
            { id: "audit", label: "Audit log" },
          ]}
        />
        {tab === "skills" && <SkillsTab />}
        {tab === "automations" && <AutomationsTab />}
        {tab === "audit" && <AuditTab />}
      </div>
    </div>
  );
}
