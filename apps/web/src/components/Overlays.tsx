/**
 * App-level overlays: command palette (⌘/Ctrl+K), "What can I say?" help sheet,
 * conversation history drawer, notification centre.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import {
  Bell,
  CornerDownLeft,
  History,
  MessageCircleQuestion,
  Search,
  ShieldAlert,
  ShieldCheck,
  AlarmClock,
  Timer,
} from "lucide-react";
import { filterCommands, type Command } from "../lib/palette";
import { EXAMPLES } from "../lib/examples";
import { api, DEV_EVENT_TYPES } from "../lib/api";
import { voice } from "../lib/voice";
import { fmtDateTime, fmtMs, fmtTime } from "../lib/format";
import { HELP_SEEN_KEY, openSettings, setThemePref, setUi, useUi, writeFlag, type Screen } from "../store/ui";
import { useSession } from "../store/session";
import type { ApprovalCard as Card } from "../store/sessionReducer";
import { collectNotifications, freshItems, notifyIfHidden, snoozeNote } from "../lib/notifications";
import type { PastTurn, SessionSummary } from "../contracts/rest";
import { Drawer, useDialogFocus } from "./Drawer";
import { Button, Empty, ErrorNote, cx } from "./ui";
import { BRIEF_UTTERANCE } from "./BriefCard";
import { newChat } from "../app/TopNav";

const SCREEN_LABELS: [Screen, string, string[]][] = [
  ["assistant", "Assistant", ["home", "chat", "ask"]],
  ["core", "Ambient display", ["core", "orb", "room"]],
  ["approvals", "Approvals", ["confirm", "pending", "mobile"]],
  ["deck", "Command Deck", ["tasks", "latency", "tools"]],
  ["memory", "Memory & Knowledge", ["facts", "graph", "corpora", "upload"]],
  ["skills", "Skills & Automations", ["tools", "watchers", "audit"]],
];

function say(text: string) {
  setUi({ screen: "assistant" });
  void voice.submitText(text, "text");
}

function useCommands(open: boolean): Command[] {
  const theme = useUi((s) => s.theme);
  const muted = useUi((s) => s.muted);
  const handsFree = useUi((s) => s.handsFree);
  const devView = useUi((s) => s.devView);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  useEffect(() => {
    if (!open) return;
    api
      .ambient()
      .then((a) => setSuggestions(a.suggestions ?? []))
      .catch(() => undefined);
  }, [open]);

  return useMemo(() => {
    const cmds: Command[] = [
      ...SCREEN_LABELS.map(([id, label, kw]) => ({
        id: `go:${id}`,
        title: `Go to ${label}`,
        group: "Navigate",
        keywords: kw,
        run: () => setUi({ screen: id }),
      })),
      { id: "settings", title: "Settings", group: "Navigate", keywords: ["preferences", "voice", "theme", "keys", "account"], run: () => openSettings() },
      { id: "keys", title: "Settings: Your AI key", group: "Navigate", keywords: ["api", "provider", "openai", "anthropic"], run: () => openSettings("keys") },
      { id: "new", title: "New chat", group: "Navigate", keywords: ["fresh", "session", "clear", "reset"], run: () => newChat() },
      { id: "brief", title: "Start the morning brief", group: "Ask AYRA", keywords: ["brief", "today"], run: () => say(BRIEF_UTTERANCE) },
      ...[...new Set([...suggestions, ...EXAMPLES.slice(0, 3).flatMap((g) => g.items), ...EXAMPLES.slice(3).flatMap((g) => g.items.slice(0, 1))])]
        .filter((u) => u !== BRIEF_UTTERANCE)
        .map((u) => ({ id: `say:${u}`, title: u, group: "Ask AYRA", keywords: ["say", "ask"], run: () => say(u) })),
      {
        id: "theme",
        title: theme === "dark" ? "Switch to light theme" : "Switch to dark theme",
        group: "Preferences",
        keywords: ["theme", "appearance", "dark", "light"],
        run: () => setThemePref(theme === "dark" ? "light" : "dark"),
      },
      { id: "mute", title: muted ? "Unmute microphone" : "Mute microphone", group: "Preferences", keywords: ["mic", "privacy"], run: () => voice.setMuted(!muted) },
      {
        id: "handsfree",
        title: handsFree ? "Turn hands-free off" : "Turn hands-free on",
        group: "Preferences",
        keywords: ["wake", "listen", "continuous"],
        run: () => void voice.setHandsFree(!handsFree),
      },
      {
        id: "dev",
        title: devView ? "Turn developer view off" : "Turn developer view on",
        group: "Preferences",
        keywords: ["telemetry", "debug", "engineering", "tools"],
        run: () => setUi({ devView: !devView }),
      },
      { id: "stop", title: "Stop speaking", group: "Preferences", keywords: ["quiet", "interrupt", "silence"], run: () => voice.stopSpeaking() },
      { id: "help", title: "What can I say?", group: "Help", keywords: ["help", "examples", "commands"], run: () => setUi({ helpOpen: true }) },
      { id: "history", title: "Open conversation history", group: "Help", keywords: ["past", "sessions", "previous"], run: () => setUi({ historyOpen: true }) },
      { id: "notifications", title: "Open notifications", group: "Help", keywords: ["bell", "alerts", "inbox"], run: () => setUi({ notificationsOpen: true }) },
      { id: "audit", title: "Open privacy & audit log", group: "Help", keywords: ["privacy", "hash"], run: () => setUi({ screen: "skills", skillsTab: "audit" }) },
      ...DEV_EVENT_TYPES.map((t) => ({
        id: `dev:${t}`,
        title: `Simulate ${t} (dev)`,
        group: "Developer",
        keywords: ["simulate", "dev", "event", "watcher"],
        run: () => void api.devEvent(t).catch(() => undefined),
      })),
    ];
    return cmds;
  }, [suggestions, theme, muted, handsFree, devView]);
}

export function CommandPalette() {
  const open = useUi((s) => s.paletteOpen);
  const close = () => setUi({ paletteOpen: false });
  const ref = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const commands = useCommands(open);
  const results = filterCommands(commands, q);
  useDialogFocus(open, ref, close);

  useEffect(() => {
    if (open) {
      setQ("");
      setActive(0);
    }
  }, [open]);
  useEffect(() => setActive(0), [q]);
  useEffect(() => {
    listRef.current?.querySelector(`[data-idx="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open) return null;
  const run = (c: Command | undefined) => {
    if (!c) return;
    close();
    // let focus restore before running (e.g. navigation)
    setTimeout(c.run, 0);
  };
  let lastGroup = "";
  return (
    <div className="fixed inset-0 z-[60] flex items-start justify-center px-4 pt-[12vh]">
      <div className="scrim absolute inset-0" onClick={close} aria-hidden />
      <div ref={ref} role="dialog" aria-modal="true" aria-label="Command palette" className="pop-enter relative w-full max-w-[620px] overflow-hidden rounded-[16px] border border-line bg-panel shadow-pop">
        <div className="flex items-center gap-3 border-b border-line px-4">
          <Search size={16} className="shrink-0 text-muted" aria-hidden />
          <input
            data-autofocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setActive((a) => Math.min(results.length - 1, a + 1));
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                setActive((a) => Math.max(0, a - 1));
              } else if (e.key === "Home") setActive(0);
              else if (e.key === "End") setActive(results.length - 1);
              else if (e.key === "Enter") {
                e.preventDefault();
                if (results[active]) run(results[active]);
                else if (q.trim()) {
                  close();
                  say(q.trim());
                }
              }
            }}
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-list"
            aria-activedescendant={results[active] ? `cmd-${active}` : undefined}
            aria-autocomplete="list"
            placeholder="Type a command, a screen, or something to ask AYRA…"
            className="h-14 min-w-0 flex-1 bg-transparent text-transcript text-ink placeholder:text-muted focus:outline-none"
          />
          <kbd className="hidden rounded border border-line px-1.5 font-mono text-[11px] text-muted sm:inline">Esc</kbd>
        </div>
        <ul ref={listRef} id="palette-list" role="listbox" aria-label="Commands" className="scroll-thin max-h-[52vh] overflow-y-auto py-2">
          {results.map((c, i) => {
            const header = c.group !== lastGroup ? c.group : null;
            lastGroup = c.group;
            return (
              <li key={c.id} role="presentation">
                {header && <p className="px-4 pb-1 pt-3 text-[12px] font-medium text-muted">{header}</p>}
                <div
                  id={`cmd-${i}`}
                  data-idx={i}
                  role="option"
                  aria-selected={i === active}
                  onMouseMove={() => setActive(i)}
                  onClick={() => run(c)}
                  className={cx(
                    "mx-2 flex min-h-10 cursor-pointer items-center gap-3 rounded-control px-3 py-2 text-body",
                    i === active ? "bg-raised text-ink" : "text-ink/90",
                  )}
                >
                  <span className="min-w-0 flex-1 truncate">{c.title}</span>
                  {i === active && <CornerDownLeft size={14} className="shrink-0 text-muted" aria-hidden />}
                </div>
              </li>
            );
          })}
          {results.length === 0 && (
            <li className="px-4 py-6 text-center text-body text-muted">
              No command matches. Press <kbd className="font-mono">Enter</kbd> to ask AYRA “{q}”.
            </li>
          )}
        </ul>
        <p className="border-t border-line px-4 py-2 text-[11px] text-muted">↑↓ to move · Enter to run · Esc to close</p>
      </div>
    </div>
  );
}

export function HelpSheet() {
  const open = useUi((s) => s.helpOpen);
  const close = () => {
    writeFlag(HELP_SEEN_KEY, "1");
    setUi({ helpOpen: false });
  };
  return (
    <Drawer
      open={open}
      onClose={close}
      title={
        <span className="inline-flex items-center gap-2">
          <MessageCircleQuestion size={18} className="text-accent" aria-hidden /> What can I say?
        </span>
      }
    >
      <p className="mb-4 text-body text-muted">
        Hold <kbd className="rounded border border-line px-1 font-mono text-[12px]">Space</kbd> (or the mic) and speak, or type. Press{" "}
        <kbd className="rounded border border-line px-1 font-mono text-[12px]">Ctrl/⌘ K</kbd> for commands. Tap an example to send it.
      </p>
      <div className="space-y-5">
        {EXAMPLES.map((g) => (
          <section key={g.group}>
            <h3 className="label-caps">{g.group}</h3>
            <p className="mb-2 text-caption text-muted">{g.blurb}</p>
            <ul className="flex flex-col gap-1.5">
              {g.items.map((u) => (
                <li key={u}>
                  <button
                    type="button"
                    onClick={() => {
                      close();
                      say(u);
                    }}
                    className="w-full rounded-control border border-line bg-raised px-3 py-2 text-left text-body text-ink hover:border-focus"
                  >
                    “{u}”
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
      <div className="mt-6 flex justify-end">
        <Button variant="primary" onClick={close}>
          Got it
        </Button>
      </div>
    </Drawer>
  );
}

export function HistoryDrawer() {
  const open = useUi((s) => s.historyOpen);
  const want = useUi((s) => s.historySessionId);
  const current = useSession((s) => s.sessionId);
  const devView = useUi((s) => s.devView);
  const [sessions, setSessions] = useState<SessionSummary[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [turns, setTurns] = useState<Record<string, PastTurn[]>>({});
  const [q, setQ] = useState("");

  useEffect(() => {
    if (!open) return;
    setErr(null);
    api
      .sessions()
      .then((s) => {
        const sorted = [...s].sort((a, b) => (b.lastActiveAt ?? "").localeCompare(a.lastActiveAt ?? ""));
        setSessions(sorted);
        setSelected((cur) => want ?? cur ?? sorted.find((x) => x.turns > 0)?.id ?? sorted[0]?.id ?? null);
      })
      .catch((e: Error) => setErr(e.message));
  }, [open, want]);

  useEffect(() => {
    if (!open || !selected || turns[selected]) return;
    api
      .sessionTurns(selected)
      .then((t) => setTurns((m) => ({ ...m, [selected]: t })))
      .catch((e: Error) => setErr(e.message));
  }, [open, selected, turns]);

  const query = q.trim().toLowerCase();
  // search over every turn loaded so far, across sessions
  const hits = query
    ? Object.entries(turns).flatMap(([sid, list]) =>
        list.filter((t) => `${t.text} ${t.reply}`.toLowerCase().includes(query)).map((t) => ({ sid, t })),
      )
    : (turns[selected ?? ""] ?? []).map((t) => ({ sid: selected!, t }));

  return (
    <Drawer
      open={open}
      onClose={() => setUi({ historyOpen: false })}
      width="max-w-[820px]"
      title={
        <span className="inline-flex items-center gap-2">
          <History size={18} className="text-muted" aria-hidden /> Conversation history
        </span>
      }
    >
      {err && <ErrorNote>History unavailable: {err}</ErrorNote>}
      <div className="grid gap-4 md:grid-cols-[240px_minmax(0,1fr)]">
        <nav aria-label="Sessions">
          {!sessions && !err && <Empty>Loading…</Empty>}
          {sessions && sessions.length === 0 && <Empty>No past sessions.</Empty>}
          <ul className="scroll-thin flex gap-1 overflow-x-auto md:max-h-[70vh] md:flex-col md:overflow-y-auto">
            {sessions?.map((s) => (
              <li key={s.id} className="shrink-0">
                <button
                  type="button"
                  aria-current={selected === s.id}
                  onClick={() => setSelected(s.id)}
                  className={cx(
                    "w-56 rounded-control border px-3 py-2 text-left md:w-full",
                    selected === s.id ? "border-line bg-raised" : "border-transparent hover:bg-raised",
                  )}
                >
                  <span className="block truncate text-body text-ink">{s.preview || "(no turns)"}</span>
                  <span className="block text-[11px] text-muted">
                    {fmtDateTime(s.lastActiveAt || s.createdAt)} · {s.turns} message{s.turns === 1 ? "" : "s"}
                    {s.id === current && " · current"}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </nav>
        <div className="min-w-0">
          <label className="relative mb-3 block">
            <span className="sr-only">Search loaded turns</span>
            <Search size={15} className="pointer-events-none absolute left-3 top-3 text-muted" aria-hidden />
            <input
              type="search"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={`Search ${Object.values(turns).reduce((a, l) => a + l.length, 0)} loaded turns…`}
              className="h-10 w-full rounded-control border border-line bg-bg pl-9 pr-3 text-body text-ink placeholder:text-muted focus:border-focus"
            />
          </label>
          {query && <p className="mb-2 text-caption text-muted">{hits.length} match{hits.length === 1 ? "" : "es"} across loaded sessions (open more sessions to search them)</p>}
          <ol className="space-y-4">
            {hits.map(({ sid, t }) => (
              <li key={`${sid}-${t.id}`} className="rounded-card border border-line p-3">
                <p className="text-body text-ink">
                  <span className="text-muted">You · </span>
                  {t.text}
                </p>
                {t.reply && (
                  <p className="mt-1.5 whitespace-pre-wrap text-body text-ink/90">
                    <span className="font-semibold text-ink">AYRA · </span>
                    {t.reply}
                  </p>
                )}
                <p className="mt-1.5 flex flex-wrap gap-x-2 text-[11px] text-muted">
                  <span>{fmtDateTime(t.createdAt)}</span>
                  {devView && t.tier && <span>· {t.tier}</span>}
                  {devView && t.firstAudioMs != null && <span>· first audio {fmtMs(t.firstAudioMs)}</span>}
                  {devView && t.interrupted && <span>· stopped early</span>}
                  {t.ok === false && <span className="text-danger">· failed</span>}
                </p>
              </li>
            ))}
            {!query && selected && turns[selected]?.length === 0 && <Empty>No turns in this session.</Empty>}
          </ol>
          <p className="mt-4 text-[11px] text-muted">History is read-only.</p>
        </div>
      </div>
    </Drawer>
  );
}

/* ---------- notification centre ---------- */

