/** "Last time…" chip: a one-line recap of the previous session (GET /v1/memory/recap). Dismissing it marks the
 *  summary surfaced on the server, so neither the chip nor the voice greeting repeats it. */
import { useEffect, useState } from "react";
import { History, X } from "lucide-react";
import { isRecapDismissed, recapLabel, rememberDismissed, type Recap } from "../lib/memoryCategories";
import { memoryExtApi } from "../lib/memoryContinuityApi";

const store = (): Storage | null => {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
};

export function LastSessionChip({ className = "" }: { className?: string }) {
  const [recap, setRecap] = useState<Recap | null>(null);

  useEffect(() => {
    let alive = true;
    memoryExtApi
      .recap()
      .then((r) => {
        if (alive && r?.recap && !isRecapDismissed(r.recap.id, store())) setRecap(r.recap);
      })
      .catch(() => {
        /* core unreachable or endpoint missing: no chip */
      });
    return () => {
      alive = false;
    };
  }, []);

  if (!recap) return null;
  const label = recapLabel(recap);

  function dismiss() {
    if (!recap) return;
    rememberDismissed(recap.id, store());
    setRecap(null);
    void memoryExtApi.dismissRecap().catch(() => undefined);
  }

  return (
    <div
      role="status"
      className={`inline-flex max-w-full items-center gap-2 rounded-full border border-line bg-panel py-1 pl-3 pr-1 text-caption text-muted ${className}`}
    >
      <History size={14} aria-hidden className="shrink-0 text-accent" />
      <span className="min-w-0 truncate" title={label}>
        {label}
      </span>
      <button
        type="button"
        onClick={dismiss}
        aria-label="Dismiss last session recap"
        className="grid h-6 w-6 shrink-0 place-items-center rounded-full hover:bg-bg hover:text-ink"
      >
        <X size={13} aria-hidden />
      </button>
    </div>
  );
}

export default LastSessionChip;
