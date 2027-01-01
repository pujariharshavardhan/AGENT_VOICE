import { describe, expect, it } from "vitest";
import {
  linkCitations,
  parseCitations,
  prepareReport,
  readResearchResult,
  renumberCitations,
  sourceStatus,
  splitSourcesSection,
  superscript,
} from "./citations";

describe("citations", () => {
  it("parses distinct markers in order of first use, ignoring link labels", () => {
    expect(parseCitations("A [3]. B [1, 3] and [2;4]. See [docs](https://x.io) [5]")).toEqual([3, 1, 2, 4, 5]);
    expect(parseCitations("no markers")).toEqual([]);
  });

  it("renumbers by first use and drops unknown numbers", () => {
    const { text, mapping } = renumberCitations("Alpha [3]. Beta [1, 9] and [3][3]. Gamma [9]. Delta [2;1].", [1, 2, 3]);
    expect(text).toBe("Alpha [1]. Beta [2] and [1]. Gamma. Delta [2][3].");
    expect([...mapping.entries()]).toEqual([
      [3, 1],
      [1, 2],
      [2, 3],
    ]);
  });

  it("leaves markdown links alone", () => {
    expect(renumberCitations("[2](https://a.b) x [2]", [2]).text).toBe("[2](https://a.b) x [1]");
  });

  it("splits a trailing sources section", () => {
    const md = "Body text [1].\n\n## Sources\n\n1. [A](https://a.example)";
    expect(splitSourcesSection(md)).toEqual({ body: "Body text [1].", tail: "## Sources\n\n1. [A](https://a.example)" });
    expect(splitSourcesSection("Just body\n").tail).toBe("");
  });

  it("links markers to their source with a superscript label", () => {
    const out = linkCitations("Fact [1]. Other [12]. Missing [3].", [
      { n: 1, url: "https://a.example/x", title: "A" },
      { n: 12, url: "https://b.example/(y)", title: "B" },
    ]);
    expect(out).toBe("Fact [¹](https://a.example/x). Other [¹²](https://b.example/%28y%29). Missing [3].");
    expect(superscript(2025)).toBe("²⁰²⁵");
  });

  it("classifies verification status", () => {
    expect(sourceStatus({ n: 1, url: "u", title: "t", verified: 2, unverified: 0 })).toBe("verified");
    expect(sourceStatus({ n: 1, url: "u", title: "t", verified: 0, unverified: 1 })).toBe("unverified");
    expect(sourceStatus({ n: 1, url: "u", title: "t", verified: 1, unverified: 1 })).toBe("partial");
    expect(sourceStatus({ n: 1, url: "u", title: "t" })).toBe("none");
  });

  it("reads a task result defensively and prepares a consistent report", () => {
    expect(readResearchResult({ summary: "x" })).toBeNull();
    expect(readResearchResult(null)).toBeNull();
    const res = readResearchResult({
      summary: "S",
      report_md: "Wind [2]. Solar [1]. Bad [7].\n\n## Sources\n\n1. [Solar](https://s.example)\n2. [Wind](https://w.example)",
      sources: [
        { n: 1, url: "https://s.example", title: "Solar", verified: 1, unverified: 0 },
        { n: 2, url: "https://w.example", title: "Wind", verified: 0, unverified: 1 },
        { n: 3, url: "https://u.example", title: "Uncited", verified: 1 },
        { bogus: true },
      ],
      findings_count: 3,
      unverified_count: 1,
      confidence: 0.6,
      confidence_label: "medium",
    })!;
    expect(res.sources).toHaveLength(3);
    const prep = prepareReport(res);
    expect(prep.body).toBe("Wind [1]. Solar [2]. Bad.");
    expect(prep.sources.map((s) => [s.n, s.title, s.cited])).toEqual([
      [1, "Wind", true],
      [2, "Solar", true],
      [3, "Uncited", false],
    ]);
    expect(prep.linked).toBe("Wind [¹](https://w.example). Solar [²](https://s.example). Bad.");
  });
});

describe("citations + markdown", () => {
  it("linked markers parse as Markdown links", async () => {
    const { parseInline } = await import("./markdown");
    const out = parseInline(linkCitations("Fact [1].", [{ n: 1, url: "https://a.example/(x)", title: "A" }]));
    expect(out[1]).toEqual({ t: "link", href: "https://a.example/%28x%29", c: [{ t: "text", v: "¹" }] });
  });
});

describe("readResearchResult source safety", () => {
  it("drops sources whose URL is not http(s)", () => {
    const r = readResearchResult({
      report_md: "Body [1].",
      sources: [
        { n: 1, url: "javascript:alert(1)", title: "x" },
        { n: 2, url: "https://ok.example/a", title: "ok" },
      ],
    });
    expect(r?.sources.map((s) => s.url)).toEqual(["https://ok.example/a"]);
  });
});
