/** Settings → Your AI key: the failover ladder. Shows each model AYRA can fall back to, in order, with a chip that
 *  reads "ok" or "resting 3m" (rate limited / overloaded models rest before AYRA tries them again).
 *  Reads GET /v1/providers itself and refreshes every 15 s while mounted. */
import { useEffect, useState } from "react";
import { api } from "../../lib/api";
import { chipLabel, chipTitle, chipTone, extractLadder, ladderSummary, rungName, type LadderRung } from "../../lib/ladderFormat";
import { Badge } from "../ui";
import { Card, Row } from "./kit";

const REFRESH_MS = 15_000;

export function ProviderLadder() {
  const [rungs, setRungs] = useState<LadderRung[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .providers()
        .then((data) => {
          if (!alive) return;
          setRungs(extractLadder(data));
          setFailed(false);
        })
        .catch(() => alive && setFailed(true));
    load();
    const t = window.setInterval(load, REFRESH_MS);
    return () => {
      alive = false;
      window.clearInterval(t);
    };
  }, []);

  // Nothing to show until the server reports a ladder (older cores do not).
  if (!rungs?.length) return null;

  return (
    <Card title="Fallback models">
      <Row label="Failover ladder" description={ladderSummary(rungs)}>
        <ol className="flex flex-wrap items-center gap-1.5" aria-label="Models in fallback order">
          {rungs.map((r, i) => (
            <li key={r.id} className="flex items-center gap-1.5" title={chipTitle(r)}>
              {i > 0 && (
                <span aria-hidden className="text-[11px] text-muted">
                  →
                </span>
              )}
              <span className="text-[12px] text-ink">{rungName(r)}</span>
              <Badge tone={chipTone(r)}>
                <span className="sr-only">{chipTitle(r)}</span>
                <span aria-hidden>{chipLabel(r)}</span>
              </Badge>
            </li>
          ))}
        </ol>
      </Row>
      {failed && <p className="px-5 pb-3 text-[12px] text-muted">Couldn’t refresh — showing the last known state.</p>}
    </Card>
  );
}

export default ProviderLadder;