export function useNotifications() {
  const timeline = useSession((s) => s.timeline);
  const approvals = useSession((s) => s.approvals);
  const seen = useUi((s) => s.seenNotifications);
  const items = useMemo(() => collectNotifications(timeline, approvals), [timeline, approvals]);
  const unread = items.filter((i) => !seen.includes(i.key)).length;
  return { items, unread };
}

/** Raise a system notification for each new proactive line that arrives while the tab is hidden (permission is
 *  only ever requested from Settings, never here). Lines present at first mount are not re-announced, and the
 *  bell may be mounted more than once, so the "already announced" set is shared at module level. */
const announced = new Set<string>();
let announcedSeeded = false;
function useBackgroundNotify(items: ReturnType<typeof collectNotifications>) {
  useEffect(() => {
    if (!announcedSeeded) {
      announcedSeeded = true;
      for (const i of items) announced.add(i.key);
      return;
    }
    for (const i of freshItems(items, announced)) {
      announced.add(i.key);
      notifyIfHidden(i);
    }
  }, [items]);
}

function SnoozeQuick({ noteId }: { noteId: string }) {
  const [state, setState] = useState<"idle" | "busy" | "done" | "error">("idle");
  const [msg, setMsg] = useState<string | null>(null);
  const snooze = async () => {
    setState("busy");
    setMsg(null);
    try {
      const r = await snoozeNote(noteId, 10);
      setState("done");
      setMsg(`Snoozed until ${fmtTime(r.dueAt)}`);
    } catch (e) {
      setState("error");
      setMsg((e as Error).message);
    }
  };
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <Button size="sm" variant="ghost" disabled={state === "busy" || state === "done"} onClick={() => void snooze()}>
        Snooze 10m
      </Button>
      {msg && <span className={cx("text-[11px]", state === "error" ? "text-danger" : "text-muted")}>{msg}</span>}
    </div>
  );
}

