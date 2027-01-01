import { Sunrise } from "lucide-react";
import type { Brief, BriefSection } from "../contracts/rest";
import { api } from "../lib/api";
import { fmtTime } from "../lib/format";
import { usePoll } from "../lib/hooks";
import { voice } from "../lib/voice";
import { Button, Empty, cx } from "./ui";

export const BRIEF_UTTERANCE = "Start the morning brief";

export function startBrief(): void {
  void voice.submitText(BRIEF_UTTERANCE, "text");
}

export function BriefSections({ sections, maxLines = 99 }: { sections: BriefSection[]; maxLines?: number }) {
  if (!sections.length) return <Empty>Nothing to report.</Empty>;
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      {sections.map((s) => (
        <section key={s.title} className="min-w-0">
          <h4 className="label-caps mb-1">{s.title}</h4>
          <ul className="space-y-1">
            {s.lines.slice(0, maxLines).map((l, i) => (
              <li key={i} className="text-body text-ink">
                {l}
              </li>
            ))}
            {s.lines.length > maxLines && <li className="text-caption text-muted">+{s.lines.length - maxLines} more</li>}
          </ul>
        </section>
      ))}
    </div>
  );
}

/** `brief` event rendered in the transcript as a structured card. */
export function BriefEventCard({ spoken, sections }: { spoken: string; sections: BriefSection[] }) {
  return (
    <section aria-label="Morning brief" className="enter rounded-card border border-accent/40 bg-panel p-4">
      <header className="mb-3 flex items-center gap-2">
        <Sunrise size={16} className="text-accent" aria-hidden />
        <h3 className="text-body font-semibold text-ink">Morning brief</h3>
      </header>
      {spoken && <p className="mb-4 text-transcript text-ink/90">{spoken}</p>}
      <BriefSections sections={sections} />
    </section>
  );
}

/** Derive sections from the REST shape when the server sends none. */
function sectionsFrom(b: Brief): BriefSection[] {
  if (Array.isArray(b.sections) && b.sections.length) return b.sections;
  const out: BriefSection[] = [];
  if (b.calendar?.length) out.push({ title: "Calendar", lines: b.calendar.map((c) => `${fmtTime(c.at)} · ${c.title}${c.where ? ` · ${c.where}` : ""}`) });
  if (b.reminders?.length) out.push({ title: "Reminders", lines: b.reminders.map((r) => (r.dueAt ? `${fmtTime(r.dueAt)} · ${r.text}` : r.text)) });
  if (b.approvals?.length) out.push({ title: "Waiting on you", lines: b.approvals.map((a) => a.effect) });
  if (b.tasks?.length) out.push({ title: "Tasks", lines: b.tasks.map((t) => `${t.title} · ${t.status}`) });
  if (b.brief?.length) out.push({ title: "Overnight", lines: b.brief.map((x) => x.text) });
  if (b.review?.length) out.push({ title: "Memory to review", lines: b.review.map((m) => m.content) });
  return out;
}

/** Ambient card: GET /v1/brief preview + a start button. */
export function BriefPreview({ className }: { className?: string }) {
  const poll = usePoll(() => api.brief(), 60_000);
  const b = poll.data;
  const sections = b ? sectionsFrom(b) : [];
  return (
    <section aria-labelledby="brief-h" className={cx("rounded-card border border-line bg-panel/70 p-4", className)}>
      <header className="mb-3 flex items-center justify-between gap-3">
        <h2 id="brief-h" className="label-caps flex items-center gap-2">
          <Sunrise size={13} aria-hidden /> Morning brief
        </h2>
        <Button size="sm" variant="primary" onClick={startBrief}>
          Start the brief
        </Button>
      </header>
      {b?.greeting && <p className="mb-3 text-body text-ink">{b.greeting}</p>}
      {poll.error && !b && <p className="text-caption text-muted">Brief unavailable right now — you can still ask for it.</p>}
      {!poll.error && !b && <p className="text-caption text-muted">Loading…</p>}
      {b && (
        <div className="space-y-3">
          {sections.slice(0, 4).map((s) => (
            <div key={s.title}>
              <h3 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted">{s.title}</h3>
              <ul>
                {s.lines.slice(0, 2).map((l, i) => (
                  <li key={i} className="truncate text-caption text-ink" title={l}>
                    {l}
                  </li>
                ))}
                {s.lines.length > 2 && <li className="text-[11px] text-muted">+{s.lines.length - 2} more</li>}
              </ul>
            </div>
          ))}
          {sections.length === 0 && <p className="text-caption text-muted">A quiet day — nothing queued.</p>}
        </div>
      )}
    </section>
  );
}
