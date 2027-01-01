/** Renders the safe markdown AST (lib/markdown.ts) as React elements — no HTML strings. */
import { createContext, memo, useContext, useMemo, useState, type ReactNode } from "react";
import { Check, Code2, Copy, FileText, FolderOpen, Globe, Loader2 } from "lucide-react";
import { artifactKind, draftId } from "../lib/artifactStream";
import { projectOf } from "../lib/project";
import { useSession } from "../store/session";
import { setUi } from "../store/ui";
import { parseMarkdown, prettyMath, type Block, type Inline } from "../lib/markdown";
import { Highlight, themes } from "prism-react-renderer";
import { useUi } from "../store/ui";
import { cx } from "./ui";

function renderInline(nodes: Inline[], key = ""): ReactNode[] {
  return nodes.map((n, i) => {
    const k = `${key}${i}`;
    switch (n.t) {
      case "text":
        return n.v;
      case "br":
        return <br key={k} />;
      case "strong":
        return (
          <strong key={k} className="font-semibold text-ink">
            {renderInline(n.c, k)}
          </strong>
        );
      case "em":
        return <em key={k}>{renderInline(n.c, k)}</em>;
      case "del":
        return (
          <del key={k} className="text-muted">
            {renderInline(n.c, k)}
          </del>
        );
      case "code":
        return (
          <code key={k} className="rounded-[5px] bg-raised px-1.5 py-[1px] font-mono text-[0.88em] text-ink">
            {n.v}
          </code>
        );
      case "link":
        return (
          <a key={k} href={n.href} target="_blank" rel="noreferrer noopener" className="text-accent underline decoration-accent/40 underline-offset-[3px] hover:decoration-accent">
            {renderInline(n.c, k)}
          </a>
        );
    }
  });
}

const LANG_ALIASES: Record<string, string> = {
  py: "python", python3: "python", js: "javascript", node: "javascript", ts: "typescript", sh: "bash", shell: "bash",
  zsh: "bash", console: "bash", html: "markup", xml: "markup", svg: "markup", "c++": "cpp", cc: "cpp", h: "c",
  golang: "go", rs: "rust", kt: "kotlin", yml: "yaml", md: "markdown", "c#": "clike", csharp: "clike", cs: "clike",
};
const LANG_LABEL: Record<string, string> = {
  javascript: "JavaScript", typescript: "TypeScript", python: "Python", bash: "Shell", markup: "HTML", cpp: "C++",
  jsx: "JSX", tsx: "TSX", json: "JSON", sql: "SQL", css: "CSS", yaml: "YAML", go: "Go", rust: "Rust", java: "Java",
  kotlin: "Kotlin", swift: "Swift", c: "C", markdown: "Markdown",
};

function prismLang(lang: string): string {
  const l = lang.trim().toLowerCase();
  return LANG_ALIASES[l] ?? (l || "clike");
}

/** Forces dark code colouring inside an always-dark surface (the voice call stage), whatever the app theme. */
export const DarkCode = createContext(false);

/** Syntax-highlighted code, coloured for the current theme (Prism One Light / One Dark). */
function Highlighted({ text, lang }: { text: string; lang: string }) {
  const themeDark = useUi((s) => s.theme === "dark");
  const dark = useContext(DarkCode) || themeDark;
  return (
    <Highlight code={text.replace(/\n$/, "")} language={lang} theme={dark ? themes.oneDark : themes.oneLight}>
      {({ tokens, getLineProps, getTokenProps }) => (
        <pre className="code-block scroll-thin m-0 overflow-x-auto px-4 py-3.5 font-mono text-[13.5px] leading-[22px]">
          <code>
            {tokens.map((line, i) => (
              <div key={i} {...getLineProps({ line })} style={undefined}>
                {line.map((token, k) => {
                  const p = getTokenProps({ token });
                  return <span key={k} className={p.className} style={{ color: p.style?.color, fontStyle: p.style?.fontStyle }}>{p.children}</span>;
                })}
                {line.length === 1 && !line[0]!.content ? "\n" : null}
              </div>
            ))}
          </code>
        </pre>
      )}
    </Highlight>
  );
}

function CodeBlock({ lang, text, open }: { lang: string; text: string; open: boolean }) {
  const [copied, setCopied] = useState(false);
  const prism = prismLang(lang);
  const label = LANG_LABEL[prism] ?? (lang ? lang : "Code");
  return (
    <div className="group/code my-4 overflow-hidden rounded-[14px] border border-line bg-[var(--code-bg)]">
      <div className="flex h-9 items-center justify-between border-b border-line/70 bg-[var(--code-head)] pl-4 pr-1.5">
        <span className="text-[12px] font-medium text-muted">{label}</span>
        <button
          type="button"
          disabled={open}
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(text);
              setCopied(true);
              setTimeout(() => setCopied(false), 1500);
            } catch {
              /* clipboard blocked */
            }
          }}
          className="inline-flex h-7 items-center gap-1.5 rounded-control px-2 text-caption text-muted transition-colors duration-[120ms] hover:bg-raised hover:text-ink disabled:opacity-40"
          aria-label="Copy code"
        >
          {copied ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      {open ? (
        // still streaming: plain text (re-highlighting every token would flicker and cost CPU)
        <pre className="code-block scroll-thin m-0 overflow-x-auto px-4 py-3.5 font-mono text-[13.5px] leading-[22px] text-ink/90">
          <code>{text}</code>
        </pre>
      ) : (
        <Highlighted text={text} lang={prism} />
      )}
    </div>
  );
}

