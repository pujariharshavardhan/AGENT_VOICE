import { afterEach, describe, expect, it, vi } from "vitest";
import {
  TaskControlError,
  budgetShare,
  fetchReport,
  finishTask,
  readLoop,
  reportFileName,
  reportUrl,
  steerTask,
} from "./tasksApi";

type Call = { url: string; init?: RequestInit };

function stubFetch(status: number, body: string, contentType = "application/json"): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return new Response(body, { status, headers: { "content-type": contentType } });
    }),
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("task controls", () => {
  it("finish posts to the finish endpoint", async () => {
    const calls = stubFetch(200, JSON.stringify({ ok: true }));
    await finishTask("task_a/b");
    expect(calls[0]!.url).toBe("/v1/tasks/task_a%2Fb/finish");
    expect(calls[0]!.init?.method).toBe("POST");
  });

  it("steer sends the trimmed note as JSON", async () => {
    const calls = stubFetch(200, JSON.stringify({ ok: true }));
    await steerTask("t1", "  only official sources  ");
    expect(calls[0]!.url).toBe("/v1/tasks/t1/steer");
    expect(JSON.parse(String(calls[0]!.init?.body))).toEqual({ note: "only official sources" });
  });

  it("steer refuses an empty note without calling the server", async () => {
    const calls = stubFetch(200, "{}");
    await expect(steerTask("t1", "   ")).rejects.toBeInstanceOf(TaskControlError);
    expect(calls).toHaveLength(0);
  });

  it("surfaces the server's detail on failure", async () => {
    stubFetch(409, JSON.stringify({ detail: "this task is not running" }));
    await expect(finishTask("t1")).rejects.toMatchObject({ status: 409, message: "this task is not running" });
  });

  it("maps a network failure to status 0", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
    await expect(finishTask("t1")).rejects.toMatchObject({ status: 0 });
  });

  it("fetches the markdown report", async () => {
    const calls = stubFetch(200, "# Report\n\nbody", "text/markdown");
    await expect(fetchReport("t9")).resolves.toBe("# Report\n\nbody");
    expect(calls[0]!.url).toBe(reportUrl("t9"));
  });
});

describe("readLoop", () => {
  it("returns null for fixed-plan tasks", () => {
    expect(readLoop({ id: "t", steps: [] })).toBeNull();
    expect(readLoop(null)).toBeNull();
  });

  it("reads budget, usage and a sanitised activity feed", () => {
    const v = readLoop({
      loop: {
        agent: "web-researcher",
        budget: { minutes: 15, rounds: 40 },
        used: { minutes: 3.5, rounds: 6 },
        events: [
          { ts: "2026-01-01T00:00:00Z", kind: "tool", text: "web.search: 5 results" },
          { ts: "x", kind: "weird", text: "kept as state" },
          { ts: "y", kind: "progress", text: "" },
          "junk",
        ],
        steerPending: 1,
        wrapUp: true,
        reportPath: "C:\\data\\reports\\2026-01-01-x-task_1.md",
      },
    })!;
    expect(v.agent).toBe("web-researcher");
    expect(v.budget).toEqual({ minutes: 15, rounds: 40 });
    expect(v.used).toEqual({ minutes: 3.5, rounds: 6 });
    expect(v.events.map((e) => e.kind)).toEqual(["tool", "state"]);
    expect(v.steerPending).toBe(1);
    expect(v.wrapUp).toBe(true);
    expect(reportFileName(v.reportPath, "task_1")).toBe("2026-01-01-x-task_1.md");
  });

  it("tolerates missing fields", () => {
    const v = readLoop({ loop: {} })!;
    expect(v.budget).toBeNull();
    expect(v.used).toEqual({ minutes: 0, rounds: 0 });
    expect(v.events).toEqual([]);
    expect(reportFileName(null, "t2")).toBe("task-t2.md");
  });
});

describe("budgetShare", () => {
  it("clamps to 0..1 and handles no limit", () => {
    expect(budgetShare(5, 10)).toBe(0.5);
    expect(budgetShare(50, 10)).toBe(1);
    expect(budgetShare(-1, 10)).toBe(0);
    expect(budgetShare(3, 0)).toBe(0);
  });
});
