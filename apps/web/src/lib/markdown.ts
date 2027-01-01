/**
 * Small, safe Markdown parser → AST (pure, unit-tested). Rendered to React elements by
 * components/Markdown.tsx — never to HTML strings, so model output cannot inject markup.
 *
 * Supports: ATX headings, paragraphs, **bold**, *em* or _em_, `code`, [links](https://…), bare URLs,
 * ~~strike~~, unordered/ordered lists (one nesting level by indent), > quotes, ``` fenced code
 * (an unclosed fence while streaming renders as code), GFM pipe tables, --- rules, hard breaks.
 */

export type Inline =
  | { t: "text"; v: string }
  | { t: "strong"; c: Inline[] }
  | { t: "em"; c: Inline[] }
  | { t: "del"; c: Inline[] }
  | { t: "code"; v: string }
  | { t: "link"; href: string; c: Inline[] }
  | { t: "br" };

export type Align = "left" | "center" | "right" | null;

export type Block =
  | { t: "h"; level: 1 | 2 | 3 | 4 | 5 | 6; c: Inline[] }
  | { t: "p"; c: Inline[] }
  | { t: "code"; lang: string; text: string; open: boolean; title?: string }
  | { t: "list"; ordered: boolean; start: number; items: Block[][] }
  | { t: "quote"; c: Block[] }
  | { t: "table"; head: Inline[][]; align: Align[]; rows: Inline[][][] }
  | { t: "hr" };

/** Only these schemes may become links. */
export function safeHref(href: string): string | null {
  const h = href.trim();
  if (/^(https?:|mailto:)/i.test(h)) return h;
  return null;
}

/* ---------- inline ---------- */