/** The turn whose answer is being rendered — titled blocks in it are live canvas artifacts. */
export const ArtifactTurn = createContext<string | null>(null);

/** A titled block (```html title="…") shows as a card in the chat; its content lives in the canvas. */
function ArtifactCard({ title, lang, text, open, index }: { title: string; lang: string; text: string; open: boolean; index: number }) {
  const turnId = useContext(ArtifactTurn);
  const key = turnId ? `${turnId}:${index}` : null;
  const realId = useSession((s) => (key ? s.streamedArtifacts[key] : undefined));
  const canvasId = useUi((s) => s.canvasId);
  if (!key) return <CodeBlock lang={lang} text={text} open={open} />;
  const target = realId ?? draftId(key);
  const showing = canvasId === target || canvasId === draftId(key);
  const kind = artifactKind(lang);
  const Icon = kind === "html" ? Globe : kind === "markdown" ? FileText : Code2;
  const lines = text ? text.split("\n").length : 0;
  const what = kind === "html" ? "Web page" : kind === "markdown" ? "Document" : LANG_LABEL[prismLang(lang)] ?? (lang || "Code");
  return (
    <button
      type="button"
      onClick={() => setUi({ canvasId: showing ? null : target, canvasVersion: null })}
      className={cx(
        "group/art my-3 flex w-full max-w-[540px] items-center gap-3 rounded-[16px] border bg-panel px-3.5 py-3 text-left transition-[border-color,box-shadow] duration-150",
        showing ? "border-focus shadow-[0_0_0_3px_rgb(37_99_235/0.10)]" : "border-line hover:border-focus/60",
      )}
      aria-label={`${showing ? "Close" : "Open"} ${title} in the canvas`}
    >
      <span className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-[12px] border border-line bg-raised text-ink">
        {open ? <Loader2 size={18} className="animate-spin text-accent" aria-hidden /> : <Icon size={18} aria-hidden />}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[14.5px] font-semibold text-ink">{title}</span>
        <span className="block text-[12.5px] text-muted">
          {open ? `Writing… ${lines} line${lines === 1 ? "" : "s"}` : `${what} · ${lines} line${lines === 1 ? "" : "s"}`}
        </span>
      </span>
      <span className="shrink-0 rounded-[9px] border border-line px-2.5 py-1 text-[12px] font-medium text-muted transition-colors group-hover/art:text-ink">
        {showing ? "Close" : "Open"}
      </span>
    </button>
  );
}

/** A multi-file project ("Brew Haven/index.html", "Brew Haven/style.css" …) as one card listing its files. */
function ProjectCard({ name, files, index }: { name: string; files: { path: string; open: boolean; lines: number }[]; index: number }) {
  const turnId = useContext(ArtifactTurn);
  const key = turnId ? `${turnId}:${index}` : null;
  const realId = useSession((s) => (key ? s.streamedArtifacts[key] : undefined));
  const canvasId = useUi((s) => s.canvasId);
  const canvasTitle = useSession((s) => (canvasId ? s.artifacts[canvasId]?.versions.at(-1)?.title : undefined));
  if (!key) return null;
  const target = realId ?? draftId(key);
  const showing = projectOf(canvasTitle)?.project === name;
  const writing = files.find((f) => f.open);
  const total = files.reduce((n, f) => n + f.lines, 0);
  return (
    <button
      type="button"
      onClick={() => setUi({ canvasId: showing ? null : target, canvasVersion: null })}
      className={cx(
        "group/art my-3 block w-full max-w-[540px] rounded-[16px] border bg-panel px-3.5 py-3 text-left transition-[border-color,box-shadow] duration-150",
        showing ? "border-focus shadow-[0_0_0_3px_rgb(37_99_235/0.10)]" : "border-line hover:border-focus/60",
      )}
      aria-label={`${showing ? "Close" : "Open"} the ${name} project in the canvas`}
    >
      <span className="flex items-center gap-3">
        <span className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-[12px] border border-line bg-raised text-ink">
          {writing ? <Loader2 size={18} className="animate-spin text-accent" aria-hidden /> : <FolderOpen size={18} aria-hidden />}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[14.5px] font-semibold text-ink">{name}</span>
          <span className="block text-[12.5px] text-muted">
            {writing ? `Writing ${writing.path}…` : `Project · ${files.length} file${files.length === 1 ? "" : "s"} · ${total} lines`}
          </span>
        </span>
        <span className="shrink-0 rounded-[9px] border border-line px-2.5 py-1 text-[12px] font-medium text-muted transition-colors group-hover/art:text-ink">
          {showing ? "Close" : "Open"}
        </span>
      </span>
      <span className="mt-2.5 flex flex-wrap gap-1.5 pl-14">
        {files.map((f) => (
          <span key={f.path} className={cx("rounded-[7px] border border-line px-1.5 py-0.5 font-mono text-[11.5px]", f.open ? "text-accent" : "text-muted")}>
            {f.path}
          </span>
        ))}
      </span>
    </button>
  );
}

