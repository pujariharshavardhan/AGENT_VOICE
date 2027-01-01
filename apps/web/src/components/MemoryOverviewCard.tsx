/**
 * "What do you know about me" — the grouped memory overview returned by memory.recall (card kind
 * `memory_overview`), or built from raw memory rows. Category counts, the top facts of each, and a link to
 * the Memory screen where everything can be inspected, corrected or deleted.
 */
import { BookOpen } from "lucide-react";
import { categoryLabel, overviewFromCard, overviewSummary, type MemoryOverview } from "../lib/memoryOverview";
import { setUi } from "../store/ui";

export function MemoryOverviewCard({ overview, card }: { overview?: MemoryOverview | null; card?: unknown }) {
  const data = overview ?? overviewFromCard(card);
  if (!data) return null;
  const openMemory = () => setUi({ screen: "memory", memoryTab: "facts" });
  return (
    <section aria-label="What I know about you" className="hud-card enter overflow-hidden p-4 sm:p-5">
      <header className="mb-3 flex min-h-7 items-center justify-between gap-3">
        <span className="shrink-0 text-[12.5px] font-medium text-muted">What I know about you</span>
        <span className="min-w-0 truncate text-[12.5px] text-muted">{overviewSummary(data)}</span>
      </header>
      {data.categories.length === 0 ? (
        <p className="text-[13.5px] text-muted">
          Nothing saved yet. Say “remember that …” and I’ll keep it.
        </p>
      ) : (
        <ul className="grid gap-2.5 sm:grid-cols-2">
          {data.categories.map((c) => (
            <li key={c.name} className="min-w-0 rounded-[10px] border border-line bg-panel px-3 py-2.5">
              <div className="mb-1 flex items-center justify-between gap-2">
                <span className="truncate text-[13px] font-medium text-ink">{categoryLabel(c.name)}</span>
                <span
                  className="shrink-0 rounded-full border border-line px-2 text-[11.5px] tabular-nums text-muted"
                  aria-label={`${c.count} saved`}
                >
                  {c.count}
                </span>
              </div>
              {c.top.length > 0 && (
                <ul className="space-y-0.5">
                  {c.top.map((f) => (
                    <li key={f.id || f.content} className="truncate text-[12.5px] text-muted" title={f.content}>
                      {f.content}
                    </li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
      <div className="mt-3 flex justify-end">
        <button
          type="button"
          onClick={openMemory}
          className="inline-flex h-8 items-center gap-1.5 rounded-full border border-line bg-panel px-3 text-[12.5px] text-ink transition-colors duration-150 hover:bg-raised"
        >
          <BookOpen size={13} aria-hidden />
          Open Memory
        </button>
      </div>
    </section>
  );
}

export default MemoryOverviewCard;
