import { useEffect, useRef, useState } from "react";
import { AlarmClock, Bell, BookOpen, Circle, LayoutDashboard, MessageSquare, Puzzle, RefreshCw, Settings, ShieldCheck, Timer, WifiOff, X } from "lucide-react";
import { HistoryButton, NotificationBell, PaletteButton } from "../components/Overlays";
import type { AgentState } from "../contracts/events";
import { useUi, setUi, type Screen } from "../store/ui";
import { useSession } from "../store/session";
import { useDisplayState, STATE_LABEL, STATE_DESCRIPTION } from "../store/displayState";
import { STATE_CSS } from "../core/states";
import { connection } from "../lib/connection";
import { fmtMs } from "../lib/format";
import { useNow } from "../lib/hooks";
import { cx } from "../components/ui";

export const SCREENS: { id: Screen; label: string; title: string; icon: typeof Circle }[] = [
  { id: "core", label: "Core", title: "Ambient", icon: Circle },
  { id: "chat", label: "Chat", title: "Conversation", icon: MessageSquare },
  { id: "approvals", label: "Approve", title: "Approvals", icon: ShieldCheck },
  { id: "deck", label: "Deck", title: "Command Deck", icon: LayoutDashboard },
  { id: "memory", label: "Memory", title: "Memory & Knowledge", icon: BookOpen },
  { id: "skills", label: "Skills", title: "Skills & Automations", icon: Puzzle },
  { id: "settings", label: "Set", title: "Settings", icon: Settings },
];