export function parseInline(src: string): Inline[] {
  const out: Inline[] = [];
  let buf = "";
  const flush = () => {
    if (buf) out.push({ t: "text", v: buf });
    buf = "";
  };
  let i = 0;
  while (i < src.length) {
    const ch = src[i]!;
    const rest = src.slice(i);

    // escapes
    if (ch === "\\" && i + 1 < src.length && /[\\`*_{}[\]()#+\-.!~|>]/.test(src[i + 1]!)) {
      buf += src[i + 1];
      i += 2;
      continue;
    }
    // hard break: two spaces + newline, or a lone newline inside a paragraph
    if (ch === "\n") {
      buf = buf.replace(/ +$/, "");
      flush();
      out.push({ t: "br" });
      i++;
      continue;
    }
    // inline code
    if (ch === "`") {
      const m = /^(`+)([\s\S]*?[^`])\1(?!`)/.exec(rest);
      if (m) {
        flush();
        out.push({ t: "code", v: m[2]!.replace(/^ (.*) $/, "$1") });
        i += m[0].length;
        continue;
      }
    }
    // strong / em / del
    const strong = /^(\*\*|__)(?=\S)([\s\S]*?\S)\1/.exec(rest);
    if (strong) {
      flush();
      out.push({ t: "strong", c: parseInline(strong[2]!) });
      i += strong[0].length;
      continue;
    }
    const del = /^~~(?=\S)([\s\S]*?\S)~~/.exec(rest);
    if (del) {
      flush();
      out.push({ t: "del", c: parseInline(del[1]!) });
      i += del[0].length;
      continue;
    }
    if (ch === "*" || (ch === "_" && !/\w/.test(src[i - 1] ?? ""))) {
      const em = ch === "*" ? /^\*(?=\S)([\s\S]*?\S)\*(?!\*)/.exec(rest) : /^_(?=\S)([\s\S]*?\S)_(?!\w)/.exec(rest);
      if (em) {
        flush();
        out.push({ t: "em", c: parseInline(em[1]!) });
        i += em[0].length;
        continue;
      }
    }
    // [text](href)
    if (ch === "[") {
      const m = /^\[([^\]]+)\]\(\s*<?((?:[^()\s>]|\([^()\s]*\))+)>?(?:\s+"[^"]*")?\s*\)/.exec(rest);
      if (m) {
        const href = safeHref(m[2]!);
        flush();
        if (href) out.push({ t: "link", href, c: parseInline(m[1]!) });
        else out.push(...parseInline(m[1]!));
        i += m[0].length;
        continue;
      }
    }
    // bare URL
    if ((ch === "h" || ch === "H") && /^https?:\/\//i.test(rest) && !/\w/.test(src[i - 1] ?? "")) {
      const m = /^https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"\]]/i.exec(rest);
      if (m) {
        flush();
        out.push({ t: "link", href: m[0], c: [{ t: "text", v: m[0] }] });
        i += m[0].length;
        continue;
      }
    }
    buf += ch;
    i++;
  }
  flush();
  return out;
}

/* ---------- blocks ---------- */

// ```lang                      — a code block
// ```html title="Landing page"  — a canvas artifact: streamed live into the side panel, shown as a card in chat
const RE_FENCE = /^ {0,3}(```+|~~~+)\s*([\w+#.-]*)(?:\s+title=["“]([^"”]{1,80})["”])?\s*$/;
const RE_H = /^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RE_HR = /^ {0,3}([-*_])(\s*\1){2,}\s*$/;
const RE_UL = /^(\s*)[-*+]\s+(.*)$/;
const RE_OL = /^(\s*)(\d{1,9})[.)]\s+(.*)$/;
const RE_QUOTE = /^ {0,3}>\s?(.*)$/;
const RE_TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function splitRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
  const cells: string[] = [];
  let cur = "";
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "\\" && s[i + 1] === "|") {
      cur += "|";
      i++;
    } else if (s[i] === "|") {
      cells.push(cur.trim());
      cur = "";
    } else cur += s[i];
  }
  cells.push(cur.trim());
  return cells;
}

function isBlockStart(line: string): boolean {
  return RE_FENCE.test(line) || RE_H.test(line) || RE_HR.test(line) || RE_UL.test(line) || RE_OL.test(line) || RE_QUOTE.test(line);
}

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n?/g, "\n").replace(/\t/g, "    ").split("\n");
  return parseLines(lines);
}

function parseLines(lines: string[]): Block[] {
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i]!;
    if (!line.trim()) {
      i++;
      continue;
    }

    const fence = RE_FENCE.exec(line);
    if (fence) {
      const marker = fence[1]!;
      const body: string[] = [];
      i++;
      let closed = false;
      while (i < lines.length) {
        if (lines[i]!.trim().startsWith(marker) && lines[i]!.trim().replace(/[`~]/g, "") === "") {
          closed = true;
          i++;
          break;
        }
        body.push(lines[i]!);
        i++;
      }
      blocks.push({ t: "code", lang: fence[2] ?? "", text: body.join("\n"), open: !closed, ...(fence[3] ? { title: fence[3] } : {}) });
      continue;
    }

    const h = RE_H.exec(line);
    if (h) {
      blocks.push({ t: "h", level: h[1]!.length as 1, c: parseInline(h[2]!) });
      i++;
      continue;
    }

    if (RE_HR.test(line)) {
      blocks.push({ t: "hr" });
      i++;
      continue;
    }

    // table: header row followed by a separator row
    if (line.includes("|") && i + 1 < lines.length && RE_TABLE_SEP.test(lines[i + 1]!)) {
      const head = splitRow(line);
      const align: Align[] = splitRow(lines[i + 1]!).map((c) =>
        c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : c.startsWith(":") ? "left" : null,
      );
      i += 2;
      const rows: Inline[][][] = [];
      while (i < lines.length && lines[i]!.includes("|") && lines[i]!.trim()) {
        const cells = splitRow(lines[i]!);
        rows.push(head.map((_, k) => parseInline(cells[k] ?? "")));
        i++;
      }
      blocks.push({ t: "table", head: head.map(parseInline), align: head.map((_, k) => align[k] ?? null), rows });
      continue;
    }

    if (RE_QUOTE.test(line)) {
      const body: string[] = [];
      while (i < lines.length && (RE_QUOTE.test(lines[i]!) || (lines[i]!.trim() && !isBlockStart(lines[i]!) && body.length))) {
        const m = RE_QUOTE.exec(lines[i]!);
        body.push(m ? m[1]! : lines[i]!);
        i++;
      }
      blocks.push({ t: "quote", c: parseLines(body) });
      continue;
    }

    const ul = RE_UL.exec(line);
    const ol = RE_OL.exec(line);
    if (ul || ol) {
      const ordered = !!ol && !ul;
      const baseIndent = (ul ?? ol)![1]!.length;
      const start = ordered ? Number(ol![2]) : 1;
      const items: string[][] = [];
      while (i < lines.length) {
        const l = lines[i]!;
        const mu = RE_UL.exec(l);
        const mo = RE_OL.exec(l);
        const m = ordered ? mo : mu;
        if (m && m[1]!.length <= baseIndent + 1) {
          items.push([ordered ? m[3]! : m[2]!]);
          i++;
          continue;
        }
        if (!l.trim()) {
          // blank line: continue the list only if the next line is still part of it
          const next = lines[i + 1];
          if (next !== undefined && (/^\s{2,}\S/.test(next) || (ordered ? RE_OL : RE_UL).test(next))) {
            i++;
            continue;
          }
          break;
        }
        if (/^\s{2,}\S/.test(l) || (!isBlockStart(l) && items.length)) {
          // nested content / lazy continuation
          items[items.length - 1]!.push(l.replace(/^\s{2,4}/, ""));
          i++;
          continue;
        }
        break;
      }
      blocks.push({
        t: "list",
        ordered,
        start,
        items: items.map((it) => {
          // a single-line item is just inline content
          if (it.length === 1) return [{ t: "p", c: parseInline(it[0]!) } as Block];
          return parseLines(it);
        }),
      });
      continue;
    }

    // paragraph: until a blank line or another block starts
    const para: string[] = [line.trim()];
    i++;
    while (i < lines.length && lines[i]!.trim() && !isBlockStart(lines[i]!) && !(lines[i]!.includes("|") && RE_TABLE_SEP.test(lines[i + 1] ?? ""))) {
      para.push(lines[i]!.trim());
      i++;
    }
    blocks.push({ t: "p", c: parseInline(para.join("\n")) });
  }
  return blocks;
}

