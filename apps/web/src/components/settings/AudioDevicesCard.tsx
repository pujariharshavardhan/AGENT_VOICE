/** Settings → Voice: microphone / speaker selection, a 3-second mic check with a level meter and a speaker test. */
import { useCallback, useEffect, useRef, useState } from "react";
import { listDevices, onDeviceChange, playTestChime, resolveDevice, supportsOutputSelection, type AudioDevice } from "../../lib/devices";
import { meterLevel, runMicCheck, verdictText, type MicCheckResult } from "../../lib/micCheck";
import { setMicDevice, setSpeakerDevice, useAudioPrefs } from "../../store/audioPrefs";
import { cx } from "../ui";
import { Card, Row, inputCls } from "./kit";

const DEFAULT = "__default__";
const btnCls =
  "inline-flex h-10 items-center gap-1.5 rounded-[10px] border border-line px-3 text-[13px] text-ink transition-colors duration-[120ms] hover:border-focus disabled:opacity-50";

function nameOf(d: AudioDevice, i: number, what: string): string {
  return d.label || `${what} ${i + 1}`;
}

function useDeviceLists() {
  const [inputs, setInputs] = useState<AudioDevice[]>([]);
  const [outputs, setOutputs] = useState<AudioDevice[]>([]);
  const [labelled, setLabelled] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const refresh = useCallback(async (prompt: boolean) => {
    const l = await listDevices({ prompt });
    setInputs(l.inputs.filter((d) => d.id !== "default" && d.id !== "communications"));
    setOutputs(l.outputs.filter((d) => d.id !== "default" && d.id !== "communications"));
    setLabelled(l.labelled);
    setLoaded(true);
  }, []);
  useEffect(() => {
    void refresh(false);
    return onDeviceChange(() => void refresh(false));
  }, [refresh]);
  return { inputs, outputs, labelled, loaded, refresh };
}

function Meter({ level }: { level: number }) {
  const bars = 16;
  const lit = Math.round(level * bars);
  return (
    <div className="flex h-6 items-end gap-[3px]" role="meter" aria-label="Microphone level" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(level * 100)}>
      {Array.from({ length: bars }, (_, i) => (
        <span
          key={i}
          className={cx("w-[5px] rounded-[2px] transition-colors duration-75", i < lit ? (i >= bars - 2 ? "bg-danger" : i >= bars - 5 ? "bg-attention" : "bg-accent") : "bg-raised")}
          style={{ height: `${30 + (i / bars) * 70}%` }}
        />
      ))}
    </div>
  );
}

