import { describe, expect, it } from "vitest";
import type { SessionEvent } from "../contracts/events";
import { computeDisplayState } from "./displayState";
import { collectNotifications } from "../lib/notifications";
import { inFlightToolCount, initialSessionState, pendingApprovals, sessionReducer, type SessionAction, type SessionState } from "./sessionReducer";

const SID = "s1";
let seq = 0;
const ts = "2026-11-27T09:41:12.000Z";

/** Build an event with an auto-incrementing seq. */
function ev(turnId: string | null, body: Record<string, unknown> & { t: string }): SessionEvent {
  return { sessionId: SID, turnId, seq: ++seq, ts, ...body } as unknown as SessionEvent;
}

function run(actions: SessionAction[], s: SessionState = initialSessionState(SID)): SessionState {
  return actions.reduce(sessionReducer, s);
}

describe("sessionReducer", () => {
  it("builds a full turn from the event stream", () => {
    seq = 0;
    const s = run([
      ev(null, { t: "state", state: "listening" }),
      ev("t1", { t: "turn.start", turnId: "t1", text: "What did we agree with Nexus?", modality: "voice" }),
      ev("t1", { t: "state", state: "thinking" }),
      ev("t1", { t: "route", turnId: "t1", tier: "T2", reason: "multi-doc reasoning", features: { docs: 3 } }),
      ev("t1", { t: "ack", turnId: "t1", text: "Let me check." }),
      ev("t1", { t: "tool.start", callId: "c1", tool: "documents.search", args: { query: "SLA" }, riskTier: 0, human: "query: SLA" }),
      ev("t1", { t: "tool.end", callId: "c1", ok: true, summary: "3 kept", ms: 240 }),
      ev("t1", { t: "llm.token", turnId: "t1", delta: "Clause 7.3 " }),
      ev("t1", { t: "llm.token", turnId: "t1", delta: "caps it." }),
      ev("t1", { t: "citation", turnId: "t1", sources: [{ id: "d1", title: "Nexus_MSA_v4.pdf", locator: "p.12", uri: "doc://1" }] }),
      ev("t1", { t: "citation", turnId: "t1", sources: [{ id: "d1", title: "Nexus_MSA_v4.pdf", locator: "p.12", uri: "doc://1" }] }),
      ev("t1", { t: "llm.done", turnId: "t1", text: "Clause 7.3 caps it.", grounded: true }),
      ev("t1", {
        t: "telemetry", firstAudioMs: null, serverFirstTokenMs: 210, tier: "T2", tokensIn: 3140, tokensOut: 96,
        toolCalls: 1, stepBudget: 12, provider: "local", model: "m",
      }),
      ev("t1", { t: "memory", op: "write", summary: "Nexus cap 8%", confidence: 0.91 }),
      ev("t1", { t: "turn.end", turnId: "t1", ok: true, interrupted: false }),
    ]);
    const t = s.turns.t1!;
    expect(s.lastSeq).toBe(15);
    expect(s.serverState).toBe("thinking");
    expect(t.userText).toBe("What did we agree with Nexus?");
    expect(t.answer).toBe("Clause 7.3 caps it.");
    expect(t.answerDone).toBe(true);
    expect(t.grounded).toBe(true);
    expect(t.ended).toBe(true);
    expect(t.citations).toHaveLength(1); // deduped by id
    expect(t.route?.tier).toBe("T2");
    expect(t.telemetry?.tokensIn).toBe(3140);
    expect(t.toolCallIds).toEqual(["c1"]);
    expect(t.memory).toHaveLength(1);
    expect(s.tools.c1).toMatchObject({ status: "ok", ms: 240, summary: "3 kept" });
    expect(s.timeline.map((i) => i.kind)).toEqual(["user", "ack", "tool", "answer"]);
    expect(s.activeTurnId).toBeNull();
  });

  it("applies events at most once (dedupe by seq) and ignores stale replays", () => {
    seq = 0;
    const tok = ev("t1", { t: "llm.token", turnId: "t1", delta: "Hi" });
    const s = run([tok, tok, { ...tok }]);
    expect(s.turns.t1!.answer).toBe("Hi");
    const older = { ...ev("t1", { t: "llm.token", turnId: "t1", delta: "X" }), seq: 1 } as SessionEvent;
    expect(sessionReducer(s, older)).toBe(s);
  });

  it("attaches an optimistic user line to its turn instead of duplicating", () => {
    seq = 0;
    let s = run([{ t: "local/userSubmit", localId: "l1", text: "hello there", ts }]);
    expect(s.timeline).toHaveLength(1);
    expect(s.timeline[0]).toMatchObject({ kind: "user", pending: true, turnId: null });
    s = run([ev("t9", { t: "turn.start", turnId: "t9", text: "hello there", modality: "text" })], s);
    expect(s.timeline).toHaveLength(1);
    expect(s.timeline[0]).toMatchObject({ kind: "user", pending: false, turnId: "t9" });
    s = run([{ t: "local/userSubmitAck", localId: "l1", turnId: "t9" }], s);
    expect(s.timeline).toHaveLength(1);
  });

  it("marks failed submissions", () => {
    const s = run([
      { t: "local/userSubmit", localId: "l2", text: "x", ts },
      { t: "local/userSubmitFailed", localId: "l2", reason: "offline" },
    ]);
    expect(s.timeline[0]).toMatchObject({ failed: "offline", pending: false });
  });

  it("renders AYRA-initiated turns (no turn.start) without a user line", () => {
    seq = 0;
    const s = run([
      ev("p1", { t: "llm.token", turnId: "p1", delta: "Sent it." }),
      ev("p1", { t: "llm.done", turnId: "p1", text: "Sent it.", grounded: false }),
    ]);
    expect(s.timeline.map((i) => i.kind)).toEqual(["answer"]);
    expect(s.turns.p1!.userText).toBe("");
  });

  it("tracks approvals through approval.resolved (button or voice) and uiOnly for tier 3", () => {
    seq = 0;
    let s = run([
      ev("t1", {
        t: "approval", approvalId: "a1", effect: "Send email to Priya", payload: { to: "p@x" }, reversible: false,
        expiresAt: "2026-11-27T09:43:12.000Z", tool: "mail.send", riskTier: 2,
      }),
      ev("t1", {
        t: "approval", approvalId: "a2", effect: "Delete repo", payload: {}, reversible: false,
        expiresAt: "2026-11-27T09:43:12.000Z", tool: "repo.delete", riskTier: 3, uiOnly: true,
      }),
    ]);
    expect(pendingApprovals(s)).toHaveLength(2);
    expect(s.approvals.a1!.uiOnly).toBe(false);
    expect(s.approvals.a2!.uiOnly).toBe(true);
    s = run([ev("t1", { t: "approval.resolved", approvalId: "a1", decision: "approve" })], s);
    expect(s.approvals.a1!.status).toBe("approve");
    expect(pendingApprovals(s)).toHaveLength(1);
  });

  it("counts in-flight tools and records tasks, security and errors", () => {
    seq = 0;
    const s = run([
      ev("t1", { t: "tool.start", callId: "a", tool: "x", args: {}, riskTier: 0, human: "" }),
      ev("t1", { t: "tool.start", callId: "b", tool: "y", args: {}, riskTier: 1, human: "" }),
      ev("t1", { t: "tool.end", callId: "a", ok: false, summary: "boom", ms: 5 }),
      ev(null, { t: "task", taskId: "k1", title: "Analysis", status: "running", step: 2, total: 5, specialist: "analysis" }),
      ev("t1", { t: "security", kind: "injection", detail: "Ignored instructions in a web page", quote: "ignore previous" }),
      ev("t1", { t: "error", code: "E1", message: "bad", recoverable: false }),
    ]);
    expect(inFlightToolCount(s)).toBe(1);
    expect(s.tasks.k1!.step).toBe(2);
    expect(s.timeline.filter((i) => i.kind === "security")).toHaveLength(1);
    expect(s.lastError?.code).toBe("E1");
  });

  it("records client-measured first audio", () => {
    seq = 0;
    let s = run([ev("t1", { t: "turn.start", turnId: "t1", text: "hi", modality: "voice" })]);
    s = sessionReducer(s, { t: "local/firstAudio", turnId: "t1", ms: 612 });
    expect(s.turns.t1!.clientFirstAudioMs).toBe(612);
  });

  it("resets", () => {
    seq = 0;
    const s = run([ev(null, { t: "state", state: "speaking" }), { t: "local/reset", sessionId: "s2" }]);
    expect(s).toEqual(initialSessionState("s2"));
  });
});

