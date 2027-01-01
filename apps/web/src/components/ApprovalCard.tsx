import { useState } from "react";
import { Check, ChevronDown, ShieldCheck, X } from "lucide-react";
import type { ApprovalCard as Card } from "../store/sessionReducer";
import { api } from "../lib/api";
import { fmtCountdown } from "../lib/format";
import { useNow } from "../lib/hooks";
import { readDiffPayload } from "../lib/diff";
import { DiffViewer } from "./DiffViewer";
import { useUi } from "../store/ui";
import { RiskBadge, cx } from "./ui";

/** The part of a payload worth showing a person: code as code, a URL/recipient as a line. */
function readablePayload(p: Record<string, unknown>): { code?: string; lang?: string; lines: [string, string][] } {
  const code = typeof p.code === "string" ? p.code : undefined;
  const lang = typeof p.language === "string" ? p.language : undefined;
  const lines: [string, string][] = [];
  for (const [k, v] of Object.entries(p)) {
    if (k === "code" || k === "language" || k === "diff" || k === "unified_diff") continue;
    if (typeof v === "string" || typeof v === "number") lines.push([k.replace(/[_-]/g, " "), String(v)]);
  }
  return { code, lang, lines: lines.slice(0, 6) };
}

/**
 * Inline, modal-free confirmation. States the effect in plain language, shows what will run,
 * says whether it can be undone, and expires rather than defaulting to yes.
 * Resolution is driven by `approval.resolved` (buttons, voice "yes, send it", or expiry);
 * the POST response is only used to show progress/errors.
 */
export function ApprovalCard({ card }: { card: Card }) {
  const now = useNow(1000);
  const devView = useUi((s) => s.devView);
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [raw, setRaw] = useState(false);
  const left = Date.parse(card.expiresAt) - now;
  const expiredLocally = card.status === "pending" && left <= 0;
  const status = expiredLocally ? "expired" : card.status;
  const pending = status === "pending";
  const view = readablePayload(card.payload);
  const diff = readDiffPayload(card.payload);

  async function decide(decision: "approve" | "reject") {
    setBusy(decision);
    setErr(null);
    try {
      await api.decide(card.approvalId, decision);
      // stay "busy" until approval.resolved arrives over the stream
    } catch (e) {
      setErr((e as Error).message);
      setBusy(null);
    }
  }

  return (
    <section
      id={`approval-${card.approvalId}`}
      aria-label={`Confirmation required: ${card.effect}`}
      className={cx(
        "enter overflow-hidden rounded-[16px] border bg-panel transition-colors duration-200",
        pending ? "border-attention/45" : "border-line",
      )}
    >
      <div className="p-4">
        <header className="flex items-start gap-3">
          <span
            className={cx(
              "inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full",
              pending ? "bg-attention/10 text-attention" : "bg-raised text-muted",
            )}
          >
            <ShieldCheck size={16} aria-hidden />
          </span>
          <div className="min-w-0 flex-1">
            <p className="flex flex-wrap items-center gap-2 text-[12.5px] font-medium text-muted">
              {pending ? "Needs your OK" : "Confirmation"}
              {devView && <RiskBadge tier={card.riskTier} />}
              {devView && <span className="font-mono text-[11px]">{card.tool}</span>}
            </p>
            <h3 className="mt-0.5 text-[15px] font-semibold leading-[22px] text-ink">{card.effect}</h3>
          </div>
        </header>

        {diff && <DiffViewer view={diff} className="mt-3" />}
        {!diff && view.code && (
          <div className="mt-3 overflow-hidden rounded-[12px] border border-line bg-raised">
            {view.lang && <p className="border-b border-line px-3 py-1.5 font-mono text-[11px] uppercase tracking-[0.08em] text-muted">{view.lang}</p>}
            <pre className="scroll-thin max-h-56 overflow-auto px-3 py-2.5 font-mono text-[12.5px] leading-5 text-ink/90">{view.code}</pre>
          </div>
        )}
        {!diff && !view.code && view.lines.length > 0 && (
          <dl className="mt-3 grid gap-1.5 rounded-[12px] bg-raised px-3 py-2.5 text-[13px]">
            {view.lines.map(([k, v]) => (
              <div key={k} className="flex min-w-0 gap-3">
                <dt className="w-24 shrink-0 capitalize text-muted">{k}</dt>
                <dd className="min-w-0 break-words text-ink">{v}</dd>
              </div>
            ))}
          </dl>
        )}

        <p className="mt-3 text-[12.5px] leading-[18px] text-muted">
          {card.reversible ? "Can be undone afterwards." : "This can’t be undone."}
          {card.uiOnly ? " Confirm here — a spoken “yes” won’t approve this one." : " You can also answer by voice."}
        </p>

        <button
          type="button"
          onClick={() => setRaw((r) => !r)}
          aria-expanded={raw}
          className="mt-1.5 inline-flex items-center gap-1 text-[12.5px] text-muted transition-colors duration-150 hover:text-ink"
        >
          Technical details <ChevronDown size={12} aria-hidden className={cx("transition-transform duration-200", raw && "rotate-180")} />
        </button>
        {raw && (
          <pre className="fade-in scroll-thin mt-2 max-h-64 overflow-auto rounded-[10px] border border-line bg-bg p-3 font-mono text-[12px] leading-5 text-ink/85">
            {`tool: ${card.tool} · risk tier ${card.riskTier}\n`}
            {JSON.stringify(card.payload, null, 2)}
          </pre>
        )}
      </div>

      {pending ? (
        <footer className="flex flex-wrap items-center gap-2 border-t border-line bg-raised/50 px-4 py-3">
          <button
            type="button"
            onClick={() => void decide("approve")}
            disabled={busy !== null}
            className="inline-flex h-9 items-center gap-1.5 rounded-full bg-ink px-4 text-[13.5px] font-medium text-bg transition-opacity duration-150 hover:opacity-90 disabled:opacity-50"
          >
            <Check size={15} aria-hidden /> {busy === "approve" ? "Approving…" : "Approve"}
          </button>
          <button
            type="button"
            onClick={() => void decide("reject")}
            disabled={busy !== null}
            className="inline-flex h-9 items-center gap-1.5 rounded-full border border-line bg-panel px-4 text-[13.5px] font-medium text-ink transition-colors duration-150 hover:bg-raised disabled:opacity-50"
          >
            <X size={15} aria-hidden /> {busy === "reject" ? "Declining…" : "Decline"}
          </button>
          <span className="tnum ml-auto text-[12px] text-muted" aria-live="off">
            Expires in {fmtCountdown(left)}
          </span>
        </footer>
      ) : (
        <p
          className={cx(
            "flex items-center gap-1.5 border-t border-line px-4 py-2.5 text-[13px] font-medium",
            status === "approve" ? "text-accent-alt" : "text-muted",
          )}
        >
          {status === "approve" ? (
            <>
              <Check size={14} aria-hidden /> Approved
            </>
          ) : status === "reject" ? (
            "Declined — nothing was done"
          ) : (
            "Expired — nothing was done"
          )}
        </p>
      )}
      {err && <p className="px-4 pb-3 text-[12.5px] text-danger">Couldn’t send your decision: {err}</p>}
    </section>
  );
}
