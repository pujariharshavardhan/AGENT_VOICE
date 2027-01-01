import { useRef, useState, type KeyboardEvent } from "react";
import { useNow } from "../lib/hooks";
import { Mic, MicOff, Send, Square } from "lucide-react";
import { useVoice, voice } from "../lib/voice";
import { useUi } from "../store/ui";
import { inputLevel, outputLevel } from "../core/levels";
import { LevelMeter } from "./charts";
import { Switch, cx } from "./ui";

/** Click-and-hold push-to-talk (also Space anywhere outside a text field). */
export function MicButton({ size = "md" }: { size?: "md" | "lg" }) {
  const muted = useUi((s) => s.muted);
  const held = useUi((s) => s.pttHeld);
  const supported = useUi((s) => s.asrSupported);
  const dim = size === "lg" ? "h-14 w-14" : "h-10 w-10";
  return (
    <button
      type="button"
      aria-label={muted ? "Microphone muted" : held ? "Listening — release to send" : "Hold to talk (or hold Space)"}
      aria-pressed={held}
      disabled={!supported}
      title={supported ? "Hold to talk · or hold Space" : "Speech recognition not supported in this browser"}
      onPointerDown={(e) => {
        e.currentTarget.setPointerCapture(e.pointerId);
        void voice.pttDown();
      }}
      onPointerUp={() => voice.pttUp()}
      onPointerCancel={() => voice.pttUp()}
      onKeyDown={(e) => {
        if ((e.key === "Enter" || e.key === " ") && !e.repeat) {
          e.preventDefault();
          e.stopPropagation();
          void voice.pttDown();
        }
      }}
      onKeyUp={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          e.stopPropagation();
          voice.pttUp();
        }
      }}
      className={cx(
        dim,
        "inline-flex shrink-0 touch-none select-none items-center justify-center rounded-full border transition-[background,border-color,transform] duration-[120ms] ease-[cubic-bezier(.2,.8,.2,1)] disabled:opacity-40",
        held ? "scale-105 border-accent bg-accent/25 text-accent" : muted ? "border-danger/60 text-danger" : "border-line bg-raised text-ink hover:border-focus",
      )}
    >
      {muted ? <MicOff size={size === "lg" ? 22 : 18} aria-hidden /> : <Mic size={size === "lg" ? 22 : 18} aria-hidden />}
    </button>
  );
}

export function MuteButton() {
  const muted = useUi((s) => s.muted);
  return (
    <button
      type="button"
      aria-pressed={muted}
      onClick={() => voice.setMuted(!muted)}
      className={cx(
        "inline-flex h-10 items-center gap-2 rounded-full border px-4 text-body transition-colors duration-[120ms]",
        muted ? "border-danger/60 bg-danger/10 text-danger" : "border-line bg-raised text-ink hover:border-focus",
      )}
    >
      {muted ? <MicOff size={16} aria-hidden /> : <Mic size={16} aria-hidden />}
      {muted ? "Mic muted — unmute" : "Mute mic"}
    </button>
  );
}

export function HandsFreeToggle() {
  const on = useUi((s) => s.handsFree);
  const muted = useUi((s) => s.muted);
  const supported = useUi((s) => s.asrSupported);
  return (
    <label className="inline-flex items-center gap-1 text-caption text-muted">
      <Switch checked={on} onChange={(v) => void voice.setHandsFree(v)} label="Hands-free listening" disabled={muted || !supported} showText={false} />
      Hands-free
    </label>
  );
}

/** "Read answers aloud" for typed messages (off by default; voice turns and voice mode always speak). */
export function ReadAloudToggle() {
  const on = useVoice((s) => s.readAloudTyped);
  const speakReplies = useUi((s) => s.speakReplies);
  return (
    <label className="inline-flex items-center gap-1 text-caption text-muted" title={speakReplies ? "Speak answers to typed messages too" : "Speech is off (Settings → Speak replies)"}>
      <Switch checked={on && speakReplies} onChange={(v) => voice.setReadAloudTyped(v)} label="Read answers aloud" disabled={!speakReplies} showText={false} />
      Read aloud
    </label>
  );
}

