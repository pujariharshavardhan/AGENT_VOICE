import { describe, expect, it } from "vitest";
import { buildPage, collectProject, projectOf, zipFiles } from "./project";
import type { ArtifactEntry } from "../store/sessionReducer";

const entry = (id: string, title: string, content: string, version = 1, streaming = false): ArtifactEntry => ({
  id, turnId: "t1", versions: [{ id, version, kind: title.endsWith(".html") ? "html" : "code", title, content, streaming }],
});

describe("multi-file projects", () => {
  it("parses <Project>/<path> titles", () => {
    expect(projectOf("Brew Haven/index.html")).toEqual({ project: "Brew Haven", path: "index.html" });
    expect(projectOf("Landing page")).toBeNull();
  });

  it("collects a project's files, saved versions over drafts, index first", () => {
    const files = collectProject({
      "draft:t1:0": entry("draft:t1:0", "Shop/index.html", "<h1>draft</h1>"),
      art_a: entry("art_a", "Shop/index.html", "<h1>saved</h1>", 2),
      art_b: entry("art_b", "Shop/style.css", "h1{color:red}"),
      art_c: entry("art_c", "Shop/menu.html", "<p>menu</p>"),
      art_x: entry("art_x", "Other/index.html", "<p>no</p>"),
    }, "Shop");
    expect(files.map((f) => f.path)).toEqual(["index.html", "menu.html", "style.css"]);
    expect(files[0]!.content).toBe("<h1>saved</h1>");
  });

  it("builds a preview page with local CSS/JS inlined and page links wired", () => {
    const files = [
      { path: "index.html", artifactId: "a", content: '<html><head><link rel="stylesheet" href="style.css"></head><body><a href="menu.html">Menu</a><script src="./app.js"></script></body></html>', streaming: false, version: 1 },
      { path: "menu.html", artifactId: "b", content: "<p>menu</p>", streaming: false, version: 1 },
      { path: "style.css", artifactId: "c", content: "a{color:green}", streaming: false, version: 1 },
      { path: "app.js", artifactId: "d", content: "console.log('hi')", streaming: false, version: 1 },
    ];
    const html = buildPage(files, "index.html");
    expect(html).toContain("a{color:green}");
    expect(html).toContain("console.log('hi')");
    expect(html).not.toContain('href="style.css"');
    expect(html).toContain("ayraPage");
    expect(buildPage(files, "menu.html")).toContain("<p>menu</p>");
  });

  it("zips files with valid headers", async () => {
    const z = new Uint8Array(await zipFiles([{ path: "index.html", content: "<h1>hi</h1>" }], "Shop").arrayBuffer());
    expect([z[0], z[1], z[2], z[3]]).toEqual([0x50, 0x4b, 0x03, 0x04]);                 // PK\3\4
    expect(new TextDecoder().decode(z)).toContain("Shop/index.html");
  });
});