/** Plain text of a markdown string (for "speak again" / copy-as-text). */
export function markdownToPlain(src: string): string {
  return src
    .replace(/^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/gm, "")
    .replace(/```[\s\S]*?(```|$)/g, " ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/(\*\*|__|~~)(.*?)\1/g, "$2")
    .replace(/(^|\W)[*_](\S.*?)[*_](?=\W|$)/g, "$1$2")
    .replace(/^\s*[-*+]\s+/gm, "")
    .replace(/^\s*>\s?/gm, "")
    .replace(/\|/g, " ")
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

const TEX: [RegExp, string][] = [
  [/\\sqrt\{([^{}]+)\}/g, "√($1)"], [/\\sqrt\s*(\w)/g, "√$1"], [/\\frac\{([^{}]+)\}\{([^{}]+)\}/g, "($1)/($2)"],
  [/\\times/g, "×"], [/\\cdot/g, "·"], [/\\div/g, "÷"], [/\\pm/g, "±"], [/\\leq?\b/g, "≤"], [/\\geq?\b/g, "≥"],
  [/\\neq?\b/g, "≠"], [/\\approx/g, "≈"], [/\\infty/g, "∞"], [/\\to\b|\\rightarrow/g, "→"], [/\\log/g, "log"],
  [/\\ln/g, "ln"], [/\\sum/g, "Σ"], [/\\pi\b/g, "π"], [/\\theta/g, "θ"], [/\\alpha/g, "α"], [/\\beta/g, "β"],
  [/\\lambda/g, "λ"], [/\\mu\b/g, "μ"], [/\\sigma/g, "σ"], [/\\Delta/g, "Δ"], [/\\ldots|\\dots/g, "…"],
  [/\\text\{([^{}]*)\}|\\mathrm\{([^{}]*)\}|\\operatorname\{([^{}]*)\}/g, "$1$2$3"], [/\\left|\\right/g, ""],
  [/\^\{?2\}?/g, "²"], [/\^\{?3\}?/g, "³"], [/\^\{([^{}]+)\}/g, "^($1)"], [/_\{([^{}]+)\}/g, "_$1"],
  [/\\,|\\;|\\!|\\ /g, " "], [/\\([{}])/g, "$1"],
];

/** Inline math → readable Unicode (√n, n², ≤ …). Only "$…$" spans that look like TeX change, so "$5 and $10" and
 *  code blocks are left alone. (The chat renders text, not TeX.) */
export function prettyMath(src: string): string {
  const parts = src.split(/(```[\s\S]*?(?:```|$))/);
  return parts
    .map((part, i) => {
      if (i % 2 === 1) return part;                                    // inside a code fence
      const tex = (m: string) => {
        let t = m;
        for (const [re, to] of TEX) t = t.replace(re, to);
        return t.replace(/\\([a-zA-Z]+)/g, "$1").replace(/[{}]/g, "").replace(/√\((\w)\)/g, "√$1");
      };
      return part
        .replace(/\$\$([^$]+)\$\$/g, (_, m: string) => tex(m))
        .replace(/\$([^$\n]{1,120}?)\$/g, (all, m: string) => (/[\\^_{}]/.test(m) ? tex(m) : all));
    })
    .join("");
}
