import { useState } from "react";
import { AlarmClock, Repeat, Timer, X } from "lucide-react";
import { api } from "../lib/api";
import { fmtCountdown, fmtTime } from "../lib/format";
import { useNow, usePoll } from "../lib/hooks";
import { deleteReminder, fetchUpcoming, type UpcomingNote } from "../lib/notifications";
import { cx } from "./ui";

/**
 * Reminders + timers, soonest first, with delete. Uses GET /v1/reminders (adds repeat info) and falls back to
 * GET /v1/notes on a core without it. A repeating reminder shows a repeat chip, and deleting it asks whether to
 * cancel just this one or the whole series.
 */
export function Upcoming({ className }: { className?: string }) {
  const poll = usePoll(async (): Promise<UpcomingNote[]> => {
    const rich = await fetchUpcoming();
    if (rich) return rich.filter((n) => !n.firedAt);
    const [r, t] = await Promise.all([api.notes("reminder"), api.notes("timer")]);
    return [...r, ...t].filter((n) => !n.firedAt);
  }, 10_000);
  const now = useNow(1000);
  const [err, setErr] = useState<string | null>(null);
  const [asking, setAsking] = useState<string | null>(null); // note id whose "this one / all" choice is open
  const items = [...(poll.data ?? [])].sort((a, b) => (a.dueAt ?? "9").localeCompare(b.dueAt ?? "9"));

  async function remove(n: UpcomingNote, series = false) {
    setAsking(null);
    poll.mutate((p) => (p ?? []).filter((x) => (series && n.seriesId ? x.seriesId !== n.seriesId : x.id !== n.id)));
    try {
      if (n.seriesId) await deleteReminder(n.id, series);
      else await api.deleteNote(n.id);
    } catch (e) {
      setErr((e as Error).message);
    }
    void poll.refresh(); // a skipped occurrence of a series is replaced by its next one
  }

  if (poll.error && !poll.data) return null; // endpoint unavailable: stay quiet on the ambient screen
  if (poll.data && items.length === 0) return null;
  return (
    <section aria-labelledby="upcoming-h" className={className}>
      <h2 id="upcoming-h" className="label-caps mb-2">
        Upcoming
      </h2>
      {err && <p className="text-caption text-danger">{err}</p>}
      <ul className="space-y-1">
        {items.slice(0, 5).map((n) => {
          const Icon = n.kind === "timer" ? Timer : AlarmClock;
          const left = n.dueAt ? Date.parse(n.dueAt) - now : null;
          return (
            <li key={n.id}>
              <div className="group flex items-center gap-2">
                <Icon size={14} className={cx("shrink-0", n.kind === "timer" ? "text-think" : "text-accent")} aria-hidden />
                <span className="min-w-0 flex-1 truncate text-body text-ink" title={n.text}>
                  {n.text}
                </span>
                {n.repeat && (
                  <span
                    className="inline-flex max-w-[45%] shrink items-center gap-1 truncate rounded-full bg-raised px-2 py-0.5 text-[11px] text-muted"
                    title={`Repeats ${n.repeat}`}
                  >
                    <Repeat size={10} aria-hidden />
                    <span className="truncate">{n.repeat}</span>
                  </span>
                )}
                <span className="tnum shrink-0 text-caption text-muted">
                  {n.kind === "timer" && left !== null ? (left > 0 ? fmtCountdown(left) : "now") : n.dueAt ? fmtTime(n.dueAt) : ""}
                </span>
                <button
                  type="button"
                  onClick={() => (n.seriesId ? setAsking(asking === n.id ? null : n.id) : void remove(n))}
                  aria-label={`Delete ${n.kind}: ${n.text}`}
                  aria-expanded={n.seriesId ? asking === n.id : undefined}
                  className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-control text-muted hover:bg-raised hover:text-ink"
                >
                  <X size={14} aria-hidden />
                </button>
              </div>
              {asking === n.id && (
                <div role="group" aria-label="Cancel which?" className="mb-1 ml-6 flex flex-wrap items-center gap-2 text-caption">
                  <span className="text-muted">Cancel</span>
                  <button type="button" onClick={() => void remove(n, false)} className="rounded-control px-2 py-1 text-ink hover:bg-raised">
                    This one
                  </button>
                  <button type="button" onClick={() => void remove(n, true)} className="rounded-control px-2 py-1 text-danger hover:bg-raised">
                    Whole series
                  </button>
                  <button type="button" onClick={() => setAsking(null)} className="rounded-control px-2 py-1 text-muted hover:bg-raised">
                    Keep
                  </button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
