/** Settings sections: Capabilities, Memory, Personalization, Notifications, Your AI key, Shortcuts, Get the apps, About. */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { KeyRound, MonitorSmartphone, Trash2 } from "lucide-react";
import type { Memory, ProviderSlotName, Skill, SystemStatus, Watcher, WatcherChannel } from "../../contracts/rest";
import type { RiskTier } from "../../contracts/events";
import { api } from "../../lib/api";
import { fmtDateTime } from "../../lib/format";
import { canInstall, isInstalled, onInstallChange, promptInstall } from "../../lib/pwa";
import { setUi, useUi } from "../../store/ui";
import { Switch, cx } from "../ui";
import { Card, EmptyCard, Row, SaveHint, SavedText, SectionHeader, Segmented, Unavailable, inputCls, usePreferences } from "./kit";
import { requestNotifyPermission } from "../../lib/notifications";
import { LlmProviderCard } from "./LlmProviderCard";
import { ProactiveSettingsCard } from "./ProactiveSettingsCard";
import { ProviderLadder } from "./ProviderLadder";
import { WatcherTopicBadge } from "../WatcherTopicBadge";

/* ---------- Capabilities ---------- */

const AREAS: [string, RegExp][] = [
  ["Web & knowledge", /web|search|wiki|news|weather|defin|dictionary|document|knowledge|fetch|read|convert|currency|memory/i],
  ["Media & creation", /image|video|youtube|music|media|photo|draw|generate/i],
  ["This PC", /browser|app|system|open|notepad|file|desktop|os\.|launch|clipboard/i],
  ["Work & productivity", /mail|calendar|ticket|slack|task|note|remind|timer|crm|db|sql|doc/i],
  ["Home", /home|light|scene|thermostat|room|device/i],
];

export function areaOf(s: Pick<Skill, "name" | "server" | "description">): string {
  const hay = `${s.name} ${s.server}`;
  for (const [area, re] of AREAS) if (re.test(hay)) return area;
  for (const [area, re] of AREAS) if (re.test(s.description)) return area;
  return "Other";
}

const RISK_WORDS: Record<RiskTier, string> = {
  0: "Only reads information",
  1: "Makes small changes you can undo",
  2: "Acts outside AYRA — asks first",
  3: "High impact — always needs a tap",
};

export function CapabilitiesSection() {
  const [skills, setSkills] = useState<Skill[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api
      .skills()
      .then(setSkills)
      .catch((e: Error) => setErr(e.message));
  }, []);
  const groups = useMemo(() => {
    const m = new Map<string, Skill[]>();
    for (const s of skills ?? []) {
      const a = areaOf(s);
      m.set(a, [...(m.get(a) ?? []), s]);
    }
    return [...m.entries()].sort((a, b) => [...AREAS.map((x) => x[0]), "Other"].indexOf(a[0]) - [...AREAS.map((x) => x[0]), "Other"].indexOf(b[0]));
  }, [skills]);

  async function patch(s: Skill, p: { enabled?: boolean; alwaysConfirm?: boolean }) {
    setSkills((list) => (list ?? []).map((x) => (x.name === s.name ? { ...x, ...p } : x)));
    try {
      await api.patchSkill(s.name, p);
    } catch {
      setSkills((list) => (list ?? []).map((x) => (x.name === s.name ? s : x)));
    }
  }

  return (
    <>
      <SectionHeader title="Capabilities" description="Turn abilities on or off, and choose which ones always ask before acting." />
      {err && <Unavailable what="Capabilities" error={err} />}
      {skills && skills.length === 0 && <EmptyCard>No capabilities are connected yet.</EmptyCard>}
      {groups.map(([area, list]) => (
        <Card key={area} title={area}>
          {list.map((s) => (
            <div key={s.name} className="flex flex-col gap-3 border-b border-line px-5 py-4 last:border-0 sm:flex-row sm:items-center">
              <div className="min-w-0 flex-1">
                <p className="text-[14px] font-medium text-ink">{s.description || s.name}</p>
                <p className="mt-0.5 text-[12px] text-muted">
                  <span className="font-mono">{s.name}</span> · {RISK_WORDS[s.riskTier] ?? "Unknown risk"}
                </p>
              </div>
              <label className="flex items-center gap-2 text-[12px] text-muted">
                Always ask
                <Switch checked={s.alwaysConfirm} onChange={(v) => void patch(s, { alwaysConfirm: v })} label={`Always ask before ${s.name}`} showText={false} />
              </label>
              <label className="flex items-center gap-2 text-[12px] text-muted">
                On
                <Switch checked={s.enabled} onChange={(v) => void patch(s, { enabled: v })} label={`Enable ${s.name}`} showText={false} />
              </label>
            </div>
          ))}
        </Card>
      ))}
    </>
  );
}

