/**
 * Clause-boundary chunker for streaming TTS.
 *
 * Buffers `llm.token` deltas and emits speakable chunks at clause boundaries
 * (`, . ; : ? !` followed by whitespace). The FIRST chunk is emitted as early as
 * possible (first boundary, any length) because first-audio latency is the headline
 * metric; later chunks are merged until they reach `minChars` so speech does not
 * stutter on every comma. A run of text with no boundary is force-split at a word
 * boundary once it exceeds `maxChars`.
 *
 * Boundaries require trailing whitespace so "8.5%" or "e.g.," mid-token never split
 * inside a number. `flush()` emits whatever remains (call on llm.done).
 */
export interface ChunkerOptions {
  /** min length for chunks after the first (default 40) */
  minChars?: number;
  /** force a split once the buffer exceeds this many chars without a boundary (default 180) */
  maxChars?: number;
  /** min length of the first chunk (default 1 — i.e. ASAP) */
  firstMinChars?: number;
}

const BOUNDARY = /[,.;:?!](?=\s)/g;

export class ClauseChunker {
  private buf = "";
  private emitted = 0;
  private readonly minChars: number;
  private readonly maxChars: number;
  private readonly firstMinChars: number;

  constructor(opts: ChunkerOptions = {}) {
    this.minChars = opts.minChars ?? 40;
    this.maxChars = opts.maxChars ?? 180;
    this.firstMinChars = opts.firstMinChars ?? 1;
  }

  /** Number of chunks emitted so far. */
  get count(): number {
    return this.emitted;
  }

  /** Text received but not yet emitted. */
  get pending(): string {
    return this.buf;
  }

  /** Append a delta; returns zero or more chunks ready to speak. */
  push(delta: string): string[] {
    this.buf += delta;
    const out: string[] = [];
    for (;;) {
      const chunk = this.take();
      if (chunk === null) break;
      out.push(chunk);
    }
    return out;
  }

  /** Emit the remainder (end of stream). */
  flush(): string[] {
    const rest = this.buf.trim();
    this.buf = "";
    if (!rest) return [];
    this.emitted++;
    return [rest];
  }

  reset(): void {
    this.buf = "";
    this.emitted = 0;
  }

  private take(): string | null {
    const min = this.emitted === 0 ? this.firstMinChars : this.minChars;
    BOUNDARY.lastIndex = 0;
    let m: RegExpExecArray | null;
    while ((m = BOUNDARY.exec(this.buf)) !== null) {
      const end = m.index + 1;
      const candidate = this.buf.slice(0, end).trim();
      if (candidate.length >= min && /[\p{L}\p{N}]/u.test(candidate)) {
        this.buf = this.buf.slice(end).replace(/^\s+/, "");
        this.emitted++;
        return candidate;
      }
    }
    if (this.buf.length > this.maxChars) {
      const cut = this.buf.lastIndexOf(" ", this.maxChars);
      const at = cut > 0 ? cut : this.maxChars;
      const candidate = this.buf.slice(0, at).trim();
      this.buf = this.buf.slice(at).replace(/^\s+/, "");
      if (candidate) {
        this.emitted++;
        return candidate;
      }
    }
    return null;
  }
}

/**
 * Streaming speech filter: what is *shown* is Markdown, what is *spoken* is prose. Fenced code blocks, table rows and
 * math are skipped (they're on screen), and Markdown symbols (#, *, `, >, list markers) are dropped so the voice never
 * reads "asterisk asterisk". Works on token deltas: complete lines are judged whole; the line in progress is spoken
 * as it arrives unless it may be the start of a code fence or a table.
 */
export class SpeechFilter {
  private inFence = false;
  private line = "";
  private emittedOfLine = 0;

  push(delta: string): string {
    let out = "";
    this.line += delta;
    let nl: number;
    while ((nl = this.line.indexOf("\n")) >= 0) {
      const full = this.line.slice(0, nl);
      this.line = this.line.slice(nl + 1);
      out += this.completeLine(full);
      this.emittedOfLine = 0;
    }
    // the line still streaming: speak it now if it's ordinary prose (keeps first audio fast)
    if (!this.inFence && this.line && !/^\s*(```|~~~|\||\$\$|<)/.test(this.line) && !/^\s*`{1,2}$|^\s*~{1,2}$/.test(this.line)) {
      const fresh = this.line.slice(this.emittedOfLine);
      if (fresh) {
        out += SpeechFilter.clean(fresh, this.emittedOfLine === 0);
        this.emittedOfLine = this.line.length;
      }
    }
    return out;
  }

  flush(): string {
    const rest = this.line;
    this.line = "";
    const out = rest ? this.completeLine(rest) : "";
    this.emittedOfLine = 0;
    return out;
  }

  private completeLine(full: string): string {
    const trimmed = full.trim();
    if (/^(```|~~~)/.test(trimmed)) {
      this.inFence = !this.inFence;
      return " ";
    }
    if (this.inFence || /^\|/.test(trimmed) || /^\$\$/.test(trimmed) || /^-{3,}$|^\*{3,}$/.test(trimmed)) return " ";
    const unsaid = full.slice(this.emittedOfLine);
    const text = SpeechFilter.clean(unsaid, this.emittedOfLine === 0);
    return text.trim() ? text + (/[.!?:;,]\s*$/.test(text) ? " " : ". ") : " ";
  }

  static clean(s: string, lineStart: boolean): string {
    let t = s;
    if (lineStart) t = t.replace(/^\s*(#{1,6}\s+|>\s+|[-*+]\s+|\d+[.)]\s+)/, "");
    return t
      .replace(/\$[^$\n]*\$/g, "")                    // inline math
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")        // links → their text
      .replace(/[*_`~#]+/g, "")
      .replace(/\s{2,}/g, " ");
  }
}
