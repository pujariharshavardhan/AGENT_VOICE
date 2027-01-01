/** Screen 2 · Conversation — voice is primary; the transcript is the receipt. */
import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Bell, ShieldAlert } from "lucide-react";
import { useSession } from "../store/session";
import type { TimelineItem, Turn } from "../store/sessionReducer";
import { useDisplayState } from "../store/displayState";
import { StateLabel } from "../core/Orb";
import OrbStatic from "../core/OrbStatic";
import { ToolCard } from "../components/ToolCard";
import { ApprovalCard } from "../components/ApprovalCard";
import { Citations } from "../components/Citations";
import { TraceWaterfall } from "../components/TraceWaterfall";
import { InputBar } from "../components/VoiceControls";
import { ArtefactCard } from "../components/ArtefactCard";
import { ResultCard } from "../components/ResultCards";
import { BriefEventCard } from "../components/BriefCard";
import { Badge, Button, Empty, cx } from "../components/ui";
import { fmtMs, fmtNum, fmtTime } from "../lib/format";
import { voice } from "../lib/voice";
import { setUi } from "../store/ui";

const STARTERS = ["What's my first meeting tomorrow?", "What did we agree with the vendor about the SLA penalty?", "Start the morning brief"];

const SECURITY_LABEL = {
  injection: "Prompt injection blocked",
  policy_block: "Blocked by policy",
  pii: "Sensitive data protected",
  budget: "Budget limit reached",
} as const;

function AnswerBlock({ turn }: { turn: Turn }) {
  const tools = turn.toolCallIds.length;
  // "not grounded" only matters when the answer came from a document lookup
  const usedSearch = useSession((s) => turn.toolCallIds.some((id) => s.tools[id]?.tool === "documents.search"));
  const streaming = !turn.answerDone && !turn.ended;
  const latency = turn.clientFirstAudioMs ?? turn.telemetry?.firstAudioMs ?? null;
  return (
    <article className="enter" aria-label="AYRA">
      <header className="mb-1 flex flex-wrap items-center gap-x-3 text-caption text-muted">
        <span className="font-semibold tracking-[0.2em] text-accent">AYRA</span>
        {!turn.userText && <Badge tone="think">AYRA-initiated</Badge>}
        <span className="tnum">
          used {turn.citations.length} source{turn.citations.length === 1 ? "" : "s"} · {tools} tool{tools === 1 ? "" : "s"}
          {latency !== null && <> · {fmtMs(latency)}</>}
        </span>
        {turn.interrupted && <Badge tone="warn">interrupted</Badge>}
        {turn.grounded === true && <Badge tone="ok">grounded</Badge>}
      </header>
      {(turn.answer || streaming) && (
        <p className="whitespace-pre-wrap text-transcript text-ink" aria-busy={streaming}>
          {turn.answer}
          {streaming && <span aria-hidden className="ml-0.5 inline-block h-4 w-[2px] translate-y-0.5 animate-pulse bg-accent motion-reduce:animate-none" />}
        </p>
      )}
      <Citations sources={turn.citations} grounded={turn.answerDone && usedSearch ? turn.grounded : null} />
      {turn.cards.length > 0 && (
        <div className="mt-3 flex flex-col gap-3">
          {turn.cards.map((c) => (
            <ResultCard key={c.key} card={c.card} />
          ))}
        </div>
      )}
    </article>
  );
}