/* ---------- Memory ---------- */

export function MemorySection() {
  const [items, setItems] = useState<Memory[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api
      .memory()
      .then(setItems)
      .catch((e: Error) => setErr(e.message));
  }, []);
  return (
    <>
      <SectionHeader
        title="Memory"
        description="Things AYRA picked up about you from your chats, so it can help you better next time. Passwords, OTPs and card or ID numbers are never saved."
      />
      <div className="mb-3 flex justify-end">
        <button type="button" onClick={() => setUi({ screen: "memory", memoryTab: "facts" })} className="inline-flex h-9 items-center rounded-[10px] border border-line px-3 text-[13px] text-ink hover:border-focus">
          Manage
        </button>
      </div>
      {err && <Unavailable what="Memory" error={err} />}
      {items && items.length === 0 && (
        <EmptyCard>
          AYRA hasn’t remembered anything about you yet. As you chat, things worth keeping — your preferences, people and plans you mention — will show up here.
        </EmptyCard>
      )}
      {items && items.length > 0 && (
        <Card>
          {items.map((m) => (
            <div key={m.id} className="flex items-start gap-3 border-b border-line px-5 py-3.5 last:border-0">
              <div className="min-w-0 flex-1">
                <p className="text-[14px] text-ink">{m.content}</p>
                <p className="mt-0.5 text-[12px] text-muted">
                  {m.kind} · {m.sourceTurn ? "from a chat" : "added"} · {fmtDateTime(m.createdAt)}
                  {m.status === "review" && " · awaiting review"}
                </p>
              </div>
              <button
                type="button"
                aria-label={`Delete: ${m.content}`}
                onClick={async () => {
                  setItems((l) => (l ?? []).filter((x) => x.id !== m.id));
                  try {
                    await api.deleteMemory(m.id);
                  } catch {
                    setItems((l) => [m, ...(l ?? [])]);
                  }
                }}
                className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[8px] text-muted hover:bg-raised hover:text-danger"
              >
                <Trash2 size={15} aria-hidden />
              </button>
            </div>
          ))}
        </Card>
      )}
    </>
  );
}

/* ---------- Personalization ---------- */

