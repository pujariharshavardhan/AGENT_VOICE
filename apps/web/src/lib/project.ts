/**
 * Multi-file projects in the canvas. Files written as titled blocks named "<Project>/<path>" —
 * ```html title="Brew Haven/index.html"```, ```css title="Brew Haven/style.css"``` — form one project:
 * file tabs, a preview where pages, stylesheets and scripts work together (links between pages navigate inside the
 * preview), and a .zip download. Each file is still its own versioned artifact.
 */
import type { Artifact } from "../contracts/events";
import type { ArtifactEntry } from "../store/sessionReducer";
import { isDraftId } from "./artifactStream";

export interface ProjectFile {
  path: string;            // "index.html", "css/style.css"
  artifactId: string;
  content: string;
  language?: string;
  streaming: boolean;
  version: number;
}

export function projectOf(title: string | undefined | null): { project: string; path: string } | null {
  const m = /^([^/]{1,60})\/(.{1,120})$/.exec((title ?? "").trim());
  return m ? { project: m[1]!.trim(), path: m[2]!.trim().replace(/^\.?\//, "") } : null;
}

/** Every file of a project in the session (saved versions win over the live drafts they came from). */
export function collectProject(artifacts: Record<string, ArtifactEntry>, project: string): ProjectFile[] {
  const byPath = new Map<string, ProjectFile>();
  for (const e of Object.values(artifacts)) {
    const v: Artifact | undefined = e.versions[e.versions.length - 1];
    const p = projectOf(v?.title);
    if (!v || !p || p.project !== project) continue;
    const f: ProjectFile = { path: p.path, artifactId: v.id, content: v.content, language: v.language,
                             streaming: !!v.streaming, version: v.version };
    const prev = byPath.get(p.path);
    const better = !prev || (isDraftId(prev.artifactId) && !isDraftId(f.artifactId) && !f.streaming)
      || (isDraftId(prev.artifactId) === isDraftId(f.artifactId) && f.version >= prev.version)
      || (f.streaming && !prev.streaming && isDraftId(f.artifactId));      // a newer rewrite being streamed now
    if (better) byPath.set(p.path, f);
  }
  const order = (x: string) => (/^index\.html?$/i.test(x) ? 0 : /\.html?$/i.test(x) ? 1 : /\.css$/i.test(x) ? 2 : /\.js$/i.test(x) ? 3 : 4);
  return [...byPath.values()].sort((a, b) => order(a.path) - order(b.path) || a.path.localeCompare(b.path));
}

const norm = (p: string) => p.replace(/^\.?\//, "").replace(/\?.*$/, "").replace(/#.*$/, "");

/**
 * One page of the project as a self-contained document for the sandboxed preview: local stylesheets and scripts
 * are inlined, and clicks on links to other local pages are sent to the canvas (which swaps the page).
 */
export function buildPage(files: ProjectFile[], page: string): string {
  const get = (p: string) => files.find((f) => f.path.toLowerCase() === norm(p).toLowerCase());
  const html = get(page)?.content ?? files.find((f) => /\.html?$/i.test(f.path))?.content ?? "";
  let out = html
    .replace(/<link\b[^>]*rel=["']?stylesheet["']?[^>]*href=["']([^"']+)["'][^>]*>|<link\b[^>]*href=["']([^"']+)["'][^>]*rel=["']?stylesheet["']?[^>]*>/gi,
      (tag, a: string | undefined, b: string | undefined) => {
        const f = get(a ?? b ?? "");
        return f ? `<style data-file="${f.path}">\n${f.content}\n</style>` : tag;
      })
    .replace(/<script\b([^>]*)\bsrc=["']([^"']+)["']([^>]*)>\s*<\/script>/gi, (tag, pre: string, src: string, post: string) => {
      const f = get(src);
      if (!f) return tag;
      const type = /type=["']module["']/i.test(pre + post) ? ' type="module"' : "";
      return `<script${type} data-file="${f.path}">\n${f.content.replace(/<\/script/gi, "<\\/script")}\n</script>`;
    });
  const pages = files.filter((f) => /\.html?$/i.test(f.path)).map((f) => f.path);
  const nav = `<script>(function(){var pages=${JSON.stringify(pages)};document.addEventListener("click",function(e){` +
    `var a=e.target&&e.target.closest?e.target.closest("a[href]"):null;if(!a)return;var h=a.getAttribute("href")||"";` +
    `if(/^(https?:|mailto:|tel:|#)/i.test(h))return;var p=h.replace(/^\\.?\\//,"").split("#")[0].split("?")[0];` +
    `if(pages.indexOf(p)>=0){e.preventDefault();parent.postMessage({ayraPage:p},"*");}},true);})();</script>`;
  return /<\/body>/i.test(out) ? out.replace(/<\/body>/i, `${nav}</body>`) : out + nav;
}

/* ------------------------------------------------------------------ .zip (stored, no compression) */
const CRC = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();
function crc32(b: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < b.length; i++) c = CRC[(c ^ b[i]!) & 0xff]! ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

export function zipFiles(files: { path: string; content: string }[], folder: string): Blob {
  const enc = new TextEncoder();
  const parts: Uint8Array[] = [];
  const central: Uint8Array[] = [];
  let offset = 0;
  for (const f of files) {
    const name = enc.encode(`${folder}/${f.path}`);
    const data = enc.encode(f.content);
    const crc = crc32(data);
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(4, 20, true);
    local.setUint16(6, 0x0800, true);                 // UTF-8 names
    local.setUint32(14, crc, true);
    local.setUint32(18, data.length, true);
    local.setUint32(22, data.length, true);
    local.setUint16(26, name.length, true);
    parts.push(new Uint8Array(local.buffer), name, data);
    const cen = new DataView(new ArrayBuffer(46));
    cen.setUint32(0, 0x02014b50, true);
    cen.setUint16(4, 20, true);
    cen.setUint16(6, 20, true);
    cen.setUint16(8, 0x0800, true);
    cen.setUint32(16, crc, true);
    cen.setUint32(20, data.length, true);
    cen.setUint32(24, data.length, true);
    cen.setUint16(28, name.length, true);
    cen.setUint32(42, offset, true);
    central.push(new Uint8Array(cen.buffer), name);
    offset += 30 + name.length + data.length;
  }
  const size = central.reduce((n, c) => n + c.length, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, size, true);
  end.setUint32(16, offset, true);
  return new Blob([...parts, ...central, new Uint8Array(end.buffer)] as BlobPart[], { type: "application/zip" });
}