const H_CLASS = {
  1: "mt-6 mb-3 text-[24px] leading-[32px] font-semibold tracking-tight",
  2: "mt-6 mb-2.5 text-[20px] leading-[28px] font-semibold tracking-tight",
  3: "mt-5 mb-2 text-[17px] leading-[26px] font-semibold",
  4: "mt-4 mb-1.5 text-[16px] leading-[24px] font-semibold",
  5: "mt-4 mb-1 text-[15px] font-semibold",
  6: "mt-4 mb-1 text-[14px] font-semibold text-muted",
} as const;

function renderBlocks(blocks: Block[], key = "", tight = false): ReactNode[] {
  return blocks.map((b, i) => {
    const k = `${key}${i}`;
    switch (b.t) {
      case "h": {
        const Tag = `h${Math.min(6, b.level + 1)}` as "h2";
        return (
          <Tag key={k} className={cx("text-ink first:mt-0", H_CLASS[b.level])}>
            {renderInline(b.c, k)}
          </Tag>
        );
      }
      case "p":
        return (
          <p key={k} className={cx(tight ? "my-0" : "my-3 first:mt-0 last:mb-0")}>
            {renderInline(b.c, k)}
          </p>
        );
      case "code":
        if (b.title) {
          const index = blocks.slice(0, i).filter((x) => x.t === "code" && x.title).length;
          const proj = projectOf(b.title);
          if (proj) {
            // one card for the whole project (its first file); the other files appear inside it
            const mine = blocks.filter((x): x is Extract<Block, { t: "code" }> => x.t === "code" && projectOf(x.title)?.project === proj.project);
            if (mine[0] !== b) return null;
            return (
              <ProjectCard
                key={k}
                name={proj.project}
                index={index}
                files={mine.map((x) => ({ path: projectOf(x.title)!.path, open: x.open, lines: x.text ? x.text.split("\n").length : 0 }))}
              />
            );
          }
          return <ArtifactCard key={k} title={b.title} lang={b.lang} text={b.text} open={b.open} index={key ? 999 + index : index} />;
        }
        return <CodeBlock key={k} lang={b.lang} text={b.text} open={b.open} />;
      case "hr":
        return <hr key={k} className="my-6 border-line" />;
      case "quote":
        return (
          <blockquote key={k} className="my-4 border-l-2 border-line pl-4 text-muted">
            {renderBlocks(b.c, k)}
          </blockquote>
        );
      case "list": {
        const Tag = b.ordered ? "ol" : "ul";
        return (
          <Tag
            key={k}
            start={b.ordered && b.start !== 1 ? b.start : undefined}
            className={cx("my-3 space-y-1.5 pl-6 first:mt-0 last:mb-0", b.ordered ? "list-decimal marker:text-muted" : "list-disc marker:text-dim")}
          >
            {b.items.map((it, j) => (
              <li key={`${k}-${j}`} className="pl-1">
                {renderBlocks(it, `${k}-${j}-`, true)}
              </li>
            ))}
          </Tag>
        );
      }
      case "table":
        return (
          <div key={k} className="scroll-thin my-4 overflow-x-auto rounded-card border border-line">
            <table className="w-full border-collapse text-[14px] leading-[22px]">
              <thead className="bg-raised/60">
                <tr>
                  {b.head.map((h, j) => (
                    <th key={j} scope="col" className="border-b border-line px-3 py-2 text-left font-semibold text-ink" style={{ textAlign: b.align[j] ?? "left" }}>
                      {renderInline(h, `${k}h${j}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {b.rows.map((r, ri) => (
                  <tr key={ri} className="border-b border-line last:border-0">
                    {r.map((c, ci) => (
                      <td key={ci} className="tnum px-3 py-2 align-top text-ink/90" style={{ textAlign: b.align[ci] ?? "left" }}>
                        {renderInline(c, `${k}r${ri}c${ci}`)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
    }
  });
}

/** Answer text. `caret` shows the soft streaming caret after the last block. */
export const Markdown = memo(function Markdown({ text, caret = false, className }: { text: string; caret?: boolean; className?: string }) {
  const blocks = useMemo(() => parseMarkdown(prettyMath(text)), [text]);
  return (
    <div className={cx("md text-[16px] leading-[1.7] text-ink", caret && "md-caret", className)}>
      {renderBlocks(blocks)}
    </div>
  );
});
