import { describe, expect, it } from "vitest";
import { activeMention, groupByRecency, historyGroup, leadingMention, matchAgents, removeMention } from "./history";

const now = new Date("2026-11-28T15:00:00");

describe("history grouping", () => {
  it("buckets by recency", () => {
    expect(historyGroup("2026-11-28T09:00:00", now)).toBe("Today");
    expect(historyGroup("2026-11-27T23:59:00", now)).toBe("Yesterday");
    expect(historyGroup("2026-11-23T10:00:00", now)).toBe("Previous 7 days");
    expect(historyGroup("2026-11-05T10:00:00", now)).toBe("Previous 30 days");
    expect(historyGroup("2025-01-01T10:00:00", now)).toBe("Older");
    expect(historyGroup("garbage", now)).toBe("Older");
  });
  it("groups newest-first and omits empty groups", () => {
    const items = [
      { id: "a", at: "2026-11-28T08:00:00" },
      { id: "b", at: "2026-11-28T12:00:00" },
      { id: "c", at: "2025-01-01T00:00:00" },
    ];
    const g = groupByRecency(items, (x) => x.at, now);
    expect(g.map((x) => x.group)).toEqual(["Today", "Older"]);
    expect(g[0]!.items.map((x) => x.id)).toEqual(["b", "a"]);
  });
});

describe("@mentions", () => {
  it("detects the mention being typed at the caret", () => {
    expect(activeMention("@cod", 4)).toEqual({ query: "cod", start: 0 });
    expect(activeMention("ask @", 5)).toEqual({ query: "", start: 4 });
    expect(activeMention("mail me@x.com", 13)).toBeNull();
    expect(activeMention("@coder fix", 10)).toBeNull();
  });
  it("removes the mention and keeps the rest", () => {
    const text = "please @res find papers";
    const m = activeMention(text, 11)!;
    expect(removeMention(text, m, 11)).toEqual({ text: "please find papers", caret: 7 });
  });
  it("reads a leading @agent from a sent message", () => {
    expect(leadingMention("@Coder fix this bug")).toEqual({ agent: "coder", text: "fix this bug" });
    expect(leadingMention("fix @coder")).toBeNull();
  });
  it("ranks agents", () => {
    const agents = [
      { id: "researcher", name: "Researcher", domain: "Knowledge" },
      { id: "coder", name: "Coder", domain: "Engineering" },
      { id: "travel", name: "Travel planner", domain: "Life" },
    ];
    expect(matchAgents(agents, "co").map((a) => a.id)).toEqual(["coder"]);
    expect(matchAgents(agents, "").length).toBe(3);
    expect(matchAgents(agents, "life").map((a) => a.id)).toEqual(["travel"]);
  });
});

import { chatToMarkdown } from "./exportChat";
import { initialSessionState, sessionReducer } from "../store/sessionReducer";
import type { SessionEvent } from "../contracts/events";

describe("export chat as markdown", () => {
  it("writes user lines, agent-attributed answers, sources and artifacts", () => {
    let seq = 0;
    const ev = (turnId: string | null, body: Record<string, unknown>) =>
      ({ sessionId: "s", turnId, seq: ++seq, ts: "2026-11-28T10:00:00Z", ...body }) as unknown as SessionEvent;
    let s = initialSessionState("s");
    for (const e of [
      ev("t1", { t: "turn.start", turnId: "t1", text: "Write fib", modality: "text" }),
      ev("t1", { t: "agent", turnId: "t1", agentId: "coder", name: "Coder", icon: "code", reason: "code" }),
      ev("t1", { t: "llm.done", turnId: "t1", text: "Here you go.", grounded: false }),
      ev("t1", { t: "citation", turnId: "t1", sources: [{ id: "1", title: "Docs", locator: "p.1", uri: "https://x.y" }] }),
      ev("t1", { t: "artifact", artifact: { id: "a1", version: 2, kind: "code", title: "fib.py", language: "python", content: "print(1)\n" } }),
    ])
      s = sessionReducer(s, e);
    const md = chatToMarkdown(s, "Test", new Date("2026-11-28T10:00:00Z"));
    expect(md).toContain("**You:** Write fib");
    expect(md).toContain("**AYRA · Coder:**");
    expect(md).toContain("- [Docs](https://x.y) — p.1");
    expect(md).toContain("```python\nprint(1)\n```");
  });
});