export function PersonalizationSection() {
  const { prefs, error, save, update } = usePreferences();
  const name = (prefs?.assistantName as string) || "AYRA";
  const [customMode, setCustomMode] = useState(false);
  const preset = customMode || (name !== "AYRA" && name !== "Jarvis") ? "custom" : name;
  return (
    <>
      <SectionHeader title="Personalization" description="Tell AYRA about yourself and how you like answers." />
      {error && <Unavailable what="Personalization" error={error} />}
      <Card>
        <div className="space-y-5 px-5 py-5">
          <Field id="p-nick" label="What should AYRA call you?">
            <SavedText id="p-nick" value={(prefs?.nickname as string) ?? ""} onSave={(v) => void update({ nickname: v })} placeholder="e.g. Harsha" maxLength={60} />
          </Field>
          <Field id="p-occ" label="What do you do?">
            <SavedText id="p-occ" value={(prefs?.occupation as string) ?? ""} onSave={(v) => void update({ occupation: v })} placeholder="e.g. Platform engineer" maxLength={120} />
          </Field>
          <Field id="p-about" label="Anything else AYRA should know about you?">
            <SavedText id="p-about" multiline value={(prefs?.about as string) ?? ""} onSave={(v) => void update({ about: v })} placeholder="Interests, values, things you're working on…" />
          </Field>
          <Field id="p-inst" label="How should AYRA respond?">
            <SavedText id="p-inst" multiline value={(prefs?.instructions as string) ?? ""} onSave={(v) => void update({ instructions: v })} placeholder="e.g. Be direct. Use metric units. Keep spoken answers short." />
          </Field>
          <div>
            <p className="mb-2 text-[14px] font-medium text-ink">Response style</p>
            <Segmented
              label="Response style"
              value={(prefs?.style as "concise" | "balanced" | "detailed") ?? "balanced"}
              onChange={(v) => void update({ style: v })}
              options={[
                { id: "concise", label: "Concise" },
                { id: "balanced", label: "Balanced" },
                { id: "detailed", label: "Detailed" },
              ]}
            />
          </div>
          <div>
            <p className="mb-2 text-[14px] font-medium text-ink">Assistant name</p>
            <div className="flex flex-wrap items-center gap-2">
              <Segmented
                label="Assistant name"
                value={preset}
                onChange={(v) => {
                  setCustomMode(v === "custom");
                  if (v !== "custom") void update({ assistantName: v });
                }}
                options={[
                  { id: "AYRA", label: "AYRA" },
                  { id: "Jarvis", label: "Jarvis" },
                  { id: "custom", label: "Custom" },
                ]}
              />
              {preset === "custom" && (
                <SavedText
                  id="p-aname"
                  value={name !== "AYRA" && name !== "Jarvis" ? name : ""}
                  onSave={(v) => v && void update({ assistantName: v })}
                  placeholder="Custom name"
                  maxLength={24}
                />
              )}
            </div>
          </div>
          <div className="text-right">
            <SaveHint state={save} />
          </div>
        </div>
      </Card>
    </>
  );
}

function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div className="[&_input]:w-full [&_input]:sm:w-full">
      <label htmlFor={id} className="mb-1.5 block text-[14px] font-medium text-ink">
        {label}
      </label>
      {children}
    </div>
  );
}

/* ---------- Notifications ---------- */