/** Separate meters for input (mic) and output (speech) — they never share a signal. */
export function LevelMeters() {
  const speaking = useVoice((s) => s.outputActive);
  return (
    <span className="inline-flex items-center gap-3 text-[11px] text-muted">
      <span className="inline-flex items-center gap-1.5">
        in <LevelMeter level={inputLevel} label="Microphone level" />
      </span>
      <span className="inline-flex items-center gap-1.5">
        out <LevelMeter level={outputLevel} label="Speech output level" color="var(--color-accent-alt)" />
      </span>
      {speaking && (
        <button
          type="button"
          onClick={() => voice.stopSpeaking()}
          className="inline-flex h-8 items-center gap-1 rounded-control border border-line px-2 text-caption text-ink hover:border-focus"
        >
          <Square size={11} aria-hidden /> Stop
        </button>
      )}
    </span>
  );
}

/** Mic + text field + send. ⌘/Ctrl+Enter (or Enter) submits; Shift+Enter is a newline. */
export function InputBar({ placeholder = "Speak, or type…" }: { placeholder?: string }) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const ref = useRef<HTMLTextAreaElement>(null);
  const micError = useUi((s) => s.micError);
  const asrSupported = useUi((s) => s.asrSupported);
  const connection = useUi((s) => s.connection);

  async function submit() {
    const t = text.trim();
    if (!t || sending) return;
    setSending(true);
    const ok = await voice.submitText(t, "text");
    setSending(false);
    if (ok) setText("");
    ref.current?.focus();
  }

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey || !e.shiftKey)) {
      e.preventDefault();
      void submit();
    }
  }

  return (
    <div className="w-full">
      <div className="flex items-end gap-2 rounded-card border border-line bg-panel p-2 focus-within:border-focus">
        <MicButton />
        <label htmlFor="aria-input" className="sr-only">
          Message AYRA
        </label>
        <textarea
          id="aria-input"
          ref={ref}
          rows={1}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKey}
          placeholder={asrSupported ? placeholder : "Type to AYRA (speech recognition unavailable in this browser)"}
          className="scroll-thin max-h-40 min-h-10 flex-1 resize-none bg-transparent px-2 py-2 text-transcript text-ink placeholder:text-muted focus:outline-none"
        />
        <span className="hidden pb-3 font-mono text-[11px] text-muted sm:inline">⌘/Ctrl ↵</span>
        <button
          type="button"
          onClick={() => void submit()}
          disabled={!text.trim() || sending}
          aria-label="Send"
          className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-control bg-accent text-bg transition-[filter,opacity] duration-[120ms] hover:brightness-110 disabled:opacity-40"
        >
          <Send size={16} aria-hidden />
        </button>
      </div>
      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 px-1">
        <span className="text-caption text-muted">
          {micError ? (
            <span className="text-attention">{micError}</span>
          ) : connection === "offline" ? (
            <span className="text-attention">Offline — messages can't be sent until AYRA core is reachable.</span>
          ) : asrSupported ? (
            "Hold the mic or Space to talk · speak over AYRA to interrupt"
          ) : (
            "Speech recognition isn't supported here — text input only."
          )}
        </span>
        <span className="flex flex-wrap items-center gap-3">
          <WakeIndicator />
          <LevelMeters />
          <HandsFreeToggle />
          <ReadAloudToggle />
        </span>
      </div>
    </div>
  );
}

/** Subtle hands-free status: "Listening for 'Hey AYRA'" or the follow-up countdown. */
export function WakeIndicator() {
  const handsFree = useUi((s) => s.handsFree);
  const requireWake = useUi((s) => s.requireWakePhrase);
  const muted = useUi((s) => s.muted);
  const followUpUntil = useUi((s) => s.followUpUntil);
  const now = useNow(500);
  if (!handsFree || muted) return null;
  const follow = followUpUntil > now ? Math.ceil((followUpUntil - now) / 1000) : 0;
  return (
    <span role="status" className="inline-flex items-center gap-2 rounded-full border border-accent/40 px-3 py-1 text-caption text-accent">
      <span aria-hidden className="relative inline-flex h-2 w-2">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-accent opacity-50 motion-reduce:animate-none" />
        <span className="relative inline-flex h-2 w-2 rounded-full bg-accent" />
      </span>
      {follow > 0 ? (
        <span className="tnum">Go ahead — follow-up open {follow}s</span>
      ) : requireWake ? (
        <span>Listening for “Hey AYRA”</span>
      ) : (
        <span>Hands-free — listening</span>
      )}
    </span>
  );
}
