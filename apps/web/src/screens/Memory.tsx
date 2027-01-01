/** Screen 4 · Memory & Knowledge — nothing in memory may be invisible to its subject. */
import { useEffect, useMemo, useRef, useState } from "react";
import { Search, Upload } from "lucide-react";
import type { GraphEdge, GraphNode, Memory, MemoryGraph, MemoryKind } from "../contracts/rest";
import { api } from "../lib/api";
import { fmtDateTime, fmtNum, hash01 } from "../lib/format";
import { usePoll } from "../lib/hooks";
import { setUi, useUi } from "../store/ui";
import { Badge, Button, Empty, ErrorNote, Panel, Tabs, cx } from "../components/ui";
import { UploadPanel } from "../components/UploadPanel";
import {
  CATEGORY_LABELS,
  MEMORY_CATEGORIES,
  categoryOf,
  countByCategory,
  filterByCategory,
  parseImport,
  previewImport,
  type MemoryCategory,
} from "../lib/memoryCategories";
import { memoryExtApi } from "../lib/memoryContinuityApi";

const KINDS: (MemoryKind | "all")[] = ["all", "semantic", "episodic", "procedural"];

function MemoryRow({ m, onChange, onDelete }: { m: Memory; onChange: (m: Memory) => void; onDelete: (m: Memory) => void }) {
  const devView = useUi((s) => s.devView);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(m.content);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [confirmDel, setConfirmDel] = useState(false);

  async function save(patch: { content?: string; status?: "kept" | "review" }) {
    setBusy(true);
    setErr(null);
    try {
      const updated = await api.patchMemory(m.id, patch);
      onChange(updated && typeof updated === "object" && "id" in updated ? updated : { ...m, ...patch });
      setEditing(false);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function setCategory(cat: MemoryCategory) {
    setBusy(true);
    setErr(null);
    try {
      const updated = await memoryExtApi.setCategory(m.id, cat);
      onChange(updated && typeof updated === "object" && "id" in updated ? updated : ({ ...m, category: cat } as Memory));
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function del() {
    setBusy(true);
    try {
      await api.deleteMemory(m.id);
      onDelete(m);
    } catch (e) {
      setErr((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <li className="py-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          {editing ? (
            <div className="flex flex-col gap-2">
              <label className="sr-only" htmlFor={`mem-${m.id}`}>
                Edit memory
              </label>
              <textarea
                id={`mem-${m.id}`}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                rows={2}
                className="w-full rounded-control border border-focus bg-bg p-2 text-body text-ink"
              />
              <div className="flex gap-2">
                <Button size="sm" variant="primary" disabled={busy || !draft.trim()} onClick={() => void save({ content: draft.trim() })}>
                  Save
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setDraft(m.content);
                    setEditing(false);
                  }}
                >
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <p className="text-body text-ink">{m.content}</p>
          )}
          <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-caption text-muted">
            <Badge tone={m.kind === "semantic" ? "accent" : m.kind === "episodic" ? "think" : "muted"}>{m.kind}</Badge>
            <Badge>{CATEGORY_LABELS[categoryOf(m)]}</Badge>
            {m.sensitive && <Badge tone="warn">sensitive</Badge>}
            {devView && <span>subject {m.subject}</span>}
            {devView && <span>· {m.sourceTurn ? <>source turn <span className="font-mono">{m.sourceTurn.slice(0, 10)}</span></> : "no source turn"}</span>}
            <span className="tnum">{fmtDateTime(m.createdAt)}</span>
            <span className="tnum">· {Math.round(m.confidence * 100)}% sure</span>
            {m.confirmed && <span>· confirmed</span>}
            {m.validTo && <span>· valid until {fmtDateTime(m.validTo)}</span>}
          </p>
          {err && <ErrorNote>{err}</ErrorNote>}
        </div>
        <div className="flex flex-wrap items-center gap-1">
          <Button
            size="sm"
            variant={m.status === "review" ? "success" : "ghost"}
            disabled={busy}
            onClick={() => void save({ status: m.status === "review" ? "kept" : "review" })}
            aria-label={m.status === "review" ? "Keep this memory" : "Mark for review"}
          >
            {m.status === "review" ? "Keep" : "Review"}
          </Button>
          <label className="sr-only" htmlFor={`cat-${m.id}`}>
            Category
          </label>
          <select
            id={`cat-${m.id}`}
            value={categoryOf(m)}
            disabled={busy}
            onChange={(e) => void setCategory(e.target.value as MemoryCategory)}
            className="h-8 rounded-control border border-line bg-panel px-2 text-caption text-ink"
          >
            {MEMORY_CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {CATEGORY_LABELS[c]}
              </option>
            ))}
          </select>
          {!editing && (
            <Button size="sm" variant="ghost" onClick={() => setEditing(true)}>
              Edit
            </Button>
          )}
          {confirmDel ? (
            <>
              <Button size="sm" variant="danger" disabled={busy} onClick={() => void del()}>
                Confirm delete
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirmDel(false)}>
                Keep
              </Button>
            </>
          ) : (
            <Button size="sm" variant="ghost" className="hover:!text-danger" onClick={() => setConfirmDel(true)}>
              Delete
            </Button>
          )}
        </div>
      </div>
    </li>
  );
}

