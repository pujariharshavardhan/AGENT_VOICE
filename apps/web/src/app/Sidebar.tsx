/** Left sidebar: new chat, search, recency-grouped history (rename/delete), agents, settings, user chip. */
import { useEffect, useMemo, useRef, useState } from "react";
import { Bot, MoreHorizontal, PanelLeftClose, Pencil, Search, Settings, ShieldCheck, SquarePen, Trash2, MonitorSpeaker } from "lucide-react";
import type { SessionSummary } from "../contracts/rest";
import { api } from "../lib/api";
import { groupByRecency } from "../lib/history";
import { useMediaQuery } from "../lib/hooks";
import { openSettings, setUi, useUi } from "../store/ui";
import { useSession } from "../store/session";
import { newChat } from "./TopNav";
import { cx } from "../components/ui";

type Row = SessionSummary & { title?: string };

function titleOf(s: Row): string {
  return (s.title || s.preview || "New chat").replace(/\s+/g, " ").trim();
}

function SessionRow({ s, active, onRenamed, onDeleted }: { s: Row; active: boolean; onRenamed: (t: string) => void; onDeleted: () => void }) {
  const [menu, setMenu] = useState(false);
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [draft, setDraft] = useState(titleOf(s));
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!menu) return;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && (setMenu(false), setConfirm(false));
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [menu]);

  if (editing)
    return (
      <form
        className="px-1.5"
        onSubmit={async (e) => {
          e.preventDefault();
          const t = draft.trim();
          setEditing(false);
          if (!t || t === titleOf(s)) return;
          onRenamed(t);
          await api.patchSession(s.id, t).catch(() => undefined);
        }}
      >
        <input
          autoFocus
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={(e) => e.currentTarget.form?.requestSubmit()}
          onKeyDown={(e) => e.key === "Escape" && setEditing(false)}
          aria-label="Chat title"
          className="h-9 w-full rounded-[8px] border border-focus bg-bg px-2 text-[14px] text-ink focus:outline-none"
        />
      </form>
    );

  return (
    <div ref={ref} className="group/row relative">
      <button
        type="button"
        onClick={() => {
          // open the chat in the main column (the live session clears the past-chat view)
          const live = s.id === useSession.getState().sessionId;
          setUi({ screen: "assistant", historyOpen: false, historySessionId: live ? null : s.id });
          if (window.matchMedia("(max-width: 1023px)").matches) setUi({ sidebarOpen: false });
        }}
        aria-current={active ? "page" : undefined}
        className={cx(
          "flex h-9 w-full items-center rounded-[8px] pl-2.5 pr-8 text-left text-[14px] transition-colors duration-150",
          active ? "bg-raised font-medium text-ink" : "text-ink/85 hover:bg-raised/70 hover:text-ink",
        )}
        title={titleOf(s)}
      >
        <span className="truncate">{titleOf(s)}</span>
      </button>
      <button
        type="button"
        aria-label={`Options for ${titleOf(s)}`}
        aria-expanded={menu}
        onClick={() => setMenu((m) => !m)}
        className={cx(
          "absolute right-1 top-1/2 inline-flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-[6px] text-muted transition-opacity duration-150 hover:bg-bg hover:text-ink focus:opacity-100",
          menu || active ? "opacity-100" : "opacity-0 group-hover/row:opacity-100",
        )}
      >
        <MoreHorizontal size={15} aria-hidden />
      </button>
      {menu && (
        <div role="menu" className="pop-enter absolute right-0 top-9 z-30 w-44 rounded-[10px] border border-line bg-panel p-1 shadow-pop">
          {!confirm ? (
            <>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setMenu(false);
                  setDraft(titleOf(s));
                  setEditing(true);
                }}
                className="flex h-9 w-full items-center gap-2 rounded-[8px] px-2.5 text-[13px] text-ink hover:bg-raised"
              >
                <Pencil size={14} aria-hidden /> Rename
              </button>
              <button type="button" role="menuitem" onClick={() => setConfirm(true)} className="flex h-9 w-full items-center gap-2 rounded-[8px] px-2.5 text-[13px] text-danger hover:bg-raised">
                <Trash2 size={14} aria-hidden /> Delete
              </button>
            </>
          ) : (
            <div className="p-1.5">
              <p className="mb-2 text-[12px] text-muted">Delete this chat?</p>
              <div className="flex gap-1.5">
                <button
                  type="button"
                  onClick={async () => {
                    setMenu(false);
                    onDeleted();
                    await api.deleteSession(s.id).catch(() => undefined);
                  }}
                  className="h-8 flex-1 rounded-[8px] bg-danger text-[12px] font-medium text-white"
                >
                  Delete
                </button>
                <button type="button" onClick={() => setConfirm(false)} className="h-8 flex-1 rounded-[8px] border border-line text-[12px] text-ink">
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function Sidebar() {
  const open = useUi((s) => s.sidebarOpen);
  const user = useUi((s) => s.user);
  const screen = useUi((s) => s.screen);
  const live = useSession((s) => s.sessionId);
  const viewing = useUi((s) => s.historySessionId);
  const current = viewing ?? live;
  const turns = useSession((s) => s.turnOrder.length);
  const approvals = useSession((s) => Object.values(s.approvals).filter((a) => a.status === "pending").length);
  const desktop = useMediaQuery("(min-width: 1024px)");
  const [sessions, setSessions] = useState<Row[] | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [q, setQ] = useState("");

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .sessions()
        .then((s) => {
          if (!alive) return;
          setSessions(s as Row[]);
          setUnavailable(false);
        })
        .catch(() => alive && setUnavailable(true));
    void load();
    const id = setInterval(load, 30_000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [live, turns > 0]);

  const groups = useMemo(() => {
    const list = (sessions ?? []).filter((s) => s.turns > 0 || s.id === live);
    const ql = q.trim().toLowerCase();
    const filtered = ql ? list.filter((s) => titleOf(s).toLowerCase().includes(ql)) : list;
    return groupByRecency(filtered, (s) => s.lastActiveAt || s.createdAt);
  }, [sessions, q, live]);

  const closeIfMobile = () => !desktop && setUi({ sidebarOpen: false });
  // crossing into phone/tablet width turns the docked sidebar into a closed drawer
  const wasDesktop = useRef(desktop);
  useEffect(() => {
    if (wasDesktop.current && !desktop) setUi({ sidebarOpen: false });
    wasDesktop.current = desktop;
  }, [desktop]);
  if (!open) return null;

  const nav = (
    <nav
      aria-label="Chats"
      className={cx(
        "flex h-full w-[264px] shrink-0 flex-col border-r border-line bg-sheet-side",
        !desktop && "drawer-enter fixed inset-y-0 left-0 z-50 shadow-pop",
      )}
    >
      <div className="flex h-14 items-center justify-between px-3">
        <button type="button" onClick={() => setUi({ screen: "assistant", historySessionId: null })} className="inline-flex h-9 items-center rounded-[8px] px-2 text-[15px] font-semibold tracking-[0.18em] text-ink transition-colors duration-150 hover:bg-raised">
          AYRA
        </button>
        <button
          type="button"
          onClick={() => setUi({ sidebarOpen: false })}
          aria-label="Close sidebar"
          data-tip="Close sidebar"
          className="inline-flex h-9 w-9 items-center justify-center rounded-[8px] text-muted hover:bg-raised hover:text-ink"
        >
          <PanelLeftClose size={18} aria-hidden />
        </button>
      </div>
      <div className="space-y-0.5 px-2">
        <button
          type="button"
          onClick={() => {
            newChat();
            closeIfMobile();
          }}
          className="group/new flex h-9 w-full items-center gap-2.5 rounded-[8px] px-2.5 text-[14px] font-medium text-ink transition-colors duration-150 hover:bg-raised"
        >
          <SquarePen size={16} aria-hidden /> New chat
          <kbd className="ml-auto font-sans text-[11px] text-dim opacity-0 transition-opacity duration-150 group-hover/new:opacity-100 max-lg:hidden">Ctrl ⇧ N</kbd>
        </button>
        {(
          [
            ["agents", "Agents", Bot, 0],
            ["approvals", "Approvals", ShieldCheck, approvals],
            ["core", "Ambient display", MonitorSpeaker, 0],
          ] as const
        ).map(([id, label, Icon, badge]) => (
          <button
            key={id}
            type="button"
            onClick={() => {
              setUi({ screen: id });
              closeIfMobile();
            }}
            aria-current={screen === id ? "page" : undefined}
            className={cx("flex h-9 w-full items-center gap-2.5 rounded-[8px] px-2.5 text-[14px] text-ink transition-colors duration-150 hover:bg-raised", screen === id && "bg-raised font-medium")}
          >
            <Icon size={16} className={screen === id ? "text-ink" : "text-muted"} aria-hidden /> {label}
            {badge > 0 && <span className="tnum ml-auto rounded-full bg-ink px-1.5 text-[11px] font-semibold leading-[18px] text-bg">{badge}</span>}
          </button>
        ))}
      </div>
      <label className="relative mx-2 mb-1 mt-3 block">
        <span className="sr-only">Search chats</span>
        <Search size={14} className="pointer-events-none absolute left-2.5 top-[11px] text-muted" aria-hidden />
        <input
          type="search"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search chats"
          className="h-9 w-full rounded-[8px] border border-line bg-bg pl-8 pr-2 text-[13px] text-ink placeholder:text-muted transition-colors duration-150 focus:border-focus focus:outline-none"
        />
      </label>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {!sessions && !unavailable && (
          <div className="mt-4 space-y-2.5 px-2.5" aria-hidden>
            {[70, 55, 80, 45, 62].map((w, i) => (
              <div key={i} className="shimmer h-3.5 rounded-full" style={{ width: `${w}%` }} />
            ))}
          </div>
        )}
        {unavailable && <p className="px-2.5 py-3 text-[13px] text-muted">History isn’t available right now.</p>}
        {sessions && groups.length === 0 && !unavailable && <p className="px-2.5 py-3 text-[13px] text-muted">{q ? "No chats match." : "Your chats will appear here."}</p>}
        {groups.map((g) => (
          <section key={g.group} className="mt-3">
            <h3 className="px-2.5 pb-1 text-[12px] font-medium text-muted">{g.group}</h3>
            {g.items.map((s) => (
              <SessionRow
                key={s.id}
                s={s}
                active={s.id === current}
                onRenamed={(t) => setSessions((l) => (l ?? []).map((x) => (x.id === s.id ? { ...x, title: t } : x)))}
                onDeleted={() => {
                  setSessions((l) => (l ?? []).filter((x) => x.id !== s.id));
                  if (s.id === live) newChat();
                  else if (s.id === viewing) setUi({ historySessionId: null });
                }}
              />
            ))}
          </section>
        ))}
      </div>
      <div className="border-t border-line p-2">
        <button
          type="button"
          onClick={() => {
            openSettings();
            closeIfMobile();
          }}
          className="flex h-12 w-full items-center gap-2.5 rounded-[10px] px-2 text-left transition-colors duration-150 hover:bg-raised"
        >
          <span aria-hidden className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-ink text-[13px] font-semibold text-bg">
            {(user?.name ?? "?").slice(0, 1).toUpperCase()}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[14px] font-medium text-ink">{user?.name ?? "Not connected"}</span>
            <span className="block text-[12px] text-muted">Settings</span>
          </span>
          <Settings size={16} className="text-muted" aria-hidden />
        </button>
      </div>
    </nav>
  );

  if (desktop) return nav;
  return (
    <>
      <div className="scrim fixed inset-0 z-40" onClick={() => setUi({ sidebarOpen: false })} aria-hidden />
      {nav}
    </>
  );
}