export function NotificationsSection() {
  const { prefs, error, save, update } = usePreferences();
  const [watchers, setWatchers] = useState<Watcher[] | null>(null);
  const [wErr, setWErr] = useState<string | null>(null);
  const [notifyPerm, setNotifyPerm] = useState<string | null>(null);
  useEffect(() => {
    api
      .watchers()
      .then(setWatchers)
      .catch((e: Error) => setWErr(e.message));
  }, []);
  async function patchW(w: Watcher, p: Partial<Pick<Watcher, "enabled" | "channel">>) {
    setWatchers((l) => (l ?? []).map((x) => (x.id === w.id ? { ...x, ...p } : x)));
    try {
      await api.patchWatcher(w.id, p);
    } catch {
      setWatchers((l) => (l ?? []).map((x) => (x.id === w.id ? w : x)));
    }
  }
  return (
    <>
      <SectionHeader title="Notifications" description="When AYRA may speak up on its own." />
      {error && <Unavailable what="Notification preferences" error={error} />}
      <Card>
        <Row label="Proactive interruptions" description="Let watchers, reminders and timers speak or notify you.">
          <Switch checked={prefs?.proactiveEnabled !== false} onChange={(v) => void update({ proactiveEnabled: v })} label="Proactive interruptions" disabled={!prefs} />
        </Row>
        <Row label="Daily cap" description="Most interruptions per day (reminders and timers always fire)." htmlFor="n-cap">
          <input
            id="n-cap"
            type="number"
            min={0}
            max={50}
            value={Number(prefs?.proactiveDailyCap ?? 3)}
            onChange={(e) => void update({ proactiveDailyCap: Math.max(0, Math.min(50, Number(e.target.value) || 0)) })}
            className={cx(inputCls, "sm:w-24")}
            disabled={!prefs}
          />
        </Row>
        <Row
          label="Desktop notifications"
          description={
            notifyPerm === "granted"
              ? "On — reminders and alerts show even when this tab is in the background."
              : notifyPerm === "denied"
                ? "Blocked in your browser’s site settings."
                : notifyPerm === "unsupported"
                  ? "This browser doesn’t support notifications."
                  : "Show reminders and alerts when AYRA’s tab is in the background."
          }
        >
          <button
            type="button"
            onClick={() => void requestNotifyPermission().then(setNotifyPerm)}
            className="inline-flex h-9 items-center rounded-[10px] border border-line px-3 text-[13px] text-ink hover:border-focus"
          >
            Enable desktop notifications
          </button>
        </Row>
        <div className="px-5 pb-3 text-right">
          <SaveHint state={save} />
        </div>
      </Card>
      <ProactiveSettingsCard />
      <Card title="PC health alerts">
        <Row label="Alert on sustained load" description="Speak up when CPU or memory stays high, the battery runs low or the system drive fills up.">
          <Switch checked={prefs?.hostAlertsEnabled === true} onChange={(v) => void update({ hostAlertsEnabled: v })} label="PC health alerts" disabled={!prefs} />
        </Row>
        {(
          [
            ["hostCpuAlertPct", "CPU above", 90, 50, 100],
            ["hostRamAlertPct", "Memory above", 90, 50, 100],
            ["batteryLowPct", "Battery below", 15, 5, 50],
          ] as const
        ).map(([key, label, def, min, max]) => (
          <Row key={key} label={label} description="Percent" htmlFor={`n-${key}`}>
            <input
              id={`n-${key}`}
              type="number"
              min={min}
              max={max}
              value={Number(prefs?.[key] ?? def)}
              onChange={(e) => void update({ [key]: Math.max(min, Math.min(max, Number(e.target.value) || def)) })}
              className={cx(inputCls, "sm:w-24")}
              disabled={!prefs || prefs?.hostAlertsEnabled !== true}
            />
          </Row>
        ))}
      </Card>
      <Card title="Watchers">
        {wErr && <p className="px-5 py-4 text-[13px] text-muted">Watchers unavailable.</p>}
        {watchers && watchers.length === 0 && <p className="px-5 py-6 text-center text-[13px] text-muted">No watchers yet — ask AYRA to “tell me when …”.</p>}
        {watchers?.map((w) => (
          <Row key={w.id} label={w.description} description={`on ${w.trigger.event} · fired ${w.firedCount}×`}>
            <WatcherTopicBadge watcher={w} compact />
            <select
              aria-label={`Channel for ${w.description}`}
              value={w.channel}
              onChange={(e) => void patchW(w, { channel: e.target.value as WatcherChannel })}
              className={cx(inputCls, "sm:w-40")}
            >
              <option value="speak">Speak aloud</option>
              <option value="notify">Notify quietly</option>
              <option value="brief">Morning brief</option>
            </select>
            <Switch checked={w.enabled} onChange={(v) => void patchW(w, { enabled: v })} label={`Watcher ${w.description}`} showText={false} />
          </Row>
        ))}
      </Card>
    </>
  );
}

/* ---------- Your AI key ---------- */

const SLOT_META: Record<ProviderSlotName, { title: string; description: string; providers: string[]; field: "model" | "voice" | null }> = {
  llm: { title: "Thinking (LLM)", description: "Answers, reasoning and tool use.", providers: ["anthropic", "openai", "ollama", "vllm", "local"], field: "model" },
  stt: { title: "Speech-to-text", description: "Turns your voice into text.", providers: ["deepgram", "openai", "whisper-local", "browser"], field: null },
  tts: { title: "Voice", description: "How AYRA sounds.", providers: ["elevenlabs", "openai", "piper"], field: "voice" },
  image: { title: "Images", description: "Image generation.", providers: ["openai", "stability", "local"], field: "model" },
};

