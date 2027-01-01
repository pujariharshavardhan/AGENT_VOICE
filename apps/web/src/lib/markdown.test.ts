import { describe, expect, it } from "vitest";
import { markdownToPlain, parseInline, parseMarkdown, safeHref } from "./markdown";

describe("markdown inline", () => {
  it("parses bold, em, code, strike and links", () => {
    expect(parseInline("a **b** *c* `d` ~~e~~")).toEqual([
      { t: "text", v: "a " },
      { t: "strong", c: [{ t: "text", v: "b" }] },
      { t: "text", v: " " },
      { t: "em", c: [{ t: "text", v: "c" }] },
      { t: "text", v: " " },
      { t: "code", v: "d" },
      { t: "text", v: " " },
      { t: "del", c: [{ t: "text", v: "e" }] },
    ]);
    expect(parseInline("[ISRO](https://isro.gov.in)")).toEqual([{ t: "link", href: "https://isro.gov.in", c: [{ t: "text", v: "ISRO" }] }]);
  });
  it("never links unsafe schemes", () => {
    expect(parseInline("[x](javascript:alert(1))")).toEqual([{ t: "text", v: "x" }]);
    expect(safeHref("data:text/html,hi")).toBeNull();
    expect(safeHref("mailto:a@b.c")).toBe("mailto:a@b.c");
  });
  it("autolinks bare URLs without trailing punctuation", () => {
    const r = parseInline("See https://docs.vllm.ai/en/latest.");
    expect(r[1]).toEqual({ t: "link", href: "https://docs.vllm.ai/en/latest", c: [{ t: "text", v: "https://docs.vllm.ai/en/latest" }] });
  });
  it("keeps snake_case words and escaped chars literal", () => {
    expect(parseInline(String.raw`my_var_name and \*not em\*`)).toEqual([{ t: "text", v: "my_var_name and *not em*" }]);
  });
  it("treats raw HTML as text", () => {
    expect(parseInline("<img src=x onerror=alert(1)>")).toEqual([{ t: "text", v: "<img src=x onerror=alert(1)>" }]);
  });
});

describe("markdown blocks", () => {
  it("parses headings, paragraphs, lists and rules", () => {
    const b = parseMarkdown("# Title\n\nSome *text*\nmore\n\n- one\n- two\n\n3. three\n4. four\n\n---");
    expect(b.map((x) => x.t)).toEqual(["h", "p", "list", "list", "hr"]);
    const ol = b[3]!;
    expect(ol.t === "list" && ol.ordered && ol.start).toBe(3);
    const ul = b[2]!;
    expect(ul.t === "list" && ul.items.length).toBe(2);
  });
  it("parses nested list items", () => {
    const b = parseMarkdown("- parent\n  - child a\n  - child b\n- sibling");
    const list = b[0]!;
    expect(list.t).toBe("list");
    if (list.t === "list") {
      expect(list.items).toHaveLength(2);
      expect(list.items[0]!.map((x) => x.t)).toEqual(["p", "list"]);
    }
  });
  it("parses fenced code, including an unclosed fence while streaming", () => {
    const closed = parseMarkdown("```ts\nconst a = 1;\n```\nafter");
    expect(closed[0]).toEqual({ t: "code", lang: "ts", text: "const a = 1;", open: false });
    expect(closed[1]!.t).toBe("p");
    const open = parseMarkdown("```python\nprint('hi')");
    expect(open[0]).toEqual({ t: "code", lang: "python", text: "print('hi')", open: true });
  });
  it("parses GFM tables with alignment", () => {
    const b = parseMarkdown("| Name | Qty |\n|:-----|----:|\n| a | 1 |\n| b | 2 |");
    const t = b[0]!;
    expect(t.t).toBe("table");
    if (t.t === "table") {
      expect(t.align).toEqual(["left", "right"]);
      expect(t.rows).toHaveLength(2);
      expect(t.rows[1]![1]).toEqual([{ t: "text", v: "2" }]);
    }
  });
  it("parses block quotes", () => {
    const b = parseMarkdown("> quoted **bold**\n> line two");
    expect(b[0]!.t).toBe("quote");
  });
  it("converts to plain text for speech/copy", () => {
    expect(markdownToPlain("## Hi\n**Bold** and [link](https://x.y) `code`\n- item")).toBe("Hi\nBold and link code\nitem");
  });
});

import { activitySummary, toolVerb, greeting } from "./activity";

describe("activity summary", () => {
  it("summarises tool calls in plain words, deduplicated", () => {
    expect(toolVerb("web.answer")).toBe("Looked it up");
    expect(toolVerb("web.search")).toBe("Searched the web");
    expect(toolVerb("web.fetch")).toBe("Read a page");
    expect(toolVerb("image.generate", true)).toBe("Creating an image");
    expect(
      activitySummary(
        [
          { tool: "web.search", status: "ok" },
          { tool: "web.search", status: "ok" },
          { tool: "web.fetch", status: "failed" },
        ],
        3,
      ),
    ).toBe("Searched the web · Read a page · 1 step failed · 3 sources");
  });
  it("greets by time of day", () => {
    expect(greeting(new Date("2026-11-28T09:00:00"))).toBe("Good morning");
    expect(greeting(new Date("2026-11-28T14:00:00"))).toBe("Good afternoon");
    expect(greeting(new Date("2026-11-28T20:00:00"))).toBe("Good evening");
  });
});
