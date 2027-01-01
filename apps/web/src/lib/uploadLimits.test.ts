import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_UPLOAD_LIMITS,
  acceptFromLimits,
  extSummary,
  fetchUploadLimits,
  formatLimit,
  parseUploadLimits,
  rejectReason,
  resetUploadLimitsCache,
  type UploadLimits,
} from "./uploadLimits";

const MB = 1024 * 1024;
const limits: UploadLimits = { maxBytes: 25 * MB, imageMaxBytes: 10 * MB, docExt: [".pdf", ".docx", ".csv"], imageExt: [".png", ".jpg"] };

describe("acceptFromLimits", () => {
  it("joins document and image extensions for a file input", () => {
    expect(acceptFromLimits(limits)).toBe(".pdf,.docx,.csv,.png,.jpg");
  });
  it("can leave images out (documents panel)", () => {
    expect(acceptFromLimits(limits, { images: false })).toBe(".pdf,.docx,.csv");
  });
  it("normalises and de-duplicates extensions", () => {
    expect(acceptFromLimits({ ...limits, docExt: ["PDF", ".pdf", "csv"], imageExt: [] })).toBe(".pdf,.csv");
  });
  it("uses default image types when the core doesn't send them", () => {
    const { imageExt: _drop, ...older } = limits;
    expect(acceptFromLimits(older)).toContain(".webp");
  });
});

describe("rejectReason", () => {
  it("accepts supported files within the cap", () => {
    expect(rejectReason({ name: "Plan.DOCX", size: 1000 }, limits)).toBeNull();
    expect(rejectReason({ name: "shot.png", size: 9 * MB }, limits)).toBeNull();
  });
  it("explains unsupported types and oversize files", () => {
    expect(rejectReason({ name: "setup.exe", size: 10 }, limits)).toBe(".exe not supported");
    expect(rejectReason({ name: "README", size: 10 }, limits)).toBe("no file type");
    expect(rejectReason({ name: "big.pdf", size: 26 * MB }, limits)).toBe("over 25 MB");
    expect(rejectReason({ name: "big.png", size: 11 * MB }, limits)).toBe("over 10 MB");
    expect(rejectReason({ name: "e.csv", size: 0 }, limits)).toBe("empty file");
  });
  it("treats images as unsupported where only documents are allowed", () => {
    expect(rejectReason({ name: "shot.png", size: 10 }, limits, { images: false })).toBe(".png not supported");
  });
});

describe("parseUploadLimits", () => {
  it("keeps valid fields and falls back for broken ones", () => {
    expect(parseUploadLimits({ maxBytes: 5 * MB, imageMaxBytes: "x", docExt: ["md"] })).toEqual({
      maxBytes: 5 * MB,
      imageMaxBytes: DEFAULT_UPLOAD_LIMITS.imageMaxBytes,
      docExt: [".md"],
      imageExt: DEFAULT_UPLOAD_LIMITS.imageExt,
    });
    expect(parseUploadLimits(null).maxBytes).toBe(DEFAULT_UPLOAD_LIMITS.maxBytes);
    expect(parseUploadLimits({ docExt: [1, 2] }).docExt).toEqual(DEFAULT_UPLOAD_LIMITS.docExt);
  });
});

describe("formatting", () => {
  it("formats limits and summarises extensions", () => {
    expect(formatLimit(25 * MB)).toBe("25 MB");
    expect(formatLimit(1.5 * MB)).toBe("1.5 MB");
    expect(formatLimit(800 * 1024)).toBe("800 KB");
    expect(extSummary({ ...limits, docExt: [".a", ".b", ".c"] }, 2)).toBe(".a · .b …");
  });
});

describe("fetchUploadLimits", () => {
  beforeEach(() => resetUploadLimitsCache());

  it("reads the core's limits once and caches them", async () => {
    const f = vi.fn(async () => new Response(JSON.stringify({ maxBytes: 3 * MB, imageMaxBytes: MB, docExt: [".pdf"] })));
    const a = await fetchUploadLimits(f as unknown as typeof fetch);
    const b = await fetchUploadLimits(f as unknown as typeof fetch);
    expect(a.maxBytes).toBe(3 * MB);
    expect(b).toBe(a);
    expect(f).toHaveBeenCalledTimes(1);
    expect(String((f.mock.calls[0] as unknown[])[0])).toContain("/v1/uploads/limits");
  });

  it("falls back to defaults when the core is unreachable, and retries later", async () => {
    const down = vi.fn(async () => {
      throw new TypeError("offline");
    });
    expect(await fetchUploadLimits(down as unknown as typeof fetch)).toEqual(DEFAULT_UPLOAD_LIMITS);
    const up = vi.fn(async () => new Response(JSON.stringify({ maxBytes: 2 * MB, imageMaxBytes: MB, docExt: [".md"] })));
    expect((await fetchUploadLimits(up as unknown as typeof fetch)).maxBytes).toBe(2 * MB);
  });
});
