import { describe, expect, it } from "vitest";
import { STAGES, summarize, VoiceTrace } from "./voiceTrace";

function clock(start = 1000) {
  let t = start;
  const now = () => t;
  return { now, advance: (ms: number) => (t += ms) };
}

describe("voiceTrace", () => {
  it("has the eight stages in order", () => {
    expect(STAGES).toEqual(["speechEnd", "finalTranscript", "sent", "firstToken", "firstClauseQueued", "ttsRequest", "ttsBytes", "playbackStart"]);
  });

  it("summary() returns offsets and intervals between present stages", () => {
    const s = summarize({ speechEnd: 100, finalTranscript: 400, sent: 410, firstToken: 900, playbackStart: 1300 });
    expect(s.at).toEqual({ speechEnd: 0, finalTranscript: 300, sent: 310, firstToken: 800, playbackStart: 1200 });
    expect(s.segments).toEqual({ finalTranscript: 300, sent: 10, firstToken: 490, playbackStart: 400 });
    expect(s.totalMs).toBe(1200);
    expect(summarize({})).toEqual({ at: {}, segments: {}, totalMs: null });
    expect(summarize({ sent: 5, playbackStart: 9 }).totalMs).toBeNull();
  });

  it("collects pending marks, binds them to the turn, and finishes once", () => {
    const c = clock();
    const tr = new VoiceTrace(c.now);
    tr.begin();
    tr.mark("speechEnd", null, 900); // back-dated
    tr.mark("finalTranscript");
    c.advance(5);
    tr.mark("sent");
    c.advance(100);
    expect(tr.bind("t1")).toBe(true);
    expect(tr.bind("t2")).toBe(false); // nothing pending any more
    c.advance(300);
    tr.mark("firstToken", "t1");
    c.advance(50);
    tr.mark("firstToken", "t1"); // first mark wins
    tr.mark("firstClauseQueued", "t1");
    c.advance(200);
    tr.mark("playbackStart", "t1");
    expect(tr.summary("t1").at.firstToken).toBe(505);
    const done = tr.finish("t1")!;
    expect(done.marks.speechEnd).toBe(900);
    expect(done.summary.segments.finalTranscript).toBe(100);
    expect(done.summary.totalMs).toBe(1655 - 900);
    expect(tr.finish("t1")).toBeNull();
  });

  it("ignores marks for turns it never traced, and stale pending traces", () => {
    const c = clock();
    const tr = new VoiceTrace(c.now);
    tr.mark("firstToken", "typed-turn");
    expect(tr.has("typed-turn")).toBe(false);
    tr.mark("speechEnd"); // auto-begins a pending trace
    c.advance(60_000);
    expect(tr.bind("late")).toBe(false);
    tr.begin();
    tr.mark("sent");
    tr.drop();
    expect(tr.marks()).toEqual({});
  });
});