export function Rail() {
  const screen = useUi((s) => s.screen);
  const approvals = useSession((s) => Object.values(s.approvals).filter((a) => a.status === "pending").length);
  return (
    <nav
      aria-label="Primary"
      className="z-30 flex shrink-0 border-line bg-panel max-md:order-last max-md:w-full max-md:border-t max-md:pb-[env(safe-area-inset-bottom)] md:w-[72px] md:flex-col md:border-r md:py-3"
    >
      <ul className="flex w-full justify-around md:h-full md:flex-col md:justify-start md:gap-1">
        {SCREENS.map((s) => {
          const Icon = s.icon;
          const active = s.id === screen;
          return (
            <li key={s.id} className={cx(s.id === "settings" && "md:mt-auto")}>
              <button
                type="button"
                aria-current={active ? "page" : undefined}
                onClick={() => setUi({ screen: s.id })}
                className={cx(
                  "relative mx-auto flex h-14 w-12 flex-col items-center justify-center gap-1 rounded-card text-[10px] leading-3 transition-colors duration-[120ms] md:w-14",
                  active ? "bg-raised text-ink" : "text-muted hover:bg-raised/60 hover:text-ink",
                )}
              >
                <Icon size={18} aria-hidden className={active ? "text-accent" : undefined} />
                {s.label}
                {s.id === "approvals" && approvals > 0 && (
                  <span className="absolute right-1.5 top-1.5 rounded-full bg-attention px-1 text-[9px] font-bold leading-3 text-bg">
                    {approvals}
                    <span className="sr-only"> pending approvals</span>
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

export function StatePill({ state }: { state: AgentState }) {
  const c = STATE_CSS[state];
  return (
    <span
      className="inline-flex h-7 items-center gap-2 rounded-full border px-3 text-[11px] font-semibold uppercase tracking-[0.16em]"
      style={{ borderColor: `${c.a}66`, color: c.text }}
    >
      <span aria-hidden className="h-1.5 w-1.5 rounded-full" style={{ background: c.a }} />
      {STATE_LABEL[state]}
    </span>
  );
}

function ConnectionBadge() {
  const status = useUi((s) => s.connection);
  const map = {
    booting: { label: "Starting", cls: "text-muted", dot: "bg-dim" },
    connecting: { label: "Connecting", cls: "text-muted", dot: "bg-attention" },
    open: { label: "Connected", cls: "text-accent-alt", dot: "bg-accent-alt" },
    reconnecting: { label: "Reconnecting", cls: "text-attention", dot: "bg-attention" },
    offline: { label: "Offline", cls: "text-danger", dot: "bg-danger" },
  } as const;
  const m = map[status];
  return (
    <span className={cx("inline-flex items-center gap-1.5 text-caption", m.cls)} title={m.label}>
      <span aria-hidden className={cx("h-2 w-2 rounded-full", m.dot)} />
      <span className="max-sm:sr-only">{m.label}</span>
    </span>
  );
}

export function TopBar() {
  const screen = useUi((s) => s.screen);
  const status = useUi((s) => s.systemStatus);
  const firstAudio = useUi((s) => s.lastFirstAudioMs);
  const state = useDisplayState();
  const title = SCREENS.find((s) => s.id === screen)?.title ?? "";
  const gpu = status?.inference.gpu;
  return (
    <header className="glass-bar relative z-40 flex h-12 shrink-0 items-center gap-2 border-b border-line px-3 md:gap-3 md:px-5">
      <h1 className="min-w-0 truncate text-body">
        <span className="font-mono text-[13px] font-semibold tracking-[0.34em] text-ink">AYRA</span>
        <span className="text-muted max-sm:hidden"> · {title}</span>
      </h1>
      <div className="ml-auto flex min-w-0 items-center gap-2 md:gap-4">
        <StatePill state={state} />
        <ConnectionBadge />
        <span className="tnum hidden truncate text-caption text-muted xl:inline" title="Values from /v1/system/status">
          {status ? (
            <>
              {gpu ? gpu : "no GPU"} · {status.inference.provider || "local engine"}
              {!status.inference.reachable && <span className="text-attention"> (unreachable)</span>} · p50{" "}
              {fmtMs(status.latency.p50)}
            </>
          ) : (
            "status unavailable"
          )}
          {firstAudio !== null && <> · last first-audio {fmtMs(firstAudio)}</>}
        </span>
        <PaletteButton />
        <div className="flex items-center">
          <HistoryButton />
          <NotificationBell />
        </div>
      </div>
    </header>
  );
}

/** "Cannot reach AYRA core — retrying" — never a blank screen. */
export function OfflineBanner() {
  const status = useUi((s) => s.connection);
  const detail = useUi((s) => s.connectionDetail);
  const next = useUi((s) => s.nextRetryAt);
  const now = useNow(500);
  if (status !== "offline" && status !== "reconnecting") return null;
  const secs = next ? Math.max(0, Math.ceil((next - now) / 1000)) : null;
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 border-y border-danger/20 bg-danger/5 px-4 py-2 text-[14px] md:px-6">
      <WifiOff size={16} className="text-danger" aria-hidden />
      <span className="text-ink">
        {status === "offline" ? "Cannot reach AYRA core — retrying" : "Connection lost — reconnecting"}
        {secs !== null && <span className="tnum text-muted"> in {secs}s</span>}
        {detail && detail !== "Cannot reach AYRA core" && <span className="text-muted"> · {detail}</span>}
      </span>
      <button
        type="button"
        onClick={() => connection.retryNow()}
        className="ml-auto inline-flex h-8 items-center gap-1.5 rounded-control border border-line bg-raised px-3 text-caption text-ink hover:border-focus"
      >
        <RefreshCw size={13} aria-hidden /> Retry now
      </button>
    </div>
  );
}

/** Announces every state change to assistive tech. */
export function LiveRegion() {
  const state = useDisplayState();
  const lastErr = useSession((s) => s.lastError);
  const conn = useUi((s) => s.connection);
  const [msg, setMsg] = useState("");
  const prev = useRef<AgentState | null>(null);
  useEffect(() => {
    if (prev.current !== state) {
      prev.current = state;
      setMsg(`AYRA state: ${STATE_LABEL[state]}. ${STATE_DESCRIPTION[state]}`);
    }
  }, [state]);
  useEffect(() => {
    if (lastErr) setMsg(`Error: ${lastErr.message}`);
  }, [lastErr]);
  useEffect(() => {
    if (conn === "offline") setMsg("Cannot reach AYRA core. Retrying.");
    if (conn === "open") setMsg("Connected to AYRA core.");
  }, [conn]);
  return (
    <div className="sr-only" aria-live="polite" aria-atomic="true">
      {msg}
    </div>
  );
}

/** "notify" proactive messages: dismissible cards, bottom-right. */
export function Notices() {
  const timeline = useSession((s) => s.timeline);
  const dismissed = useUi((s) => s.dismissedNotices);
  const items = timeline
    .filter(
      (i) =>
        i.kind === "proactive" &&
        (i.channel === "notify" || i.source === "reminder" || i.source === "timer") &&
        i.channel !== "brief" &&
        !dismissed.includes(i.key),
    )
    .slice(-3);
  if (items.length === 0) return null;
  return (
    <div className="pointer-events-none fixed right-4 top-16 z-40 flex max-sm:right-2 w-[min(360px,calc(100vw-32px))] flex-col gap-2" aria-live="polite">
      {items.map(
        (i) =>
          i.kind === "proactive" && (
            <div
              key={i.key}
              className={cx(
                "enter pointer-events-auto flex items-start gap-3 rounded-[14px] border border-line bg-panel p-3.5 shadow-pop",
              )}
            >
              {i.source === "timer" ? (
                <Timer size={18} className="mt-0.5 shrink-0 text-think" aria-hidden />
              ) : i.source === "reminder" ? (
                <AlarmClock size={18} className="mt-0.5 shrink-0 text-think" aria-hidden />
              ) : (
                <Bell size={16} className="mt-0.5 shrink-0 text-accent" aria-hidden />
              )}
              <div className="min-w-0 flex-1">
                <p className="text-[12.5px] font-medium text-muted">{i.source === "timer" ? "Timer done" : i.source === "reminder" ? "Reminder" : "Heads up"}</p>
                <p className="mt-0.5 text-[14px] leading-[21px] text-ink">{i.text}</p>
              </div>
              <button
                type="button"
                aria-label="Dismiss notification"
                onClick={() => setUi({ dismissedNotices: [...dismissed, i.key] })}
                className="-mr-1 -mt-1 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-[8px] text-muted transition-colors duration-150 hover:bg-raised hover:text-ink"
              >
                <X size={14} aria-hidden />
              </button>
            </div>
          ),
      )}
    </div>
  );
}
