/**
 * Full-screen voice call. A dark, lit stage (always dark — like a call screen, whatever the app theme) with one
 * real glass orb as the light source: its colour washes the room, pools on the floor beneath it, and a halo of
 * light around it shows who is talking (your voice / AYRA's voice), thinking (orbiting comet) or working (sparks).
 * Captions both ways, words fading in as they're spoken; a call timer; a glass control dock.
 */
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { Captions, CaptionsOff, ChevronDown, MessageSquare, Mic, MicOff, Pause, PhoneOff, Play, X } from "lucide-react";
import { AuraOrb } from "../core/AuraOrb";
import { lookFor } from "../core/orbLooks";
import { useDisplayState, STATE_LABEL } from "../store/displayState";
import { useUi } from "../store/ui";
import { useSession } from "../store/session";
import { useVoice, voice } from "../lib/voice";
import { markdownToPlain } from "../lib/markdown";
import { inputLevel } from "../core/levels";
import { ResultCard } from "./ResultCards";
import { DarkCode, Markdown } from "./Markdown";
import { VoiceHalo, VoiceWave } from "./VoiceHalo";
import { useDialogFocus } from "./Drawer";
import { cx } from "./ui";
import "../styles/voice-stage.css";

const HINT: Record<string, string> = {
  idle: "Go ahead — I’m listening",
  listening: "Listening…",
  thinking: "Thinking…",
  acting: "Working on it…",
  speaking: "Talk any time to interrupt",
  attention: "Needs your confirmation",
};

const CAPTIONS_KEY = "ayra.voice.captions";
const readCaptions = () => {
  try {
    return localStorage.getItem(CAPTIONS_KEY) !== "0";
  } catch {
    return true;
  }
};

/** End-of-turn indicator: when you pause, a thin line fills toward "send"; keep talking and it empties. */
function TurnBar() {
  const [p, setP] = useState<number | null>(null);
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const v = voice.turnProgress();
      setP((old) => (old === v || (old !== null && v !== null && Math.abs(old - v) < 0.02) ? old : v));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);
  return (
    <div className={cx("mx-auto flex h-5 items-center justify-center gap-2 transition-opacity duration-200", p === null ? "opacity-0" : "opacity-100")} aria-hidden>
      <span className="h-[3px] w-24 overflow-hidden rounded-full bg-white/10">
        <span className="block h-full rounded-full bg-[var(--stage-b)] shadow-[0_0_8px_var(--stage-b)]" style={{ width: `${Math.round((p ?? 0) * 100)}%`, transition: "width 90ms linear" }} />
      </span>
      <span className="text-[11.5px] text-white/45">{(p ?? 0) > 0.98 ? "Sent" : "sending when you pause"}</span>
    </div>
  );
}

function CallTimer() {
  const [start] = useState(() => Date.now());
  const [now, setNow] = useState(start);
  useEffect(() => {
    const i = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(i);
  }, []);
  const s = Math.max(0, Math.floor((now - start) / 1000));
  const mm = Math.floor(s / 60), ss = String(s % 60).padStart(2, "0");
  return <span className="tabular-nums">{mm}:{ss}</span>;
}

/** Words fade in as they arrive — reads like live speech, not a paragraph dropping in. */
function LiveWords({ text, max = 46, className }: { text: string; max?: number; className?: string }) {
  const words = text.split(/\s+/).filter(Boolean);
  const from = Math.max(0, words.length - max);
  return (
    <p className={className}>
      {from > 0 && <span className="opacity-40">… </span>}
      {words.slice(from).map((w, i) => (
        <span key={from + i} className="cap-word">{w} </span>
      ))}
    </p>
  );
}