function ApprovalQuick({ a }: { a: Card }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const decide = async (d: "approve" | "reject") => {
    setBusy(true);
    setErr(null);
    try {
      await api.decide(a.approvalId, d);
    } catch (e) {
      setErr((e as Error).message);
      setBusy(false);
    }
  };
  return (
    <div className="mt-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="primary" disabled={busy} onClick={() => void decide("approve")}>
          Approve
        </Button>
        <Button size="sm" variant="danger" disabled={busy} onClick={() => void decide("reject")}>
          Reject
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            setUi({ screen: "assistant", notificationsOpen: false });
            setTimeout(() => document.getElementById(`approval-${a.approvalId}`)?.scrollIntoView({ block: "center", behavior: "smooth" }), 80);
          }}
        >
          View card
        </Button>
      </div>
      {a.uiOnly && <p className="mt-1 text-[11px] text-attention">Tier 3 — tap required; a spoken “yes” won’t approve this.</p>}
      {err && <p className="mt-1 text-[11px] text-danger">{err}</p>}
    </div>
  );
}

const NOTIF_ICON = { approval: ShieldCheck, notify: Bell, reminder: AlarmClock, timer: Timer, security: ShieldAlert } as const;
const NOTIF_LABEL = { approval: "Needs your confirmation", notify: "Watcher", reminder: "Reminder", timer: "Timer", security: "Security" } as const;

