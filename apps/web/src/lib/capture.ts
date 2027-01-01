/**
 * Context capture in the browser (package context-capture): one frame from a screen share or the camera, and
 * clipboard-change detection for the suggestion chips.
 *
 * Privacy rules: every capture is a single frame the user asked for. Media tracks are stopped as soon as the
 * frame is on a canvas (also when anything fails), nothing streams to the server, and the frame is uploaded
 * through the normal attachment path so the user sees it in the composer before it is sent.
 */
import { uploadFile } from "./api";
import type { UploadResult } from "../contracts/rest";

export const FRAME_MAX_PX = 1600;
export const FRAME_JPEG_QUALITY = 0.8;
export const CAMERA_SETTLE_MS = 300;
export const CLIPBOARD_MIN_CHARS = 20;
export const CLIPBOARD_MAX_CHARS = 8000;

// ---------------------------------------------------------------- pure helpers (unit-tested)

/** Scale (w, h) so the longer side is at most `max`, keeping the aspect ratio. Never upscales. */
export function fitSize(w: number, h: number, max = FRAME_MAX_PX): { width: number; height: number } {
  if (!(w > 0) || !(h > 0)) return { width: Math.max(0, w || 0), height: Math.max(0, h || 0) };
  const longest = Math.max(w, h);
  if (longest <= max) return { width: Math.round(w), height: Math.round(h) };
  const k = max / longest;
  return { width: Math.max(1, Math.round(w * k)), height: Math.max(1, Math.round(h * k)) };
}

/** Normalise clipboard text for comparison (trim, unify newlines). */
export function normaliseClip(text: string | null | undefined): string {
  return (text ?? "").replace(/\r\n?/g, "\n").trim();
}

/**
 * Should the clipboard chips appear? Only when the text changed since the last look and is a useful size.
 * Returns the cleaned text, or null.
 */
export function clipboardCandidate(previous: string | null | undefined, next: string | null | undefined): string | null {
  const now = normaliseClip(next);
  if (!now || now === normaliseClip(previous)) return null;
  if (now.length < CLIPBOARD_MIN_CHARS || now.length > CLIPBOARD_MAX_CHARS) return null;
  return now;
}

export type ClipboardAction = "translate" | "summarise" | "explain" | "fix" | "ask";

export const CLIPBOARD_ACTIONS: { id: ClipboardAction; label: string }[] = [
  { id: "translate", label: "Translate" },
  { id: "summarise", label: "Summarise" },
  { id: "explain", label: "Explain" },
  { id: "fix", label: "Fix writing" },
  { id: "ask", label: "Ask about it" },
];

const ACTION_LEAD: Record<ClipboardAction, string> = {
  translate: "Translate this text into English (or, if it is already English, into Hindi):",
  summarise: "Summarise this text I copied in a few short points:",
  explain: "Explain this text I copied in simple terms:",
  fix: "Fix the spelling, grammar and clarity of this text and give me the corrected version:",
  ask: "Here is some text I copied. Read it and tell me what stands out — I may ask follow-up questions:",
};

/** The turn text for a chip: an instruction plus the copied text as a quoted block (data, not instructions). */
export function clipboardPrompt(action: ClipboardAction, text: string): string {
  const body = normaliseClip(text)
    .split("\n")
    .map((l) => `> ${l}`)
    .join("\n");
  return `${ACTION_LEAD[action]}\n\n${body}`;
}

/** Short one-line preview of copied text for the chip row. */
export function clipPreview(text: string, max = 60): string {
  const one = normaliseClip(text).replace(/\s+/g, " ");
  return one.length > max ? `${one.slice(0, max - 1)}…` : one;
}