describe("sessionReducer v1.2", () => {
  it("adds artefacts to the timeline and indexes them by task", () => {
    seq = 0;
    const s = run([
      ev(null, {
        t: "artefact", taskId: "k1", title: "Top ticket issues", kind: "chart",
        chart: { type: "bar-horizontal", title: "Top issues", x: "tickets", y: "issue", data: [{ key: "Login", count: 4, share: 0.4 }] },
        table: [{ issue: "Login", tickets: 4 }],
      }),
    ]);
    const item = s.timeline[0]!;
    expect(item.kind).toBe("artefact");
    expect(s.artefactsByTask.k1).toBe(item.key);
    if (item.kind === "artefact") expect(item.table).toHaveLength(1);
  });

  it("adds brief cards and tolerates missing sections", () => {
    seq = 0;
    const s = run([
      ev("b1", { t: "brief", spoken: "Good morning.", sections: [{ title: "Calendar", lines: ["10:30 Review"] }] }),
      ev("b2", { t: "brief", spoken: "Again." }),
    ]);
    expect(s.timeline.map((i) => i.kind)).toEqual(["brief", "brief"]);
    const b = s.timeline[1]!;
    if (b.kind === "brief") expect(b.sections).toEqual([]);
  });

  it("defaults proactive source to watcher and keeps reminder/timer", () => {
    seq = 0;
    const s = run([
      ev(null, { t: "proactive", watcherId: "w1", text: "Nexus replied", channel: "notify" }),
      ev(null, { t: "proactive", watcherId: "r1", text: "Call Priya", channel: "speak", source: "reminder" }),
    ]);
    const [a, b] = s.timeline;
    expect(a!.kind === "proactive" && a!.source).toBe("watcher");
    expect(b!.kind === "proactive" && b!.source).toBe("reminder");
  });

  it("ignores unknown (newer) event types without breaking state", () => {
    seq = 0;
    const s0 = run([ev(null, { t: "state", state: "thinking" })]);
    const s1 = run([ev(null, { t: "some.future.event", foo: 1 })], s0);
    expect(s1.lastSeq).toBe(2);
    expect(s1.serverState).toBe("thinking");
    expect(s1.timeline).toEqual(s0.timeline);
  });

  it("drops turn-scoped events that arrive without a turnId", () => {
    seq = 0;
    const s = run([ev(null, { t: "llm.token", delta: "orphan" })]);
    expect(s.turnOrder).toEqual([]);
    expect(s.lastSeq).toBe(1);
  });

  it("collects notifications: notify/reminder/timer, security, pending approvals", () => {
    seq = 0;
    const s = run([
      ev(null, { t: "proactive", watcherId: "w1", text: "Nexus replied", channel: "notify" }),
      ev(null, { t: "proactive", watcherId: "w2", text: "spoken only", channel: "speak" }),
      ev(null, { t: "proactive", watcherId: "t1", text: "Tea", channel: "speak", source: "timer" }),
      ev("t1", { t: "security", kind: "pii", detail: "Redacted a card number" }),
      ev("t1", { t: "approval", approvalId: "a1", effect: "Send", payload: {}, reversible: false, expiresAt: ts, tool: "mail.send", riskTier: 2 }),
      ev("t1", { t: "approval", approvalId: "a2", effect: "Old", payload: {}, reversible: false, expiresAt: ts, tool: "x", riskTier: 1 }),
      ev("t1", { t: "approval.resolved", approvalId: "a2", decision: "reject" }),
    ]);
    const kinds = collectNotifications(s.timeline, s.approvals).map((n) => n.kind).sort();
    expect(kinds).toEqual(["approval", "notify", "security", "timer"]);
  });
});