function ForgetEverything() {
  const user = useUi((s) => s.user);
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!user) return null;
  return (
    <div className="rounded-card border border-danger/40 p-4">
      {!open ? (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-body text-muted">Remove every memory AYRA holds about {user.name}. A tombstone is kept so it is not re-learned.</p>
          <Button variant="danger" onClick={() => setOpen(true)}>
            Forget everything about me
          </Button>
        </div>
      ) : (
        <form
          className="flex flex-col gap-3"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            try {
              await api.forget(user.id);
              setResult("Done — all memories about you were forgotten.");
              setOpen(false);
              setTyped("");
            } catch (err) {
              setResult(`Failed: ${(err as Error).message}`);
            } finally {
              setBusy(false);
            }
          }}
        >
          <label htmlFor="forget-confirm" className="text-body text-ink">
            This cannot be undone. Type <span className="font-mono text-danger">forget</span> to confirm.
          </label>
          <input
            id="forget-confirm"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            autoComplete="off"
            className="h-10 max-w-xs rounded-control border border-line bg-bg px-3 text-body text-ink focus:border-focus"
          />
          <div className="flex gap-2">
            <Button type="submit" variant="danger" disabled={typed.trim().toLowerCase() !== "forget" || busy}>
              Forget everything
            </Button>
            <Button variant="ghost" onClick={() => setOpen(false)}>
              Cancel
            </Button>
          </div>
        </form>
      )}
      {result && (
        <p role="status" className="mt-2 text-caption text-muted">
          {result}
        </p>
      )}
    </div>
  );
}