/** Mic toggle with a live ring that follows your voice, so you can SEE that you're being heard. */
function MicButton({ muted, onToggle }: { muted: boolean; onToggle: () => void }) {
  const ring = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    let raf = 0, lv = 0;
    const tick = () => {
      lv += ((muted ? 0 : Math.min(1, inputLevel.current * 1.6)) - lv) * 0.3;
      if (ring.current) {
        ring.current.style.transform = `scale(${1 + lv * 0.35})`;
        ring.current.style.opacity = String(Math.min(0.9, lv * 1.4));
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [muted]);
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-pressed={muted}
      aria-label={muted ? "Unmute" : "Mute"}
      title={muted ? "Unmute" : "Mute"}
      className={cx("dock-btn relative", muted && "dock-btn--danger")}
    >
      <span ref={ring} aria-hidden className="pointer-events-none absolute inset-0 rounded-full border-2 border-[var(--stage-b)] opacity-0" />
      {muted ? <MicOff size={22} aria-hidden /> : <Mic size={22} aria-hidden />}
    </button>
  );
}

export default function VoiceMode() {
  const ref = useRef<HTMLDivElement>(null);
  const state = useDisplayState();
  const muted = useUi((s) => s.muted);
  const asrSupported = useUi((s) => s.asrSupported);
  const partial = useSession((s) => s.partial);
  const latestCard = useSession((s) => s.latestCard);
  const lastTurn = useSession((s) => {
    const id = s.turnOrder[s.turnOrder.length - 1];
    return id ? s.turns[id] : undefined;
  });
  const [cardFloor] = useState(() => latestCard?.key ?? null);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const [answerDismissed, setAnswerDismissed] = useState<string | null>(null);
  const [answerFloor] = useState(() => {
    const s = useSession.getState();
    return s.turnOrder[s.turnOrder.length - 1] ?? null;
  });
  const [captions, setCaptions] = useState(readCaptions);
  const micDenied = useVoice((s) => s.micDenied);
  const listeningPaused = useVoice((s) => s.listeningPaused);
  const micError = useUi((s) => s.micError);
  const paused = useVoice((s) => s.paused);
  const outputActive = useVoice((s) => s.outputActive);
  const mediaGuard = useVoice((s) => s.mediaGuard);
  const engine = useVoice((s) => s.engine);
  const liveUser = useVoice((s) => s.liveUser);
  const liveAgent = useVoice((s) => s.liveAgent);
  const liveThinking = useVoice((s) => s.liveThinking);
  const live = engine === "live";

  // Every way out (End, X, Esc, switch to chat, tab hidden) goes through voice.endVoiceMode → voiceMode=false;
  // the voice controller reacts to that transition: silences audio, drops the turn, interrupts the server,
  // releases the mic and restores hands-free. Listening (no wake word) starts when voiceMode turns on.
  const close = (toChat = true) => voice.endVoiceMode(toChat);
  useDialogFocus(true, ref, () => close());

  const toggleCaptions = () => {
    setCaptions((v) => {
      try {
        localStorage.setItem(CAPTIONS_KEY, v ? "0" : "1");
      } catch {
        /* private mode: just don't remember */
      }
      return !v;
    });
  };

  const shown = muted ? "idle" : state;
  const look = lookFor(paused ? "idle" : shown);
  const stageVars = { "--stage-a": look.a, "--stage-b": look.b, "--stage-c": look.c } as CSSProperties;
  const card = latestCard && latestCard.key !== cardFloor && latestCard.key !== dismissed ? latestCard : null;
  // When the answer is something to LOOK at (code, a long write-up), show it right here — "it's on your screen"
  const answerTurn = !card && lastTurn && lastTurn.turnId !== answerFloor && lastTurn.turnId !== answerDismissed &&
    lastTurn.answer && (/```/.test(lastTurn.answer) || lastTurn.answer.length > 700) ? lastTurn : null;
  const sheet = !!(card || answerTurn);
  // live call: captions are what was actually said aloud (the full answer, code and cards are in the chat)
  const userLine = live ? liveUser : partial?.text || lastTurn?.userText || "";
  const ariaLine = live ? liveAgent : lastTurn?.answer ? markdownToPlain(lastTurn.answer) : (lastTurn?.ack ?? "");
  const status = paused ? "Paused" : shown === "idle" ? (muted ? "Muted" : "Live") : STATE_LABEL[shown];
  const hint = micDenied
    ? "Microphone access is blocked"
    : muted
      ? "Microphone muted — tap the mic to talk"
      : engine === null
        ? "Connecting… you can start talking"
      : !asrSupported && !live
        ? "Speech recognition isn’t supported in this browser"
        : live && liveThinking && state !== "speaking"
          ? "Working on it — the full answer will appear in the chat"
          : mediaGuard && state !== "speaking"
          ? "Music is playing — say “Hey AYRA …” when you need me"
          : paused
          ? "Paused — carry on when you’re ready, or ask something new"
          : listeningPaused && state === "speaking"
            ? "I’ll listen again when I finish"
            : HINT[state];

  return (
    <div ref={ref} role="dialog" aria-modal="true" aria-label="Voice mode" className="voice-stage fixed inset-0 z-[65] flex flex-col overflow-hidden" style={stageVars}>
      <div className="stage-ambient" aria-hidden />
      <div className="stage-vignette" aria-hidden />
      <div className="stage-grain" aria-hidden />

      <header className="relative z-10 flex h-16 items-center justify-between px-4 md:px-6">
        <div className="flex items-center gap-3">
          <span className="text-[13px] font-semibold tracking-[0.28em] text-white/90">AYRA</span>
          <span className="flex items-center gap-1.5 rounded-full bg-white/[0.06] px-2.5 py-1 text-[11.5px] text-white/60 ring-1 ring-white/10">
            <span className="live-dot" aria-hidden />
            <CallTimer />
          </span>
        </div>
        <span
          className={cx("status-pill", shown === "thinking" && !paused && "status-pill--shimmer")}
          aria-live="polite"
        >
          <span className="status-dot" aria-hidden />
          {status}
        </span>
        <div className="flex items-center gap-1">
          <button type="button" onClick={toggleCaptions} aria-pressed={captions} aria-label={captions ? "Hide captions" : "Show captions"} title={captions ? "Hide captions" : "Show captions"} className="stage-icon-btn">
            {captions ? <Captions size={19} aria-hidden /> : <CaptionsOff size={19} aria-hidden />}
          </button>
          <button type="button" onClick={() => close()} aria-label="Close voice mode" title="Back to chat" className="stage-icon-btn">
            <ChevronDown size={20} aria-hidden />
          </button>
        </div>
      </header>

      <main className="relative z-10 flex min-h-0 flex-1 flex-col items-center justify-center px-6">
        <div className={cx("relative aspect-square transition-[width] duration-500 ease-[cubic-bezier(0.2,0.8,0.2,1)]", sheet ? "w-[min(150px,34vw,20vh)]" : ariaLine && captions ? "w-[min(260px,56vw,30vh)]" : "w-[min(300px,60vw,40vh)]")}>
          <div className="stage-floor" aria-hidden />
          <div className="absolute inset-[-30%]">
            <VoiceHalo state={paused ? "idle" : shown} ball={0.555} />
          </div>
          <AuraOrb state={paused ? "idle" : shown} fill label={false} dark />
        </div>

        {!sheet && <VoiceWave state={paused ? "idle" : shown} className="pointer-events-none mt-[min(40px,4.5vh)] block h-14 w-[min(520px,86vw)]" />}
        <p className={cx("h-6 text-center text-[15px] font-medium tracking-[-0.005em] transition-colors duration-300", sheet ? "mt-6" : "mt-3", shown === "listening" ? "text-white/85" : "text-white/55")}>{hint}</p>
        {mediaGuard && !micDenied && (
          <button
            type="button"
            onClick={() => voice.clearMediaGuard()}
            className="mt-3 inline-flex h-9 items-center gap-2 rounded-full bg-white/10 px-4 text-[13px] font-medium text-white ring-1 ring-white/15 transition-colors hover:bg-white/15"
          >
            <Mic size={14} aria-hidden /> Listen without “Hey AYRA”
          </button>
        )}
        {(micDenied || (!asrSupported && !muted)) && (
          <div role="alert" className="mt-3 flex max-w-[480px] flex-col items-center gap-3 text-center">
            <p className="text-[14px] leading-6 text-white/60">{micDenied ? (micError ?? "Allow the microphone for this site in your browser settings, or type instead.") : "You can still type to AYRA."}</p>
            <button type="button" onClick={() => close(true)} className="inline-flex h-10 items-center gap-2 rounded-full bg-white px-4 text-[14px] font-medium text-black">
              <MessageSquare size={16} aria-hidden /> Type instead
            </button>
          </div>
        )}

        {captions && (
          <div className="mt-5 w-full max-w-[680px] space-y-3 text-center" aria-live="polite">
            {userLine && (
              <p className={cx("mx-auto line-clamp-2 max-w-[560px] text-[15.5px] leading-7", partial ? "text-white/75" : "text-white/45")}>
                <span className="mr-2 align-middle text-[10.5px] font-semibold uppercase tracking-[0.18em] text-[var(--stage-b)]">You</span>
                {userLine}
              </p>
            )}
            <TurnBar />
            {ariaLine && (
              <div className="caption-window">
                <LiveWords
                  key={lastTurn?.turnId ?? "a"}
                  text={ariaLine}
                  className="caption-fade text-[19px] font-[450] leading-[30px] tracking-[-0.012em] text-white md:text-[22px] md:leading-[34px]"
                />
              </div>
            )}
          </div>
        )}

        {card && (
          <div className="pop-enter stage-sheet absolute inset-x-3 bottom-3 mx-auto max-h-[46vh] max-w-[680px] overflow-y-auto rounded-[22px]">
            <div className="sticky top-0 z-10 flex justify-end p-1.5">
              <button type="button" onClick={() => setDismissed(card.key)} aria-label="Dismiss card" className="inline-flex h-8 w-8 items-center justify-center rounded-full bg-raised text-muted hover:text-ink">
                <X size={15} aria-hidden />
              </button>
            </div>
            <div className="-mt-8 p-2">
              <ResultCard card={card.card} />
            </div>
          </div>
        )}
        {answerTurn && (
          <div className="pop-enter stage-sheet absolute inset-x-3 bottom-3 mx-auto max-h-[52vh] max-w-[760px] overflow-y-auto rounded-[22px]">
            <div className="sticky top-0 z-10 flex items-center justify-between gap-2 bg-[rgb(18_18_22/0.92)] px-4 py-2 backdrop-blur">
              <span className="truncate text-[12.5px] font-medium text-muted">{answerTurn.userText}</span>
              <button type="button" onClick={() => setAnswerDismissed(answerTurn.turnId)} aria-label="Dismiss answer" className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-raised text-muted hover:text-ink">
                <X size={15} aria-hidden />
              </button>
            </div>
            <div className="px-5 pb-5 pt-1 text-[15px] leading-[25px] text-ink">
              <DarkCode.Provider value>
                <Markdown text={answerTurn.answer} caret={!answerTurn.answerDone} />
              </DarkCode.Provider>
            </div>
          </div>
        )}
      </main>

      <footer className="relative z-10 flex justify-center pb-[max(26px,env(safe-area-inset-bottom))] pt-4">
        <div className="dock">
          <MicButton
            muted={muted}
            onToggle={() => {
              voice.setMuted(!muted);
              if (muted) setTimeout(() => void voice.setHandsFree(true), 50);
            }}
          />
          {(outputActive || paused) && (
            <button
              type="button"
              onClick={() => (paused ? voice.resumeSpeaking() : voice.pauseSpeaking())}
              aria-label={paused ? "Continue speaking" : "Pause"}
              title={paused ? "Continue" : "Pause"}
              className="dock-btn"
            >
              {paused ? <Play size={21} aria-hidden /> : <Pause size={21} aria-hidden />}
            </button>
          )}
          <button type="button" onClick={() => close()} aria-label="Switch to chat" title="Switch to chat" className="dock-btn">
            <MessageSquare size={21} aria-hidden />
          </button>
          <button type="button" onClick={() => close()} aria-label="End voice mode" title="End call" className="dock-end">
            <PhoneOff size={20} aria-hidden />
            <span className="hidden sm:inline">End</span>
          </button>
        </div>
      </footer>
    </div>
  );
}
