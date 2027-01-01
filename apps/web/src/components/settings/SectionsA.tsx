/** Settings sections: General, Account, Privacy, Billing, Usage. */
import { useEffect, useState } from "react";
import { Download, ExternalLink, Volume2 } from "lucide-react";
import type { Me, Usage } from "../../contracts/rest";
import { api, type TtsVoices } from "../../lib/api";
import { browserTtsSupported } from "../../lib/tts";
import { pickBestVoice } from "../../lib/ttsQueue";
import { useVoice, voice } from "../../lib/voice";
import { fmtMs, fmtNum } from "../../lib/format";
import { setUi, setThemePref, themePref, useUi, type ThemePref } from "../../store/ui";
import { Switch, cx } from "../ui";
import { Card, EmptyCard, Row, SaveHint, SavedText, SectionHeader, Segmented, Unavailable, inputCls, usePreferences } from "./kit";
import { AudioDevicesCard } from "./AudioDevicesCard";
import { HotkeyCard } from "./HotkeyCard";
import { PronunciationCard } from "./PronunciationCard";
import { SpeechLanguageCard } from "./SpeechLanguageCard";
import { LatencyWaterfall } from "../LatencyWaterfall";

const WAKE_WORDS = ["Hey AYRA", "AYRA", "Hey Jarvis", "Jarvis"];