function Item({ item }: { item: TimelineItem }) {
  const turns = useSession((s) => s.turns);
  const tools = useSession((s) => s.tools);
  const approvals = useSession((s) => s.approvals);
  switch (item.kind) {
    case "user":
      return (
        <div className="enter flex flex-col items-end">
          <p
            className={cx(
              "max-w-[85%] whitespace-pre-wrap rounded-card rounded-br-sm border px-4 py-2.5 text-transcript",
              item.failed ? "border-danger/50 text-ink/80" : "border-line bg-raised text-ink",
            )}
          >
            {item.text}
          </p>
          <span className="mt-1 text-caption text-muted">
            you · {fmtTime(item.ts, true)}
            {item.pending && " · sending…"}
            {item.failed && <span className="text-danger"> · {item.failed}</span>}
          </span>
        </div>
      );
    case "ack":
      return <p className="enter text-body italic text-muted">AYRA: “{item.text}”</p>;
    case "answer": {
      const t = turns[item.turnId];
      return t && (t.answer || t.cards.length > 0) ? <AnswerBlock turn={t} /> : null;
    }
    case "tool": {
      const c = tools[item.callId];
      return c ? <ToolCard call={c} /> : null;
    }
    case "approval": {
      const a = approvals[item.approvalId];
      return a ? <ApprovalCard card={a} /> : null;
    }
    case "security":
      return (
        <div role="note" className="enter flex gap-3 rounded-card border border-danger/50 bg-danger/5 p-3">
          <ShieldAlert size={16} className="mt-0.5 shrink-0 text-danger" aria-hidden />
          <div className="min-w-0">
            <p className="text-body font-semibold text-ink">{SECURITY_LABEL[item.secKind]}</p>
            <p className="text-caption text-muted">{item.detail}</p>
            {item.quote && (
              <blockquote className="mt-2 border-l-2 border-danger/60 pl-3 font-mono text-[12px] leading-5 text-ink/85">“{item.quote}”</blockquote>
            )}
          </div>
        </div>
      );
    case "card":
      return (
        <article aria-label="AYRA" className="enter">
          <header className="mb-1 flex items-center gap-3 text-caption text-muted">
            <span className="font-semibold tracking-[0.2em] text-accent">AYRA</span>
            <Badge tone="think">AYRA-initiated</Badge>
          </header>
          <ResultCard card={item.card} />
        </article>
      );
    case "artefact":
      return <ArtefactCard title={item.title} chart={item.chart} table={item.table} taskId={item.taskId} />;
    case "brief":
      return <BriefEventCard spoken={item.spoken} sections={item.sections} />;
    case "proactive":
      if (item.channel !== "speak") return null; // notify → toast, brief → Ambient list
      return (
        <div className="enter flex gap-2 text-transcript text-ink">
          <Bell size={15} className="mt-1.5 shrink-0 text-accent" aria-hidden />
          <p>
            <span className="mr-2 text-caption font-semibold tracking-[0.2em] text-accent">
              AYRA · {item.source === "timer" ? "TIMER" : item.source === "reminder" ? "REMINDER" : "WATCHER"}
            </span>
            {item.text}
          </p>
        </div>
      );
    case "error":
      return (
        <div role="alert" className="enter flex gap-2 rounded-card border border-attention/50 p-3 text-body">
          <AlertTriangle size={16} className="mt-0.5 shrink-0 text-attention" aria-hidden />
          <span>
            <span className="text-ink">{item.message}</span>
            <span className="ml-2 font-mono text-caption text-muted">{item.code}</span>
            {item.recoverable && <span className="text-caption text-muted"> · recoverable</span>}
          </span>
        </div>
      );
  }
}

const CONTEXT_LABEL: Record<string, string> = {
  "memory.semantic": "Memory · semantic",
  "memory.episodic": "Memory · episodic",
  document: "Document",
  transcript: "Transcript",
  working: "Working memory",
};

