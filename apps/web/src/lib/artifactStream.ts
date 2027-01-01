/**
 * Live artifacts: a titled fenced block in an answer — ```html title="Landing page" — is a canvas artifact.
 *
 * While the answer streams, each titled block becomes a *draft* artifact (id "draft:<turnId>:<n>") whose content
 * grows token by token, so the canvas shows the code being written live. When the turn ends the server saves the
 * block as a real, versioned artifact and links it back with streamKey "<turnId>:<n>"; the canvas then switches to
 * the saved one (Run, Edit, versions). The chat shows a compact card instead of the raw block.
 */
import type { Artifact } from "../contracts/events";
import { parseMarkdown } from "./markdown";

export interface StreamedBlock {
  key: string;            // "<turnId>:<n>"
  index: number;
  title: string;
  lang: string;
  content: string;
  open: boolean;          // still being written
}

const HTML_LANGS = new Set(["html", "htm", "xhtml", "svg"]);
const DOC_LANGS = new Set(["markdown", "md", "mdx", "text", "txt"]);
const RUNNABLE = new Set(["python", "py", "javascript", "js", "node"]);

export function artifactKind(lang: string): Artifact["kind"] {
  const l = lang.toLowerCase();
  return HTML_LANGS.has(l) ? "html" : DOC_LANGS.has(l) ? "markdown" : "code";
}

/** Titled blocks in answer order (top level only — the model writes artifacts at the top level). */
export function streamedBlocks(turnId: string, text: string): StreamedBlock[] {
  if (!text.includes("title=")) return [];
  const out: StreamedBlock[] = [];
  for (const b of parseMarkdown(text)) {
    if (b.t === "code" && b.title) {
      const index = out.length;
      out.push({ key: `${turnId}:${index}`, index, title: b.title, lang: b.lang, content: b.text, open: b.open });
    }
  }
  return out;
}

export const draftId = (key: string) => `draft:${key}`;
export const isDraftId = (id: string | null | undefined) => !!id && id.startsWith("draft:");

export function draftArtifact(b: StreamedBlock): Artifact {
  const kind = artifactKind(b.lang);
  return {
    id: draftId(b.key),
    version: 0,
    kind,
    title: b.title,
    language: kind === "code" ? b.lang.toLowerCase() || undefined : kind === "html" ? "html" : "markdown",
    content: b.content,
    runnable: RUNNABLE.has(b.lang.toLowerCase()),
    streaming: b.open,
  };
}
