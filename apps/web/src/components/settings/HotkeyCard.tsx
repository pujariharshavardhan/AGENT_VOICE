/** Settings → Voice: optional global push-to-talk shortcut (GET/PUT /v1/voice/hotkey). Off by default.
 *  While it's on, holding the chord anywhere on the PC talks to AYRA (released = sent). The core only watches the
 *  chord's own keys and tells this app "held / released"; it never records typing or acts on its own. */
import { useEffect, useState } from "react";
import { API_BASE } from "../../lib/api";
import { Switch, cx } from "../ui";
import { Card, Row, SaveHint, Unavailable, inputCls } from "./kit";

export interface HotkeyStatus {
  enabled: boolean;
  chord: string;
  default?: string;
  scope: "global" | "unavailable";
  running?: boolean;
  note?: string | null;
}

const PRESETS = ["Ctrl+Alt+Space", "Ctrl+Shift+Space", "Ctrl+Alt+A", "F8", "F9"];

async function call(method: "GET" | "PUT", body?: { enabled: boolean; chord?: string }): Promise<HotkeyStatus> {
  const res = await fetch(`${API_BASE}/v1/voice/hotkey`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : `${res.status} ${res.statusText}`;
    throw new Error(detail);
  }
  return data as HotkeyStatus;
}

export function HotkeyCard() {
  const [st, setSt] = useState<HotkeyStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [save, setSave] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [problem, setProblem] = useState<string | null>(null);
  const [custom, setCustom] = useState("");

  useEffect(() => {
    call("GET")
      .then((s) => {
        setSt(s);
        setCustom(s.chord);
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  const apply = async (enabled: boolean, chord: string) => {
    setSave("saving");
    setProblem(null);
    try {
      const s = await call("PUT", { enabled, chord });
      setSt(s);
      setCustom(s.chord);
      setSave("saved");
    } catch (e) {
      setProblem((e as Error).message);
      setSave("error");
    }
    setTimeout(() => setSave("idle"), 1800);
  };

  if (error) return <Unavailable what="Push-to-talk shortcut" error={error} />;
  const unavailable = st?.scope === "unavailable";
  const chord = st?.chord ?? "Ctrl+Alt+Space";
  const options = [...new Set([...PRESETS, chord])];

  return (
    <Card title="Push-to-talk shortcut">
      <Row
        label="Hold a shortcut anywhere to talk"
        description={
          unavailable
            ? st?.note || "Global shortcuts aren't available where AYRA's core is running."
            : st?.enabled
              ? `Hold ${chord} in any app to talk to AYRA; let go to send.`
              : `Off. When on, hold ${chord} in any app to talk — even when this window isn't in front.`
        }
      >
        <Switch
          checked={!!st?.enabled}
          onChange={(v) => void apply(v, chord)}
          label="Global push-to-talk shortcut"
          disabled={!st || (unavailable && !st.enabled)}
        />
      </Row>
      <Row label="Shortcut" description={problem ?? "Ctrl, Alt, Shift or Win plus one key — or a lone function key."} htmlFor="ptt-chord">
        <select
          aria-label="Choose a shortcut"
          value={options.includes(custom) ? custom : chord}
          onChange={(e) => void apply(!!st?.enabled, e.target.value)}
          className={cx(inputCls, "sm:w-44")}
          disabled={!st}
        >
          {options.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
        <input
          id="ptt-chord"
          value={custom}
          onChange={(e) => setCustom(e.target.value)}
          onBlur={() => custom.trim() && custom.trim() !== chord && void apply(!!st?.enabled, custom.trim())}
          onKeyDown={(e) => {
            if (e.key === "Enter") (e.target as HTMLInputElement).blur();
          }}
          placeholder="e.g. Ctrl+Alt+Space"
          maxLength={40}
          className={cx(inputCls, "sm:w-44", problem && "border-danger")}
          disabled={!st}
          aria-invalid={!!problem}
        />
      </Row>
      <div className="px-5 pb-3 text-right">
        <SaveHint state={save} />
      </div>
    </Card>
  );
}