function ContextPanel() {
  const turnOrder = useSession((s) => s.turnOrder);
  const turns = useSession((s) => s.turns);
  const notes = useSession((s) => s.memoryNotes);
  const [selected, setSelected] = useState<string | null>(null);
  const [traceOpen, setTraceOpen] = useState(false);
  const rev = [...turnOrder].reverse();
  const fallback = rev.find((id) => turns[id]?.userText) ?? rev.find((id) => turns[id]?.answer);
  const turnId = selected && turns[selected] ? selected : fallback;
  const t = turnId ? turns[turnId] : undefined;
  useEffect(() => setTraceOpen(false), [turnId]);

  const tel = t?.telemetry;
  const firstAudio = t?.clientFirstAudioMs ?? tel?.firstAudioMs ?? null;
  const tier = t?.route?.tier ?? tel?.tier;
  const answered = turnOrder.filter((id) => turns[id]?.answer);

  return (
    <aside aria-label="Turn context" className="scroll-thin flex h-full flex-col gap-6 overflow-y-auto p-4">
      {answered.length > 1 && (
        <label className="flex flex-col gap-1 text-caption text-muted">
          Inspect turn
          <select
            value={turnId ?? ""}
            onChange={(e) => setSelected(e.target.value)}
            className="h-10 rounded-control border border-line bg-raised px-2 text-body text-ink"
          >
            {answered
              .slice()
              .reverse()
              .map((id) => (
                <option key={id} value={id}>
                  {fmtTime(turns[id]!.startedTs, true)} · {(turns[id]!.userText || "AYRA-initiated").slice(0, 36)}
                </option>
              ))}
          </select>
        </label>
      )}

      <section>
        <h2 className="label-caps mb-2">Context used</h2>
        {!t || t.context.length === 0 ? (
          <Empty>{t ? "No retrieved context for this turn." : "Context appears here once you ask something."}</Empty>
        ) : (
          <ul className="space-y-2.5">
            {t.context.map((c, i) => (
              <li key={i}>
                <p className="text-[11px] text-muted">{CONTEXT_LABEL[c.kind] ?? c.kind}</p>
                <p className="text-body text-ink">{c.label}</p>
                {c.detail && <p className="text-caption text-muted">{c.detail}</p>}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section>
        <h2 className="label-caps mb-2">Turn telemetry</h2>
        {!t ? (
          <Empty>No turn yet.</Empty>
        ) : (
          <dl className="space-y-2">
            <div>
              <dt className="text-[11px] text-muted">end of speech → first audio (measured here)</dt>
              <dd className={cx("tnum text-title", firstAudio !== null && firstAudio > 800 ? "text-attention" : "text-ink")}>
                {fmtMs(firstAudio)}
              </dd>
            </div>
            {tel && (
              <div>
                <dt className="text-[11px] text-muted">server first token</dt>
                <dd className="tnum text-body text-ink">{fmtMs(tel.serverFirstTokenMs)}</dd>
              </div>
            )}
            <div>
              <dt className="text-[11px] text-muted">model tier</dt>
              <dd className="text-body text-ink">{tier ?? "—"}</dd>
            </div>
            {t.route?.reason && (
              <div>
                <dt className="text-[11px] text-muted">route reason</dt>
                <dd className="text-body text-ink">{t.route.reason}</dd>
              </div>
            )}
            {tel && (
              <>
                <div>
                  <dt className="text-[11px] text-muted">tokens in / out</dt>
                  <dd className="tnum text-body text-ink">
                    {fmtNum(tel.tokensIn)} / {fmtNum(tel.tokensOut)}
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] text-muted">tool calls</dt>
                  <dd className="tnum text-body text-ink">
                    {tel.toolCalls} of {tel.stepBudget} budget
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] text-muted">provider / model</dt>
                  <dd className="break-all font-mono text-[12px] text-ink">
                    {tel.provider} / {tel.model}
                  </dd>
                </div>
              </>
            )}
            <Button size="sm" onClick={() => setTraceOpen((o) => !o)} aria-expanded={traceOpen}>
              {traceOpen ? "Hide trace" : "Open trace"}
            </Button>
            {traceOpen && turnId && <TraceWaterfall turnId={turnId} onClose={() => setTraceOpen(false)} />}
          </dl>
        )}
      </section>

      <section>
        <h2 className="label-caps mb-2">Memory write queued</h2>
        {notes.length === 0 ? (
          <Empty>No memory writes this session.</Empty>
        ) : (
          <ul className="space-y-2">
            {notes
              .slice(-5)
              .reverse()
              .map((n) => (
                <li key={n.seq} className="text-body">
                  <span className="text-ink">“{n.summary}”</span>
                  <span className="block text-caption text-muted">
                    {n.op}
                    {n.kind && ` · ${n.kind}`} · confidence {n.confidence.toFixed(2)}
                  </span>
                </li>
              ))}
          </ul>
        )}
      </section>
    </aside>
  );
}

export function ConversationScreen() {
  const timeline = useSession((s) => s.timeline);
  const partial = useSession((s) => s.partial);
  const state = useDisplayState();
  const [ctxOpen, setCtxOpen] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const answerLen = useSession((s) => {
    const id = s.turnOrder[s.turnOrder.length - 1];
    const t = id ? s.turns[id] : undefined;
    return t ? t.answer.length + t.cards.length * 100000 : 0;
  });

  useEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [timeline.length, answerLen, partial?.text]);

  return (
    <div className="grid h-full grid-cols-1 xl:grid-cols-[minmax(0,1fr)_320px] lg:grid-cols-[minmax(0,1fr)_280px]">
      <div className="flex min-h-0 flex-col">
        <div className="flex items-center gap-3 border-b border-line px-4 py-2 md:px-6">
          <div className="h-10 w-10 shrink-0">
            <OrbStatic state={state} />
          </div>
          <StateLabel state={state} size="sm" />
          <Button size="sm" variant="ghost" className="ml-auto lg:hidden" aria-expanded={ctxOpen} onClick={() => setCtxOpen((o) => !o)}>
            {ctxOpen ? "Hide context" : "Context & telemetry"}
          </Button>
        </div>
        <div
          ref={scroller}
          onScroll={(e) => {
            const el = e.currentTarget;
            stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
          className="scroll-thin min-h-0 flex-1 overflow-y-auto px-4 md:px-6"
          role="log"
          aria-label="Conversation transcript"
          aria-live="off"
        >
          <div className="mx-auto flex max-w-[760px] flex-col gap-5 py-6">
            {timeline.length === 0 && !partial && (
              <div className="py-16 text-center">
                <p className="text-title text-ink">Hold Space and speak, or type below.</p>
                <p className="mt-2 text-body text-muted">Tool work, sources and confirmations appear inline as AYRA works.</p>
                <ul className="mx-auto mt-6 flex max-w-[600px] flex-wrap justify-center gap-2">
                  {STARTERS.map((u) => (
                    <li key={u}>
                      <button
                        type="button"
                        onClick={() => void voice.submitText(u, "text")}
                        className="h-10 rounded-full border border-line bg-panel px-4 text-body text-ink hover:border-focus"
                      >
                        {u}
                      </button>
                    </li>
                  ))}
                </ul>
                <button type="button" onClick={() => setUi({ helpOpen: true })} className="mt-4 text-body text-accent underline-offset-4 hover:underline">
                  What can I say?
                </button>
              </div>
            )}
            {timeline.map((i) => (
              <Item key={i.key} item={i} />
            ))}
            {partial && (
              <div className="flex flex-col items-end" aria-live="polite">
                <p className="max-w-[85%] rounded-card border border-dashed border-focus px-4 py-2.5 text-transcript italic text-muted">
                  {partial.text}
                </p>
                <span className="mt-1 text-caption text-muted">you · listening…</span>
              </div>
            )}
          </div>
        </div>
        <div className="border-t border-line px-4 py-3 md:px-6">
          <div className="mx-auto max-w-[760px]">
            <InputBar />
          </div>
        </div>
      </div>
      <div
        className={cx(
          "min-h-0 border-line bg-panel lg:block lg:border-l lg:bg-panel/40",
          ctxOpen ? "fixed inset-x-0 bottom-16 top-28 z-20 block border-t md:bottom-0 md:left-[72px] lg:static" : "hidden",
        )}
      >
        <ContextPanel />
      </div>
    </div>
  );
}
