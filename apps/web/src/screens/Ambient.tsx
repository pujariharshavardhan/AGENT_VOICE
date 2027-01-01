/** Screen 1 · Ambient — the resting state. The Core carries the status signal. */
import { ShieldCheck, X } from "lucide-react";
import { ResultCard } from "../components/ResultCards";
import { StateLabel } from "../core/Orb";
import { AuraOrb } from "../core/AuraOrb";
import { useDisplayState } from "../store/displayState";
import { useSession } from "../store/session";
import { setUi, useUi } from "../store/ui";
import { api } from "../lib/api";
import { fmtNum, fmtTime } from "../lib/format";
import { useNow, usePoll } from "../lib/hooks";
import { voice } from "../lib/voice";
import { HandsFreeToggle, LevelMeters, MicButton, MuteButton, WakeIndicator } from "../components/VoiceControls";
import { cx } from "../components/ui";
import { BriefPreview } from "../components/BriefCard";
import { Upcoming } from "../components/Upcoming";
import { ScheduledTasks } from "../components/ScheduledTasks";
import { useHostMetrics, useHostThresholds } from "../components/HostMetricsPanel";
import { batteryLabel, fmtPct, hasHostMetrics, isWarn, ramLabel } from "../lib/hostMetrics";

function Clock() {
  const now = new Date(useNow(1000));
  return (
    <div>
      <p className="tnum text-[56px] font-light leading-[60px] tracking-tight text-ink">
        {now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
      </p>
      <p className="mt-1 text-body text-muted">{now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}</p>
    </div>
  );
}

function SystemPanel() {
  const s = useUi((x) => x.systemStatus);
  const err = useUi((x) => x.systemStatusError);
  const conn = useUi((x) => x.connection);
  const pendingLive = useSession((x) => Object.values(x.approvals).filter((a) => a.status === "pending").length);
  const host = useHostMetrics(5000);
  const th = useHostThresholds();
  const pc = hasHostMetrics(host.data) ? host.data.current : null;
  const hostRows: [string, string, boolean?][] = pc
    ? [
        ["CPU", fmtPct(pc.cpuPct), isWarn("cpu", pc.cpuPct, th)],
        ["RAM", ramLabel(pc), isWarn("ram", pc.ramPct, th)],
        ...(pc.batteryPct != null
          ? ([["Battery", batteryLabel(pc), isWarn("battery", pc.batteryPct, th, pc.batteryPlugged)]] as [string, string, boolean][])
          : []),
      ]
    : [];
  const rows: [string, string, boolean?][] = s
    ? [
        ["Voice pipeline", conn === "open" ? `ready · ${s.voice.mode}` : "waiting for core", conn !== "open"],
        ["Memory", `${fmtNum(s.memory.facts)} facts`],
        ["Skills", `${fmtNum(s.skills.connected)} connected`],
        ["Pending approvals", fmtNum(Math.max(s.approvalsPending, pendingLive)), Math.max(s.approvalsPending, pendingLive) > 0],
        ["Watchers", `${fmtNum(s.watchersActive)} active`],
        ...hostRows,
      ]
    : hostRows;
  return (
    <section aria-labelledby="sys-h" className="w-full rounded-card border border-line bg-panel/70 p-4 backdrop-blur">
      <h2 id="sys-h" className="label-caps mb-2">
        System
      </h2>
      {!s && <p className="text-caption text-muted">{err ? "Status unavailable — core unreachable." : "Loading…"}</p>}
      <dl>
        {rows.map(([k, v, warn]) => (
          <div key={k} className="flex items-baseline justify-between gap-4 py-1">
            <dt className="text-caption text-muted">{k}</dt>
            <dd className={cx("tnum text-body", warn ? "text-attention" : "text-ink")}>{v}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

export function AmbientScreen() {
  const state = useDisplayState();
  const dismissed = useUi((s) => s.suggestionsDismissed);
  const muted = useUi((s) => s.muted);
  const asrSupported = useUi((s) => s.asrSupported);
  const handsFree = useUi((s) => s.handsFree);
  const requireWake = useUi((s) => s.requireWakePhrase);
  const ambient = usePoll(() => api.ambient(), 30_000);
  const timeline = useSession((s) => s.timeline);
  const briefs = timeline.filter((i) => i.kind === "proactive" && i.channel === "brief").slice(-4);
  const lastAnswer = useSession((s) => {
    const id = s.turnOrder[s.turnOrder.length - 1];
    const t = id ? s.turns[id] : undefined;
    return t && t.answer ? t.answer : null;
  });
  const partial = useSession((s) => s.partial);
  const latestCard = useSession((s) => s.latestCard);
  const dismissedCard = useUi((s) => s.dismissedCardKey);
  const showing = latestCard && latestCard.key !== dismissedCard ? latestCard : null;
  const suggestions = (ambient.data?.suggestions ?? []).slice(0, 4);
  const next = ambient.data?.next;

  return (
    <div className="scroll-thin relative grid h-full grid-cols-1 content-start gap-x-8 gap-y-6 overflow-y-auto p-4 md:p-8 lg:grid-cols-[minmax(220px,1fr)_minmax(360px,1.5fr)_minmax(260px,1fr)] lg:content-stretch">
      <div className="hud-backdrop" aria-hidden />
      {/* left: time, next commitment, upcoming, brief */}
      <div className="relative z-[1] flex min-w-0 flex-col gap-7 max-lg:order-2">
        <Clock />
        <section aria-labelledby="next-h">
          <h2 id="next-h" className="label-caps">
            Next{next ? ` · ${fmtTime(next.at)}` : ""}
          </h2>
          <p className="mt-1 text-body text-ink">{next ? next.title : ambient.error ? "Calendar unavailable" : "Nothing scheduled"}</p>
          {next?.where && <p className="text-caption text-muted">{next.where}</p>}
        </section>
        <Upcoming />
        <ScheduledTasks />
        {briefs.length > 0 && (
          <section aria-labelledby="brief-q-h">
            <h2 id="brief-q-h" className="label-caps">
              For your brief
            </h2>
            <ul className="mt-1 space-y-1">
              {briefs.map((b) => b.kind === "proactive" && <li key={b.key} className="text-caption text-muted">· {b.text}</li>)}
            </ul>
          </section>
        )}
      </div>

      {/* centre: the Core carries the status signal */}
      <div className="relative z-[1] flex min-w-0 flex-col items-center justify-center max-lg:order-1 lg:min-h-[560px]">
        <div className={cx("aspect-square w-full transition-[max-width] duration-[280ms] ease-[cubic-bezier(.2,.8,.2,1)]", showing ? "max-w-[min(240px,52vw)]" : "max-w-[min(380px,72vw)]")}>
          <AuraOrb state={state} fill label={false} />
        </div>
        <StateLabel state={state} size="lg" describe />
        <p className="mt-3 line-clamp-3 min-h-6 max-w-[560px] text-center text-transcript" aria-hidden={!partial}>
          {partial ? (
            <span className="italic text-muted">{partial.text}</span>
          ) : lastAnswer && (state === "speaking" || state === "thinking") ? (
            <span className="text-ink/90">{lastAnswer.slice(-180)}</span>
          ) : null}
        </p>
        <div className="mt-4 flex items-center gap-4">
          <MicButton size="lg" />
          <div className="text-left">
            <p className="text-title text-ink">“Hey AYRA”</p>
            <p className="text-caption text-muted">
              {muted ? "Mic muted" : asrSupported ? "or hold Space / the mic to talk" : "Speech recognition unsupported — type in Chat"}
            </p>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-center gap-4">
          <HandsFreeToggle />
          <LevelMeters />
        </div>
        <div className="mt-2 min-h-7">
          <WakeIndicator />
        </div>

        {showing && (
          <section aria-label="Now showing" className="mt-6 w-full max-w-[720px]">
            <div className="mb-2 flex items-center justify-between">
              <span className="hud-label">Now showing</span>
              <button
                type="button"
                onClick={() => setUi({ dismissedCardKey: showing.key })}
                aria-label="Dismiss"
                className="inline-flex h-8 w-8 items-center justify-center rounded-control text-muted hover:bg-raised hover:text-ink"
              >
                <X size={15} aria-hidden />
              </button>
            </div>
            <div className="scroll-thin max-h-[min(62vh,640px)] overflow-y-auto">
              <ResultCard key={showing.key} card={showing.card} large />
            </div>
          </section>
        )}

        {/* suggestions: ≤4, contextual, clear the moment the user speaks */}
        {!showing && !dismissed && suggestions.length > 0 && (
          <ul className="mt-6 grid w-full max-w-[560px] grid-cols-1 gap-2 sm:grid-cols-2" aria-label="Suggestions">
            {suggestions.map((s) => (
              <li key={s} className="min-w-0">
                <button
                  type="button"
                  title={s}
                  onClick={() => {
                    setUi({ suggestionsDismissed: true });
                    void voice.submitText(s, "text");
                  }}
                  className="enter flex h-10 w-full items-center rounded-full border border-line bg-panel px-4 text-left text-body text-ink transition-colors duration-[120ms] hover:border-focus"
                >
                  <span className="truncate">{s}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* right: system health, privacy, brief */}
      <div className="relative z-[1] flex min-w-0 flex-col gap-4 max-lg:order-3">
        <SystemPanel />
        <div className="flex flex-wrap items-center gap-2">
          <MuteButton />
          <button
            type="button"
            onClick={() => setUi({ screen: "skills", skillsTab: "audit" })}
            className="inline-flex h-10 items-center gap-2 rounded-full px-3 text-body text-accent underline-offset-4 hover:underline"
          >
            <ShieldCheck size={16} aria-hidden /> Privacy log
          </button>
        </div>
        <p className="text-caption text-muted">
          {handsFree
            ? requireWake
              ? "Hands-free: the wake phrase is matched in this browser on recognised text; nothing reaches AYRA until it’s heard."
              : "Hands-free without a wake phrase: everything you say is sent to AYRA."
            : "Nothing is sent to AYRA until you hold to talk."}{" "}
          Recognition uses the browser’s Web Speech service (Chrome sends audio to Google).
        </p>
        <BriefPreview />
      </div>
    </div>
  );
}
