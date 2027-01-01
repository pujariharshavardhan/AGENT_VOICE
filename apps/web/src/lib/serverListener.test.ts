import { describe, expect, it } from "vitest";
import { encodeWav, Segmenter, DEFAULT_SEGMENTER } from "./serverListener";

const CHUNK_MS = 40;
const chunk = (v = 0.1) => new Float32Array(1920).fill(v);       // 40 ms at 48 kHz

function run(pattern: string, opts = DEFAULT_SEGMENTER) {
  const clips: { chunks: number; endAt: number }[] = [];
  let starts = 0;
  const seg = new Segmenter(opts, (s, endAt) => clips.push({ chunks: s.length, endAt }), () => starts++);
  let now = 0;
  for (const ch of pattern) {                                        // "v" = voice frame, "." = quiet frame
    now += CHUNK_MS;
    seg.push(chunk(ch === "v" ? 0.3 : 0.001), CHUNK_MS, ch === "v", now);
  }
  return { clips, starts };
}

describe("VAD clip segmenter", () => {
  it("cuts one clip per utterance, with pre-roll, after ~0.55 s of quiet", () => {
    const { clips, starts } = run("....................vvvvvvvvvvvvvvvvvvvv" + ".".repeat(20));
    expect(starts).toBe(1);
    expect(clips).toHaveLength(1);
    expect(clips[0]!.chunks).toBeGreaterThan(20);                    // voice + pre-roll + tail
    expect(clips[0]!.endAt).toBe(40 * 40);                           // when the voice stopped, not when it was cut
  });

  it("keeps a short pause inside one clip", () => {
    const { clips } = run("vvvvvvvvvv" + "....." + "vvvvvvvvvv" + ".".repeat(20));   // 200 ms breath
    expect(clips).toHaveLength(1);
  });

  it("drops bursts too short to be speech (a click, a cough)", () => {
    const { clips } = run("..vv" + ".".repeat(30));
    expect(clips).toHaveLength(0);
  });

  it("splits two utterances separated by a long silence", () => {
    const { clips } = run("vvvvvvvvvv" + ".".repeat(20) + "vvvvvvvvvv" + ".".repeat(20));
    expect(clips).toHaveLength(2);
  });
});

describe("WAV encoding", () => {
  it("writes a valid 16 kHz mono PCM header and resamples 48 kHz → 16 kHz", async () => {
    const blob = encodeWav([new Float32Array(48_000).fill(0.5)], 48_000);
    const buf = new DataView(await blob.arrayBuffer());
    const tag = (o: number) => String.fromCharCode(...[0, 1, 2, 3].map((i) => buf.getUint8(o + i)));
    expect(tag(0)).toBe("RIFF");
    expect(tag(8)).toBe("WAVE");
    expect(buf.getUint32(24, true)).toBe(16_000);
    expect(buf.getUint16(22, true)).toBe(1);
    expect(buf.getUint32(40, true)).toBe(16_000 * 2);                // 1 s of 16-bit samples
    expect(buf.getInt16(44 + 100, true)).toBe(16383);                // 0.5 × 32767, truncated
  });
});
