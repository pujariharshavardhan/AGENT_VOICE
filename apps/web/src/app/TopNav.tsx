/** Minimal top bar: logo, docked orb + state, connection, notifications, and one menu. */
import { useRef, useState } from "react";
import {
  BookOpen,
  Command,
  History,
  HelpCircle,
  LayoutDashboard,
  LayoutGrid,
  MonitorSpeaker,
  Plus,
  Puzzle,
  Settings,
  ShieldCheck,
  Sun,
  Moon,
  Monitor,
  PanelLeftOpen,
  Share,
} from "lucide-react";
import { chatToMarkdown, downloadMarkdown } from "../lib/exportChat";
import { openSettings, setThemePref, setUi, themePref, useUi, type Screen, type ThemePref } from "../store/ui";
import { useSession } from "../store/session";
import { useDisplayState, STATE_LABEL } from "../store/displayState";
import { STATE_CSS } from "../core/states";
import { MiniOrb } from "../core/MiniOrb";
import { connection } from "../lib/connection";
import { NotificationBell } from "../components/Overlays";
import { useDialogFocus } from "../components/Drawer";
import { cx } from "../components/ui";

export const SCREEN_TITLES: Record<Screen, string> = {
  assistant: "Assistant",
  agents: "Agents",
  chat: "Conversation",
  core: "Ambient display",
  approvals: "Approvals",
  deck: "Command Deck",
  memory: "Memory & Knowledge",
  skills: "Skills & Automations",
  settings: "Settings",
};

export function newChat(): void {
  connection.newSession();
  setUi({ screen: "assistant", suggestionsDismissed: false, dismissedCardKey: null, menuOpen: false, historySessionId: null, historyOpen: false });
}

function ConnDot() {
  const status = useUi((s) => s.connection);
  const map = {
    booting: ["bg-dim", "Starting"],
    connecting: ["bg-attention", "Connecting"],
    open: ["bg-accent-alt", "Connected"],
    reconnecting: ["bg-attention", "Reconnecting"],
    offline: ["bg-danger", "Offline"],
  } as const;
  const [dot, label] = map[status];
  if (status === "open") return <span className="sr-only">Connected</span>;
  return (
    <span className="mr-1 inline-flex items-center gap-1.5 text-caption text-muted" title={label}>
      <span aria-hidden className={cx("h-2 w-2 rounded-full", dot)} />
      <span className="max-sm:sr-only">{label}</span>
    </span>
  );
}

function ThemeRow() {
  const [pref, setPref] = useState<ThemePref>(themePref());
  const opts: [ThemePref, string, typeof Sun][] = [
    ["light", "Light", Sun],
    ["dark", "Dark", Moon],
    ["system", "System", Monitor],
  ];
  return (
    <div className="mt-1 border-t border-line px-1.5 pb-1 pt-2">
      <p className="px-1.5 pb-1.5 text-[12px] text-muted">Appearance</p>
      <div role="radiogroup" aria-label="Theme" className="grid grid-cols-3 gap-1 rounded-[10px] bg-raised p-1">
        {opts.map(([id, label, Icon]) => (
          <button
            key={id}
            type="button"
            role="radio"
            aria-checked={pref === id}
            onClick={() => {
              setPref(id);
              setThemePref(id);
            }}
            className={cx(
              "flex h-8 items-center justify-center gap-1.5 rounded-[8px] text-[12px] transition-colors duration-150",
              pref === id ? "bg-bg font-medium text-ink shadow-[0_1px_2px_rgb(0_0_0/0.08)]" : "text-muted hover:text-ink",
            )}
          >
            <Icon size={13} aria-hidden /> {label}
          </button>
        ))}
      </div>
    </div>
  );
}

