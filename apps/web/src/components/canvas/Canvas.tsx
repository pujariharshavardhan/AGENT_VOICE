/**
 * Canvas — a resizable right panel for artifacts (code, documents, HTML, markdown), like
 * Claude Artifacts / ChatGPT Canvas. Lazy-loaded with its syntax highlighter.
 * HTML previews run in a sandboxed iframe (allow-scripts only — never same-origin).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { Highlight, themes } from "prism-react-renderer";
import { Check, Code2, Copy, Download, Eye, Pencil, Play, X, Loader2 } from "lucide-react";
import type { Artifact } from "../../contracts/events";
import { api } from "../../lib/api";
import { dispatch, useSession } from "../../store/session";
import { setUi, useUi } from "../../store/ui";
import { useMediaQuery } from "../../lib/hooks";
import { isDraftId } from "../../lib/artifactStream";
import { buildPage, collectProject, projectOf, zipFiles } from "../../lib/project";
import { Markdown } from "../Markdown";
import { cx } from "../ui";

const EXT: Record<string, string> = {
  python: "py",
  typescript: "ts",
  javascript: "js",
  tsx: "tsx",
  jsx: "jsx",
  html: "html",
  css: "css",
  json: "json",
  bash: "sh",
  shell: "sh",
  sql: "sql",
  go: "go",
  rust: "rs",
  java: "java",
  markdown: "md",
};

function fileName(a: Artifact): string {
  const base = a.title.replace(/[^\w.-]+/g, "_").slice(0, 60) || "artifact";
  if (/\.\w{1,5}$/.test(base)) return base;
  const ext = a.kind === "markdown" || a.kind === "document" ? "md" : a.kind === "html" ? "html" : (EXT[(a.language ?? "").toLowerCase()] ?? "txt");
  return `${base}.${ext}`;
}

function prismLang(a: Artifact): string {
  if (a.kind === "html") return "markup";
  if (a.kind === "markdown" || a.kind === "document") return "markdown";
  const l = (a.language ?? "").toLowerCase();
  return l === "html" ? "markup" : l === "shell" || l === "sh" ? "bash" : l || "clike";
}

function CodeView({ artifact }: { artifact: Artifact }) {
  const dark = useUi((s) => s.theme === "dark");
  return (
    <Highlight code={artifact.content.replace(/\n$/, "")} language={prismLang(artifact)} theme={dark ? themes.oneDark : themes.oneLight}>
      {({ className, style, tokens, getLineProps, getTokenProps }) => (
        <pre className={cx(className, "code-block m-0 min-h-full overflow-auto p-4 font-mono text-[13px] leading-[21px]")} style={{ ...style, background: "transparent" }}>
          {tokens.map((line, i) => (
            <div key={i} {...getLineProps({ line })} className="table-row">
              <span className="table-cell select-none pr-4 text-right text-dim" style={{ minWidth: 36 }}>
                {i + 1}
              </span>
              <span className="table-cell whitespace-pre">
                {line.map((token, k) => (
                  <span key={k} {...getTokenProps({ token })} />
                ))}
              </span>
            </div>
          ))}
        </pre>
      )}
    </Highlight>
  );
}

export default function Canvas() {
  const id = useUi((s) => s.canvasId);
  const wantVersion = useUi((s) => s.canvasVersion);
  const entry = useSession((s) => (id ? s.artifacts[id] : undefined));
  const phone = useMediaQuery("(max-width: 767px)");
  const [width, setWidth] = useState(() => Math.round(Math.min(720, Math.max(420, window.innerWidth * 0.42))));
  const [tab, setTab] = useState<"preview" | "code">("preview");
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState<"save" | "run" | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const dragging = useRef(false);

  const versions = entry?.versions ?? [];
  const artifact = useMemo(
    () => versions.find((v) => v.version === wantVersion) ?? versions[versions.length - 1] ?? null,
    [versions, wantVersion],
  );
  // multi-file project ("Brew Haven/index.html", "Brew Haven/style.css" …): file tabs + a combined preview
  const proj = projectOf(artifact?.title);
  const allArtifacts = useSession((s) => s.artifacts);
  const files = useMemo(() => (proj ? collectProject(allArtifacts, proj.project) : []), [allArtifacts, proj?.project]); // eslint-disable-line react-hooks/exhaustive-deps
  const projectPages = files.filter((f) => /\.html?$/i.test(f.path)).map((f) => f.path);
  const [page, setPage] = useState("index.html");
  const frame = useRef<HTMLIFrameElement>(null);
  useEffect(() => {
    const onMsg = (e: MessageEvent) => {
      const p = (e.data as { ayraPage?: unknown } | null)?.ayraPage;
      if (e.source === frame.current?.contentWindow && typeof p === "string") setPage(p);
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, []);
  const shownPage = projectPages.includes(page) ? page : (projectPages.find((p) => /^index\.html?$/i.test(p)) ?? projectPages[0] ?? "");
  const isPageFile = !proj || /\.(html?|md|markdown)$/i.test(proj.path);

  const previewable =
    (artifact && (artifact.kind === "html" || artifact.kind === "markdown" || artifact.kind === "document")) || (!!proj && projectPages.length > 0);
  const draft_ = isDraftId(id);
  const writing = proj ? files.some((f) => f.streaming) || !!artifact?.streaming : !!artifact?.streaming;
  const savedId = useSession((s) => (draft_ && id ? s.streamedArtifacts[id.slice("draft:".length)] : undefined));
  const scroller = useRef<HTMLDivElement>(null);

  // a live draft has been saved: show the saved artifact (Run, Edit, versions) in its place
  useEffect(() => {
    if (savedId) setUi({ canvasId: savedId, canvasVersion: null });
  }, [savedId]);

  // while it's being written: show the code and follow the newest line; when done, show the result
  useEffect(() => {
    if (writing) {
      setTab("code");
      const el = scroller.current;
      if (el) el.scrollTop = el.scrollHeight;
    }
  }, [writing, artifact?.content]);
  const wasWriting = useRef(false);
  useEffect(() => {
    if (wasWriting.current && !writing) {
      // finished: a website project opens on its home page, in the preview
      const home = proj ? files.find((f) => /^index\.html?$/i.test(f.path)) ?? files.find((f) => /\.html?$/i.test(f.path)) : null;
      if (home && home.artifactId !== id) {
        setPage(home.path);
        setUi({ canvasId: home.artifactId, canvasVersion: null });
      } else if (previewable) setTab("preview");
    }
    wasWriting.current = writing;
  }, [writing, previewable]); // eslint-disable-line react-hooks/exhaustive-deps

  // fetch the latest version if we only know the id (e.g. reopened after reload)
  useEffect(() => {
    if (!id || entry || isDraftId(id)) return;
    api
      .artifact(id)
      .then((a) => dispatch({ t: "local/artifactVersion", artifact: a }))
      .catch(() => setNote("This artifact isn’t available."));
  }, [id, entry]);

  useEffect(() => {
    setEditing(false);
    setNote(null);
    setTab(previewable && !writing && isPageFile ? "preview" : "code");
    if (proj && /\.html?$/i.test(proj.path)) setPage(proj.path);
  }, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const move = (e: PointerEvent) => {
      if (!dragging.current) return;
      setWidth(Math.round(Math.min(window.innerWidth - 360, Math.max(360, window.innerWidth - e.clientX))));
    };
    const up = () => {
      dragging.current = false;
      document.body.style.cursor = "";
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    return () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
  }, []);

  if (!id) return null;
  const close = () => setUi({ canvasId: null, canvasVersion: null });

  async function save() {
    if (!artifact) return;
    setBusy("save");
    setNote(null);
    try {
      const next = await api.putArtifact(artifact.id, draft);
      dispatch({ t: "local/artifactVersion", artifact: next });
      setUi({ canvasVersion: null });
      setEditing(false);
    } catch (e) {
      setNote(`Couldn’t save: ${(e as Error).message}`);
    } finally {
      setBusy(null);
    }
  }

  async function run() {
    if (!artifact) return;
    setBusy("run");
    setNote(null);
    try {
      await api.runArtifact(artifact.id);
      setNote("Waiting for your approval in the chat — the result will appear there.");
    } catch (e) {
      setNote(`Couldn’t start the run: ${(e as Error).message}`);
    } finally {
      setBusy(null);
    }
  }

  const iconBtn = "inline-flex h-8 items-center gap-1.5 rounded-[8px] px-2 text-[13px] text-muted transition-colors duration-150 hover:bg-raised hover:text-ink disabled:opacity-40";

  return (
    <aside
      aria-label="Canvas"
      className={cx("drawer-enter flex min-h-0 flex-col border-l border-line bg-panel", phone ? "fixed inset-0 z-50" : "relative shrink-0")}
      style={phone ? undefined : { width }}
    >
      {!phone && (
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize canvas"
          tabIndex={0}
          onPointerDown={(e) => {
            dragging.current = true;
            document.body.style.cursor = "col-resize";
            e.preventDefault();
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft") setWidth((w) => Math.min(window.innerWidth - 360, w + 40));
            if (e.key === "ArrowRight") setWidth((w) => Math.max(360, w - 40));
          }}
          className="absolute -left-1 top-0 z-10 h-full w-2 cursor-col-resize after:absolute after:left-[3px] after:top-1/2 after:h-10 after:w-[3px] after:-translate-y-1/2 after:rounded-full after:bg-line hover:after:bg-focus"
        />
      )}
      <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line px-3">
        <div className="min-w-0 flex-1">
          <p className="truncate text-[14px] font-semibold text-ink">{proj ? proj.project : (artifact?.title ?? "Loading…")}</p>
          <p className="flex items-center gap-1.5 text-[11px] text-muted">
            {writing && <Loader2 size={11} className="animate-spin text-accent" aria-hidden />}
            {writing ? `Writing… ${artifact!.content.split("\n").length} lines · ` : ""}
            {artifact ? `${artifact.language || artifact.kind}` : ""}
            {versions.length > 1 && artifact ? ` · v${artifact.version} of ${versions.length}` : ""}
          </p>
        </div>
        {versions.length > 1 && (
          <select
            aria-label="Version"
            value={artifact?.version ?? ""}
            onChange={(e) => setUi({ canvasVersion: Number(e.target.value) })}
            className="h-8 rounded-[8px] border border-line bg-bg px-2 text-[12px] text-ink"
          >
            {versions.map((v) => (
              <option key={v.version} value={v.version}>
                v{v.version}
              </option>
            ))}
          </select>
        )}
        <button type="button" onClick={close} aria-label="Close canvas" className="inline-flex h-9 w-9 items-center justify-center rounded-[8px] text-muted hover:bg-raised hover:text-ink">
          <X size={17} aria-hidden />
        </button>
      </header>
      {proj && files.length > 0 && (
        <nav aria-label="Project files" className="scroll-thin flex shrink-0 items-center gap-1 overflow-x-auto border-b border-line px-2 py-1.5">
          {files.map((f) => (
            <button
              key={f.path}
              type="button"
              onClick={() => {
                setUi({ canvasId: f.artifactId, canvasVersion: null });
                if (/\.html?$/i.test(f.path)) setPage(f.path);
              }}
              className={cx(
                "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-[8px] px-2.5 font-mono text-[12px] transition-colors",
                f.artifactId === artifact?.id ? "bg-raised font-medium text-ink" : "text-muted hover:bg-raised/60 hover:text-ink",
              )}
            >
              {f.streaming && <Loader2 size={11} className="animate-spin text-accent" aria-hidden />}
              {f.path}
            </button>
          ))}
        </nav>
      )}
      {artifact && (
        <div className="flex shrink-0 flex-wrap items-center gap-1 border-b border-line px-2 py-1.5">
          {previewable && !editing && (
            <div role="tablist" aria-label="View" className="mr-1 inline-flex rounded-[9px] bg-raised p-0.5">
              {(
                [
                  ["preview", "Preview", Eye],
                  ["code", "Code", Code2],
                ] as const
              ).map(([t, label, Icon]) => (
                <button
                  key={t}
                  type="button"
                  role="tab"
                  aria-selected={tab === t}
                  onClick={() => setTab(t)}
                  className={cx("inline-flex h-7 items-center gap-1.5 rounded-[7px] px-2.5 text-[12px]", tab === t ? "bg-bg font-medium text-ink shadow-[0_1px_2px_rgb(0_0_0/0.08)]" : "text-muted")}
                >
                  <Icon size={13} aria-hidden /> {label}
                </button>
              ))}
            </div>
          )}
          <span className="flex-1" />
          <button
            type="button"
            className={iconBtn}
            onClick={async () => {
              try {
                await navigator.clipboard.writeText(artifact.content);
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              } catch {
                /* blocked */
              }
            }}
          >
            {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />} {copied ? "Copied" : "Copy"}
          </button>
          <button
            type="button"
            className={iconBtn}
            onClick={() => {
              const a = document.createElement("a");
              const folder = proj ? proj.project.replace(/[^\w .-]+/g, "_").trim() || "project" : "";
              a.href = URL.createObjectURL(
                proj ? zipFiles(files, folder) : new Blob([artifact.content], { type: "text/plain;charset=utf-8" }),
              );
              a.download = proj ? `${folder}.zip` : fileName(artifact);
              a.click();
              setTimeout(() => URL.revokeObjectURL(a.href), 4000);
            }}
            title={proj ? "Download every file of the project as a .zip" : undefined}
          >
            <Download size={14} aria-hidden /> {proj ? "Download project" : "Download"}
          </button>
          {draft_ ? null : !editing ? (
            <button
              type="button"
              className={iconBtn}
              onClick={() => {
                setDraft(artifact.content);
                setEditing(true);
                setTab("code");
              }}
            >
              <Pencil size={14} aria-hidden /> Edit
            </button>
          ) : (
            <>
              <button type="button" className={iconBtn} onClick={() => setEditing(false)}>
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void save()}
                disabled={busy === "save" || draft === artifact.content}
                className="inline-flex h-8 items-center gap-1.5 rounded-[8px] bg-ink px-3 text-[13px] font-medium text-bg disabled:opacity-40"
              >
                {busy === "save" && <Loader2 size={13} className="animate-spin" aria-hidden />} Save version
              </button>
            </>
          )}
          {artifact.runnable && !editing && !draft_ && (
            <button
              type="button"
              onClick={() => void run()}
              disabled={busy === "run"}
              className="ml-1 inline-flex h-8 items-center gap-1.5 rounded-[8px] bg-ink px-3 text-[13px] font-medium text-bg disabled:opacity-40"
              title="Runs in a sandbox after you approve it"
            >
              {busy === "run" ? <Loader2 size={13} className="animate-spin" aria-hidden /> : <Play size={13} aria-hidden />} Run
            </button>
          )}
        </div>
      )}
      {note && <p className="shrink-0 border-b border-line bg-raised px-4 py-2 text-[12.5px] text-muted">{note}</p>}
      <div ref={scroller} className="scroll-thin min-h-0 flex-1 overflow-auto bg-bg">
        {!artifact ? (
          <div className="space-y-2 p-4" aria-hidden>
            {Array.from({ length: 10 }, (_, i) => (
              <div key={i} className="shimmer h-3.5 rounded" style={{ width: `${40 + ((i * 37) % 55)}%` }} />
            ))}
          </div>
        ) : editing ? (
          <textarea
            aria-label="Edit artifact"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            spellCheck={false}
            className="block h-full min-h-[60vh] w-full resize-none bg-bg p-4 font-mono text-[13px] leading-[21px] text-ink focus:outline-none"
          />
        ) : tab === "preview" && proj && projectPages.length > 0 ? (
          <div className="flex h-full min-h-[60vh] flex-col">
            {projectPages.length > 1 && (
              <div className="flex shrink-0 items-center gap-1 border-b border-line bg-raised/60 px-3 py-1.5 text-[12px] text-muted">
                <span className="mr-1">Page</span>
                {projectPages.map((p) => (
                  <button key={p} type="button" onClick={() => setPage(p)}
                    className={cx("rounded-[7px] px-2 py-0.5", p === shownPage ? "bg-bg font-medium text-ink shadow-[0_1px_2px_rgb(0_0_0/0.08)]" : "hover:text-ink")}>
                    {p}
                  </button>
                ))}
              </div>
            )}
            <iframe
              ref={frame}
              title={`Preview: ${proj.project} — ${shownPage}`}
              sandbox="allow-scripts"
              srcDoc={buildPage(files, shownPage)}
              referrerPolicy="no-referrer"
              className="w-full flex-1 border-0 bg-white"
            />
          </div>
        ) : tab === "preview" && artifact.kind === "html" ? (
          <iframe
            title={`Preview: ${artifact.title}`}
            sandbox="allow-scripts"
            srcDoc={artifact.content}
            referrerPolicy="no-referrer"
            className="h-full min-h-[60vh] w-full border-0 bg-white"
          />
        ) : tab === "preview" && (artifact.kind === "markdown" || artifact.kind === "document") ? (
          <div className="mx-auto max-w-[720px] px-6 py-6">
            <Markdown text={artifact.content} />
          </div>
        ) : (
          <CodeView artifact={artifact} />
        )}
      </div>
    </aside>
  );
}
