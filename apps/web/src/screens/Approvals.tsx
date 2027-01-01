/**
 * Approvals — the mobile surface (§7.7): push-to-talk, approvals, the morning brief.
 * Lists live approval cards from this session plus pending ones from other surfaces (GET /v1/approvals).
 */
import { useMemo } from "react";
import { useSession } from "../store/session";
import type { ApprovalCard as Card } from "../store/sessionReducer";
import { useDisplayState } from "../store/displayState";
import { api } from "../lib/api";
import { usePoll } from "../lib/hooks";
import { ApprovalCard } from "../components/ApprovalCard";
import { BriefPreview } from "../components/BriefCard";
import { MicButton } from "../components/VoiceControls";
import { StateLabel } from "../core/Orb";
import OrbStatic from "../core/OrbStatic";
import { Empty, ErrorNote } from "../components/ui";

export default function ApprovalsScreen() {
  const live = useSession((s) => s.approvals);
  const state = useDisplayState();
  const poll = usePoll(() => api.approvals("pending"), 5000);

  const cards = useMemo(() => {
    const map = new Map<string, Card>();
    for (const a of poll.data ?? []) {
      map.set(a.id, {
        approvalId: a.id,
        turnId: a.turnId,
        tool: a.tool,
        riskTier: a.riskTier,
        effect: a.effect,
        payload: a.payload,
        reversible: a.reversible,
        expiresAt: a.expiresAt,
        uiOnly: a.riskTier >= 3,
        status: "pending",
        ts: a.createdAt,
      });
    }
    // the live stream is authoritative for anything it knows about (incl. approval.resolved)
    for (const a of Object.values(live)) if (a.status === "pending" || map.has(a.approvalId)) map.set(a.approvalId, a);
    return [...map.values()].sort((a, b) => (a.status === "pending" ? 0 : 1) - (b.status === "pending" ? 0 : 1) || b.ts.localeCompare(a.ts));
  }, [poll.data, live]);
  const pending = cards.filter((c) => c.status === "pending");

  return (
    <div className="scroll-thin h-full overflow-y-auto px-4 pb-12 pt-6 md:px-6 md:pt-10">
      <div className="mx-auto flex max-w-[720px] flex-col gap-6">
        <header>
          <h1 className="text-[28px] font-semibold leading-[36px] tracking-[-0.025em] text-ink md:text-[32px] md:leading-[40px]">Approvals</h1>
          <p className="mt-1.5 text-[15px] leading-[24px] text-muted">Anything AYRA wants to do that can’t be undone waits here for your OK.</p>
        </header>
        <section className="flex items-center gap-4 rounded-[16px] border border-line bg-panel p-4">
          <div className="h-14 w-14 shrink-0">
            <OrbStatic state={state} />
          </div>
          <div className="min-w-0 flex-1">
            <StateLabel state={state} size="sm" />
            <p className="mt-1 text-[13px] text-muted">Hold to talk — say “yes, go ahead” to approve most requests by voice.</p>
          </div>
          <MicButton size="lg" />
        </section>

        <section aria-labelledby="pending-h">
          <h2 id="pending-h" className="mb-3 flex items-center gap-2 text-[14px] font-semibold text-ink">
            Waiting on you
            {pending.length > 0 && <span className="tnum rounded-full bg-attention/10 px-2 text-[12px] font-medium leading-5 text-attention">{pending.length}</span>}
          </h2>
          {poll.error && !poll.data && <ErrorNote>Could not load approvals from other surfaces: {poll.error}</ErrorNote>}
          {cards.length === 0 ? (
            <Empty>Nothing needs your confirmation.</Empty>
          ) : (
            <div className="flex flex-col gap-3">
              {cards.slice(0, 12).map((c) => (
                <ApprovalCard key={c.approvalId} card={c} />
              ))}
            </div>
          )}
        </section>

        <BriefPreview />
      </div>
    </div>
  );
}
