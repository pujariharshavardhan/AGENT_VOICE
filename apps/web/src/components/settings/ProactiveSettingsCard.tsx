/** Settings → Notifications: morning brief on first connect, idle check-in and quiet hours.
 *  Reads and writes /v1/me/preferences itself (keys: autoBrief, briefIncludeNews, briefNewsTopic, briefLastSession,
 *  checkinEnabled, checkinIdleMinutes, checkinCooldownMinutes, quietHoursFrom, quietHoursTo). */
import { useEffect, useState } from "react";
import { describeTime, validateQuietHours } from "../../lib/timeOfDay";
import { Switch, cx } from "../ui";
import { Card, Row, SaveHint, SavedText, Unavailable, inputCls, usePreferences } from "./kit";

const IDLE_OPTIONS = [10, 15, 30, 60, 120];
const COOLDOWN_OPTIONS = [30, 60, 120, 240];

function str(v: unknown, fallback = ""): string {
  return typeof v === "string" ? v : fallback;
}

function num(v: unknown, fallback: number): number {
  return typeof v === "number" && Number.isFinite(v) ? v : fallback;
}

function QuietHoursRow({ from, to, disabled, onSave }: { from: string; to: string; disabled: boolean; onSave: (from: string, to: string) => void }) {
  const [f, setF] = useState(from);
  const [t, setT] = useState(to);
  useEffect(() => {
    setF(from);
    setT(to);
  }, [from, to]);
  const check = validateQuietHours(f, t);
  const commit = (nf: string, nt: string) => {
    if (validateQuietHours(nf, nt).ok && (nf !== from || nt !== to)) onSave(nf, nt);
  };
  const active = Boolean(from && to);
  return (
    <Row
      label="Quiet hours"
      description={
        check.ok
          ? active
            ? `Nothing is spoken unprompted from ${describeTime(from)} to ${describeTime(to)}. You can also say “don’t bother me after 11pm”.`
            : "Off. Pick a window, or say “don’t bother me after 11pm”."
          : check.error
      }
    >
      <input
        type="time"
        aria-label="Quiet hours start"
        value={f}
        onChange={(e) => {
          setF(e.target.value);
          commit(e.target.value, t);
        }}
        className={cx(inputCls, "sm:w-32")}
        disabled={disabled}
      />
      <span className="text-muted">to</span>
      <input
        type="time"
        aria-label="Quiet hours end"
        value={t}
        onChange={(e) => {
          setT(e.target.value);
          commit(f, e.target.value);
        }}
        className={cx(inputCls, "sm:w-32")}
        disabled={disabled}
      />
      {active && (
        <button
          type="button"
          onClick={() => {
            setF("");
            setT("");
            onSave("", "");
          }}
          className="h-10 rounded-[10px] px-3 text-[13px] text-muted transition-colors duration-[120ms] hover:text-ink disabled:opacity-50"
          disabled={disabled}
        >
          Turn off
        </button>
      )}
    </Row>
  );
}

export function ProactiveSettingsCard() {
  const { prefs, error, save, update } = usePreferences();
  const off = !prefs;
  const autoBrief = str(prefs?.autoBrief, "off") === "first_connect_of_day";
  const includeNews = prefs?.briefIncludeNews === true;
  const checkin = prefs?.checkinEnabled === true;
  const idle = num(prefs?.checkinIdleMinutes, 15);
  const cooldown = num(prefs?.checkinCooldownMinutes, 60);

  return (
    <>
      {error && <Unavailable what="Brief and check-in preferences" error={error} />}
      <Card title="Morning brief & check-ins">
        <Row label="Brief me when I first connect" description="Once a day (after 4 AM), AYRA speaks your brief when you open it — unless you start talking first.">
          <Switch checked={autoBrief} onChange={(v) => void update({ autoBrief: v ? "first_connect_of_day" : "off" })} label="Brief me when I first connect" disabled={off} />
        </Row>
        <Row label="Recap our last conversation" description="Adds a short “since we last spoke” line to the brief.">
          <Switch checked={prefs?.briefLastSession !== false} onChange={(v) => void update({ briefLastSession: v })} label="Recap our last conversation" disabled={off} />
        </Row>
        <Row label="Include headlines" description="Top three stories, skipped quietly if the news can’t be reached.">
          <Switch checked={includeNews} onChange={(v) => void update({ briefIncludeNews: v })} label="Include headlines" disabled={off} />
        </Row>
        {includeNews && (
          <Row label="News topic" description="Leave empty for top stories." htmlFor="p-news-topic">
            <SavedText id="p-news-topic" value={str(prefs?.briefNewsTopic)} onSave={(v) => void update({ briefNewsTopic: v })} placeholder="e.g. cricket, AI, markets" maxLength={100} />
          </Row>
        )}
        <Row label="Check in when I’m quiet" description="One short spoken line after a while of silence — never in meetings, focus mode or quiet hours, and within your daily cap.">
          <Switch checked={checkin} onChange={(v) => void update({ checkinEnabled: v })} label="Check in when I’m quiet" disabled={off} />
        </Row>
        {checkin && (
          <Row label="Check-in timing" description="How long to wait, and the minimum gap between check-ins.">
            <select aria-label="Idle minutes before a check-in" value={idle} onChange={(e) => void update({ checkinIdleMinutes: Number(e.target.value) })} className={cx(inputCls, "sm:w-36")} disabled={off}>
              {[...new Set([...IDLE_OPTIONS, idle])].sort((a, b) => a - b).map((m) => (
                <option key={m} value={m}>
                  after {m} min
                </option>
              ))}
            </select>
            <select aria-label="Minimum minutes between check-ins" value={cooldown} onChange={(e) => void update({ checkinCooldownMinutes: Number(e.target.value) })} className={cx(inputCls, "sm:w-40")} disabled={off}>
              {[...new Set([...COOLDOWN_OPTIONS, cooldown])].sort((a, b) => a - b).map((m) => (
                <option key={m} value={m}>
                  at most every {m >= 60 && m % 60 === 0 ? `${m / 60} h` : `${m} min`}
                </option>
              ))}
            </select>
          </Row>
        )}
        <QuietHoursRow
          from={str(prefs?.quietHoursFrom)}
          to={str(prefs?.quietHoursTo)}
          disabled={off}
          onSave={(quietHoursFrom, quietHoursTo) => void update({ quietHoursFrom, quietHoursTo })}
        />
        <div className="px-5 pb-3 text-right">
          <SaveHint state={save} />
        </div>
      </Card>
    </>
  );
}

export default ProactiveSettingsCard;
