import { useEffect, useRef, useState, type DragEvent } from "react";
import { AlertTriangle, FileUp, Loader2, Trash2, X } from "lucide-react";
import type { UploadedDocument } from "../contracts/rest";
import { api, uploadDocument } from "../lib/api";
import {
  DEFAULT_UPLOAD_LIMITS,
  acceptFromLimits,
  extSummary,
  fetchUploadLimits,
  formatLimit,
  rejectReason,
  type UploadLimits,
} from "../lib/uploadLimits";
import { Badge, Button, Panel, cx } from "./ui";

/** The documents panel indexes text; images go through the chat composer instead. */
const DOCS_ONLY = { images: false } as const;

interface Job {
  id: string;
  file: File;
  corpus: string;
  state: "uploading" | "done" | "error" | "deleting" | "deleted";
  progress: number;
  result?: UploadedDocument;
  error?: string;
  abort?: () => void;
}

export function acceptsFile(name: string, limits: UploadLimits = DEFAULT_UPLOAD_LIMITS): boolean {
  const lower = name.toLowerCase();
  return limits.docExt.some((ext) => lower.endsWith(ext));
}

interface Rejected {
  key: string;
  name: string;
  reason: string;
}

/** Drag-and-drop / picker upload into a corpus with an ACL; per-document delete. */
export function UploadPanel({ corpora, onUploaded }: { corpora: string[]; onUploaded: () => void }) {
  const [corpus, setCorpus] = useState(corpora[0] ?? "");
  const [acl, setAcl] = useState("");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [drag, setDrag] = useState(false);
  const [rejected, setRejected] = useState<Rejected[]>([]);
  const [limits, setLimits] = useState<UploadLimits>(DEFAULT_UPLOAD_LIMITS);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let live = true;
    void fetchUploadLimits().then((l) => live && setLimits(l));
    return () => {
      live = false;
    };
  }, []);

  const patch = (id: string, p: Partial<Job>) => setJobs((js) => js.map((j) => (j.id === id ? { ...j, ...p } : j)));

  function start(files: FileList | File[]) {
    const list = [...files];
    const verdicts = list.map((f) => ({ file: f, reason: rejectReason(f, limits, DOCS_ONLY) }));
    setRejected(
      verdicts
        .filter((v) => v.reason)
        .map((v, i) => ({ key: `${v.file.name}-${Date.now()}-${i}`, name: v.file.name, reason: v.reason! })),
    );
    for (const file of verdicts.filter((v) => !v.reason).map((v) => v.file)) {
      const id = `${file.name}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
      const { promise, abort } = uploadDocument(file, { corpus: corpus.trim() || undefined, acl: acl.trim() || undefined }, (p) => patch(id, { progress: p }));
      setJobs((js) => [{ id, file, corpus: corpus.trim(), state: "uploading", progress: 0, abort }, ...js]);
      promise
        .then((result) => {
          patch(id, { state: "done", progress: 1, result });
          onUploaded();
        })
        .catch((e: Error) => patch(id, { state: "error", error: e.message }));
    }
  }

  async function remove(j: Job) {
    if (!j.result) return;
    patch(j.id, { state: "deleting" });
    try {
      await api.deleteDocument(j.result.docId);
      patch(j.id, { state: "deleted" });
      onUploaded();
    } catch (e) {
      patch(j.id, { state: "done", error: `Delete failed: ${(e as Error).message}` });
    }
  }

  const quarantined = jobs.reduce((a, j) => a + (j.state === "done" ? (j.result?.quarantined ?? 0) : 0), 0);

  return (
    <Panel title="Add documents" meta={`${extSummary(limits)} · up to ${formatLimit(limits.maxBytes)}`}>
      <div className="grid gap-3 md:grid-cols-2">
        <label className="flex flex-col gap-1 text-caption text-muted">
          Corpus
          <input
            value={corpus}
            onChange={(e) => setCorpus(e.target.value)}
            list="corpus-names"
            placeholder="personal"
            className="h-10 rounded-control border border-line bg-bg px-3 text-body text-ink placeholder:text-muted focus:border-focus"
          />
          <datalist id="corpus-names">
            {corpora.map((c) => (
              <option key={c} value={c} />
            ))}
          </datalist>
        </label>
        <label className="flex flex-col gap-1 text-caption text-muted">
          Who can read it (ACL, comma-separated)
          <input
            value={acl}
            onChange={(e) => setAcl(e.target.value)}
            placeholder="me, team:platform"
            className="h-10 rounded-control border border-line bg-bg px-3 text-body text-ink placeholder:text-muted focus:border-focus"
          />
        </label>
      </div>
      <div
        onDragOver={(e: DragEvent) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e: DragEvent) => {
          e.preventDefault();
          setDrag(false);
          if (e.dataTransfer.files.length) start(e.dataTransfer.files);
        }}
        className={cx(
          "mt-3 flex flex-col items-center justify-center gap-2 rounded-card border border-dashed px-4 py-8 text-center transition-colors duration-[120ms]",
          drag ? "border-accent bg-accent/5" : "border-line",
        )}
      >
        <FileUp size={22} className="text-muted" aria-hidden />
        <p className="text-body text-ink">Drop files here</p>
        <Button size="sm" onClick={() => input.current?.click()}>
          Choose files…
        </Button>
        <input
          ref={input}
          type="file"
          multiple
          accept={acceptFromLimits(limits, DOCS_ONLY)}
          className="sr-only"
          tabIndex={-1}
          aria-hidden
          onChange={(e) => {
            if (e.target.files?.length) start(e.target.files);
            e.target.value = "";
          }}
        />
        <p className="text-[11px] text-muted">Text is chunked, scanned for instruction-like content, and indexed. Suspicious chunks are quarantined, not served.</p>
      </div>
      {rejected.length > 0 && (
        <ul className="mt-2 flex flex-wrap gap-2" aria-label="Files not uploaded" role="status">
          {rejected.map((r) => (
            <li
              key={r.key}
              className="inline-flex max-w-full items-center gap-1 rounded-full border border-attention/60 px-2 py-[1px] text-[11px] leading-4 text-attention"
            >
              <span className="truncate text-ink" title={r.name}>
                {r.name}
              </span>
              <span>· {r.reason}</span>
              <button
                type="button"
                className="ml-0.5 rounded-full text-muted hover:text-ink focus-visible:outline focus-visible:outline-1 focus-visible:outline-focus"
                aria-label={`Dismiss ${r.name}`}
                onClick={() => setRejected((rs) => rs.filter((x) => x.key !== r.key))}
              >
                <X size={11} aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      )}
      {quarantined > 0 && (
        <p role="status" className="mt-3 flex items-start gap-2 rounded-control border border-attention/50 bg-attention/5 p-2 text-caption text-ink">
          <AlertTriangle size={14} className="mt-0.5 shrink-0 text-attention" aria-hidden />
          {quarantined} chunk{quarantined === 1 ? " was" : "s were"} quarantined — they contained instruction-like text and won’t be used to answer.
        </p>
      )}
      {jobs.length > 0 && (
        <ul className="mt-3 divide-y divide-line" aria-live="polite">
          {jobs.map((j) => (
            <li key={j.id} className="flex flex-wrap items-center gap-3 py-2">
              <div className="min-w-0 flex-1">
                <p className={cx("truncate text-body", j.state === "deleted" ? "text-muted line-through" : "text-ink")}>{j.result?.title ?? j.file.name}</p>
                <p className="text-caption text-muted">
                  {j.state === "uploading" && <>Uploading… {Math.round(j.progress * 100)}%</>}
                  {j.state === "done" && (
                    <>
                      {j.result?.corpus || j.corpus || "default corpus"} · {j.result?.chunks ?? 0} chunks
                    </>
                  )}
                  {j.state === "deleting" && "Deleting…"}
                  {j.state === "deleted" && "Deleted"}
                  {j.state === "error" && <span className="text-danger">{j.error}</span>}
                  {j.state === "done" && j.error && <span className="text-danger"> · {j.error}</span>}
                </p>
                {j.state === "uploading" && (
                  <div className="mt-1 h-1 bg-raised" role="progressbar" aria-valuenow={Math.round(j.progress * 100)} aria-valuemin={0} aria-valuemax={100} aria-label={`Uploading ${j.file.name}`}>
                    <div className="h-1 rounded-r-[4px] bg-accent" style={{ width: `${j.progress * 100}%` }} />
                  </div>
                )}
              </div>
              {j.state === "uploading" && <Loader2 size={14} className="animate-spin text-muted motion-reduce:animate-none" aria-hidden />}
              {j.state === "done" && (j.result?.quarantined ?? 0) > 0 && <Badge tone="warn">{j.result!.quarantined} quarantined</Badge>}
              {j.state === "done" && <Badge tone="ok">indexed</Badge>}
              {j.state === "uploading" && (
                <Button size="sm" variant="ghost" onClick={() => j.abort?.()}>
                  Cancel
                </Button>
              )}
              {j.state === "done" && j.result && (
                <Button size="sm" variant="danger" onClick={() => void remove(j)} aria-label={`Delete document ${j.result.title}`}>
                  <Trash2 size={12} aria-hidden /> Delete
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
