import { useState } from "react";
import { AlertTriangle, Check, ChevronRight, Clock, Loader2, Undo2, X } from "lucide-react";
import type { ToolCall, ToolChoice } from "../store/sessionReducer";
import { fmtMs, humanArgs } from "../lib/format";
import { useNow } from "../lib/hooks";
import { api } from "../lib/api";
import { RiskBadge, cx } from "./ui";

/** Parses "· undo for 30s" off a tool.end summary. */
export function undoWindowSeconds(summary: string | null): number | null {
  const m = summary?.match(/undo for (\d+)\s*s\b/i);
  return m ? Number(m[1]) : null;
}

export function UndoButton({ callId, deadline, onDone }: { callId: string; deadline: number | null; onDone?: (msg: string) => void }) {
  const now = useNow(1000);
  const [state, setState] = useState<"idle" | "busy" | "done" | "error">("idle");
  const [msg, setMsg] = useState<string | null>(null);
  if (state === "done") return <span className="text-caption text-accent-alt">{msg ?? "Undone"}</span>;
  const left = deadline !== null ? Math.ceil((deadline - now) / 1000) : null;
  if (left !== null && left <= 0) return null;
  return (
    <span className="inline-flex items-center gap-2">
      <button
        type="button"
        disabled={state === "busy"}
        onClick={async (e) => {
          e.stopPropagation();
          setState("busy");
          try {
            const r = await api.undoTool(callId);
            setMsg(r.summary || (r.ok ? "Undone" : "Undo failed"));
            setState(r.ok ? "done" : "error");
            onDone?.(r.summary);
          } catch (err) {
            setMsg((err as Error).message);
            setState("error");
          }
        }}
        className="inline-flex h-8 items-center gap-1 rounded-control border border-line px-2 text-caption text-ink hover:border-focus disabled:opacity-50"
      >
        <Undo2 size={13} aria-hidden /> Undo{left !== null && <span className="tnum text-muted">{left}s</span>}
      </button>
      {state === "error" && <span className="text-caption text-attention">{msg}</span>}
    </span>
  );
}

/** The text turn sent when the user taps a quick-reply choice. */
export function choiceText(choice: ToolChoice): string {
  return `I mean ${choice.label}.`;
}

async function sendChoice(choice: ToolChoice): Promise<void> {
  const { voice } = await import("../lib/voice");      // lazy: keeps this card free of the voice runtime in tests
  await voice.submitText(choiceText(choice), "text");
}

/** Amber "not confirmed" chip: the action was requested but its effect couldn't be checked. */
export function UnverifiedChip() {
  return (
    <span
      className="inline-flex items-center gap-1 rounded-control border border-attention/40 px-1.5 text-caption text-attention"
      title="Requested, but ARIA couldn't confirm it took effect"
    >
      <AlertTriangle size={12} aria-hidden /> not confirmed
    </span>
  );
}

/** Quick-reply chips for an ambiguous result: tapping one answers with that choice. */
export function ChoiceChips({ choices, onPick }: { choices: ToolChoice[]; onPick?: (c: ToolChoice) => void }) {
  const [picked, setPicked] = useState<string | null>(null);
  return (
    <div className="flex flex-wrap gap-1.5" role="group" aria-label="Choose one">
      {choices.map((c, i) => (
        <button
          key={`${c.label}:${i}`}
          type="button"
          disabled={picked !== null}
          onClick={(ev) => {
            ev.stopPropagation();
            setPicked(c.label);
            if (onPick) onPick(c);
            else void sendChoice(c).catch(() => setPicked(null));
          }}
          className={cx(
            "inline-flex h-8 items-center rounded-control border px-2.5 text-caption hover:border-focus disabled:opacity-50",
            picked === c.label ? "border-focus text-ink" : "border-line text-ink",
          )}
        >
          {c.label}
        </button>
      ))}
    </div>
  );
}

/** Compact inline tool card: name, args in human terms, risk tier, duration, outcome; expandable raw payload. */
export function ToolCard({ call, onChoice }: { call: ToolCall; onChoice?: (c: ToolChoice) => void }) {
  const [open, setOpen] = useState(false);
  const undoS = call.status === "ok" ? undoWindowSeconds(call.summary) : null;
  const deadline = undoS !== null && call.endedTs ? Date.parse(call.endedTs) + undoS * 1000 : null;
  const outcome =
    call.status === "running" ? (
      <span className="inline-flex items-center gap-1 text-think">
        <Loader2 size={13} className="animate-spin motion-reduce:animate-none" aria-hidden /> running
      </span>
    ) : call.status === "ok" && /awaiting your confirmation/i.test(call.summary ?? "") ? (
      <span className="inline-flex items-center gap-1 text-attention">
        <Clock size={13} aria-hidden /> awaiting your confirmation
      </span>
    ) : call.status === "ok" ? (
      <span className="inline-flex items-center gap-1 text-accent-alt">
        <Check size={13} aria-hidden /> completed
      </span>
    ) : (
      <span className="inline-flex items-center gap-1 text-danger">
        <X size={13} aria-hidden /> failed
      </span>
    );
  return (
    <div className="enter rounded-card border border-line bg-panel">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-start gap-2 px-3 py-2.5 text-left"
      >
        <ChevronRight
          size={14}
          aria-hidden
          className={cx("mt-1 shrink-0 text-muted transition-transform duration-[120ms]", open && "rotate-90")}
        />
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="font-mono text-[13px] text-ink">{call.tool}</span>
            <RiskBadge tier={call.riskTier} />
          </span>
          <span className="mt-0.5 block truncate text-caption text-muted">
            {call.human || humanArgs(call.args)}
            {call.summary && <> → {call.summary}</>}
          </span>
          <span className="mt-0.5 flex flex-wrap items-center gap-x-3 text-caption">
            {outcome}
            {call.status === "ok" && call.verified === "unknown" && <UnverifiedChip />}
            {call.status === "ok" && call.verified === "no" && (
              <span className="inline-flex items-center gap-1 rounded-control border border-danger/40 px-1.5 text-caption text-danger">
                <X size={12} aria-hidden /> didn&apos;t take effect
              </span>
            )}
            {call.ms !== null && <span className="tnum text-muted">{fmtMs(call.ms)}</span>}
          </span>
        </span>
      </button>
      {call.status === "ok" && call.choices && call.choices.length > 0 && (
        <div className="px-3 pb-2 pl-8">
          <ChoiceChips choices={call.choices} onPick={onChoice} />
        </div>
      )}
      {undoS !== null && (
        <div className="px-3 pb-2 pl-8">
          <UndoButton callId={call.callId} deadline={deadline} />
        </div>
      )}
      {open && (
        <pre className="scroll-thin mx-3 mb-3 max-h-64 overflow-auto rounded-control bg-bg p-3 font-mono text-[12px] leading-5 text-muted">
          {JSON.stringify({ callId: call.callId, tool: call.tool, args: call.args, summary: call.summary, ms: call.ms, verified: call.verified, choices: call.choices }, null, 2)}
        </pre>
      )}
    </div>
  );
}
