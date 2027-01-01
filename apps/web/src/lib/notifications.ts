/** Notification centre model (pure, unit-tested), background Web Notifications and reminder REST helpers. */
import type { ApprovalCard as Card, TimelineItem } from "../store/sessionReducer";
import type { Note } from "../contracts/rest";
import { API_BASE } from "./api";

export interface NotificationItem {
  key: string;
  kind: "approval" | "notify" | "reminder" | "timer" | "security";
  text: string;
  ts: string;
  approval?: Card;
  quote?: string;
  /** reminder/timer only: the note that fired (proactive.watcherId) — lets the centre offer Snooze. */
  noteId?: string;
}

/** Proactive notify/reminder/timer messages, security notices and pending approvals, newest first. */
export function collectNotifications(timeline: TimelineItem[], approvals: Record<string, Card>): NotificationItem[] {
  const out: NotificationItem[] = [];
  for (const i of timeline) {
    if (i.kind === "proactive" && (i.channel === "notify" || i.source === "reminder" || i.source === "timer")) {
      const kind = i.source === "reminder" ? "reminder" : i.source === "timer" ? "timer" : "notify";
      out.push({ key: i.key, kind, text: i.text, ts: i.ts, ...(kind !== "notify" && i.watcherId ? { noteId: i.watcherId } : {}) });
    } else if (i.kind === "security") {
      out.push({ key: i.key, kind: "security", text: i.detail, ts: i.ts, quote: i.quote });
    }
  }
  for (const a of Object.values(approvals)) {
    if (a.status === "pending") out.push({ key: `approval:${a.approvalId}`, kind: "approval", text: a.effect, ts: a.ts, approval: a });
  }
  return out.sort((a, b) => b.ts.localeCompare(a.ts));
}

/* ---------------------------------------------------------------- Web Notifications (background tab) */

type Permission = "default" | "granted" | "denied";

/** The slice of the browser the background-notification code touches; injectable so it is testable in Node. */
export interface NotifyEnv {
  hidden: () => boolean;
  permission: () => Permission | "unsupported";
  request: () => Promise<Permission>;
  show: (title: string, options: { body: string; tag: string; silent?: boolean }) => void;
}

export function browserNotifyEnv(): NotifyEnv {
  const N = typeof globalThis !== "undefined" ? (globalThis as { Notification?: typeof Notification }).Notification : undefined;
  return {
    hidden: () => typeof document !== "undefined" && document.hidden === true,
    permission: () => (N ? (N.permission as Permission) : "unsupported"),
    request: async () => (N ? ((await N.requestPermission()) as Permission) : "denied"),
    show: (title, options) => {
      if (!N) return;
      try {
        new N(title, options);
      } catch {
        /* some mobile browsers only allow notifications from a service worker — stay silent */
      }
    },
  };
}

/**
 * Ask the browser for notification permission. Only call this from an explicit user action (a Settings button);
 * nothing in this module asks on page load.
 */
export async function requestNotifyPermission(env: NotifyEnv = browserNotifyEnv()): Promise<Permission | "unsupported"> {
  const p = env.permission();
  if (p === "unsupported" || p === "granted" || p === "denied") return p;
  try {
    return await env.request();
  } catch {
    return "denied";
  }
}

export const NOTIF_TITLE: Record<NotificationItem["kind"], string> = {
  approval: "AYRA needs your confirmation",
  notify: "AYRA",
  reminder: "Reminder",
  timer: "Timer",
  security: "AYRA security notice",
};

/** Which items deserve a system notification: proactive reminders, timers and watcher notices (not approvals). */
export function webNotificationFor(item: NotificationItem): { title: string; body: string; tag: string } | null {
  if (item.kind !== "reminder" && item.kind !== "timer" && item.kind !== "notify") return null;
  const body = item.text.replace(/^(Reminder|Timer done):\s*/i, "").trim() || item.text;
  return { title: NOTIF_TITLE[item.kind], body, tag: item.noteId ?? item.key };
}

/**
 * Raise a system notification for a proactive event that arrives while the tab is hidden. Never prompts: when
 * permission has not been granted it does nothing. Returns true when a notification was shown.
 */
export function notifyIfHidden(item: NotificationItem, env: NotifyEnv = browserNotifyEnv()): boolean {
  if (!env.hidden() || env.permission() !== "granted") return false;
  const n = webNotificationFor(item);
  if (!n) return false;
  env.show(n.title, { body: n.body, tag: n.tag });
  return true;
}

/** Items from `items` whose keys are not in `seen` — used to notify each proactive line exactly once. */
export function freshItems(items: NotificationItem[], seen: Set<string>): NotificationItem[] {
  return items.filter((i) => !seen.has(i.key));
}

/* ---------------------------------------------------------------- reminder REST helpers */

export interface UpcomingNote extends Note {
  seriesId?: string;
  repeat?: string;
}

async function call<T>(method: string, path: string, body?: unknown, fetchImpl: typeof fetch = fetch): Promise<T> {
  const res = await fetchImpl(API_BASE + path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data: unknown = undefined;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : res.statusText;
    const err = new Error(`${res.status} ${detail}`) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }
  return data as T;
}

/** Push a reminder/timer back (default 10 minutes). Works for one that already fired (re-arms a copy). */
export function snoozeNote(id: string, minutes = 10, fetchImpl?: typeof fetch) {
  return call<{ ok: boolean; noteId: string; dueAt: string }>("POST", `/v1/notes/${encodeURIComponent(id)}/snooze`, { minutes }, fetchImpl);
}

/** Delete one occurrence, or (series=true) stop the whole repeating series. */
export function deleteReminder(id: string, series = false, fetchImpl?: typeof fetch) {
  return call<{ ok: boolean; series: boolean }>("DELETE", `/v1/notes/${encodeURIComponent(id)}${series ? "?series=true" : ""}`, undefined, fetchImpl);
}

/** Pending reminders and timers with repeat info; null when the endpoint is not available on this core. */
export async function fetchUpcoming(fetchImpl?: typeof fetch): Promise<UpcomingNote[] | null> {
  try {
    const r = await call<{ items: UpcomingNote[] }>("GET", "/v1/reminders", undefined, fetchImpl);
    return Array.isArray(r?.items) ? r.items : [];
  } catch (e) {
    if ((e as { status?: number }).status === 404) return null;
    throw e;
  }
}
