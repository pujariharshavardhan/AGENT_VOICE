/**
 * Clipboard suggestion chips (package context-capture). Off by default: only when the user turned on the
 * `clipboardActions` preference does AYRA peek at the clipboard — once, when this window regains focus. If the
 * text is new and a useful size, a row of chips offers Translate / Summarise / Explain / Fix writing / Ask about it.
 * Nothing is sent until a chip is tapped; the text never leaves the browser otherwise.
 */
import { useEffect, useRef, useState } from "react";
import { ClipboardList, X } from "lucide-react";
import { api } from "../lib/api";
import { CLIPBOARD_ACTIONS, clipboardCandidate, clipboardPrompt, clipPreview, type ClipboardAction } from "../lib/capture";
import { voice } from "../lib/voice";

export function ClipboardChips({ disabled = false }: { disabled?: boolean }) {
  const [text, setText] = useState<string | null>(null);
  const last = useRef<string | null>(null);
  const primed = useRef(false);

  useEffect(() => {
    let alive = true;
    const check = async () => {
      if (document.visibilityState === "hidden" || !navigator.clipboard?.readText) return;
      let enabled = false;
      try {
        const prefs = (await api.preferences()) as Record<string, unknown>;
        enabled = prefs.clipboardActions === true;
      } catch {
        return;
      }
      if (!enabled || !alive || !document.hasFocus()) {
        if (!enabled) setText(null);
        return;
      }
      let clip: string;
      try {
        clip = await navigator.clipboard.readText();
      } catch {
        return; // permission denied or the document lost focus — stay quiet
      }
      if (!alive) return;
      // The first look only records what's already there: chips are for something copied while away.
      if (!primed.current) {
        primed.current = true;
        last.current = clip;
        return;
      }
      const fresh = clipboardCandidate(last.current, clip);
      last.current = clip;
      if (fresh) setText(fresh);
    };
    const onFocus = () => void check();
    window.addEventListener("focus", onFocus);
    void check();
    return () => {
      alive = false;
      window.removeEventListener("focus", onFocus);
    };
  }, []);

  if (!text) return null;

  async function send(action: ClipboardAction) {
    const t = text;
    if (!t) return;
    setText(null);
    await voice.submitText(clipboardPrompt(action, t), "text");
  }

  return (
    <div className="pop-enter mb-2 flex flex-wrap items-center gap-1.5 px-2" role="group" aria-label="Do something with the text you copied">
      <span className="inline-flex min-w-0 max-w-full items-center gap-1.5 text-[12px] text-muted" title={text.slice(0, 400)}>
        <ClipboardList size={14} aria-hidden className="shrink-0" />
        <span className="truncate">Copied: “{clipPreview(text, 48)}”</span>
      </span>
      {CLIPBOARD_ACTIONS.map((a) => (
        <button
          key={a.id}
          type="button"
          disabled={disabled}
          onClick={() => void send(a.id)}
          className="inline-flex h-7 items-center rounded-full border border-line bg-panel px-2.5 text-[12.5px] text-ink transition-colors duration-150 hover:bg-raised disabled:opacity-40"
        >
          {a.label}
        </button>
      ))}
      <button type="button" onClick={() => setText(null)} aria-label="Dismiss clipboard suggestions" className="inline-flex h-7 w-7 items-center justify-center rounded-full text-muted hover:bg-raised hover:text-ink">
        <X size={13} aria-hidden />
      </button>
    </div>
  );
}
