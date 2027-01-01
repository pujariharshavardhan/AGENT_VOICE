/**
 * Secure secret entry for the browser agent (`secret.request`). The value lives only in this
 * component's local state, is sent once to POST /v1/secrets/{id}, and is cleared immediately —
 * it never enters the session store, logs, the transcript or speech.
 */
import { useEffect, useRef, useState } from "react";
import { Eye, EyeOff, KeyRound, Loader2, Lock } from "lucide-react";
import { useSession, dispatch } from "../store/session";
import { api } from "../lib/api";
import { fmtCountdown } from "../lib/format";
import { useNow } from "../lib/hooks";
import { useDialogFocus } from "./Drawer";

export function SecretPrompt() {
  const req = useSession((s) => s.secretRequest);
  const ref = useRef<HTMLDivElement>(null);
  const [value, setValue] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const now = useNow(1000);

  // wipe on every request change / close
  useEffect(() => {
    setValue("");
    setShow(false);
    setErr(null);
    setBusy(false);
  }, [req?.requestId]);
  useEffect(() => () => setValue(""), []);

  const cancel = async () => {
    if (!req) return;
    const id = req.requestId;
    setValue("");
    dispatch({ t: "local/secretClosed", requestId: id });
    await api.cancelSecret(id).catch(() => undefined);
  };
  useDialogFocus(!!req, ref, () => void cancel());

  if (!req) return null;
  const left = Date.parse(req.expiresAt) - now;
  const expired = Number.isFinite(left) && left <= 0;

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center p-4">
      <div className="scrim absolute inset-0 backdrop-blur-[2px]" aria-hidden />
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="secret-h" className="pop-enter relative w-full max-w-[440px] rounded-[18px] border border-line bg-panel p-6 shadow-pop">
        <span className="inline-flex h-11 w-11 items-center justify-center rounded-full bg-raised text-ink">
          <KeyRound size={20} aria-hidden />
        </span>
        <h2 id="secret-h" className="mt-4 text-[20px] font-semibold tracking-[-0.01em] text-ink">
          {req.label || "Enter a secret"}
        </h2>
        <p className="mt-1 text-[14px] leading-[22px] text-muted">
          {req.purpose}
          {req.site && (
            <>
              {" "}
              on <span className="font-medium text-ink">{req.site}</span>
            </>
          )}
        </p>
        <form
          className="mt-5"
          autoComplete="off"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!value || busy || expired) return;
            setBusy(true);
            setErr(null);
            const v = value;
            setValue(""); // drop it from the UI before the request returns
            try {
              await api.submitSecret(req.requestId, v);
              dispatch({ t: "local/secretClosed", requestId: req.requestId });
            } catch (e2) {
              setErr((e2 as Error).message);
              setBusy(false);
            }
          }}
        >
          <label htmlFor="secret-input" className="sr-only">
            {req.label}
          </label>
          <div className="relative">
            <input
              id="secret-input"
              data-autofocus
              type={show ? "text" : "password"}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              autoComplete="new-password"
              autoCorrect="off"
              autoCapitalize="off"
              spellCheck={false}
              disabled={busy || expired}
              className="h-12 w-full rounded-[12px] border border-line bg-bg pl-4 pr-12 font-mono text-[15px] text-ink focus:border-ink/40 focus:outline-none"
            />
            <button
              type="button"
              onClick={() => setShow((s) => !s)}
              aria-label={show ? "Hide" : "Show"}
              className="absolute right-1.5 top-1.5 inline-flex h-9 w-9 items-center justify-center rounded-[9px] text-muted hover:bg-raised hover:text-ink"
            >
              {show ? <EyeOff size={16} aria-hidden /> : <Eye size={16} aria-hidden />}
            </button>
          </div>
          <p className="mt-3 flex items-start gap-2 rounded-[10px] bg-raised p-3 text-[12.5px] leading-5 text-muted">
            <Lock size={14} className="mt-0.5 shrink-0 text-ink" aria-hidden />
            This goes only to the browser agent for this step; it is never saved or shown in chat.
          </p>
          {err && <p className="mt-2 text-[13px] text-danger">Couldn’t send: {err}</p>}
          {expired && <p className="mt-2 text-[13px] text-attention">This request expired.</p>}
          <div className="mt-5 flex items-center gap-2">
            {Number.isFinite(left) && !expired && <span className="tnum text-[12px] text-dim">Expires in {fmtCountdown(left)}</span>}
            <span className="flex-1" />
            <button type="button" onClick={() => void cancel()} className="h-10 rounded-[10px] px-4 text-[14px] text-ink hover:bg-raised">
              Cancel
            </button>
            <button type="submit" disabled={!value || busy || expired} className="inline-flex h-10 items-center gap-2 rounded-[10px] bg-ink px-4 text-[14px] font-medium text-bg disabled:opacity-40">
              {busy && <Loader2 size={14} className="animate-spin" aria-hidden />} Submit
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
