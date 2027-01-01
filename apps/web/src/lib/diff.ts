/**
 * Unified-diff parsing for approval cards and edit results. Pure functions, no React.
 *
 * The backend attaches `payload.diff` to a files.patch approval, either as the unified diff text or as an object
 * `{ diff, file, added, removed, ok, error, warning, truncated }`. `readDiffPayload` accepts both.
 */

export type DiffLineKind = "add" | "del" | "ctx" | "note";

export interface DiffLine {
  kind: DiffLineKind;
  text: string;
  /** line number in the old file (del / ctx) */
  oldNo?: number;
  /** line number in the new file (add / ctx) */
  newNo?: number;
}

export interface DiffHunk {
  header: string;
  oldStart: number;
  newStart: number;
  lines: DiffLine[];
}

export interface FileDiff {
  /** display name (b/ side, without the a/ b/ prefix) */
  file: string;
  oldFile: string;
  added: number;
  removed: number;
  hunks: DiffHunk[];
}

export interface DiffView {
  files: FileDiff[];
  added: number;
  removed: number;
  truncated: boolean;
  error?: string;
  warning?: string;
}

const HUNK_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/;

function stripPrefix(name: string): string {
  const n = name.split("\t")[0].trim();
  if (n === "/dev/null") return n;
  return n.replace(/^[ab]\//, "");
}

/** Parse unified diff text (one or more files) into files → hunks → numbered lines. */
export function parseUnifiedDiff(text: string): FileDiff[] {
  const files: FileDiff[] = [];
  let file: FileDiff | null = null;
  let hunk: DiffHunk | null = null;
  let oldNo = 0;
  let newNo = 0;
  const lines = (text ?? "").replace(/\r\n/g, "\n").split("\n");
  if (lines.length && lines[lines.length - 1] === "") lines.pop();

  const ensureFile = (): FileDiff => {
    if (!file) {
      file = { file: "", oldFile: "", added: 0, removed: 0, hunks: [] };
      files.push(file);
    }
    return file;
  };

  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    if (ln.startsWith("--- ") && i + 1 < lines.length && lines[i + 1].startsWith("+++ ")) {
      const oldName = stripPrefix(ln.slice(4));
      const newName = stripPrefix(lines[i + 1].slice(4));
      file = { file: newName === "/dev/null" ? oldName : newName, oldFile: oldName, added: 0, removed: 0, hunks: [] };
      files.push(file);
      hunk = null;
      i++;
      continue;
    }
    if (ln.startsWith("diff ") || ln.startsWith("index ")) continue;
    const m = HUNK_RE.exec(ln);
    if (m) {
      const f = ensureFile();
      oldNo = Number(m[1]);
      newNo = Number(m[2]);
      hunk = { header: ln, oldStart: oldNo, newStart: newNo, lines: [] };
      f.hunks.push(hunk);
      continue;
    }
    if (!hunk) continue;
    const f = ensureFile();
    if (ln.startsWith("+")) {
      hunk.lines.push({ kind: "add", text: ln.slice(1), newNo: newNo++ });
      f.added++;
    } else if (ln.startsWith("-")) {
      hunk.lines.push({ kind: "del", text: ln.slice(1), oldNo: oldNo++ });
      f.removed++;
    } else if (ln.startsWith("\\") || ln.startsWith("…")) {
      hunk.lines.push({ kind: "note", text: ln.replace(/^\\\s?/, "") });
    } else {
      hunk.lines.push({ kind: "ctx", text: ln.startsWith(" ") ? ln.slice(1) : ln, oldNo: oldNo++, newNo: newNo++ });
    }
  }
  return files.filter((f) => f.hunks.length > 0 || f.file);
}

function num(v: unknown): number | undefined {
  return typeof v === "number" && Number.isFinite(v) ? v : undefined;
}

/** The diff carried by an approval / result payload, or null when there is none. */
export function readDiffPayload(payload: Record<string, unknown> | null | undefined): DiffView | null {
  if (!payload || !("diff" in payload)) return null;
  const raw = payload.diff;
  let text = "";
  let meta: Record<string, unknown> = {};
  if (typeof raw === "string") text = raw;
  else if (raw && typeof raw === "object") {
    meta = raw as Record<string, unknown>;
    text = typeof meta.diff === "string" ? meta.diff : "";
  } else return null;

  const files = parseUnifiedDiff(text);
  const fallbackName =
    (typeof meta.file === "string" && meta.file) ||
    (typeof payload.path === "string" ? payload.path.split(/[\\/]/).pop() : "") ||
    "file";
  for (const f of files) if (!f.file) f.file = fallbackName;
  const error = typeof meta.error === "string" && meta.error ? meta.error : undefined;
  if (!files.length && !error) return null;
  const added = num(meta.added) ?? files.reduce((s, f) => s + f.added, 0);
  const removed = num(meta.removed) ?? files.reduce((s, f) => s + f.removed, 0);
  return {
    files,
    added,
    removed,
    truncated: meta.truncated === true || /\n… \[diff truncated\]/.test(text),
    error,
    warning: typeof meta.warning === "string" && meta.warning ? meta.warning : undefined,
  };
}

/** "+3 −1" style summary for headers and spoken-adjacent labels. */
export function diffStat(added: number, removed: number): string {
  return `+${added} −${removed}`;
}
