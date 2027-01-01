import { describe, expect, it, vi } from "vitest";
import type { TimelineItem } from "../store/sessionReducer";
import {
  collectNotifications,
  deleteReminder,
  fetchUpcoming,
  freshItems,
  notifyIfHidden,
  requestNotifyPermission,
  snoozeNote,
  webNotificationFor,
  type NotificationItem,
  type NotifyEnv,
} from "./notifications";

function env(over: Partial<{ hidden: boolean; permission: NotifyEnv extends { permission: () => infer P } ? P : never }> = {}) {
  const shown: { title: string; body: string; tag: string }[] = [];
  const request = vi.fn(async () => "granted" as const);
  const e: NotifyEnv = {
    hidden: () => over.hidden ?? true,
    permission: () => over.permission ?? "granted",
    request,
    show: (title, o) => shown.push({ title, body: o.body, tag: o.tag }),
  };
  return { e, shown, request };
}

const reminder: NotificationItem = { key: "proactive:7", kind: "reminder", text: "Reminder: stand up.", ts: "2026-12-14T08:30:00Z", noteId: "n_1" };

function proactive(seq: number, source: "reminder" | "timer" | "watcher", channel: "speak" | "notify" = "speak"): TimelineItem {
  return { kind: "proactive", key: `proactive:${seq}`, watcherId: `n_${seq}`, text: `Reminder: thing ${seq}.`, channel, source, ts: `2026-12-14T08:3${seq}:00Z` } as TimelineItem;
}

describe("collectNotifications", () => {
  it("carries the note id for reminders and timers so they can be snoozed", () => {
    const items = collectNotifications([proactive(1, "reminder"), proactive(2, "timer"), proactive(3, "watcher", "notify")], {});
    const byKind = Object.fromEntries(items.map((i) => [i.kind, i]));
    expect(byKind.reminder.noteId).toBe("n_1");
    expect(byKind.timer.noteId).toBe("n_2");
    expect(byKind.notify.noteId).toBeUndefined();
  });
});

describe("background web notifications", () => {
  it("shows a notification only while the page is hidden and permission is granted", () => {
    const a = env({ hidden: true });
    expect(notifyIfHidden(reminder, a.e)).toBe(true);
    expect(a.shown).toEqual([{ title: "Reminder", body: "stand up.", tag: "n_1" }]);

    const visible = env({ hidden: false });
    expect(notifyIfHidden(reminder, visible.e)).toBe(false);
    expect(visible.shown).toHaveLength(0);
  });

  it("never prompts for permission on its own", () => {
    for (const permission of ["default", "denied", "unsupported"] as const) {
      const a = env({ permission });
      expect(notifyIfHidden(reminder, a.e)).toBe(false);
      expect(a.request).not.toHaveBeenCalled();
      expect(a.shown).toHaveLength(0);
    }
  });

  it("asks for permission only through requestNotifyPermission, and not again once decided", async () => {
    const a = env({ permission: "default" });
    await expect(requestNotifyPermission(a.e)).resolves.toBe("granted");
    expect(a.request).toHaveBeenCalledTimes(1);
    const decided = env({ permission: "denied" });
    await expect(requestNotifyPermission(decided.e)).resolves.toBe("denied");
    expect(decided.request).not.toHaveBeenCalled();
    const none = env({ permission: "unsupported" });
    await expect(requestNotifyPermission(none.e)).resolves.toBe("unsupported");
  });

  it("skips approvals and security notices, and announces each line once", () => {
    expect(webNotificationFor({ ...reminder, kind: "approval" })).toBeNull();
    expect(webNotificationFor({ ...reminder, kind: "security" })).toBeNull();
    expect(webNotificationFor({ ...reminder, kind: "timer", text: "Timer done: eggs." })?.body).toBe("eggs.");
    const seen = new Set(["proactive:7"]);
    expect(freshItems([reminder, { ...reminder, key: "proactive:8" }], seen).map((i) => i.key)).toEqual(["proactive:8"]);
  });

  it("does nothing when the Notification API is missing (Node / old browsers)", async () => {
    // default env reads the real globals: in Node there is no Notification and no document
    expect(notifyIfHidden(reminder)).toBe(false);
    await expect(requestNotifyPermission()).resolves.toBe("unsupported");
  });
});

describe("reminder REST helpers", () => {
  function fakeFetch(status: number, body: unknown) {
    return vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify(body), { status })) as unknown as typeof fetch & ReturnType<typeof vi.fn>;
  }

  it("snoozes for 10 minutes by default", async () => {
    const f = fakeFetch(200, { ok: true, noteId: "n_1", dueAt: "2026-12-14T08:40:00Z" });
    const r = await snoozeNote("n_1", undefined, f);
    expect(r.noteId).toBe("n_1");
    const [url, init] = f.mock.calls[0] as [string, RequestInit];
    expect(url).toMatch(/\/v1\/notes\/n_1\/snooze$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ minutes: 10 });
  });

  it("deletes one occurrence or the whole series", async () => {
    const f = fakeFetch(200, { ok: true, series: true });
    await deleteReminder("n_2", true, f);
    await deleteReminder("n_3", false, f);
    expect((f.mock.calls[0] as [string])[0]).toMatch(/\/v1\/notes\/n_2\?series=true$/);
    expect((f.mock.calls[1] as [string])[0]).toMatch(/\/v1\/notes\/n_3$/);
  });

  it("falls back (null) when the upcoming endpoint is missing, and surfaces other errors", async () => {
    await expect(fetchUpcoming(fakeFetch(404, { detail: "Not Found" }))).resolves.toBeNull();
    await expect(fetchUpcoming(fakeFetch(500, { detail: "boom" }))).rejects.toThrow(/500/);
    const items = await fetchUpcoming(fakeFetch(200, { items: [{ id: "n_1", text: "x", kind: "reminder", dueAt: null, firedAt: null, createdAt: "", repeat: "weekdays at 8:30 am" }] }));
    expect(items?.[0].repeat).toBe("weekdays at 8:30 am");
  });
});