export function NotificationBell() {
  const open = useUi((s) => s.notificationsOpen);
  const { items, unread } = useNotifications();
  useBackgroundNotify(items);
  const panel = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const close = () => setUi({ notificationsOpen: false });
  useDialogFocus(open, panel, close);

  useEffect(() => {
    if (!open) return;
    // opening the centre marks everything currently listed as seen
    setUi({ seenNotifications: [...new Set([...useUi.getState().seenNotifications, ...items.map((i) => i.key)])] });
    const onDown = (e: MouseEvent) => {
      if (!panel.current?.contains(e.target as Node) && !btn.current?.contains(e.target as Node)) close();
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open, items]);

  return (
    <div className="relative">
      <button
        ref={btn}
        type="button"
        aria-label={`Notifications${unread ? `, ${unread} unread` : ""}`}
        aria-expanded={open}
        onClick={() => setUi({ notificationsOpen: !open })}
        data-tip="Notifications"
        className="relative inline-flex h-9 w-9 items-center justify-center rounded-[8px] text-muted transition-colors duration-150 hover:bg-raised hover:text-ink"
      >
        <Bell size={18} aria-hidden />
        {unread > 0 && (
          <span className="tnum absolute -right-0.5 -top-0.5 min-w-[18px] rounded-full bg-attention px-1 text-center text-[10px] font-semibold leading-[18px] text-white ring-2 ring-bg">
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>
      {open && (
        <div
          ref={panel}
          role="dialog"
          aria-label="Notifications"
          className="pop-enter fixed inset-x-2 top-14 z-50 max-h-[70vh] origin-top-right overflow-hidden rounded-[14px] border border-line bg-panel shadow-pop sm:absolute sm:inset-x-auto sm:right-0 sm:top-11 sm:w-[380px]"
        >
          <header className="flex items-center justify-between px-4 pb-2 pt-3.5">
            <h2 className="text-[14px] font-semibold text-ink">Notifications</h2>
            {items.length > 0 && <span className="tnum text-[12px] text-muted">{items.length}</span>}
          </header>
          <ul className="scroll-thin max-h-[calc(70vh-50px)] divide-y divide-line overflow-y-auto border-t border-line">
            {items.length === 0 && (
              <li className="flex flex-col items-center gap-2 px-4 py-10 text-center">
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-full bg-raised text-muted">
                  <Bell size={18} aria-hidden />
                </span>
                <span className="text-[14px] font-medium text-ink">You're all caught up</span>
                <span className="text-[13px] text-muted">Reminders, timers and confirmations show up here.</span>
              </li>
            )}
            {items.map((n) => {
              const Icon = NOTIF_ICON[n.kind];
              return (
                <li key={n.key} className="flex gap-3 px-4 py-3">
                  <Icon
                    size={16}
                    aria-hidden
                    className={cx("mt-0.5 shrink-0", n.kind === "security" ? "text-danger" : n.kind === "approval" ? "text-attention" : "text-accent")}
                  />
                  <div className="min-w-0 flex-1">
                    <p className="flex flex-wrap items-center gap-2 text-[12px] text-muted">
                      {NOTIF_LABEL[n.kind]} · {fmtTime(n.ts)}
                    </p>
                    <p className="mt-0.5 text-[14px] leading-[21px] text-ink">{n.text}</p>
                    {n.quote && <p className="mt-1 truncate font-mono text-[11px] text-muted">“{n.quote}”</p>}
                    {n.approval && <ApprovalQuick a={n.approval} />}
                    {(n.kind === "reminder" || n.kind === "timer") && n.noteId && <SnoozeQuick noteId={n.noteId} />}
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}

export function HistoryButton() {
  return (
    <button
      type="button"
      aria-label="Conversation history"
      onClick={() => setUi({ historyOpen: true })}
      className="inline-flex h-10 w-10 items-center justify-center rounded-control text-muted hover:bg-raised hover:text-ink"
    >
      <History size={18} aria-hidden />
    </button>
  );
}

export function PaletteButton() {
  return (
    <button
      type="button"
      onClick={() => setUi({ paletteOpen: true })}
      className="hidden h-9 items-center gap-2 rounded-control border border-line px-2.5 text-caption text-muted hover:border-focus hover:text-ink md:inline-flex"
      aria-label="Open command palette"
    >
      <Search size={14} aria-hidden /> Commands <kbd className="font-mono text-[11px]">Ctrl K</kbd>
    </button>
  );
}

