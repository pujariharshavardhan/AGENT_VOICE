import { describe, expect, it } from "vitest";
import type { SessionEvent } from "../contracts/events";
import { initialSessionState, sessionReducer, toolOutcomeExtras, type SessionAction, type SessionState } from "./sessionReducer";
import { choiceText } from "../components/ToolCard";

const SID = "s1";
let seq = 0;
const ts = "2026-12-14T09:00:00.000Z";

function ev(turnId: string | null, body: Record<string, unknown> & { t: string }): SessionEvent {
  return { sessionId: SID, turnId, seq: ++seq, ts, ...body } as unknown as SessionEvent;
}

function run(actions: SessionAction[], s: SessionState = initialSessionState(SID)): SessionState {
  return actions.reduce(sessionReducer, s);
}

const start = (callId: string) =>
  ev("t1", { t: "tool.start", callId, tool: "apps.open", args: { app: "WhatsApp" }, riskTier: 1, human: "app: WhatsApp" });

describe("tool outcome verification", () => {
  it("carries verified=unknown onto the tool entry", () => {
    const s = run([start("c1"), ev("t1", { t: "tool.end", callId: "c1", ok: true, summary: "launched", ms: 40, verified: "unknown" })]);
    expect(s.tools.c1.status).toBe("ok");
    expect(s.tools.c1.verified).toBe("unknown");
    expect(s.tools.c1.choices).toBeUndefined();
  });

  it("a later tool.end for the same call adds verification without duplicating the card", () => {
    const s = run([
      start("c2"),
      ev("t1", { t: "tool.end", callId: "c2", ok: true, summary: "launched · undo for 30s", ms: 40 }),
      ev("t1", { t: "tool.end", callId: "c2", ok: true, summary: "launched · undo for 30s", ms: 40, verified: "unknown" }),
    ]);
    expect(s.tools.c2.verified).toBe("unknown");
    expect(s.tools.c2.summary).toContain("undo for 30s");
    expect(s.timeline.filter((i) => i.key === "tool:c2")).toHaveLength(1);
  });

  it("normalises choices from objects and strings", () => {
    const s = run([
      start("c3"),
      ev("t1", {
        t: "tool.end", callId: "c3", ok: true, summary: "2 matches", ms: 12,
        choices: [{ label: "WhatsApp Desktop", value: "wa" }, "WhatsApp Beta", { name: "Store app" }, { nolabel: 1 }, 7],
      }),
    ]);
    expect(s.tools.c3.choices?.map((c) => c.label)).toEqual(["WhatsApp Desktop", "WhatsApp Beta", "Store app"]);
    expect(s.tools.c3.choices?.[0].value).toBe("wa");
  });

  it("keeps verification on a tool.end that arrives without a tool.start", () => {
    const s = run([ev("t1", { t: "tool.end", callId: "c4", ok: true, summary: "ok", ms: 1, verified: "no" })]);
    expect(s.tools.c4.verified).toBe("no");
  });

  it("ignores unknown verified values and empty choices", () => {
    expect(toolOutcomeExtras({ verified: "maybe", choices: [] })).toEqual({});
    expect(toolOutcomeExtras(undefined)).toEqual({});
  });

  it("a tapped choice becomes a text turn naming it", () => {
    expect(choiceText({ label: "WhatsApp Beta" })).toBe("I mean WhatsApp Beta.");
  });
});