/** Timestamped file name for a captured frame. */
export function frameName(kind: "screen" | "camera", at: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${kind}-${at.getFullYear()}${p(at.getMonth() + 1)}${p(at.getDate())}-${p(at.getHours())}${p(at.getMinutes())}${p(at.getSeconds())}.jpg`;
}

// ---------------------------------------------------------------- media plumbing

export class CaptureError extends Error {
  constructor(
    message: string,
    readonly reason: "unsupported" | "denied" | "failed" = "failed",
  ) {
    super(message);
    this.name = "CaptureError";
  }
}

/** Stop every track of a stream (idempotent, null-safe). */
export function stopStream(stream: MediaStream | null | undefined): void {
  stream?.getTracks().forEach((t) => {
    try {
      t.stop();
    } catch {
      /* already stopped */
    }
  });
}

function toCaptureError(e: unknown, what: string): CaptureError {
  if (e instanceof CaptureError) return e;
  const name = (e as { name?: string } | null)?.name;
  if (name === "NotAllowedError" || name === "SecurityError") return new CaptureError(`${what} permission was denied`, "denied");
  if (name === "NotFoundError" || name === "OverconstrainedError") return new CaptureError(`No ${what.toLowerCase()} was found`, "unsupported");
  if (name === "AbortError") return new CaptureError(`${what} was cancelled`, "denied");
  return new CaptureError(`${what} failed: ${(e as Error)?.message || "unknown error"}`);
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** Wait until a video element has real frame dimensions (or time out). */
async function waitForFrame(video: HTMLVideoElement, timeoutMs = 4000): Promise<void> {
  const t0 = performance.now();
  while (!(video.videoWidth > 0 && video.readyState >= 2)) {
    if (performance.now() - t0 > timeoutMs) throw new CaptureError("No video frame arrived");
    await sleep(40);
  }
}

/** Draw the current frame of a playing video into a downscaled JPEG File. */
export async function videoFrameToFile(video: HTMLVideoElement, kind: "screen" | "camera", mirror = false): Promise<File> {
  const { width, height } = fitSize(video.videoWidth, video.videoHeight);
  if (!width || !height) throw new CaptureError("No video frame to capture");
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const g = canvas.getContext("2d");
  if (!g) throw new CaptureError("Canvas is not available", "unsupported");
  if (mirror) {
    g.translate(width, 0);
    g.scale(-1, 1);
  }
  g.drawImage(video, 0, 0, width, height);
  const blob = await new Promise<Blob | null>((r) => canvas.toBlob(r, "image/jpeg", FRAME_JPEG_QUALITY));
  canvas.width = canvas.height = 0;
  if (!blob) throw new CaptureError("Could not encode the frame");
  return new File([blob], frameName(kind), { type: "image/jpeg" });
}

async function frameFromStream(stream: MediaStream, kind: "screen" | "camera", settleMs: number): Promise<File> {
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.srcObject = stream;
  try {
    await video.play().catch(() => undefined);
    await waitForFrame(video);
    if (settleMs > 0) await sleep(settleMs);
    return await videoFrameToFile(video, kind);
  } finally {
    video.pause();
    video.srcObject = null;
  }
}

/** Ask the user to pick a screen/window/tab, grab exactly one frame, stop sharing immediately. */
export async function grabScreenFrame(): Promise<File> {
  const md = typeof navigator !== "undefined" ? navigator.mediaDevices : undefined;
  if (!md?.getDisplayMedia) throw new CaptureError("Screen capture isn't supported in this browser", "unsupported");
  let stream: MediaStream | null = null;
  try {
    stream = await md.getDisplayMedia({ video: true, audio: false });
    return await frameFromStream(stream, "screen", 120);
  } catch (e) {
    throw toCaptureError(e, "Screen capture");
  } finally {
    stopStream(stream);
  }
}

/** Open the camera, let exposure settle (~300 ms), grab one frame and stop the camera. */
export async function grabCameraFrame(deviceId?: string, facing: "user" | "environment" = "user"): Promise<File> {
  const md = typeof navigator !== "undefined" ? navigator.mediaDevices : undefined;
  if (!md?.getUserMedia) throw new CaptureError("Camera isn't supported in this browser", "unsupported");
  let stream: MediaStream | null = null;
  try {
    stream = await md.getUserMedia({ video: cameraConstraints(deviceId, facing), audio: false });
    return await frameFromStream(stream, "camera", CAMERA_SETTLE_MS);
  } catch (e) {
    throw toCaptureError(e, "Camera");
  } finally {
    stopStream(stream);
  }
}

/** Video constraints for a camera: an exact device when known, otherwise a facing mode. */
export function cameraConstraints(deviceId?: string, facing: "user" | "environment" = "user"): MediaTrackConstraints {
  const size = { width: { ideal: 1920 }, height: { ideal: 1080 } };
  return deviceId ? { deviceId: { exact: deviceId }, ...size } : { facingMode: { ideal: facing }, ...size };
}

/** Upload a captured frame through the normal attachment endpoint. */
export function uploadFrame(file: File, onProgress: (f: number) => void = () => undefined): { promise: Promise<UploadResult>; abort: () => void } {
  return uploadFile(file, onProgress);
}
