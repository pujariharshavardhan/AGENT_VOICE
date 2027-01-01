import { describe, expect, it } from "vitest";
import {
  MAX_RECONNECTS,
  RECONNECT_WINDOW_MS,
  applySinkId,
  linkLabel,
  liveSocketUrl,
  newLinkTracker,
  reduceLinkEvent,
  supportsSinkId,
} from "./liveResume";

describe("reduceLinkEvent", () => {
  it("goes live on ready", () => {
    const r = reduceLinkEvent(newLinkTracker(), { t: "ready" }, 0);
    expect(r.tracker.state).toBe("live");
    expect(r.action.kind).toBe("none");
  });

  it("treats resumed as seamless: live, no reconnect, nothing shown", () => {
    const live = reduceLinkEvent(newLinkTracker(), { t: "ready" }, 0).tracker;
    const r = reduceLinkEvent(live, { t: "resumed" }, 10);
    expect(r.action).toEqual({ kind: "resumed" });
    expect(r.tracker.state).toBe("live");
    expect(r.tracker.reconnects).toEqual([]);
    expect(linkLabel(r.tracker.state)).toBeNull();
  });

  it("reconnects with resume on the fallback path and shows the reconnecting label", () => {
    const r = reduceLinkEvent(newLinkTracker(), { t: "reconnect" }, 1000);
    expect(r.action).toEqual({ kind: "reconnect", resume: true });
    expect(r.tracker.state).toBe("reconnecting");
    expect(linkLabel(r.tracker.state)).toBe("Reconnecting voice…");
    const back = reduceLinkEvent(r.tracker, { t: "ready" }, 2000);
    expect(linkLabel(back.tracker.state)).toBeNull();
  });

  it("gives up after too many reconnects in the window, but forgets old ones", () => {
    let t = newLinkTracker();
    for (let i = 0; i < MAX_RECONNECTS; i++) {
      const r = reduceLinkEvent(t, { t: "reconnect" }, i * 100);
      expect(r.action.kind).toBe("reconnect");
      t = r.tracker;
    }
    const over = reduceLinkEvent(t, { t: "reconnect" }, 500);
    expect(over.action.kind).toBe("give_up");
    expect(over.tracker.state).toBe("lost");
    const later = reduceLinkEvent(t, { t: "reconnect" }, RECONNECT_WINDOW_MS + 1000);
    expect(later.action.kind).toBe("reconnect");
  });

  it("ignores unrelated events without changing the tracker", () => {
    const t = newLinkTracker();
    const r = reduceLinkEvent(t, { t: "out" }, 0);
    expect(r.tracker).toBe(t);
    expect(r.action.kind).toBe("none");
  });

  it("does not mutate its input", () => {
    const t = newLinkTracker();
    reduceLinkEvent(t, { t: "reconnect" }, 0);
    expect(t).toEqual(newLinkTracker());
  });
});

describe("liveSocketUrl", () => {
  it("builds the plain and the resume URL, defaulting to Aoede", () => {
    expect(liveSocketUrl("ws://h:8000/", "s 1", "Kore")).toBe("ws://h:8000/v1/live/s%201?voice=Kore");
    expect(liveSocketUrl("ws://h:8000", "s1", "", true)).toBe("ws://h:8000/v1/live/s1?voice=Aoede&resume=1");
  });
});

describe("sink selection", () => {
  it("detects support and applies a device, mapping default to the system device", async () => {
    const calls: string[] = [];
    const ctx = { setSinkId: async (id: string) => void calls.push(id) };
    expect(supportsSinkId(ctx)).toBe(true);
    expect(await applySinkId(ctx, "spk-2")).toBe(true);
    expect(await applySinkId(ctx, "default")).toBe(true);
    expect(calls).toEqual(["spk-2", ""]);
  });

  it("degrades gracefully when unsupported or refused", async () => {
    expect(supportsSinkId({})).toBe(false);
    expect(await applySinkId({}, "x")).toBe(false);
    expect(await applySinkId(null, "x")).toBe(false);
    const refusing = { setSinkId: async () => { throw new Error("NotFoundError"); } };
    expect(await applySinkId(refusing, "gone")).toBe(false);
  });
});