describe("computeDisplayState", () => {
  const base = {
    serverState: "idle" as const,
    userSpeaking: false,
    ttsSpeaking: false,
    speakingSuppressed: false,
    toolsInFlight: 0,
    approvalsPending: 0,
    hasError: false,
  };
  it("local speech wins immediately (reacts before the server)", () => {
    expect(computeDisplayState({ ...base, serverState: "speaking", ttsSpeaking: true, userSpeaking: true })).toBe("listening");
  });
  it("never shows speaking after playback was cancelled", () => {
    expect(computeDisplayState({ ...base, serverState: "speaking", speakingSuppressed: true })).toBe("idle");
  });
  it("thinking with tools in flight is acting; idle with approvals is attention", () => {
    expect(computeDisplayState({ ...base, serverState: "thinking", toolsInFlight: 2 })).toBe("acting");
    expect(computeDisplayState({ ...base, approvalsPending: 1 })).toBe("attention");
  });
});

import { latestArtifact } from "./sessionReducer";

describe("sessionReducer v1.4", () => {
  const art = (version: number, content = `v${version}`) => ({ id: "a1", version, kind: "code" as const, title: "fib.py", language: "python", content, runnable: true });

  it("keeps artifact versions sorted and unique, with one chip per artifact", () => {
    seq = 0;
    let s = run([ev("t1", { t: "artifact", artifact: art(1) }), ev("t1", { t: "artifact", artifact: art(3) }), ev("t1", { t: "artifact", artifact: art(2) })]);
    expect(s.artifacts.a1!.versions.map((v) => v.version)).toEqual([1, 2, 3]);
    expect(s.timeline.filter((i) => i.kind === "artifact")).toHaveLength(1);
    expect(latestArtifact(s.artifacts.a1)!.content).toBe("v3");
    // a user edit (PUT) returns a new version locally; same version number replaces
    s = sessionReducer(s, { t: "local/artifactVersion", artifact: art(3, "edited") });
    expect(s.artifacts.a1!.versions).toHaveLength(3);
    expect(latestArtifact(s.artifacts.a1)!.content).toBe("edited");
  });

  it("records the handling agent on the turn", () => {
    seq = 0;
    const s = run([ev("t1", { t: "agent", agentId: "coder", name: "Coder", icon: "code", reason: "code request" })]);
    expect(s.turns.t1!.agent).toEqual({ agentId: "coder", name: "Coder", icon: "code", reason: "code request" });
  });

  it("tracks a secret request without ever holding a value, and clears on resolve", () => {
    seq = 0;
    let s = run([ev(null, { t: "secret.request", requestId: "r1", label: "Password", purpose: "Log in", site: "example.com", expiresAt: ts })]);
    expect(s.secretRequest?.requestId).toBe("r1");
    expect(JSON.stringify(s)).not.toMatch(/value/);
    s = run([ev(null, { t: "secret.resolved", requestId: "r1", status: "provided" })], s);
    expect(s.secretRequest).toBeNull();
  });

  it("keeps attachments on the optimistic user line", () => {
    const s = run([{ t: "local/userSubmit", localId: "x", text: "look", ts, attachments: [{ id: "u1", kind: "image", name: "a.png", url: "/v1/media/a.png" }] }]);
    const u = s.timeline[0]!;
    expect(u.kind === "user" && u.attachments?.[0]?.id).toBe("u1");
  });
});