export function GeneralSection() {
  const u = useUi();
  const readAloud = useVoice((s) => s.readAloudTyped);
  const [pref, setPref] = useState<ThemePref>(themePref());
  const { prefs } = usePreferences();
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [serverVoices, setServerVoices] = useState<TtsVoices | null>(null);
  const [serverErr, setServerErr] = useState(false);

  useEffect(() => {
    api
      .ttsVoices()
      .then((v) => setServerVoices({ voices: Array.isArray(v?.voices) ? v.voices : [], default: v?.default ?? "" }))
      .catch(() => setServerErr(true));
    if (!browserTtsSupported()) return;
    const load = () => setVoices(window.speechSynthesis.getVoices());
    load();
    window.speechSynthesis.addEventListener("voiceschanged", load);
    return () => window.speechSynthesis.removeEventListener("voiceschanged", load);
  }, []);
  const best = pickBestVoice(voices);

  return (
    <>
      <SectionHeader title="General" description="How AYRA looks, sounds and listens on this device." />
      <Card>
        <Row label="Theme" description="Light is the default. Dark suits a display left on at night. System follows your device.">
          <Segmented<ThemePref>
            label="Theme"
            value={pref}
            onChange={(p) => {
              setPref(p);
              setThemePref(p);
            }}
            options={[
              { id: "light", label: "Light" },
              { id: "dark", label: "Dark" },
              { id: "system", label: "System" },
            ]}
          />
        </Row>
        <Row label="Assistant name" description="Shown in greetings and replies. Change it under Personalization." htmlFor="gen-name">
          <span className="text-[14px] text-ink">{(prefs?.assistantName as string) || "AYRA"}</span>
        </Row>
        <Row label="Developer view" description="Show tool cards, risk tiers and turn telemetry by default.">
          <Switch checked={u.devView} onChange={(v) => setUi({ devView: v })} label="Developer view" />
        </Row>
      </Card>

      <Card title="Voice">
        <Row label="Speak replies" description="Master switch for AYRA's voice. Voice conversations are spoken as they stream; talk over AYRA to interrupt.">
          <Switch checked={u.speakReplies} onChange={(v) => setUi({ speakReplies: v })} label="Speak replies" />
        </Row>
        <Row label="Read answers aloud" description="Also speak answers to messages you type (off: only voice conversations are spoken).">
          <Switch checked={readAloud} onChange={(v) => voice.setReadAloudTyped(v)} label="Read answers aloud" />
        </Row>
        <Row label="Voice engine" description="Automatic uses your configured voice provider and falls back to this browser.">
          <Segmented
            label="Voice engine"
            value={u.ttsEngine}
            onChange={(v) => setUi({ ttsEngine: v })}
            options={[
              { id: "auto", label: "Automatic" },
              { id: "server", label: "Server" },
              { id: "browser", label: "Browser" },
            ]}
          />
        </Row>
        {u.ttsEngine !== "browser" && (
          <Row label="Server voice" htmlFor="gen-svoice">
            <select id="gen-svoice" value={u.serverVoice ?? ""} onChange={(e) => setUi({ serverVoice: e.target.value || null })} className={inputCls} disabled={!serverVoices}>
              <option value="">{serverVoices ? `Default${serverVoices.default ? ` (${serverVoices.default})` : ""}` : serverErr ? "Unavailable" : "Loading…"}</option>
              {serverVoices?.voices.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.name} · {v.lang}
                  {v.gender ? ` · ${v.gender}` : ""}
                </option>
              ))}
            </select>
          </Row>
        )}
        {u.ttsEngine !== "server" && (
          <Row label="Browser voice" htmlFor="gen-bvoice">
            <select id="gen-bvoice" value={u.voiceURI ?? ""} onChange={(e) => setUi({ voiceURI: e.target.value || null })} className={inputCls}>
              <option value="">Best available{best ? ` (${best.name})` : ""}</option>
              {voices.map((v) => (
                <option key={v.voiceURI} value={v.voiceURI}>
                  {v.name} · {v.lang}
                </option>
              ))}
            </select>
          </Row>
        )}
        <Row label="Speaking rate" description={`${u.speechRate.toFixed(2)}×`} htmlFor="gen-rate">
          <input id="gen-rate" type="range" min={0.7} max={1.5} step={0.05} value={u.speechRate} onChange={(e) => setUi({ speechRate: Number(e.target.value) })} className="w-48 accent-[var(--color-accent)]" />
          <button
            type="button"
            onClick={() => voice.previewVoice()}
            className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line px-3 text-[13px] text-ink hover:border-focus"
          >
            <Volume2 size={14} aria-hidden /> Preview
          </button>
        </Row>
      </Card>

      <Card title="Listening">
        <Row label="Wake word" description={`Hands-free only sends what starts with: ${WAKE_WORDS.map((w) => `“${w}”`).join(", ")}. Matched in this browser.`}>
          <Switch checked={u.requireWakePhrase} onChange={(v) => setUi({ requireWakePhrase: v })} label="Require a wake word" />
        </Row>
        <Row label="Send when" description={u.voiceSubmit === "keyword" ? "Nothing is sent until you say “send” (or “enter”, “over”, “go ahead”). Pause as long as you like." : "Sent after you pause. Unfinished sentences get extra time; say “send” to send at once."} htmlFor="gen-submit">
          <select id="gen-submit" value={u.voiceSubmit} onChange={(e) => setUi({ voiceSubmit: e.target.value as "auto" | "keyword" })} className={inputCls}>
            <option value="auto">I pause (automatic)</option>
            <option value="keyword">I say “send”</option>
          </select>
        </Row>
        <Row label="Pause before sending" description="How long AYRA waits in silence before treating your sentence as finished." htmlFor="gen-patience">
          <select id="gen-patience" value={u.voicePatience} disabled={u.voiceSubmit === "keyword"} onChange={(e) => setUi({ voicePatience: e.target.value as "quick" | "normal" | "patient" })} className={inputCls}>
            <option value="quick">Short (~0.5 s)</option>
            <option value="normal">Normal (~1 s)</option>
            <option value="patient">Long (~2 s) — I think while I talk</option>
          </select>
        </Row>
        <Row label="Hands-free" description="Keep listening continuously (wake word applies).">
          <Switch checked={u.handsFree} onChange={(v) => void voice.setHandsFree(v)} label="Hands-free" disabled={u.muted || !u.asrSupported} />
        </Row>
      </Card>
      <SpeechLanguageCard />
      <AudioDevicesCard />
      <HotkeyCard />
      <PronunciationCard />
    </>
  );
}

