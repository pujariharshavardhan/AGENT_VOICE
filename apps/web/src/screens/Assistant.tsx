/**
 * Assistant — the default home (#/). One centred column: greeting + orb when empty; a clean
 * conversation with rich answers once it starts. Engineering detail is one click away
 * ("Details" per answer, or Settings → Developer view), never in the way.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  Check,
  ChevronDown,
  Copy,
  Info,
  RotateCcw,
  ShieldAlert,
  Volume2,
  Bell,
  FileCode2,
  FileText,
  Globe,
  Pencil,
  SquarePen,
  ThumbsDown,
  ThumbsUp,
} from "lucide-react";
import type { PastTurn } from "../contracts/rest";
import { api } from "../lib/api";
import { cardSources } from "../lib/cards";
import { isTechnicalReason } from "../lib/activity";
import { newChat } from "../app/TopNav";
import { dispatch, useSession } from "../store/session";
import type { TimelineItem, Turn } from "../store/sessionReducer";
import { useDisplayState, STATE_DESCRIPTION } from "../store/displayState";
import { setUi, useUi } from "../store/ui";
import { latestArtifact, type Attachment } from "../store/sessionReducer";
import { AgentAvatar } from "../components/AgentIcon";
import { mediaUrl } from "../lib/api";
import { getFeedback, setFeedback } from "../lib/feedback";
import { AuraOrb } from "../core/AuraOrb";
import { MiniOrb } from "../core/MiniOrb";
import { Composer } from "../components/Composer";
import { LastSessionChip } from "../components/LastSessionChip";
import { ArtifactTurn, Markdown } from "../components/Markdown";
import { draftArtifact, draftId, streamedBlocks } from "../lib/artifactStream";
import { ResultCard } from "../components/ResultCards";
import { Citations, SourceChips } from "../components/Citations";
import { ToolCard } from "../components/ToolCard";
import { ApprovalCard } from "../components/ApprovalCard";
import { ArtefactCard } from "../components/ArtefactCard";
import { BriefEventCard } from "../components/BriefCard";
import { TraceWaterfall } from "../components/TraceWaterfall";
import { cx } from "../components/ui";
import { activitySummary, greeting } from "../lib/activity";
import { markdownToPlain } from "../lib/markdown";
import { fmtDateTime, fmtMs, fmtNum, fmtTime } from "../lib/format";
import { voice } from "../lib/voice";

/* ---------- empty state ---------- */

/** The first screen: presence, a greeting and the input — nothing to dismiss, no canned prompts. */
function Welcome() {
  const user = useUi((s) => s.user);
  const state = useDisplayState();
  const first = user?.name?.split(/\s+/)[0];
  return (
    <div className="flex min-h-full flex-col items-center justify-center px-4 pb-10 pt-8 text-center">
      <AuraOrb state={state} size={104} />
      <h1 className="mt-8 text-[30px] font-semibold leading-[38px] tracking-[-0.03em] text-ink md:text-[40px] md:leading-[48px]">
        {greeting()}
        {first ? `, ${first}` : ""}
      </h1>
      <p className="mt-2 text-[16px] leading-[26px] text-muted md:text-[17px]">What can I do for you today?</p>
      <div className="mt-8 w-full max-w-[760px] text-left">
        <LastSessionChip className="mb-2" />
        <Composer autoFocus />
      </div>
    </div>
  );
}

/* ---------- answer ---------- */

function useTurnTools(turn: Turn) {
  const tools = useSession((s) => s.tools);
  return useMemo(() => turn.toolCallIds.map((id) => tools[id]).filter((t): t is NonNullable<typeof t> => !!t), [turn.toolCallIds, tools]);
}

