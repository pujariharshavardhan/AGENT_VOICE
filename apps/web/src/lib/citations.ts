/** Pure helpers for numbered-citation reports (research_web task results).
 *
 * A report is Markdown whose sentences end in markers like `[2]` or `[1, 3]`. The server already renumbers them,
 * but the UI never trusts that blindly: markers pointing at a missing source are dropped, numbering is made
 * sequential by first use, and the server's own trailing "## Sources" list is split off so the component can
 * render a richer list (verified / unverified badges). */

export type ResearchSource = {
  n: number;
  url: string;
  title: string;
  cited?: boolean;
  findings?: number;
  verified?: number;
  unverified?: number;
};

export type ResearchResult = {
  summary: string;
  report_md: string;
  sources: ResearchSource[];
  findings_count: number;
  unverified_count: number;
  confidence: number | null;
  confidence_label: string | null;
  uncited_sentences: string[];
};

const CITE_GROUP = /\[(\s*\d+\s*(?:[,;]\s*\d+\s*)*)\]/g;
const SOURCES_HEADING = /^\s{0,3}#{1,6}\s*(sources|references|bibliography|citations|works cited)\b.*$/im;

/** Distinct citation numbers in order of first appearance. Ignores Markdown link labels like `[text](url)`. */
export function parseCitations(md: string): number[] {
  const out: number[] = [];
  for (const m of md.matchAll(CITE_GROUP)) {
    const after = md[(m.index ?? 0) + m[0].length];
    if (after === "(") continue;
    for (const part of m[1]!.split(/[,;]/)) {
      const n = Number.parseInt(part.trim(), 10);
      if (Number.isFinite(n) && !out.includes(n)) out.push(n);
    }
  }
  return out;
}

/** Keep only markers whose number is in `valid`, renumber them 1..k by first use, collapse repeats.
 * Returns the rewritten text and the old→new mapping. */
export function renumberCitations(md: string, valid: Iterable<number>): { text: string; mapping: Map<number, number> } {
  const ok = new Set(valid);
  const mapping = new Map<number, number>();
  const DROP = "\u0000";
  let text = md.replace(CITE_GROUP, (whole, inner: string, offset: number, src: string) => {
    if (src[offset + whole.length] === "(") return whole; // a Markdown link label, not a citation
    const nums: number[] = [];
    for (const part of inner.split(/[,;]/)) {
      const n = Number.parseInt(part.trim(), 10);
      if (!ok.has(n)) continue;
      if (!mapping.has(n)) mapping.set(n, mapping.size + 1);
      const m = mapping.get(n)!;
      if (!nums.includes(m)) nums.push(m);
    }
    return nums.length ? nums.sort((a, b) => a - b).map((x) => `[${x}]`).join("") : DROP;
  });
  text = text.replace(/[ \t]*\u0000/g, "").replace(/(\[\d+\])(?:\1)+/g, "$1");
  return { text, mapping };
}

/** Split off a trailing source list ("## Sources", "## References"…) so it can be rendered separately. */
export function splitSourcesSection(md: string): { body: string; tail: string } {
  const m = SOURCES_HEADING.exec(md);
  if (!m) return { body: md.trimEnd(), tail: "" };
  return { body: md.slice(0, m.index).trimEnd(), tail: md.slice(m.index).trim() };
}

const SUP: Record<string, string> = { "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹" };
export const superscript = (n: number): string => String(n).replace(/\d/g, (d) => SUP[d] ?? d);

/** Turn `[n]` markers into Markdown links to the source URL (superscript label, so the Markdown inline parser
 * accepts it as a link). Markers with no http(s) source stay as plain text. */
export function linkCitations(md: string, sources: ResearchSource[]): string {
  const byN = new Map(sources.map((s) => [s.n, s]));
  return md.replace(/\[(\d+)\](?!\()/g, (whole, d: string) => {
    const s = byN.get(Number(d));
    if (!s || !/^https?:\/\//i.test(s.url)) return whole;
    return `[${superscript(s.n)}](${s.url.replace(/[()\s]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase().padStart(2, "0"))})`;
  });
}

/** Normalise a (possibly re-ordered) source list so numbers are 1..k in citation order, then append any
 * uncited sources. Used when the client renumbers the body itself. */
export function reorderSources(sources: ResearchSource[], mapping: Map<number, number>): ResearchSource[] {
  const cited = sources.filter((s) => mapping.has(s.n)).map((s) => ({ ...s, n: mapping.get(s.n)!, cited: true }));
  cited.sort((a, b) => a.n - b.n);
  const rest = sources.filter((s) => !mapping.has(s.n)).map((s, i) => ({ ...s, n: cited.length + i + 1, cited: false }));
  return [...cited, ...rest];
}

/** Verification badge for a source. */
export function sourceStatus(s: ResearchSource): "verified" | "partial" | "unverified" | "none" {
  const v = s.verified ?? 0;
  const u = s.unverified ?? 0;
  if (v + u === 0) return "none";
  if (u === 0) return "verified";
  return v === 0 ? "unverified" : "partial";
}

const num = (x: unknown, d = 0): number => (typeof x === "number" && Number.isFinite(x) ? x : d);
const str = (x: unknown): string => (typeof x === "string" ? x : "");

/** Defensive reader for an untyped task.result. Returns null when it is not a research report. */
export function readResearchResult(raw: unknown): ResearchResult | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.report_md !== "string" || !r.report_md.trim()) return null;
  const sources: ResearchSource[] = Array.isArray(r.sources)
    ? r.sources.flatMap((s, i) => {
        if (!s || typeof s !== "object") return [];
        const o = s as Record<string, unknown>;
        const url = str(o.url);
        // sources come from web pages the model read: only http(s) links may become clickable hrefs
        if (!url || !/^https?:\/\//i.test(url.trim())) return [];
        return [{
          n: num(o.n, i + 1),
          url,
          title: str(o.title) || url,
          cited: o.cited !== false,
          findings: num(o.findings),
          verified: num(o.verified),
          unverified: num(o.unverified),
        }];
      })
    : [];
  return {
    summary: str(r.summary),
    report_md: r.report_md,
    sources,
    findings_count: num(r.findings_count),
    unverified_count: num(r.unverified_count),
    confidence: typeof r.confidence === "number" ? r.confidence : null,
    confidence_label: str(r.confidence_label) || null,
    uncited_sentences: Array.isArray(r.uncited_sentences) ? r.uncited_sentences.filter((x): x is string => typeof x === "string") : [],
  };
}

/** Everything the component needs: body with clean numbering + linked markers, and the matching source list. */
export function prepareReport(res: ResearchResult): { body: string; linked: string; sources: ResearchSource[] } {
  const { body } = splitSourcesSection(res.report_md);
  const { text, mapping } = renumberCitations(body, res.sources.map((s) => s.n));
  const sources = reorderSources(res.sources, mapping);
  return { body: text, linked: linkCitations(text, sources), sources };
}
