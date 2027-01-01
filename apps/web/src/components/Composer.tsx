/**
 * The composer: attachments row, auto-growing text, and a toolbar — attach, agent picker,
 * voice mode, mic (hold to talk / click to start-stop), send. `@` opens agent autocomplete.
 */
import { useEffect, useLayoutEffect, useRef, useState, type ClipboardEvent, type DragEvent, type KeyboardEvent } from "react";
import { ArrowUp, AudioLines, Camera, Check, ChevronDown, FileText, Loader2, Mic, MicOff, Monitor, Plus, Sparkles, Square, X } from "lucide-react";
import { useVoice, voice } from "../lib/voice";
import { uploadFile } from "../lib/api";
import { DEFAULT_UPLOAD_LIMITS, acceptFromLimits, fetchUploadLimits, rejectReason, type UploadLimits } from "../lib/uploadLimits";
import { useAgents } from "../lib/agents";
import { activeMention, leadingMention, matchAgents, removeMention, type MentionQuery } from "../lib/history";
import { setUi, useUi } from "../store/ui";
import { useSession } from "../store/session";
import type { Attachment } from "../store/sessionReducer";
import { inputLevel, outputLevel, type LevelRef } from "../core/levels";
import { HandsFreeToggle, ReadAloudToggle, WakeIndicator } from "./VoiceControls";
import { AgentAvatar } from "./AgentIcon";
import { cx } from "./ui";
import { CameraSheet } from "./CameraSheet";
import { ClipboardChips } from "./ClipboardChips";
import { CaptureError, grabScreenFrame } from "../lib/capture";

const TAP_MS = 280;
const MAX_FILES = 6;

/** Thin rounded bars driven by a level ref in rAF (never re-renders). */
export function LiveWave({ level = inputLevel, tone = "accent", count = 36, height = 24 }: { level?: LevelRef; tone?: "accent" | "ink"; count?: number; height?: number }) {
  const bars = useRef<(HTMLSpanElement | null)[]>([]);
  useEffect(() => {
    const hist: number[] = new Array(count).fill(0);
    let raf = 0;
    let f = 0;
    const tick = () => {
      raf = requestAnimationFrame(tick);
      if (++f % 2) return;
      hist.shift();
      hist.push(level.current);
      for (let i = 0; i < count; i++) {
        const b = bars.current[i];
        if (b) b.style.transform = `scaleY(${Math.max(0.1, Math.min(1, (hist[i] ?? 0) * 1.4))})`;
      }
    };
    tick();
    return () => cancelAnimationFrame(raf);
  }, [level, count]);
  return (
    <span className="flex items-center gap-[3px]" style={{ height }} aria-hidden>
      {Array.from({ length: count }, (_, i) => (
        <span
          key={i}
          ref={(el) => {
            bars.current[i] = el;
          }}
          className={cx("w-[2.5px] origin-center rounded-full transition-colors duration-200", tone === "accent" ? "bg-accent" : "bg-ink")}
          style={{ height, transform: "scaleY(0.1)", opacity: 0.35 + (i / count) * 0.65 }}
        />
      ))}
    </span>
  );
}

interface Pending {
  key: string;
  file: File;
  preview: string | null;
  progress: number;
  state: "uploading" | "done" | "error";
  result?: Attachment;
  error?: string;
  abort?: () => void;
}