export function AudioDevicesCard() {
  const mic = useAudioPrefs((s) => s.micDevice);
  const speaker = useAudioPrefs((s) => s.speakerDevice);
  const { inputs, outputs, labelled, loaded, refresh } = useDeviceLists();
  const canPickOutput = supportsOutputSelection() && outputs.length > 0;

  const micRes = resolveDevice(mic, inputs);
  const spkRes = resolveDevice(speaker, outputs);

  const [checking, setChecking] = useState(false);
  const [level, setLevel] = useState(0);
  const [result, setResult] = useState<MicCheckResult | null>(null);
  const [checkError, setCheckError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const [testing, setTesting] = useState(false);
  const [testNote, setTestNote] = useState<string | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);

  const checkMic = async () => {
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    setChecking(true);
    setResult(null);
    setCheckError(null);
    try {
      const r = await runMicCheck({ deviceId: micRes.id, signal: ac.signal, onLevel: setLevel });
      if (!ac.signal.aborted) setResult(r);
      if (!labelled) void refresh(false);              // permission was just granted: names are available now
    } catch (e) {
      if ((e as Error).name !== "AbortError") {
        const name = (e as Error).name;
        setCheckError(
          name === "NotAllowedError"
            ? "Microphone permission was blocked. Allow it from the address bar, then try again."
            : name === "NotFoundError"
              ? "No microphone was found."
              : name === "NotReadableError"
                ? "The microphone is in use by another app or can’t be opened."
                : (e as Error).message || "The microphone couldn’t be opened.",
        );
      }
    } finally {
      if (abortRef.current === ac) {
        setChecking(false);
        setLevel(0);
      }
    }
  };

  const testSpeaker = async () => {
    setTesting(true);
    setTestNote(null);
    try {
      const { routed } = await playTestChime(spkRes.id);
      if (!routed && spkRes.id) setTestNote("Couldn’t reach that speaker — the chime played on the default output.");
      else setTestNote("Did you hear a three-note chime? If not, check the volume and the selected speaker.");
    } catch {
      setTestNote("Audio playback isn’t available in this browser.");
    } finally {
      setTesting(false);
    }
  };

  const verdict = result ? verdictText(result.verdict) : null;
  const aec =
    result?.echoCancellation === true
      ? "Echo cancellation is on, so AYRA won’t hear herself through your speakers."
      : result?.echoCancellation === false
        ? "Echo cancellation isn’t active on this mic — use headphones so AYRA doesn’t hear herself."
        : result
          ? "This browser doesn’t report whether echo cancellation is active."
          : null;

  return (
    <Card title="Audio devices">
      <Row
        label="Microphone"
        htmlFor="ad-mic"
        description={
          micRes.fallback
            ? `${mic?.label || "The selected microphone"} isn’t connected — using the system default until it’s back.`
            : !labelled && loaded
              ? "Device names appear after you allow microphone access."
              : "Used for everything AYRA hears. Switching takes effect immediately."
        }
      >
        <select
          id="ad-mic"
          className={cx(inputCls, "sm:w-72")}
          value={micRes.id && inputs.some((d) => d.id === micRes.id) ? micRes.id : DEFAULT}
          onChange={(e) => {
            const id = e.target.value;
            const d = inputs.find((x) => x.id === id);
            setMicDevice(id === DEFAULT || !d ? null : { id: d.id, label: d.label });
            setResult(null);
          }}
        >
          <option value={DEFAULT}>System default</option>
          {inputs.map((d, i) => (
            <option key={d.id || i} value={d.id}>
              {nameOf(d, i, "Microphone")}
            </option>
          ))}
        </select>
        {!labelled && loaded && (
          <button type="button" className={btnCls} onClick={() => void refresh(true)}>
            Show names
          </button>
        )}
      </Row>

      <Row
        label="Check microphone"
        description={checking ? "Say a sentence at your normal volume…" : "Records three seconds (nothing is saved) and tells you how you sound."}
      >
        {(checking || result) && <Meter level={checking ? level : result ? meterLevel(result.loudRms) : 0} />}
        {checking ? (
          <button type="button" className={btnCls} onClick={() => abortRef.current?.abort()}>
            Stop
          </button>
        ) : (
          <button type="button" className={btnCls} onClick={() => void checkMic()}>
            Check microphone
          </button>
        )}
      </Row>
      {(verdict || checkError) && (
        <div role="status" aria-live="polite" className="border-b border-line px-4 py-3 text-[13px] leading-5 sm:px-5">
          {checkError ? (
            <p className="text-danger">{checkError}</p>
          ) : (
            verdict && (
              <>
                <p className={cx("font-medium", result?.verdict === "good" ? "text-accent" : result?.verdict === "clipping" || result?.verdict === "silent" ? "text-danger" : "text-attention")}>
                  {verdict.title}
                </p>
                <p className="mt-0.5 text-muted">{verdict.detail}</p>
                {aec && <p className="mt-1 text-muted">{aec}</p>}
                {result?.deviceLabel && <p className="mt-1 text-dim">Tested: {result.deviceLabel}</p>}
              </>
            )
          )}
        </div>
      )}

      <Row
        label="Speaker"
        htmlFor="ad-speaker"
        description={
          !supportsOutputSelection()
            ? "This browser always plays through the system default output. Change it in your system sound settings."
            : spkRes.fallback
              ? `${speaker?.label || "The selected speaker"} isn’t connected — using the system default until it’s back.`
              : "Where AYRA’s voice, chimes and sounds play."
        }
      >
        {canPickOutput && (
          <select
            id="ad-speaker"
            className={cx(inputCls, "sm:w-72")}
            value={spkRes.id && outputs.some((d) => d.id === spkRes.id) ? spkRes.id : DEFAULT}
            onChange={(e) => {
              const id = e.target.value;
              const d = outputs.find((x) => x.id === id);
              setSpeakerDevice(id === DEFAULT || !d ? null : { id: d.id, label: d.label });
              setTestNote(null);
            }}
          >
            <option value={DEFAULT}>System default</option>
            {outputs.map((d, i) => (
              <option key={d.id || i} value={d.id}>
                {nameOf(d, i, "Speaker")}
              </option>
            ))}
          </select>
        )}
        <button type="button" className={btnCls} onClick={() => void testSpeaker()} disabled={testing}>
          {testing ? "Playing…" : "Test speaker"}
        </button>
      </Row>
      {testNote && (
        <p role="status" className="px-4 pb-4 text-[13px] leading-5 text-muted sm:px-5">
          {testNote}
        </p>
      )}
    </Card>
  );
}