function KeySlot({ slot }: { slot: ProviderSlotName }) {
  const providers = useUi((s) => s.providers);
  const cur = providers?.[slot];
  const meta = SLOT_META[slot];
  const [provider, setProvider] = useState(cur?.provider ?? meta.providers[0]!);
  const [key, setKey] = useState("");
  const [extra, setExtra] = useState(meta.field === "voice" ? (cur?.voice ?? "") : (cur?.model ?? ""));
  const [baseUrl, setBaseUrl] = useState(cur?.baseUrl ?? "");
  const [state, setState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    if (cur?.provider) setProvider(cur.provider);
  }, [cur?.provider]);
  const local = /ollama|vllm|local|piper|browser|whisper-local/.test(provider);
  const options = meta.providers.includes(provider) ? meta.providers : [provider, ...meta.providers];

  async function save() {
    setState("saving");
    setMsg(null);
    try {
      await api.putProvider(slot, {
        provider,
        ...(key.trim() ? { apiKey: key.trim() } : {}),
        ...(meta.field && extra.trim() ? { [meta.field]: extra.trim() } : {}),
        ...(baseUrl.trim() ? { baseUrl: baseUrl.trim() } : {}),
      });
      setKey(""); // never keep a key in the page
      setState("saved");
      const p = await api.providers().catch(() => null);
      if (p) setUi({ providers: p });
    } catch (e) {
      setState("error");
      setMsg((e as Error).message);
    }
    setTimeout(() => setState("idle"), 2500);
  }

  return (
    <div className="border-b border-line px-5 py-5 last:border-0">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <p className="text-[14px] font-semibold text-ink">{meta.title}</p>
        <span className={cx("inline-flex items-center gap-1.5 text-[12px]", cur?.configured ? "text-accent-alt" : "text-muted")}>
          <span aria-hidden className={cx("h-2 w-2 rounded-full", cur?.configured ? "bg-accent-alt" : "bg-dim")} />
          {cur ? (cur.configured ? `Connected · ${cur.provider}${cur.keyHint ? ` · ${cur.keyHint}` : ""}` : "Not configured") : "Status unavailable"}
        </span>
      </div>
      <p className="mb-3 text-[13px] text-muted">{meta.description}</p>
      <div className="grid gap-2 sm:grid-cols-2">
        <select aria-label={`${meta.title} provider`} value={provider} onChange={(e) => setProvider(e.target.value)} className={cx(inputCls, "sm:w-full")}>
          {options.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
        {!local && (
          <input
            type="password"
            aria-label={`${meta.title} API key`}
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder={cur?.keyHint ? `Replace key (${cur.keyHint})` : "API key"}
            autoComplete="off"
            spellCheck={false}
            className={cx(inputCls, "font-mono sm:w-full")}
          />
        )}
        {meta.field && (
          <input
            aria-label={`${meta.title} ${meta.field}`}
            value={extra}
            onChange={(e) => setExtra(e.target.value)}
            placeholder={meta.field === "voice" ? "Voice (optional)" : "Model (optional)"}
            className={cx(inputCls, "sm:w-full")}
          />
        )}
        {(provider === "ollama" || provider === "vllm") && (
          <input aria-label={`${meta.title} base URL`} value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="Base URL, e.g. http://localhost:11434" className={cx(inputCls, "sm:w-full")} />
        )}
      </div>
      <div className="mt-3 flex items-center gap-3">
        <button type="button" onClick={() => void save()} disabled={state === "saving"} className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-ink px-4 text-[13px] font-semibold text-bg disabled:opacity-50">
          <KeyRound size={14} aria-hidden /> Save
        </button>
        <SaveHint state={state} />
        {msg && <span className="text-[12px] text-danger">{msg}</span>}
      </div>
    </div>
  );
}

export function KeysSection() {
  const providers = useUi((s) => s.providers);
  return (
    <>
      <SectionHeader title="Your AI key" description="Bring your own providers. Keys are stored on this computer’s AYRA server (.env), never in the browser." />
      {!providers && <Unavailable what="Provider status" />}
      <Card>
        <LlmProviderCard />
        {(["stt", "tts", "image"] as ProviderSlotName[]).map((s) => (
          <KeySlot key={s} slot={s} />
        ))}
      </Card>
      <ProviderLadder />
      <p className="text-[12px] text-muted">A slot that isn’t configured falls back to a local engine where one exists — add the key here or to services/orchestrator/.env and restart.</p>
    </>
  );
}

/* ---------- Shortcuts ---------- */

export const SHORTCUTS: [string, string][] = [
  ["Hold Space", "Talk (push-to-talk)"],
  ["Ctrl/⌘ + K", "Command palette"],
  ["Enter · Ctrl/⌘ + Enter", "Send"],
  ["Shift + Enter", "New line"],
  ["Esc", "Stop speaking · close dialogs"],
  ["Ctrl + Shift + N", "New chat"],
  ["Ctrl/⌘ + ,", "Settings"],
  ["Ctrl + Shift + H", "Hands-free on/off"],
];