function AgentPicker() {
  const agentId = useUi((s) => s.agentId);
  const { agents } = useAgents();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const current = agents.find((a) => a.id === agentId);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className={cx(
          "inline-flex h-9 items-center gap-1.5 rounded-full px-2.5 text-[13px] transition-colors duration-150",
          current ? "bg-ink text-bg" : "text-muted hover:bg-bg hover:text-ink",
        )}
        title="Choose an agent (or type @)"
      >
        {current ? <AgentAvatar icon={current.icon || current.id} size={20} className="border-0 bg-transparent text-bg shadow-none" /> : <Sparkles size={15} aria-hidden />}
        <span className="max-w-[120px] truncate">{current?.name ?? "Auto"}</span>
        <ChevronDown size={13} aria-hidden />
      </button>
      {open && (
        <div role="listbox" aria-label="Agents" className="pop-enter absolute bottom-11 left-0 z-40 max-h-[320px] w-[280px] overflow-y-auto rounded-[14px] border border-line bg-panel p-1.5 shadow-pop">
          {[{ id: "", name: "Auto", description: "AYRA picks the best specialist", icon: "sparkles" }, ...agents].map((a) => (
            <button
              key={a.id || "auto"}
              type="button"
              role="option"
              aria-selected={agentId === a.id}
              onClick={() => {
                setUi({ agentId: a.id });
                setOpen(false);
              }}
              className="flex w-full items-center gap-2.5 rounded-[10px] px-2 py-2 text-left hover:bg-raised"
            >
              <AgentAvatar icon={a.icon || a.id || "sparkles"} size={28} />
              <span className="min-w-0 flex-1">
                <span className="block text-[13.5px] font-medium text-ink">{a.name}</span>
                <span className="block truncate text-[12px] text-muted">{a.description}</span>
              </span>
              {agentId === a.id && <Check size={15} className="text-ink" aria-hidden />}
            </button>
          ))}
          {agents.length === 0 && <p className="px-2 py-2 text-[12px] text-muted">Agent catalogue not available yet.</p>}
        </div>
      )}
    </div>
  );
}