function Menu() {
  const open = useUi((s) => s.menuOpen);
  const approvals = useSession((s) => Object.values(s.approvals).filter((a) => a.status === "pending").length);
  const panel = useRef<HTMLDivElement>(null);
  const close = () => setUi({ menuOpen: false });
  useDialogFocus(open, panel, close);

  const items: { id: string; label: string; icon: typeof Plus; run: () => void; badge?: number; hint?: string }[] = [
    { id: "new", label: "New chat", icon: Plus, run: newChat },
    { id: "history", label: "History", icon: History, run: () => setUi({ historyOpen: true }) },
    { id: "approvals", label: "Approvals", icon: ShieldCheck, run: () => setUi({ screen: "approvals" }), badge: approvals },
    { id: "core", label: "Ambient display", icon: MonitorSpeaker, run: () => setUi({ screen: "core" }) },
    { id: "deck", label: "Command Deck", icon: LayoutDashboard, run: () => setUi({ screen: "deck" }) },
    { id: "memory", label: "Memory", icon: BookOpen, run: () => setUi({ screen: "memory" }) },
    { id: "skills", label: "Skills & automations", icon: Puzzle, run: () => setUi({ screen: "skills" }) },
    { id: "settings", label: "Settings", icon: Settings, run: () => openSettings(), hint: "Ctrl ," },
    { id: "palette", label: "Commands", icon: Command, run: () => setUi({ paletteOpen: true }), hint: "Ctrl K" },
    { id: "help", label: "What can I say?", icon: HelpCircle, run: () => setUi({ helpOpen: true }) },
  ];

  return (
    <div className="relative">
      <button
        type="button"
        aria-label="Menu"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setUi({ menuOpen: !open, notificationsOpen: false })}
        data-tip="Menu"
        className="relative inline-flex h-9 w-9 items-center justify-center rounded-[8px] text-muted transition-colors duration-[120ms] hover:bg-raised hover:text-ink"
      >
        <LayoutGrid size={18} aria-hidden />
        {approvals > 0 && <span aria-hidden className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-attention ring-2 ring-bg" />}
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={close} aria-hidden />
          <div
            ref={panel}
            role="menu"
            aria-label="Navigation"
            onKeyDown={(e) => {
              if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
              e.preventDefault();
              const btns = [...(panel.current?.querySelectorAll<HTMLButtonElement>("[role=menuitem]") ?? [])];
              const i = btns.indexOf(document.activeElement as HTMLButtonElement);
              btns[(i + (e.key === "ArrowDown" ? 1 : -1) + btns.length) % btns.length]?.focus();
            }}
            className="pop-enter absolute right-0 top-11 z-50 w-64 origin-top-right overflow-hidden rounded-[14px] border border-line bg-panel p-1.5 shadow-pop"
          >
            {items.map((it, i) => {
              const Icon = it.icon;
              return (
                <button
                  key={it.id}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    close();
                    it.run();
                  }}
                  className={cx(
                    "flex h-9 w-full items-center gap-3 rounded-[8px] px-2.5 text-left text-[14px] text-ink transition-colors duration-[120ms] hover:bg-raised focus-visible:bg-raised focus-visible:outline-none",
                    (i === 2 || i === 8) && "relative mt-2 before:absolute before:-top-1 before:inset-x-1 before:h-px before:bg-line",
                  )}
                >
                  <Icon size={16} className="shrink-0 text-muted" aria-hidden />
                  <span className="flex-1">{it.label}</span>
                  {!!it.badge && <span className="tnum rounded-full bg-attention px-1.5 text-[11px] font-bold leading-[18px] text-bg">{it.badge}</span>}
                  {it.hint && <kbd className="font-mono text-[11px] text-muted">{it.hint}</kbd>}
                </button>
              );
            })}
            <ThemeRow />
          </div>
        </>
      )}
    </div>
  );
}

export function TopNav() {
  const screen = useUi((s) => s.screen);
  const sidebarOpen = useUi((s) => s.sidebarOpen);
  const viewing = useUi((s) => s.historySessionId !== null && !s.historyOpen);
  const state = useDisplayState();
  const ttsSpeaking = useUi((s) => s.ttsSpeaking);
  const started = useSession((s) => s.timeline.length > 0);
  const home = screen === "assistant" || screen === "chat";
  const live = state !== "idle";
  const c = STATE_CSS[state];
  return (
    <header className="glass-bar relative z-30 flex h-14 shrink-0 items-center gap-1.5 px-3 md:px-4">
      {!sidebarOpen && (
        <button
          type="button"
          onClick={() => setUi({ sidebarOpen: true })}
          aria-label="Open sidebar"
          data-tip="Open sidebar"
          className="inline-flex h-9 w-9 items-center justify-center rounded-[8px] text-muted transition-colors duration-150 hover:bg-raised hover:text-ink"
        >
          <PanelLeftOpen size={18} aria-hidden />
        </button>
      )}
      {!sidebarOpen && (
        <button
          type="button"
          onClick={() => setUi({ screen: "assistant", historySessionId: null })}
          className="inline-flex h-9 items-center rounded-[8px] px-2 text-[15px] font-semibold tracking-[0.18em] text-ink transition-colors duration-150 hover:bg-raised"
          aria-label="AYRA — home"
        >
          AYRA
        </button>
      )}
      {!home && <h1 className="ml-1 hidden min-w-0 truncate text-[14px] font-medium text-ink sm:block">{SCREEN_TITLES[screen]}</h1>}
      {home && viewing && <h1 className="ml-1 hidden min-w-0 truncate text-[14px] font-medium text-muted sm:block">Past chat</h1>}
      <div
        className={cx(
          "pointer-events-none absolute left-1/2 top-1/2 flex -translate-x-1/2 -translate-y-1/2 items-center gap-2 rounded-full border border-line bg-panel py-1 pl-1 pr-3 shadow-[var(--shadow-card)] transition-[opacity,transform] duration-200 max-sm:hidden",
          live && (started || !home) ? "opacity-100" : "scale-95 opacity-0",
        )}
        aria-hidden={!live}
      >
        <MiniOrb state={state} size={20} />
        <span className="text-[12.5px] font-medium" style={{ color: c.text }}>
          {state === "speaking" && !ttsSpeaking ? "Writing" : STATE_LABEL[state]}
        </span>
      </div>
      <div className="ml-auto flex items-center gap-0.5">
        <span className="mr-1.5 sm:hidden">{live && <MiniOrb state={state} size={20} />}</span>
        <ConnDot />
        {started && home && !viewing && (
          <button
            type="button"
            onClick={() => downloadMarkdown(chatToMarkdown(useSession.getState()), `aria-chat-${new Date().toISOString().slice(0, 10)}.md`)}
            aria-label="Export chat as Markdown"
            data-tip="Export chat"
            className="inline-flex h-9 w-9 items-center justify-center rounded-[8px] text-muted transition-colors duration-150 hover:bg-raised hover:text-ink max-sm:hidden"
          >
            <Share size={17} aria-hidden />
          </button>
        )}
        <NotificationBell />
        <Menu />
      </div>
    </header>
  );
}