export function ShortcutsSection() {
  return (
    <>
      <SectionHeader title="Shortcuts" description="Everything AYRA does, from the keyboard." />
      <Card>
        <table className="w-full text-[14px]">
          <tbody>
            {SHORTCUTS.map(([k, v]) => (
              <tr key={k} className="border-b border-line last:border-0">
                <td className="px-5 py-3 text-ink">{v}</td>
                <td className="px-5 py-3 text-right">
                  <kbd className="rounded-[6px] border border-line bg-raised px-2 py-1 font-mono text-[12px] text-ink">{k}</kbd>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </>
  );
}

/* ---------- Get the apps ---------- */

export function AppsSection() {
  const [available, setAvailable] = useState(canInstall());
  const [installed, setInstalled] = useState(isInstalled());
  const [result, setResult] = useState<string | null>(null);
  useEffect(
    () =>
      onInstallChange(() => {
        setAvailable(canInstall());
        setInstalled(isInstalled());
      }),
    [],
  );
  return (
    <>
      <SectionHeader title="Get the apps" description="AYRA installs like an app on your desktop, phone or a display in the room — same assistant everywhere." />
      <Card>
        <Row
          label="Install AYRA"
          description={installed ? "AYRA is installed on this device." : available ? "Adds AYRA to your apps with its own window." : "Your browser hasn’t offered installation yet — use the steps below."}
        >
          <button
            type="button"
            disabled={!available}
            onClick={async () => setResult(await promptInstall())}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-ink px-4 text-[13px] font-semibold text-bg disabled:opacity-40"
          >
            <MonitorSmartphone size={14} aria-hidden /> Install
          </button>
        </Row>
        {result && result !== "unavailable" && <p className="px-5 pb-3 text-[13px] text-muted">{result === "accepted" ? "Installed." : "Installation dismissed."}</p>}
      </Card>
      <Card>
        <Row label="Desktop (Chrome or Edge)" description="Click the install icon in the address bar, or ⋮ menu → Install AYRA." />
        <Row label="Android" description="Chrome ⋮ menu → Add to Home screen." />
        <Row label="iPhone & iPad" description="Safari → Share → Add to Home Screen." />
        <Row label="Room display" description="Open the Ambient display in kiosk mode, e.g. chrome --kiosk http://<this-pc>:5173/#/core">
          <button type="button" onClick={() => setUi({ screen: "core" })} className="text-[13px] text-accent hover:underline">
            Open Ambient
          </button>
        </Row>
      </Card>
    </>
  );
}

/* ---------- About ---------- */

export function AboutSection() {
  const status = useUi((s) => s.systemStatus) as SystemStatus | null;
  const providers = useUi((s) => s.providers);
  const [ready, setReady] = useState<string>("checking…");
  useEffect(() => {
    api
      .readyz()
      .then(() => setReady("ready"))
      .catch((e: Error) => setReady(`not ready (${e.message})`));
  }, []);
  return (
    <>
      <SectionHeader title="About" description="AYRA — a voice-first assistant that runs on your own machine and your own keys." />
      <Card>
        <Row label="Web app" description="Session contract v1.3 · React 19 · Three.js" />
        <Row label="AYRA core" description={status ? `version ${status.version} · ${ready}` : `unreachable · ${ready}`} />
        <Row
          label="Providers"
          description={
            providers
              ? `LLM ${providers.llm.provider}${providers.llm.model ? ` (${providers.llm.model})` : ""} · STT ${providers.stt.provider} · Voice ${providers.tts.provider} · Images ${providers.image.provider}`
              : "unavailable"
          }
        />
      </Card>
      <Card title="Open-source & data credits">
        <ul className="px-5 py-3 text-[13px] leading-6 text-muted">
          <li>Piper — local neural text-to-speech voices</li>
          <li>Wikipedia & Wikidata — knowledge answers and photos (CC BY-SA)</li>
          <li>Open-Meteo — weather forecasts (CC BY 4.0)</li>
          <li>Three.js, React, Tailwind CSS, Zustand, Lucide icons</li>
        </ul>
      </Card>
      <p className="text-[12px] text-muted">
        Documentation: <span className="font-mono">apps/web/README.md</span> (how the web app works, accessibility) and the orchestrator README.
      </p>
    </>
  );
}