function AddMemory({ category, onAdded }: { category: MemoryCategory | "all"; onAdded: (m: Memory) => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={async (e) => {
        e.preventDefault();
        const content = text.trim();
        if (!content) return;
        setBusy(true);
        setNote(null);
        try {
          const res = await memoryExtApi.add(content, category === "all" ? undefined : category);
          if (res.duplicate) setNote("AYRA already knows that.");
          else onAdded(res.memory);
          setText("");
        } catch (err) {
          setNote((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <label htmlFor="mem-add" className="sr-only">
        Add a memory
      </label>
      <input
        id="mem-add"
        value={text}
        onChange={(e) => setText(e.target.value)}
        maxLength={2000}
        placeholder="Add a memory, e.g. My sister Priya lives in Pune"
        className="h-10 min-w-[220px] flex-1 rounded-control border border-line bg-panel px-3 text-body text-ink placeholder:text-muted focus:border-focus"
      />
      <Button type="submit" variant="primary" disabled={busy || !text.trim()}>
        Add
      </Button>
      {note && (
        <p role="status" className="w-full text-caption text-muted">
          {note}
        </p>
      )}
    </form>
  );
}

function ImportMemories({ existing, onImported }: { existing: string[]; onImported: () => void }) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<{ name: string; payload: unknown; rows: string[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const preview = pending ? previewImport(pending.rows, existing) : null;

  async function pick(file: File) {
    setNote(null);
    try {
      const parsed = parseImport(await file.text());
      if (parsed.rows.length === 0) setNote("No memories found in that file.");
      else setPending({ name: file.name, ...parsed });
    } catch {
      setNote("Could not read that file.");
    }
  }

  async function confirm() {
    if (!pending) return;
    setBusy(true);
    try {
      const res = await memoryExtApi.import(pending.payload);
      setNote(
        `Imported ${res.imported} to review` +
          (res.duplicates ? ` · ${res.duplicates} already known` : "") +
          (res.rejected ? ` · ${res.rejected} skipped (secrets/sensitive)` : "") +
          (res.capped ? ` · ${res.capped} over the limit` : ""),
      );
      setPending(null);
      onImported();
    } catch (err) {
      setNote((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        ref={fileRef}
        type="file"
        accept=".json,.txt,.md,application/json,text/plain"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void pick(f);
          e.target.value = "";
        }}
      />
      <Button variant="ghost" onClick={() => fileRef.current?.click()} disabled={busy}>
        <Upload size={14} aria-hidden /> Import
      </Button>
      {pending && preview && (
        <span className="flex flex-wrap items-center gap-2 text-caption text-muted">
          <span className="tnum">
            {pending.name}: {preview.fresh} new
            {preview.duplicates > 0 && ` · ${preview.duplicates} duplicate`}
            {preview.capped > 0 && ` · ${preview.capped} over the limit`}
          </span>
          <Button size="sm" variant="primary" disabled={busy || preview.fresh === 0} onClick={() => void confirm()}>
            Import {preview.fresh}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setPending(null)}>
            Cancel
          </Button>
        </span>
      )}
      {note && (
        <span role="status" className="text-caption text-muted">
          {note}
        </span>
      )}
    </div>
  );
}

function FactsTab() {
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [kind, setKind] = useState<MemoryKind | "all">("all");
  const [status, setStatus] = useState<"all" | "review" | "kept">("all");
  const [category, setCategory] = useState<MemoryCategory | "all">("all");
  useEffect(() => {
    const id = setTimeout(() => setDebounced(q), 250);
    return () => clearTimeout(id);
  }, [q]);
  const poll = usePoll(() => api.memory({ q: debounced || undefined, type: kind === "all" ? undefined : kind }), 15000, [debounced, kind]);
  const items = filterByCategory(poll.data ?? [], category).filter((m) => (status === "all" ? true : m.status === status));
  const catCounts = useMemo(() => countByCategory(poll.data ?? []), [poll.data]);
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const m of poll.data ?? []) c[m.kind] = (c[m.kind] ?? 0) + 1;
    return c;
  }, [poll.data]);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <label className="relative min-w-[220px] flex-1">
          <span className="sr-only">Search memory</span>
          <Search size={15} className="pointer-events-none absolute left-3 top-3 text-muted" aria-hidden />
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search everything AYRA believes…"
            className="h-10 w-full rounded-control border border-line bg-panel pl-9 pr-3 text-body text-ink placeholder:text-muted focus:border-focus"
          />
        </label>
        <div role="group" aria-label="Filter by kind" className="flex flex-wrap gap-1">
          {KINDS.map((k) => (
            <button
              key={k}
              type="button"
              aria-pressed={kind === k}
              onClick={() => setKind(k)}
              className={cx(
                "h-10 rounded-full border px-3 text-caption",
                kind === k ? "border-accent text-ink" : "border-line text-muted hover:text-ink",
              )}
            >
              {k}
              {k !== "all" && kind === "all" && counts[k] !== undefined && <span className="tnum text-muted"> {counts[k]}</span>}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-2 text-caption text-muted">
          Status
          <select
            value={status}
            onChange={(e) => setStatus(e.target.value as typeof status)}
            className="h-10 rounded-control border border-line bg-panel px-2 text-body text-ink"
          >
            <option value="all">all</option>
            <option value="review">review</option>
            <option value="kept">kept</option>
          </select>
        </label>
      </div>
      <div role="group" aria-label="Filter by category" className="flex flex-wrap gap-1">
        {(["all", ...MEMORY_CATEGORIES] as const).map((c) => (
          <button
            key={c}
            type="button"
            aria-pressed={category === c}
            onClick={() => setCategory(c)}
            className={cx(
              "h-8 rounded-full border px-3 text-caption",
              category === c ? "border-accent text-ink" : "border-line text-muted hover:text-ink",
            )}
          >
            {c === "all" ? "All" : CATEGORY_LABELS[c]}
            {c !== "all" && catCounts[c] > 0 && <span className="tnum text-muted"> {catCounts[c]}</span>}
          </button>
        ))}
      </div>
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-[260px] flex-1">
          <AddMemory category={category} onAdded={(m) => poll.mutate((p) => [m, ...(p ?? [])])} />
        </div>
        <ImportMemories existing={(poll.data ?? []).map((m) => m.content)} onImported={() => void poll.refresh()} />
      </div>
      <Panel>
        {poll.error && !poll.data && <ErrorNote>Memory unavailable: {poll.error}</ErrorNote>}
        {poll.loading && !poll.data && <Empty>Loading…</Empty>}
        {poll.data && items.length === 0 && <Empty>No memories match.</Empty>}
        <ul className="divide-y divide-line">
          {items.map((m) => (
            <MemoryRow
              key={m.id}
              m={m}
              onChange={(u) => poll.mutate((p) => (p ?? []).map((x) => (x.id === u.id ? u : x)))}
              onDelete={(d) => poll.mutate((p) => (p ?? []).filter((x) => x.id !== d.id))}
            />
          ))}
        </ul>
      </Panel>
      <ForgetEverything />
    </div>
  );
}

/* ---------- graph ---------- */

interface Placed extends GraphNode {
  x: number;
  y: number;
}

/** Small deterministic force layout (seeded radial start, fixed iterations). */
function layout(nodes: GraphNode[], edges: GraphEdge[], w: number, h: number): Placed[] {
  const n = nodes.length;
  const pts = nodes.map((nd, i) => {
    const a = (i / Math.max(1, n)) * Math.PI * 2 + hash01(nd.id) * 0.3;
    const r = Math.min(w, h) * 0.32;
    return { ...nd, x: w / 2 + Math.cos(a) * r, y: h / 2 + Math.sin(a) * r, vx: 0, vy: 0 };
  });
  const idx = new Map(pts.map((p, i) => [p.id, i]));
  const k = Math.sqrt((w * h) / Math.max(1, n)) * 0.55;
  for (let it = 0; it < 220; it++) {
    const t = 1 - it / 220;
    for (let i = 0; i < n; i++) {
      const a = pts[i]!;
      for (let j = i + 1; j < n; j++) {
        const b = pts[j]!;
        const dx = a.x - b.x || 0.01;
        const dy = a.y - b.y || 0.01;
        const d2 = dx * dx + dy * dy;
        const f = (k * k) / d2;
        a.vx += dx * f * 0.05;
        a.vy += dy * f * 0.05;
        b.vx -= dx * f * 0.05;
        b.vy -= dy * f * 0.05;
      }
    }
    for (const e of edges) {
      const ai = idx.get(e.source);
      const bi = idx.get(e.target);
      if (ai === undefined || bi === undefined) continue;
      const a = pts[ai]!;
      const b = pts[bi]!;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const f = (d - k) / d;
      a.vx += dx * f * 0.06;
      a.vy += dy * f * 0.06;
      b.vx -= dx * f * 0.06;
      b.vy -= dy * f * 0.06;
    }
    for (const p of pts) {
      p.vx += (w / 2 - p.x) * 0.004;
      p.vy += (h / 2 - p.y) * 0.004;
      const sp = Math.min(12 * t + 0.5, Math.sqrt(p.vx * p.vx + p.vy * p.vy));
      const ang = Math.atan2(p.vy, p.vx);
      p.x = Math.min(w - 40, Math.max(40, p.x + Math.cos(ang) * sp));
      p.y = Math.min(h - 24, Math.max(24, p.y + Math.sin(ang) * sp));
      p.vx *= 0.5;
      p.vy *= 0.5;
    }
  }
  return pts.map(({ vx: _vx, vy: _vy, ...p }) => p);
}

const TYPE_COLORS = ["var(--color-accent)", "var(--color-accent-alt)", "var(--color-think)", "var(--color-attention)", "var(--color-muted)"];

function GraphTab() {
  const DAYS = 365;
  const [offset, setOffset] = useState(0); // days before now
  const [at, setAt] = useState<string | undefined>(undefined);
  useEffect(() => {
    const id = setTimeout(() => setAt(offset === 0 ? undefined : new Date(Date.now() - offset * 86400000).toISOString()), 200);
    return () => clearTimeout(id);
  }, [offset]);
  const poll = usePoll<MemoryGraph>(() => api.graph(at), 0, [at]);
  const [hover, setHover] = useState<string | null>(null);
  const W = 900;
  const H = 520;

  const atMs = at ? Date.parse(at) : Date.now();
  const edges = (poll.data?.edges ?? []).filter(
    (e) => Date.parse(e.validFrom) <= atMs && (e.validTo === null || Date.parse(e.validTo) > atMs),
  );
  const nodes = poll.data?.nodes ?? [];
  const placed = useMemo(() => layout(nodes, edges, W, H), [poll.data, at]); // eslint-disable-line react-hooks/exhaustive-deps
  const pos = new Map(placed.map((p) => [p.id, p]));
  const types = [...new Set(nodes.map((n) => n.type))];
  const colorOf = (t: string) => TYPE_COLORS[types.indexOf(t) % TYPE_COLORS.length]!;
  const date = new Date(atMs);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-4">
        <label htmlFor="scrub" className="text-caption text-muted">
          What did AYRA believe on
        </label>
        <input
          id="scrub"
          type="range"
          min={0}
          max={DAYS}
          step={1}
          value={DAYS - offset}
          onChange={(e) => setOffset(DAYS - Number(e.target.value))}
          className="min-w-[200px] flex-1 accent-[var(--color-accent)]"
          aria-valuetext={date.toDateString()}
        />
        <span className="tnum w-40 text-body text-ink">{offset === 0 ? "now" : date.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" })}</span>
        {offset !== 0 && (
          <Button size="sm" variant="ghost" onClick={() => setOffset(0)}>
            Back to now
          </Button>
        )}
      </div>
      <Panel>
        {poll.error && <ErrorNote>Graph unavailable: {poll.error}</ErrorNote>}
        {poll.data && nodes.length === 0 && <Empty>No entities in memory yet.</Empty>}
        {nodes.length > 0 && (
          <>
            <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={`Memory graph: ${nodes.length} entities, ${edges.length} relationships`}>
              {edges.map((e) => {
                const a = pos.get(e.source);
                const b = pos.get(e.target);
                if (!a || !b) return null;
                const lit = hover === e.source || hover === e.target;
                return (
                  <g key={e.id}>
                    <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={lit ? "var(--color-accent)" : "var(--color-line)"} strokeWidth={lit ? 1.5 : 1} />
                    {lit && (
                      <text x={(a.x + b.x) / 2} y={(a.y + b.y) / 2 - 4} textAnchor="middle" fontSize="11" fill="var(--color-muted)">
                        {e.relation}
                      </text>
                    )}
                  </g>
                );
              })}
              {placed.map((p) => (
                <g
                  key={p.id}
                  tabIndex={0}
                  role="button"
                  aria-label={`${p.label} (${p.type})`}
                  onMouseEnter={() => setHover(p.id)}
                  onMouseLeave={() => setHover(null)}
                  onFocus={() => setHover(p.id)}
                  onBlur={() => setHover(null)}
                  className="cursor-default outline-none"
                >
                  <circle cx={p.x} cy={p.y} r={hover === p.id ? 8 : 6} fill={colorOf(p.type)} stroke="var(--color-bg)" strokeWidth={2} />
                  <text x={p.x} y={p.y + 20} textAnchor="middle" fontSize="12" fill={hover === p.id ? "var(--color-ink)" : "var(--color-muted)"}>
                    {p.label.length > 22 ? p.label.slice(0, 21) + "…" : p.label}
                  </text>
                </g>
              ))}
            </svg>
            <ul className="mt-2 flex flex-wrap gap-3" aria-label="Entity types">
              {types.map((t) => (
                <li key={t} className="inline-flex items-center gap-1.5 text-caption text-muted">
                  <span className="h-2.5 w-2.5 rounded-full" style={{ background: colorOf(t) }} aria-hidden />
                  {t}
                </li>
              ))}
              <li className="text-caption text-muted">· hover or focus an entity to see its relations</li>
            </ul>
          </>
        )}
      </Panel>
    </div>
  );
}

function CorporaTab() {
  const poll = usePoll(() => api.corpora(), 15000);
  return (
    <div className="flex flex-col gap-4">
    <UploadPanel corpora={(poll.data ?? []).map((c) => c.name)} onUploaded={() => void poll.refresh()} />
    <Panel title="Corpora" meta="freshness and access">
      {poll.error && !poll.data && <ErrorNote>Corpora unavailable: {poll.error}</ErrorNote>}
      {poll.data && poll.data.length === 0 && <Empty>No corpora ingested.</Empty>}
      {poll.data && poll.data.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-body">
            <thead>
              <tr className="text-caption text-muted">
                <th className="py-2 font-medium">Name</th>
                <th className="py-2 font-medium">Owner</th>
                <th className="py-2 font-medium">Access</th>
                <th className="py-2 text-right font-medium">Docs</th>
                <th className="py-2 text-right font-medium">Chunks</th>
                <th className="py-2 text-right font-medium">Updated</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {poll.data.map((c) => (
                <tr key={c.id}>
                  <td className="py-2 text-ink">{c.name}</td>
                  <td className="py-2 text-muted">{c.owner}</td>
                  <td className="py-2">
                    <span className="flex flex-wrap gap-1">
                      {c.acl.map((a) => (
                        <Badge key={a}>{a}</Badge>
                      ))}
                    </span>
                  </td>
                  <td className="tnum py-2 text-right">{fmtNum(c.docs)}</td>
                  <td className="tnum py-2 text-right">{fmtNum(c.chunks)}</td>
                  <td className="tnum py-2 text-right text-muted">{fmtDateTime(c.updatedAt)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
    </div>
  );
}

export default function MemoryScreen() {
  const tab = useUi((s) => s.memoryTab);
  return (
    <div className="scroll-thin h-full overflow-y-auto p-4 md:p-6">
      <div className="mx-auto flex max-w-[1100px] flex-col gap-4">
        <Tabs
          label="Memory views"
          value={tab}
          onChange={(v) => setUi({ memoryTab: v })}
          tabs={[
            { id: "facts", label: "What AYRA believes" },
            { id: "graph", label: "Graph" },
            { id: "corpora", label: "Corpora" },
          ]}
        />
        {tab === "facts" && <FactsTab />}
        {tab === "graph" && <GraphTab />}
        {tab === "corpora" && <CorporaTab />}
      </div>
    </div>
  );
}