export function AccountSection() {
  const [me, setMe] = useState<Me | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [save, setSave] = useState<"idle" | "saving" | "saved" | "error">("idle");
  useEffect(() => {
    api
      .me()
      .then(setMe)
      .catch((e: Error) => setErr(e.message));
  }, []);
  const zones = (() => {
    try {
      return (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.("timeZone") ?? [];
    } catch {
      return [];
    }
  })();
  async function patch(p: Partial<Me>) {
    setMe((m) => (m ? { ...m, ...p } : m));
    setSave("saving");
    try {
      const next = await api.patchMe(p);
      if (next) setMe(next);
      if (p.name) setUi({ user: { id: me?.id ?? "", name: p.name } });
      setSave("saved");
    } catch {
      setSave("error");
    }
    setTimeout(() => setSave("idle"), 1800);
  }
  return (
    <>
      <SectionHeader title="Account" description="Who AYRA is working for." />
      {err && <Unavailable what="Your account" error={err} />}
      {me && (
        <Card>
          <Row label="Name" htmlFor="acc-name">
            <SavedText id="acc-name" value={me.name ?? ""} onSave={(v) => v && void patch({ name: v })} />
          </Row>
          <Row label="Email" htmlFor="acc-email">
            <SavedText id="acc-email" value={me.email ?? ""} onSave={(v) => void patch({ email: v })} placeholder="you@example.com" />
          </Row>
          <Row label="Time zone" description="Used for reminders, the brief and quiet hours." htmlFor="acc-tz">
            <select id="acc-tz" value={me.timezone ?? ""} onChange={(e) => void patch({ timezone: e.target.value })} className={inputCls}>
              {!zones.includes(me.timezone) && <option value={me.timezone}>{me.timezone || "—"}</option>}
              {zones.map((z) => (
                <option key={z} value={z}>
                  {z}
                </option>
              ))}
            </select>
          </Row>
          <div className="px-5 pb-3 text-right">
            <SaveHint state={save} />
          </div>
        </Card>
      )}
    </>
  );
}

export function PrivacySection() {
  const { prefs, error, save, update } = usePreferences();
  const user = useUi((s) => s.user);
  const [exporting, setExporting] = useState(false);
  const [exportErr, setExportErr] = useState<string | null>(null);
  const [confirm, setConfirm] = useState("");
  const [deleting, setDeleting] = useState<"idle" | "busy" | "done" | "error">("idle");

  async function exportData() {
    setExporting(true);
    setExportErr(null);
    try {
      const data = await api.exportData();
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `aria-export-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch (e) {
      setExportErr((e as Error).message);
    } finally {
      setExporting(false);
    }
  }

  const toggle = (key: "allowWeb" | "allowOpenApps" | "saveMemories" | "clipboardActions", label: string, description: string, defaultOn = true) => (
    <Row label={label} description={description}>
      <Switch checked={defaultOn ? prefs?.[key] !== false : prefs?.[key] === true} onChange={(v) => void update({ [key]: v })} label={label} disabled={!prefs} />
    </Row>
  );

  return (
    <>
      <SectionHeader title="Privacy" description="Decide what AYRA may reach, and take your data with you." />
      {error && <Unavailable what="Privacy preferences" error={error} />}
      <Card>
        {toggle("allowWeb", "Allow web access", "Search the web and read pages to answer you.")}
        {toggle("allowOpenApps", "Allow opening apps & websites on this PC", "Lets AYRA open Chrome, YouTube or apps on the machine it runs on. Every action is audited.")}
        {toggle("saveMemories", "Save memories from chats", "AYRA keeps facts you mention so it can help later. Passwords, OTPs and card or ID numbers are never saved.")}
        {toggle("clipboardActions", "Clipboard suggestions", "When you come back to AYRA after copying text, offer Translate, Summarise or Explain. The text stays in this browser until you tap one.", false)}
        <Row label="Audio & transcripts" description="Speech is processed by your speech provider (or this browser) and only the text is stored with your conversation." />
        <div className="px-5 pb-3 text-right">
          <SaveHint state={save} />
        </div>
      </Card>
      <Card>
        <Row label="Export my data" description="Download everything AYRA stores about you as JSON.">
          <button type="button" onClick={() => void exportData()} disabled={exporting} className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line px-3 text-[13px] text-ink hover:border-focus disabled:opacity-50">
            <Download size={14} aria-hidden /> {exporting ? "Preparing…" : "Export"}
          </button>
        </Row>
        {exportErr && <p className="px-5 pb-3 text-[13px] text-danger">Export failed: {exportErr}</p>}
        <Row label="Audit log" description="Every tool AYRA used and every decision, hash-chained.">
          <button type="button" onClick={() => setUi({ screen: "skills", skillsTab: "audit" })} className="text-[13px] text-accent hover:underline">
            Open audit log
          </button>
        </Row>
        <div className="border-t border-line px-5 py-4">
          <p className="text-[14px] font-medium text-danger">Delete all my data</p>
          <p className="mt-0.5 text-[13px] text-muted">Forget every memory about you. This can’t be undone. Type <span className="font-mono text-ink">delete</span> to confirm.</p>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <input value={confirm} onChange={(e) => setConfirm(e.target.value)} aria-label="Type delete to confirm" className={inputCls} autoComplete="off" />
            <button
              type="button"
              disabled={confirm.trim().toLowerCase() !== "delete" || deleting === "busy" || !user}
              onClick={async () => {
                if (!user) return;
                setDeleting("busy");
                try {
                  await api.forget(user.id);
                  setDeleting("done");
                  setConfirm("");
                } catch {
                  setDeleting("error");
                }
              }}
              className="inline-flex h-10 items-center rounded-[10px] bg-danger px-4 text-[13px] font-semibold text-white disabled:opacity-40"
            >
              Delete everything
            </button>
            {deleting === "done" && <span className="text-[13px] text-muted">Done — your memories were deleted.</span>}
            {deleting === "error" && <span className="text-[13px] text-danger">Couldn’t delete — try again.</span>}
          </div>
        </div>
      </Card>
    </>
  );
}

const BILLING: Record<string, { name: string; url: string }> = {
  anthropic: { name: "Anthropic", url: "https://console.anthropic.com/settings/billing" },
  openai: { name: "OpenAI", url: "https://platform.openai.com/settings/organization/billing" },
  deepgram: { name: "Deepgram", url: "https://console.deepgram.com" },
  elevenlabs: { name: "ElevenLabs", url: "https://elevenlabs.io/app/subscription" },
};

export function BillingSection() {
  const providers = useUi((s) => s.providers);
  const used = providers
    ? [...new Set(Object.values(providers).filter((p) => p?.configured).map((p) => String(p.provider).toLowerCase()))]
    : [];
  return (
    <>
      <SectionHeader title="Billing" description="AYRA uses your own API keys — you pay each provider directly. No subscription." />
      {used.length === 0 ? (
        <EmptyCard>No paid providers are connected. Local engines (like the built-in voice) cost nothing. Add a key under “Your AI key”.</EmptyCard>
      ) : (
        <Card>
          {used.map((p) => {
            const b = BILLING[p];
            return (
              <Row key={p} label={b?.name ?? p} description={b ? "Billed by the provider to your account." : "No billing page known for this provider."}>
                {b && (
                  <a href={b.url} target="_blank" rel="noreferrer" className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line px-3 text-[13px] text-ink hover:border-focus">
                    Manage billing <ExternalLink size={13} aria-hidden />
                  </a>
                )}
              </Row>
            );
          })}
        </Card>
      )}
    </>
  );
}

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-[12px] border border-line bg-sheet p-4">
      <p className="text-[12px] text-muted">{label}</p>
      <p className="tnum mt-1 text-[24px] font-semibold leading-8 text-ink">{value}</p>
      {sub && <p className="mt-0.5 text-[12px] text-muted">{sub}</p>}
    </div>
  );
}

export function UsageSection() {
  const [u, setU] = useState<Usage | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api
      .usage(30)
      .then(setU)
      .catch((e: Error) => setErr(e.message));
  }, []);
  // a fixed 30-day axis, so one active day doesn't become a full-width slab
  const byDate = new Map((u?.perDay ?? []).map((d) => [d.date.slice(0, 10), d]));
  const days = u
    ? Array.from({ length: 30 }, (_, i) => {
        const dt = new Date(Date.now() - (29 - i) * 86400000);
        const key = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
        return byDate.get(key) ?? { date: key, turns: 0, tokens: 0 };
      })
    : [];
  const active = days.filter((d) => d.turns > 0).length;
  const max = Math.max(1, ...days.map((d) => d.turns));
  const topMax = Math.max(1, ...(u?.topTools ?? []).map((t) => t.count));
  return (
    <>
      <SectionHeader title="Usage" description="Your last 30 days with AYRA." />
      {err && <Unavailable what="Usage" error={err} />}
      {u && (
        <>
          <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
            <Tile label="Turns" value={fmtNum(u.turns)} sub={`${fmtNum(u.voiceTurns)} voice · ${fmtNum(u.textTurns)} typed`} />
            <Tile label="Tokens" value={fmtNum(u.tokensIn + u.tokensOut)} sub={`${fmtNum(u.tokensIn)} in · ${fmtNum(u.tokensOut)} out`} />
            <Tile label="Tool calls" value={fmtNum(u.toolCalls)} />
            <Tile label="Response time" value={fmtMs(u.latency?.p50)} sub={`p95 ${fmtMs(u.latency?.p95)}`} />
          </div>
          <Card title="Turns per day">
            {active === 0 ? (
              <p className="px-5 py-6 text-center text-[13px] text-muted">No activity yet.</p>
            ) : (
              <div className="px-5 py-4">
                <div className="flex h-32 items-end justify-between gap-[3px]" role="img" aria-label={`Turns per day over ${days.length} days, peak ${max}`}>
                  {days.map((d, i) => (
                    <div key={d.date} className="group flex h-full max-w-[14px] flex-1 items-end" title={`${d.date}: ${d.turns} turns`}>
                      <div
                        className={cx("w-full rounded-t-[4px] transition-colors duration-150", i === days.length - 1 ? "bg-accent" : "bg-ink/20 group-hover:bg-ink/60")}
                        style={{ height: d.turns ? `${(d.turns / max) * 100}%` : "2px", opacity: d.turns ? 1 : 0.5 }}
                      />
                    </div>
                  ))}
                </div>
                <div className="mt-1.5 flex justify-between text-[11px] text-muted">
                  <span>{days[0]?.date}</span>
                  <span>peak {max}/day</span>
                  <span>{days[days.length - 1]?.date}</span>
                </div>
              </div>
            )}
          </Card>
          <Card title="Top tools">
            {(u.topTools ?? []).length === 0 ? (
              <p className="px-5 py-6 text-center text-[13px] text-muted">No tools used yet.</p>
            ) : (
              <ul className="px-5 py-3">
                {u.topTools.slice(0, 8).map((t) => (
                  <li key={t.tool} className="py-1.5">
                    <div className="flex justify-between text-[13px]">
                      <span className="font-mono text-ink">{t.tool}</span>
                      <span className="tnum text-muted">{fmtNum(t.count)}</span>
                    </div>
                    <div className="mt-1 h-1.5 rounded-full bg-raised">
                      <div className="h-1.5 rounded-full bg-ink/70" style={{ width: `${(t.count / topMax) * 100}%` }} />
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <LatencyWaterfall className="mb-4" />
          {u.providers && (
            <p className="text-[12px] text-muted">
              Providers: {Object.entries(u.providers).filter(([, v]) => v).map(([k, v]) => `${k.toUpperCase()} ${v}`).join(" · ") || "—"}
            </p>
          )}
        </>
      )}
    </>
  );
}