function Activity({ turn, open, onToggle }: { turn: Turn; open: boolean; onToggle: () => void }) {
  const calls = useTurnTools(turn);
  if (calls.length === 0) return null;
  const running = calls.some((c) => c.status === "running");
  const failed = calls.some((c) => c.status === "failed");
  const text = activitySummary(calls, turn.citations.length);
  return (
    <div className="mb-2">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="inline-flex max-w-full items-center gap-2 rounded-full py-1 pr-2 text-[13px] leading-5 text-muted transition-colors duration-[120ms] hover:text-ink"
      >
        {running ? (
          <span aria-hidden className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-think motion-reduce:animate-none" />
        ) : failed ? (
          <AlertTriangle size={13} className="shrink-0 text-attention" aria-hidden />
        ) : (
          <Check size={13} className="shrink-0 text-accent-alt" aria-hidden />
        )}
        <span className="truncate">{text}</span>
        <ChevronDown size={13} aria-hidden className={cx("shrink-0 transition-transform duration-[200ms]", open && "rotate-180")} />
      </button>
      {open && (
        <div className="mt-2 flex flex-col gap-2">
          {calls.map((c) => (
            <ToolCard key={c.callId} call={c} />
          ))}
        </div>
      )}
    </div>
  );
}

function Details({ turn }: { turn: Turn }) {
  const [trace, setTrace] = useState(false);
  const tel = turn.telemetry;
  const firstAudio = turn.clientFirstAudioMs ?? tel?.firstAudioMs ?? null;
  const rows: [string, string][] = [
    ["First audio (measured here)", fmtMs(firstAudio)],
    ["Model tier", turn.route?.tier ?? tel?.tier ?? "—"],
  ];
  if (turn.route?.reason) rows.push(["Why this tier", turn.route.reason]);
  if (tel) {
    rows.push(["Server first token", fmtMs(tel.serverFirstTokenMs)]);
    rows.push(["Tokens in / out", `${fmtNum(tel.tokensIn)} / ${fmtNum(tel.tokensOut)}`]);
    rows.push(["Tool calls", `${tel.toolCalls} of ${tel.stepBudget}`]);
    rows.push(["Model", `${tel.provider} / ${tel.model}`]);
  }
  return (
    <div className="fade-in mt-3 rounded-[14px] border border-line bg-panel p-4 text-caption">
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
        {rows.map(([k, v]) => (
          <div key={k} className="min-w-0">
            <dt className="text-[11px] text-muted">{k}</dt>
            <dd className="break-words text-body text-ink">{v}</dd>
          </div>
        ))}
      </dl>
      {turn.context.length > 0 && (
        <div className="mt-4">
          <p className="hud-label mb-1.5">Context used</p>
          <ul className="space-y-1">
            {turn.context.map((c, i) => (
              <li key={i} className="text-body text-ink">
                <span className="text-muted">{c.kind.replace("memory.", "memory · ")} — </span>
                {c.label}
                {c.detail && <span className="text-muted"> · {c.detail}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {turn.memory.length > 0 && (
        <div className="mt-4">
          <p className="hud-label mb-1.5">Memory written</p>
          {turn.memory.map((m) => (
            <p key={m.seq} className="text-body text-ink">
              “{m.summary}” <span className="text-muted">· {m.op} · {m.confidence.toFixed(2)}</span>
            </p>
          ))}
        </div>
      )}
      <button type="button" onClick={() => setTrace((t) => !t)} className="mt-3 text-caption text-accent hover:underline">
        {trace ? "Hide trace" : "Show trace"}
      </button>
      {trace && <TraceWaterfall turnId={turn.turnId} onClose={() => setTrace(false)} />}
    </div>
  );
}

function ActionButton({ label, onClick, children }: { label: string; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      data-tip={label}
      className="inline-flex h-8 w-8 items-center justify-center rounded-[8px] text-muted transition-colors duration-[120ms] hover:bg-raised hover:text-ink"
    >
      {children}
    </button>
  );
}

/** Titled blocks in an answer → live canvas drafts; the canvas opens on the one being written (once). */
const autoOpened = new Set<string>();
function useLiveArtifacts(turnId: string, answer: string, streaming: boolean) {
  useEffect(() => {
    if (!answer || !answer.includes("title=")) return;
    const blocks = streamedBlocks(turnId, answer);
    for (const b of blocks) dispatch({ t: "local/artifactDraft", artifact: draftArtifact(b), turnId });
    const writing = blocks.find((b) => b.open);
    if (streaming && writing && !autoOpened.has(writing.key)) {
      autoOpened.add(writing.key);
      setUi({ canvasId: draftId(writing.key), canvasVersion: null });
    }
  }, [turnId, answer, streaming]);
}

function PastReply({ id, text }: { id: string; text: string }) {
  useLiveArtifacts(id, text, false);
  return (
    <ArtifactTurn.Provider value={id}>
      <Markdown text={text} />
    </ArtifactTurn.Provider>
  );
}

function Reply({ turn }: { turn: Turn }) {
  const devView = useUi((s) => s.devView);
  const active = useSession((s) => s.activeTurnId === turn.turnId);
  const state = useDisplayState();
  const [toolsOpen, setToolsOpen] = useState(devView);
  const [details, setDetails] = useState(false);
  const [copied, setCopied] = useState(false);
  const streaming = !turn.answerDone && !turn.ended;
  useLiveArtifacts(turn.turnId, turn.answer, streaming);
  const waiting = !turn.answer && turn.cards.length === 0 && !turn.ended;
  // sources for synthesised web answers (news/entity cards already show their own)
  const derived = useMemo(() => cardSources(turn.cards.map((c) => c.card).filter((c) => c.kind === "web" || c.kind === "page")), [turn.cards]);

  return (
    <article className="group/msg enter flex gap-3 sm:gap-4" aria-label="AYRA">
      <span className="mt-0.5 hidden shrink-0 sm:block" title={turn.agent ? `${turn.agent.name} — ${turn.agent.reason}` : undefined}>
        {turn.agent ? <AgentAvatar icon={turn.agent.icon || turn.agent.agentId} size={28} /> : <MiniOrb state={active && streaming ? state : "idle"} size={26} />}
      </span>
      <div className="min-w-0 flex-1">
      {turn.agent && (
        <p className="mb-1 flex min-h-7 items-center gap-1.5 text-[13px] font-semibold text-ink" title={turn.agent.reason || undefined}>
          <span className="sm:hidden">
            <AgentAvatar icon={turn.agent.icon || turn.agent.agentId} size={20} />
          </span>
          {turn.agent.name}
          {turn.agent.reason && (devView || !isTechnicalReason(turn.agent.reason)) && (
            <span className="hidden truncate font-normal text-muted md:inline">· {turn.agent.reason}</span>
          )}
        </p>
      )}
      <Activity turn={turn} open={toolsOpen} onToggle={() => setToolsOpen((o) => !o)} />
      {turn.ack && !turn.answer && <p className="mb-2 text-[15px] italic text-muted">{turn.ack}</p>}
      {waiting && (
        <div role="status" className="pt-1">
          <div className="flex items-center gap-2.5 text-[14px] text-muted">
            <MiniOrb state={active ? state : "thinking"} size={16} />
            {active ? STATE_DESCRIPTION[state === "idle" ? "thinking" : state] : "Working on it…"}
          </div>
          <div className="mt-3 space-y-2.5" aria-hidden>
            <div className="shimmer h-3.5 w-[92%] rounded-full" />
            <div className="shimmer h-3.5 w-[78%] rounded-full" />
            <div className="shimmer h-3.5 w-[54%] rounded-full" />
          </div>
        </div>
      )}
      {turn.answer && (
        <ArtifactTurn.Provider value={turn.turnId}>
          <Markdown text={turn.answer} caret={streaming} />
        </ArtifactTurn.Provider>
      )}
      {turn.citations.length > 0 ? <Citations sources={turn.citations} grounded={null} /> : <SourceChips sources={derived} />}
      {turn.cards.length > 0 && (
        <div className="mt-4 flex flex-col gap-3">
          {turn.cards.map((c) => (
            <ResultCard key={c.key} card={c.card} />
          ))}
        </div>
      )}
      {turn.interrupted && <p className="mt-2 text-caption text-muted">— interrupted</p>}
      {!streaming && (turn.answer || turn.cards.length > 0) && (
        <div className="-ml-2 mt-2 flex items-center gap-0.5 opacity-100 transition-opacity duration-[200ms] md:opacity-0 md:group-hover/msg:opacity-100 md:group-focus-within/msg:opacity-100">
          {turn.answer && (
            <ActionButton
              label={copied ? "Copied" : "Copy"}
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(turn.answer);
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1500);
                } catch {
                  /* blocked */
                }
              }}
            >
              {copied ? <Check size={15} aria-hidden /> : <Copy size={15} aria-hidden />}
            </ActionButton>
          )}
          {turn.answer && (
            <ActionButton label="Speak again" onClick={() => voice.speakText(markdownToPlain(turn.answer))}>
              <Volume2 size={15} aria-hidden />
            </ActionButton>
          )}
          {turn.userText && (
            <ActionButton label="Regenerate" onClick={() => void voice.submitText(turn.userText, "text")}>
              <RotateCcw size={15} aria-hidden />
            </ActionButton>
          )}
          <Feedback turnId={turn.turnId} />
          <button
            type="button"
            onClick={() => setDetails((d) => !d)}
            aria-expanded={details}
            className="ml-1 inline-flex h-8 items-center gap-1.5 rounded-[8px] px-2 text-[12.5px] text-muted transition-colors duration-[120ms] hover:bg-raised hover:text-ink"
          >
            <Info size={14} aria-hidden /> Details
          </button>
          {devView && turn.telemetry && <span className="tnum ml-2 text-[11px] text-muted">{fmtMs(turn.clientFirstAudioMs ?? turn.telemetry.firstAudioMs)}</span>}
        </div>
      )}
      {details && <Details turn={turn} />}
      </div>
    </article>
  );
}

function Feedback({ turnId }: { turnId: string }) {
  const [v, setV] = useState<1 | -1 | 0>(() => getFeedback(turnId));
  const set = (n: 1 | -1) => {
    const next = v === n ? 0 : n;
    setV(next);
    setFeedback(turnId, next);
  };
  return (
    <>
      <ActionButton label={v === 1 ? "Marked helpful" : "Helpful"} onClick={() => set(1)}>
        <ThumbsUp size={15} aria-hidden className={v === 1 ? "fill-ink text-ink" : undefined} />
      </ActionButton>
      <ActionButton label={v === -1 ? "Marked not helpful" : "Not helpful"} onClick={() => set(-1)}>
        <ThumbsDown size={15} aria-hidden className={v === -1 ? "fill-ink text-ink" : undefined} />
      </ActionButton>
    </>
  );
}

/* ---------- artifact chip (reopens the canvas) ---------- */

function ArtifactChip({ id }: { id: string }) {
  const entry = useSession((s) => s.artifacts[id]);
  const open = useUi((s) => s.canvasId === id);
  const a = latestArtifact(entry);
  if (!a) return null;
  const Icon = a.kind === "code" ? FileCode2 : a.kind === "html" ? Globe : FileText;
  return (
    <button
      type="button"
      onClick={() => setUi({ canvasId: open ? null : id, canvasVersion: null })}
      aria-pressed={open}
      className={cx(
        "enter flex w-full max-w-[420px] items-center gap-3 rounded-[14px] border bg-panel p-3 text-left shadow-[var(--shadow-card)] transition-colors duration-150 sm:ml-11 sm:w-[calc(100%-44px)]",
        open ? "border-ink/40" : "border-line hover:border-focus",
      )}
    >
      <span className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-[10px] bg-raised text-ink">
        <Icon size={18} aria-hidden />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[14px] font-medium text-ink">{a.title}</span>
        <span className="block text-[12px] text-muted">
          {a.language || a.kind} · v{a.version}
          {entry && entry.versions.length > 1 ? ` · ${entry.versions.length} versions` : ""} · {open ? "Open in canvas" : "Click to open"}
        </span>
      </span>
    </button>
  );
}

/* ---------- timeline ---------- */

function UserBubble({ text, pending, failed, ts, attachments, editable }: { text: string; pending: boolean; failed?: string; ts: string; attachments?: Attachment[]; editable?: boolean }) {
  const imgs = (attachments ?? []).filter((a) => a.kind === "image");
  const docs = (attachments ?? []).filter((a) => a.kind !== "image");
  return (
    <div data-role="user" className="group/user enter flex flex-col items-end">
      {imgs.length > 0 && (
        <div className="mb-1.5 flex max-w-[85%] flex-wrap justify-end gap-1.5">
          {imgs.map((a) => (
            <a key={a.id} href={mediaUrl(a.url) ?? undefined} target="_blank" rel="noreferrer">
              <img src={mediaUrl(a.url) ?? undefined} alt={a.name} className="h-32 max-w-[220px] rounded-[16px] border border-line object-cover" />
            </a>
          ))}
        </div>
      )}
      {docs.length > 0 && (
        <div className="mb-1.5 flex flex-wrap justify-end gap-1.5">
          {docs.map((a) => (
            <span key={a.id} className="inline-flex items-center gap-2 rounded-[12px] border border-line bg-panel px-3 py-2 text-[13px] text-ink">
              <FileText size={15} className="text-muted" aria-hidden /> {a.name}
            </span>
          ))}
        </div>
      )}
      {text.includes("```") ? (
        /* pasted code renders as a real code block, not raw backticks */
        <div
          className={cx(
            "w-full max-w-[85%] break-words rounded-[20px] border px-4 py-3 text-[15px] leading-[24px] sm:max-w-[75%] [&_.md>*:last-child]:mb-0",
            failed ? "border-danger/50 text-ink/80" : "border-line bg-raised/60 text-ink",
            pending && "opacity-80",
          )}
        >
          <Markdown text={text} className="!text-[15px] !leading-[24px]" />
        </div>
      ) : (
        <p
          className={cx(
            "max-w-[85%] whitespace-pre-wrap break-words rounded-[20px] px-4 py-2.5 text-[16px] leading-[24px] sm:max-w-[75%]",
            failed ? "border border-danger/50 text-ink/80" : "bg-raised text-ink",
            pending && "opacity-80",
          )}
        >
          {text}
        </p>
      )}
      {(failed || pending) && (
        <span className="mt-1 text-[12px] text-muted">
          {pending && "Sending…"}
          {failed && <span className="text-danger">{failed}</span>}
        </span>
      )}
      {editable && !pending && (
        <div className="mt-1 flex gap-0.5 opacity-100 transition-opacity duration-200 md:opacity-0 md:group-hover/user:opacity-100 md:group-focus-within/user:opacity-100">
          <ActionButton label="Edit and resend" onClick={() => setUi({ draft: text })}>
            <Pencil size={14} aria-hidden />
          </ActionButton>
          <ActionButton label="Copy" onClick={() => void navigator.clipboard?.writeText(text).catch(() => undefined)}>
            <Copy size={14} aria-hidden />
          </ActionButton>
        </div>
      )}
      <span className="sr-only">{fmtTime(ts)}</span>
    </div>
  );
}

const SECURITY = { injection: "Ignored instructions hidden in a source", policy_block: "Blocked by policy", pii: "Protected sensitive data", budget: "Stopped at the step budget" } as const;

function Notice({ item }: { item: Extract<TimelineItem, { kind: "security" }> }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="enter text-[13px] text-muted sm:pl-11">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="inline-flex items-center gap-2 hover:text-ink">
        <ShieldAlert size={14} className="text-attention" aria-hidden />
        {SECURITY[item.secKind] ?? "Security notice"}
        <ChevronDown size={12} aria-hidden className={cx("transition-transform duration-[200ms]", open && "rotate-180")} />
      </button>
      {open && (
        <div className="mt-1.5 pl-6">
          <p>{item.detail}</p>
          {item.quote && <blockquote className="mt-1 border-l-2 border-attention/50 pl-3 font-mono text-[12px] text-ink/80">“{item.quote}”</blockquote>}
        </div>
      )}
    </div>
  );
}

function Timeline() {
  const timeline = useSession((s) => s.timeline);
  const turns = useSession((s) => s.turns);
  const approvals = useSession((s) => s.approvals);
  const tools = useSession((s) => s.tools);
  const devView = useUi((s) => s.devView);
  const lastUserKey = [...timeline].reverse().find((x) => x.kind === "user")?.key;
  const userTurns = new Set(timeline.flatMap((i) => (i.kind === "user" && i.turnId ? [i.turnId] : [])));

  return (
    <>
      {timeline.map((i) => {
        switch (i.kind) {
          case "user": {
            const t = i.turnId ? turns[i.turnId] : undefined;
            return (
              <div key={i.key} className="flex flex-col gap-5">
                <UserBubble text={i.text} pending={i.pending} failed={i.failed} ts={i.ts} attachments={i.attachments} editable={i.key === lastUserKey} />
                {t && <Reply turn={t} />}
              </div>
            );
          }
          case "answer": {
            // AYRA-initiated (no user line for this turn)
            if (userTurns.has(i.turnId)) return null;
            const t = turns[i.turnId];
            return t ? <Reply key={i.key} turn={t} /> : null;
          }
          case "approval": {
            const a = approvals[i.approvalId];
            return a ? (
              <div key={i.key} className="sm:pl-11">
                <ApprovalCard card={a} />
              </div>
            ) : null;
          }
          case "security":
            return <Notice key={i.key} item={i} />;
          case "error":
            return (
              <p key={i.key} role="alert" className="enter flex items-start gap-2.5 rounded-[12px] border border-attention/30 bg-attention/5 px-3.5 py-2.5 text-[14px] leading-[21px] text-ink sm:ml-11">
                <AlertTriangle size={15} className="mt-0.5 shrink-0 text-attention" aria-hidden /> {i.message}
              </p>
            );
          case "proactive":
            if (i.channel !== "speak") return null;
            return (
              <p key={i.key} className="enter flex items-start gap-2 text-[16px] leading-[26px] text-ink">
                <Bell size={15} className="mt-1.5 shrink-0 text-accent" aria-hidden />
                {i.text}
              </p>
            );
          case "card":
            return (
              <div key={i.key} className="sm:pl-11">
                <ResultCard card={i.card} />
              </div>
            );
          case "artifact":
            return <ArtifactChip key={i.key} id={i.artifactId} />;
          case "artefact":
            return <ArtefactCard key={i.key} title={i.title} chart={i.chart} table={i.table} taskId={i.taskId} />;
          case "brief":
            return <BriefEventCard key={i.key} spoken={i.spoken} sections={i.sections} />;
          case "tool": {
            // tool calls outside any turn (rare) are shown only in developer view
            const c = tools[i.callId];
            return devView && c && !c.turnId ? <ToolCard key={i.key} call={c} /> : null;
          }
          case "ack":
            return null; // shown inside the reply
        }
      })}
    </>
  );
}

/* ---------- a past chat, opened from the sidebar (read-only) ---------- */

function PastChat({ id }: { id: string }) {
  const [turns, setTurns] = useState<PastTurn[] | null>(null);
  const [err, setErr] = useState(false);
  useEffect(() => {
    let alive = true;
    setTurns(null);
    setErr(false);
    api
      .sessionTurns(id)
      .then((t) => alive && setTurns(t))
      .catch(() => alive && setErr(true));
    return () => {
      alive = false;
    };
  }, [id]);
  const first = turns?.[0];
  return (
    <div className="mx-auto flex max-w-[820px] flex-col gap-7 px-4 pb-10 pt-6 md:px-6">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-[14px] border border-line bg-panel px-4 py-3">
        <button
          type="button"
          onClick={() => setUi({ historySessionId: null })}
          className="inline-flex h-8 items-center gap-1.5 rounded-[8px] px-2 text-[13px] font-medium text-ink transition-colors duration-150 hover:bg-raised"
        >
          <ArrowLeft size={15} aria-hidden /> Back to current chat
        </button>
        <span className="min-w-0 flex-1 truncate text-[13px] text-muted">{first ? `Read-only · ${fmtDateTime(first.createdAt)}` : "Read-only"}</span>
        <button
          type="button"
          onClick={newChat}
          className="inline-flex h-8 items-center gap-1.5 rounded-full bg-ink px-3 text-[13px] font-medium text-bg transition-opacity duration-150 hover:opacity-90"
        >
          <SquarePen size={14} aria-hidden /> New chat
        </button>
      </div>
      {!turns && !err && (
        <div className="space-y-6" aria-label="Loading chat">
          {[0, 1].map((i) => (
            <div key={i} className="space-y-3">
              <div className="shimmer ml-auto h-10 w-[46%] rounded-[20px]" />
              <div className="shimmer h-3.5 w-[90%] rounded-full sm:ml-11" />
              <div className="shimmer h-3.5 w-[70%] rounded-full sm:ml-11" />
            </div>
          ))}
        </div>
      )}
      {err && <p className="rounded-[14px] border border-dashed border-line p-6 text-center text-[14px] text-muted">This chat couldn’t be loaded. Try again in a moment.</p>}
      {turns?.length === 0 && <p className="text-center text-[14px] text-muted">This chat is empty.</p>}
      {turns?.map((t) => (
        <div key={t.id} className="flex flex-col gap-5">
          <div data-role="user" className="flex flex-col items-end">
            <p className="max-w-[85%] whitespace-pre-wrap break-words rounded-[20px] bg-raised px-4 py-2.5 text-[16px] leading-[24px] text-ink sm:max-w-[75%]">{t.text}</p>
          </div>
          <article className="flex gap-3 sm:gap-4" aria-label="AYRA">
            <span className="mt-0.5 hidden shrink-0 sm:block">
              <MiniOrb state="idle" size={26} />
            </span>
            <div className="min-w-0 flex-1">
              {t.reply ? <PastReply id={t.id} text={t.reply} /> : <p className="text-[15px] italic text-muted">No reply was recorded.</p>}
              {t.interrupted && <p className="mt-1.5 text-[12px] text-muted">Stopped early</p>}
            </div>
          </article>
        </div>
      ))}
    </div>
  );
}

export default function AssistantScreen() {
  const viewing = useUi((s) => (s.historySessionId && !s.historyOpen && s.historySessionId !== useSession.getState().sessionId ? s.historySessionId : null));
  const started = useSession((s) => s.timeline.length > 0);
  const timelineLen = useSession((s) => s.timeline.length);
  const tail = useSession((s) => {
    const id = s.turnOrder[s.turnOrder.length - 1];
    const t = id ? s.turns[id] : undefined;
    return t ? t.answer.length + t.cards.length * 1e5 + t.toolCallIds.length * 1e7 : 0;
  });
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useEffect(() => {
    const el = scroller.current;
    if (el && started && stick.current && !viewing) el.scrollTo({ top: el.scrollHeight });
  }, [timelineLen, tail, started, viewing]);

  // sending a message while reading a past chat returns to the live one
  const firstLen = useRef(timelineLen);
  useEffect(() => {
    if (timelineLen !== firstLen.current && useUi.getState().historySessionId) setUi({ historySessionId: null });
    firstLen.current = timelineLen;
  }, [timelineLen]);
  useEffect(() => {
    scroller.current?.scrollTo({ top: 0 });
  }, [viewing]);

  return (
    <div className="relative flex h-full flex-col">
      {!started && !viewing && <div className="assistant-glow" aria-hidden />}
      <div
        ref={scroller}
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
        }}
        className="scroll-thin relative min-h-0 flex-1 overflow-y-auto"
      >
        {viewing ? (
          <PastChat id={viewing} />
        ) : started ? (
          <div role="log" aria-label="Conversation" className="mx-auto flex max-w-[820px] flex-col gap-8 px-4 pb-10 pt-6 md:px-6">
            <Timeline />
          </div>
        ) : (
          <Welcome />
        )}
      </div>
      {(started || viewing) && (
        <div className="relative shrink-0 px-3 pb-[max(12px,env(safe-area-inset-bottom))] pt-1 md:px-6 md:pb-4">
          <div aria-hidden className="pointer-events-none absolute inset-x-0 -top-6 h-6 bg-gradient-to-t from-bg to-transparent" />
          <div className="mx-auto max-w-[820px]">
            <Composer />
          </div>
        </div>
      )}
    </div>
  );
}