export function Composer({ autoFocus = false, placeholder = "Message AYRA" }: { autoFocus?: boolean; placeholder?: string }) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [files, setFiles] = useState<Pending[]>([]);
  const [drag, setDrag] = useState(false);
  const [mention, setMention] = useState<MentionQuery | null>(null);
  const [mentionIdx, setMentionIdx] = useState(0);
  const cameraOpen = useUi((s) => s.cameraOpen);
  const setCameraOpen = (open: boolean) => setUi({ cameraOpen: open });
  const [limits, setLimits] = useState<UploadLimits>(DEFAULT_UPLOAD_LIMITS);
  useEffect(() => {
    let alive = true;
    void fetchUploadLimits().then((l) => alive && setLimits(l));
    return () => {
      alive = false;
    };
  }, []);
  const [grabbing, setGrabbing] = useState(false);
  const [captureError, setCaptureError] = useState<string | null>(null);
  const ta = useRef<HTMLTextAreaElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const held = useUi((s) => s.pttHeld);
  const speaking = useUi((s) => s.userSpeaking);
  const transcribing = useUi((s) => s.transcribing);
  const muted = useUi((s) => s.muted);
  const micError = useUi((s) => s.micError);
  const asrSupported = useUi((s) => s.asrSupported);
  const serverStt = useUi((s) => !!s.providers?.stt.configured);
  const connection = useUi((s) => s.connection);
  // anything queued, synthesising or playing — not just audible — so Stop also catches the first clause in flight
  const ttsSpeaking = useVoice((s) => s.outputActive);
  const draft = useUi((s) => s.draft);
  const partial = useSession((s) => s.partial);
  const { agents } = useAgents();
  const downAt = useRef(0);
  const toggled = useRef(false);
  const listening = held || (speaking && !!partial);
  const canTalk = !muted && (asrSupported || serverStt);
  const uploading = files.some((f) => f.state === "uploading");
  const mentionList = mention ? matchAgents(agents, mention.query) : [];

  useLayoutEffect(() => {
    const el = ta.current;
    if (!el) return;
    el.style.height = "0px";
    el.style.height = `${Math.min(220, el.scrollHeight)}px`;
  }, [text]);

  useEffect(() => {
    if (autoFocus && window.matchMedia?.("(pointer: fine)").matches) ta.current?.focus({ preventScroll: true });
  }, [autoFocus]);

  useEffect(() => {
    if (!held) toggled.current = false;
  }, [held]);

  // "Edit" on a past prompt drops its text in here
  useEffect(() => {
    if (draft === null) return;
    setText(draft);
    setUi({ draft: null });
    requestAnimationFrame(() => {
      ta.current?.focus();
      ta.current?.setSelectionRange(draft.length, draft.length);
    });
  }, [draft]);

  useEffect(() => () => files.forEach((f) => f.preview && URL.revokeObjectURL(f.preview)), []); // eslint-disable-line react-hooks/exhaustive-deps

  function addFiles(list: FileList | File[]) {
    const room = MAX_FILES - files.length;
    const accepted: File[] = [];
    for (const file of [...list]) {
      const why = rejectReason(file, limits);
      if (why) setCaptureError(`${file.name}: ${why}`);
      else accepted.push(file);
    }
    for (const file of accepted.slice(0, Math.max(0, room))) {
      const key = `${file.name}-${file.size}-${Math.random().toString(36).slice(2, 7)}`;
      const preview = file.type.startsWith("image/") ? URL.createObjectURL(file) : null;
      const { promise, abort } = uploadFile(file, (p) => setFiles((fs) => fs.map((f) => (f.key === key ? { ...f, progress: p } : f))));
      setFiles((fs) => [...fs, { key, file, preview, progress: 0, state: "uploading", abort }]);
      promise
        .then((r) =>
          setFiles((fs) =>
            fs.map((f) => (f.key === key ? { ...f, state: "done", progress: 1, result: { id: r.id, kind: r.kind, name: r.name || file.name, url: r.url, size: r.size } } : f)),
          ),
        )
        .catch((e: Error) => setFiles((fs) => fs.map((f) => (f.key === key ? { ...f, state: "error", error: e.message } : f))));
    }
  }

  /** One frame of a screen/window/tab the user picks; sharing stops as soon as the frame is taken. */
  async function lookAtScreen() {
    if (grabbing || files.length >= MAX_FILES) return;
    setGrabbing(true);
    setCaptureError(null);
    try {
      addFiles([await grabScreenFrame()]);
    } catch (e) {
      const err = e instanceof CaptureError ? e : null;
      if (err?.reason !== "denied") setCaptureError(err?.message ?? "Screen capture failed");
    } finally {
      setGrabbing(false);
    }
  }

  function removeFile(key: string) {
    setFiles((fs) => {
      const f = fs.find((x) => x.key === key);
      f?.abort?.();
      if (f?.preview) URL.revokeObjectURL(f.preview);
      return fs.filter((x) => x.key !== key);
    });
  }

  async function submit() {
    let t = text.trim();
    const ready = files.filter((f) => f.state === "done" && f.result).map((f) => f.result!);
    if ((!t && !ready.length) || sending || uploading) return;
    let agentId: string | undefined;
    const lead = leadingMention(t);
    if (lead) {
      const hit = agents.find((a) => a.id.toLowerCase() === lead.agent || a.name.toLowerCase() === lead.agent);
      if (hit) {
        agentId = hit.id;
        t = lead.text;
      }
    }
    setSending(true);
    const ok = await voice.submitText(t || "(see attachment)", "text", undefined, { attachments: ready, agentId });
    setSending(false);
    if (ok) {
      setText("");
      files.forEach((f) => f.preview && URL.revokeObjectURL(f.preview));
      setFiles([]);
    }
    ta.current?.focus();
  }

  function pickMention(id: string) {
    if (!mention) return;
    const caret = ta.current?.selectionStart ?? text.length;
    const r = removeMention(text, mention, caret);
    setText(r.text);
    setUi({ agentId: id });
    setMention(null);
    requestAnimationFrame(() => ta.current?.setSelectionRange(r.caret, r.caret));
  }

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (mention && mentionList.length) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        setMentionIdx((i) => (i + (e.key === "ArrowDown" ? 1 : -1) + mentionList.length) % mentionList.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        pickMention(mentionList[mentionIdx]!.id);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setMention(null);
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submit();
    }
  }

  function onChange(v: string, caret: number) {
    setText(v);
    const m = activeMention(v, caret);
    setMention(m);
    if (m) setMentionIdx(0);
  }

  return (
    <div
      className="relative w-full"
      onDragOver={(e: DragEvent) => {
        if ([...e.dataTransfer.types].includes("Files")) {
          e.preventDefault();
          setDrag(true);
        }
      }}
      onDragLeave={() => setDrag(false)}
      onDrop={(e: DragEvent) => {
        e.preventDefault();
        setDrag(false);
        if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
      }}
    >
      {mention && mentionList.length > 0 && (
        <div role="listbox" aria-label="Mention an agent" className="pop-enter absolute bottom-full left-2 z-40 mb-2 w-[300px] rounded-[14px] border border-line bg-panel p-1.5 shadow-pop">
          <p className="px-2 pb-1 pt-0.5 text-[11px] text-muted">Hand this to…</p>
          {mentionList.map((a, i) => (
            <button
              key={a.id}
              type="button"
              role="option"
              aria-selected={i === mentionIdx}
              onMouseEnter={() => setMentionIdx(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                pickMention(a.id);
              }}
              className={cx("flex w-full items-center gap-2.5 rounded-[10px] px-2 py-1.5 text-left", i === mentionIdx && "bg-raised")}
            >
              <AgentAvatar icon={a.icon || a.id} size={26} />
              <span className="min-w-0 flex-1">
                <span className="block text-[13.5px] font-medium text-ink">@{a.name}</span>
                <span className="block truncate text-[12px] text-muted">{a.description}</span>
              </span>
            </button>
          ))}
        </div>
      )}
      <ClipboardChips disabled={sending || connection === "offline"} />
      <div
        className={cx(
          "composer-surface rounded-[28px] px-2.5 pb-2.5 pt-2",
          listening && "ring-1 ring-accent/60",
          drag && "ring-2 ring-ink/30",
        )}
      >
        {files.length > 0 && (
          <ul className="flex flex-wrap gap-2 px-1.5 pb-2 pt-1" aria-label="Attachments">
            {files.map((f) => (
              <li key={f.key} className="group/att relative">
                {f.preview ? (
                  <img src={f.preview} alt={f.file.name} className={cx("h-16 w-16 rounded-[12px] object-cover", f.state !== "done" && "opacity-60")} />
                ) : (
                  <span className={cx("flex h-16 max-w-[200px] items-center gap-2 rounded-[12px] border border-line bg-bg px-3", f.state === "error" && "border-danger/50")}>
                    <FileText size={18} className="shrink-0 text-muted" aria-hidden />
                    <span className="min-w-0">
                      <span className="block truncate text-[13px] text-ink">{f.file.name}</span>
                      <span className="block text-[11px] text-muted">{f.state === "error" ? f.error : `${Math.max(1, Math.round(f.file.size / 1024))} KB`}</span>
                    </span>
                  </span>
                )}
                {f.state === "uploading" && (
                  <span className="absolute inset-x-1.5 bottom-1.5 h-1 overflow-hidden rounded-full bg-bg/80" aria-label={`Uploading ${f.file.name}`}>
                    <span className="block h-1 bg-ink" style={{ width: `${Math.round(f.progress * 100)}%` }} />
                  </span>
                )}
                {f.state === "error" && f.preview && <span className="absolute inset-0 flex items-center justify-center rounded-[12px] bg-danger/20 text-[11px] font-medium text-danger">Failed</span>}
                <button
                  type="button"
                  onClick={() => removeFile(f.key)}
                  aria-label={`Remove ${f.file.name}`}
                  className="absolute -right-1.5 -top-1.5 inline-flex h-6 w-6 items-center justify-center rounded-full bg-ink text-bg shadow-sm"
                >
                  <X size={12} aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="relative min-h-11 px-2">
          {listening || transcribing ? (
            <div className="flex min-h-11 items-center gap-3" aria-live="polite">
              {transcribing ? (
                <span className="inline-flex items-center gap-2 text-[16px] text-muted">
                  <Loader2 size={16} className="animate-spin motion-reduce:animate-none" aria-hidden /> Transcribing…
                </span>
              ) : (
                <>
                  <LiveWave />
                  <span className="min-w-0 flex-1 truncate text-[16px] italic text-muted">{partial?.text || "Listening… speak, then pause — I'll send it"}</span>
                  {held && partial?.text && <span className="hidden shrink-0 text-[12px] text-dim sm:inline">sends when you pause</span>}
                </>
              )}
            </div>
          ) : (
            <>
              <label htmlFor="aria-input" className="sr-only">
                Message AYRA
              </label>
              <textarea
                id="aria-input"
                ref={ta}
                rows={1}
                value={text}
                onChange={(e) => onChange(e.target.value, e.target.selectionStart)}
                onKeyDown={onKey}
                onBlur={() => setTimeout(() => setMention(null), 120)}
                onPaste={(e: ClipboardEvent<HTMLTextAreaElement>) => {
                  const imgs = [...e.clipboardData.files].filter((f) => f.type.startsWith("image/"));
                  if (imgs.length) {
                    e.preventDefault();
                    addFiles(imgs);
                  }
                }}
                placeholder={placeholder}
                aria-autocomplete="list"
                aria-expanded={!!mention && mentionList.length > 0}
                className="scroll-thin block max-h-[220px] min-h-11 w-full resize-none bg-transparent py-[10px] text-[16px] leading-6 text-ink placeholder:text-dim focus:outline-none"
              />
            </>
          )}
        </div>
        <div className="flex items-center gap-1 pt-1">
          <button
            type="button"
            onClick={() => fileInput.current?.click()}
            aria-label="Attach files"
            title="Attach files (or paste / drop)"
            disabled={files.length >= MAX_FILES}
            className="inline-flex h-9 w-9 items-center justify-center rounded-full border border-line text-ink transition-colors duration-150 hover:bg-raised disabled:opacity-40"
          >
            <Plus size={18} aria-hidden />
          </button>
          <input
            ref={fileInput}
            type="file"
            multiple
            accept={acceptFromLimits(limits)}
            className="sr-only"
            tabIndex={-1}
            aria-hidden
            onChange={(e) => {
              if (e.target.files?.length) addFiles(e.target.files);
              e.target.value = "";
            }}
          />
          <button
            type="button"
            onClick={() => void lookAtScreen()}
            aria-label="Look at screen"
            title="Look at screen — share one frame of a screen, window or tab"
            disabled={grabbing || files.length >= MAX_FILES}
            className="inline-flex h-9 w-9 items-center justify-center rounded-full text-muted transition-colors duration-150 hover:bg-bg hover:text-ink disabled:opacity-40"
          >
            {grabbing ? <Loader2 size={16} className="animate-spin motion-reduce:animate-none" aria-hidden /> : <Monitor size={17} aria-hidden />}
          </button>
          <button
            type="button"
            onClick={() => {
              setCaptureError(null);
              setCameraOpen(true);
            }}
            aria-label="Camera"
            title="Camera — take one photo and attach it"
            disabled={files.length >= MAX_FILES}
            className="inline-flex h-9 w-9 items-center justify-center rounded-full text-muted transition-colors duration-150 hover:bg-bg hover:text-ink disabled:opacity-40"
          >
            <Camera size={17} aria-hidden />
          </button>
          <AgentPicker />
          <span className="flex-1" />
          {ttsSpeaking && !listening && (
            <>
              <span className="hidden sm:inline-flex" title="AYRA is speaking">
                <LiveWave level={outputLevel} tone="ink" count={14} height={18} />
              </span>
              <button
                type="button"
                onClick={() => voice.stopSpeaking()}
                aria-label="Stop speaking"
                className="inline-flex h-9 w-9 items-center justify-center rounded-full text-muted hover:bg-bg hover:text-ink"
              >
                <Square size={14} aria-hidden />
              </button>
            </>
          )}
          <button
            type="button"
            aria-label={muted ? "Microphone muted" : held ? "Send now" : "Talk — tap and speak (sends when you stop), or hold"}
            aria-pressed={held}
            disabled={!canTalk && !held}
            title={muted ? "Mic muted" : held ? "Listening — I'll send when you stop talking (click to send now)" : "Tap and speak — I'll send when you stop · or hold to talk · Space also works"}
            onPointerDown={(e) => {
              if (e.button !== 0) return;
              if (toggled.current) {
                toggled.current = false;
                // still recording → this click sends now; already auto-sent → start a new recording
                if (useUi.getState().pttHeld) {
                  voice.pttUp();
                  return;
                }
              }
              downAt.current = performance.now();
              e.currentTarget.setPointerCapture(e.pointerId);
              void voice.pttDown();
            }}
            onPointerUp={() => {
              if (!downAt.current) return;
              const quick = performance.now() - downAt.current < TAP_MS;
              downAt.current = 0;
              if (quick) {
                toggled.current = true;
                voice.startAutoSend();               // tap-to-talk: sends by itself when you stop speaking
              } else voice.pttUp();
            }}
            onPointerCancel={() => {
              downAt.current = 0;
              voice.pttUp();
            }}
            onKeyDown={(e) => {
              if ((e.key === "Enter" || e.key === " ") && !e.repeat) {
                e.preventDefault();
                e.stopPropagation();
                voice.toggleTalk();
              }
            }}
            className={cx(
              "relative inline-flex h-9 w-9 touch-none select-none items-center justify-center rounded-full transition-[background-color,color,transform] duration-200 ease-out disabled:opacity-40",
              held ? "scale-105 bg-accent text-white" : muted ? "text-danger hover:bg-danger/10" : "text-muted hover:bg-bg hover:text-ink",
            )}
          >
            {held && <span aria-hidden className="absolute inset-0 animate-ping rounded-full bg-accent/30 motion-reduce:animate-none" />}
            {muted ? <MicOff size={17} aria-hidden /> : <Mic size={17} aria-hidden />}
          </button>
          {text.trim() || files.length ? (
            <button
              type="button"
              onClick={() => void submit()}
              disabled={sending || uploading || listening}
              aria-label="Send"
              className="inline-flex h-9 w-9 items-center justify-center rounded-full bg-ink text-bg transition-[opacity,transform] duration-200 hover:scale-[1.04] disabled:opacity-30"
            >
              {uploading ? <Loader2 size={16} className="animate-spin motion-reduce:animate-none" aria-hidden /> : <ArrowUp size={18} strokeWidth={2.4} aria-hidden />}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setUi({ voiceMode: true })}
              aria-label="Start voice mode"
              title="Voice mode"
              className="inline-flex h-9 items-center gap-1.5 rounded-full bg-ink px-3 text-[13px] font-medium text-bg transition-transform duration-200 hover:scale-[1.03]"
            >
              <AudioLines size={16} aria-hidden /> <span className="max-sm:hidden">Voice</span>
            </button>
          )}
        </div>
      </div>
      <div className="mt-2 flex min-h-6 flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 text-[12px] text-dim">
        <span className="flex items-center gap-3">
          <HandsFreeToggle />
          <ReadAloudToggle />
          <WakeIndicator />
        </span>
        <span className="truncate">
          {captureError ? (
            <span className="text-attention">{captureError}</span>
          ) : micError ? (
            <span className="text-attention">{micError}</span>
          ) : connection === "offline" ? (
            <span className="text-attention">Offline — can't send until AYRA core is back.</span>
          ) : (
            <span className="max-sm:hidden">AYRA can make mistakes. Check important info.</span>
          )}
        </span>
      </div>
      <CameraSheet open={cameraOpen} onClose={() => setCameraOpen(false)} onCapture={(file) => addFiles([file])} />
    </div>
  );
}

