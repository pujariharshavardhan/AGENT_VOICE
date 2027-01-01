import { describe, expect, it } from "vitest";
import { diffStat, parseUnifiedDiff, readDiffPayload } from "./diff";

const ONE = [
  "--- a/app.py",
  "+++ b/app.py",
  "@@ -1,4 +1,5 @@",
  " def add(a, b):",
  "-    return a + b",
  "+    total = a + b",
  "+    return total",
  " ",
  " print(add(1, 2))",
  "",
].join("\n");

describe("parseUnifiedDiff", () => {
  it("parses one file with numbered lines and counts", () => {
    const [f] = parseUnifiedDiff(ONE);
    expect(f.file).toBe("app.py");
    expect(f.added).toBe(2);
    expect(f.removed).toBe(1);
    expect(f.hunks).toHaveLength(1);
    const lines = f.hunks[0].lines;
    expect(lines.map((l) => l.kind)).toEqual(["ctx", "del", "add", "add", "ctx", "ctx"]);
    expect(lines[0]).toMatchObject({ oldNo: 1, newNo: 1, text: "def add(a, b):" });
    expect(lines[1]).toMatchObject({ kind: "del", oldNo: 2 });
    expect(lines[3]).toMatchObject({ kind: "add", newNo: 3, text: "    return total" });
    expect(lines[5]).toMatchObject({ oldNo: 4, newNo: 5 });
  });

  it("splits multiple files and hunks, keeps no-newline notes, handles CRLF", () => {
    const text = [
      "diff --git a/x.ts b/x.ts",
      "index 1..2 100644",
      "--- a/x.ts",
      "+++ b/x.ts",
      "@@ -1 +1 @@",
      "-a",
      "+b",
      "\\ No newline at end of file",
      "@@ -10,2 +10,1 @@ function f() {",
      " keep",
      "-drop",
      "--- a/y.json",
      "+++ b/y.json",
      "@@ -1 +1,2 @@",
      " {",
      "+  \"k\": 1",
    ].join("\r\n");
    const files = parseUnifiedDiff(text);
    expect(files.map((f) => [f.file, f.added, f.removed, f.hunks.length])).toEqual([
      ["x.ts", 1, 2, 2],
      ["y.json", 1, 0, 1],
    ]);
    expect(files[0].hunks[0].lines[2]).toEqual({ kind: "note", text: "No newline at end of file" });
    expect(files[0].hunks[1].oldStart).toBe(10);
  });

  it("returns nothing for empty or non-diff text", () => {
    expect(parseUnifiedDiff("")).toEqual([]);
    expect(parseUnifiedDiff("just words\nmore words")).toEqual([]);
  });
});

describe("readDiffPayload", () => {
  it("accepts the diff as plain text", () => {
    const v = readDiffPayload({ path: "C:/p/app.py", diff: ONE });
    expect(v?.files[0].file).toBe("app.py");
    expect([v?.added, v?.removed]).toEqual([2, 1]);
  });

  it("accepts the backend's object form and trusts its counts", () => {
    const v = readDiffPayload({
      path: "x",
      diff: { ok: true, file: "app.py", diff: ONE + "… [diff truncated]\n", added: 9, removed: 4, warning: "still broken" },
    });
    expect(v).toMatchObject({ added: 9, removed: 4, truncated: true, warning: "still broken" });
  });

  it("surfaces a refused preview and ignores payloads without a diff", () => {
    const v = readDiffPayload({ diff: { ok: false, diff: "", error: "edit 1 doesn't match the file", added: 0, removed: 0 } });
    expect(v?.files).toEqual([]);
    expect(v?.error).toMatch(/doesn't match/);
    expect(readDiffPayload({ path: "a.txt", content: "x" })).toBeNull();
    expect(readDiffPayload({ diff: 3 })).toBeNull();
    expect(readDiffPayload(null)).toBeNull();
  });

  it("formats a stat", () => {
    expect(diffStat(3, 1)).toBe("+3 −1");
  });
});
