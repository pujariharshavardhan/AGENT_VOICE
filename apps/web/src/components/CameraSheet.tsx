/**
 * Camera snapshot sheet (package context-capture): a live preview so the user can frame the shot, a front/back
 * toggle, Capture and Cancel. A red dot shows whenever the camera is on. The camera stops the moment a frame is
 * captured, the sheet is cancelled or closed — nothing is recorded or streamed.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Camera, Loader2, SwitchCamera, X } from "lucide-react";
import { cameraConstraints, CaptureError, stopStream, videoFrameToFile } from "../lib/capture";
import { useDialogFocus } from "./Drawer";
import { cx } from "./ui";

type Facing = "user" | "environment";

export function CameraSheet({ open, onClose, onCapture }: { open: boolean; onClose: () => void; onCapture: (file: File) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const [facing, setFacing] = useState<Facing>("user");
  const [live, setLive] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [canFlip, setCanFlip] = useState(false);

  const stop = useCallback(() => {
    stopStream(stream.current);
    stream.current = null;
    if (video.current) video.current.srcObject = null;
    setLive(false);
  }, []);

  const close = useCallback(() => {
    stop();
    onClose();
  }, [onClose, stop]);

  useDialogFocus(open, ref, close);

  // start (or restart, on flip) the preview while open; always stop on close/unmount
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    const md = navigator.mediaDevices;
    if (!md?.getUserMedia) {
      setError("Camera isn't supported in this browser.");
      return;
    }
    setError(null);
    md.getUserMedia({ video: cameraConstraints(undefined, facing), audio: false })
      .then(async (s) => {
        if (cancelled) {
          stopStream(s);
          return;
        }
        stopStream(stream.current);
        stream.current = s;
        if (video.current) {
          video.current.srcObject = s;
          await video.current.play().catch(() => undefined);
        }
        setLive(true);
        md.enumerateDevices?.()
          .then((ds) => !cancelled && setCanFlip(ds.filter((d) => d.kind === "videoinput").length > 1))
          .catch(() => undefined);
      })
      .catch((e: { name?: string; message?: string }) => {
        if (cancelled) return;
        setError(
          e?.name === "NotAllowedError" ? "Camera permission was denied. Allow it in the browser's site settings." : e?.name === "NotFoundError" ? "No camera was found." : `Camera failed: ${e?.message || "unknown error"}`,
        );
      });
    return () => {
      cancelled = true;
      stopStream(stream.current);
      stream.current = null;
      setLive(false);
    };
  }, [open, facing]);

  async function capture() {
    const v = video.current;
    if (!v || !live || busy) return;
    setBusy(true);
    try {
      const file = await videoFrameToFile(v, "camera"); // unmirrored, so text in the photo reads correctly
      stop();
      onCapture(file);
      onClose();
    } catch (e) {
      setError(e instanceof CaptureError ? e.message : "Couldn't capture that frame.");
    } finally {
      setBusy(false);
    }
  }

  if (!open) return null;
  return (
    <div className="fixed inset-0 z-[75] flex items-end justify-center p-0 sm:items-center sm:p-4">
      <div className="scrim absolute inset-0 backdrop-blur-[2px]" aria-hidden onClick={close} />
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby="camera-h" className="pop-enter relative w-full max-w-[560px] rounded-t-[20px] border border-line bg-panel p-4 shadow-pop sm:rounded-[18px]">
        <div className="mb-3 flex items-center gap-2">
          <h2 id="camera-h" className="text-[16px] font-semibold text-ink">
            Camera snapshot
          </h2>
          {live && (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-danger/10 px-2 py-0.5 text-[12px] font-medium text-danger" role="status">
              <span aria-hidden className="h-2 w-2 animate-pulse rounded-full bg-danger motion-reduce:animate-none" />
              Camera on
            </span>
          )}
          <span className="flex-1" />
          <button type="button" onClick={close} aria-label="Cancel" className="inline-flex h-8 w-8 items-center justify-center rounded-full text-muted hover:bg-raised hover:text-ink">
            <X size={16} aria-hidden />
          </button>
        </div>
        <div className="relative aspect-video w-full overflow-hidden rounded-[14px] bg-black">
          <video ref={video} muted playsInline aria-label="Camera preview" className={cx("h-full w-full object-contain", facing === "user" && "-scale-x-100")} />
          {!live && !error && (
            <span className="absolute inset-0 flex items-center justify-center gap-2 text-[13px] text-white/80">
              <Loader2 size={16} className="animate-spin motion-reduce:animate-none" aria-hidden /> Starting camera…
            </span>
          )}
          {error && <span className="absolute inset-0 flex items-center justify-center p-6 text-center text-[13px] text-white/90">{error}</span>}
        </div>
        <p className="mt-2 text-[12px] text-dim">One photo is attached to your message. The camera turns off as soon as you capture or cancel.</p>
        <div className="mt-3 flex items-center gap-2">
          {canFlip && (
            <button
              type="button"
              onClick={() => setFacing((f) => (f === "user" ? "environment" : "user"))}
              disabled={busy}
              aria-label={facing === "user" ? "Switch to back camera" : "Switch to front camera"}
              className="inline-flex h-10 items-center gap-1.5 rounded-full border border-line px-3 text-[13px] text-ink hover:bg-raised disabled:opacity-40"
            >
              <SwitchCamera size={16} aria-hidden /> {facing === "user" ? "Back" : "Front"}
            </button>
          )}
          <span className="flex-1" />
          <button type="button" onClick={close} className="inline-flex h-10 items-center rounded-full px-4 text-[13px] text-muted hover:bg-raised hover:text-ink">
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void capture()}
            disabled={!live || busy}
            className="inline-flex h-10 items-center gap-1.5 rounded-full bg-ink px-4 text-[13px] font-medium text-bg transition-transform duration-200 hover:scale-[1.03] disabled:opacity-40"
          >
            {busy ? <Loader2 size={16} className="animate-spin motion-reduce:animate-none" aria-hidden /> : <Camera size={16} aria-hidden />} Capture
          </button>
        </div>
      </div>
    </div>
  );
}
