/** Upload limits come from the core (GET /v1/uploads/limits) so the UI and the backend never disagree. */
import { API_BASE } from "./api";

export interface UploadLimits {
  /** Largest document the core accepts, in bytes. */
  maxBytes: number;
  /** Largest chat image, in bytes. */
  imageMaxBytes: number;
  /** Document extensions, lower-case with a leading dot (".pdf", ".docx", …). */
  docExt: string[];
  /** Image extensions (optional: older cores don't send it). */
  imageExt?: string[];
}

const MB = 1024 * 1024;

/** Used until the core answers, or if it can't be reached; matches the backend defaults. */
export const DEFAULT_UPLOAD_LIMITS: UploadLimits = {
  maxBytes: 25 * MB,
  imageMaxBytes: 10 * MB,
  docExt: [".csv", ".docx", ".htm", ".html", ".json", ".markdown", ".md", ".pdf", ".pptx", ".tsv", ".txt", ".xlsx"],
  imageExt: [".png", ".jpg", ".jpeg", ".webp", ".gif"],
};

const DEFAULT_IMAGE_EXT = DEFAULT_UPLOAD_LIMITS.imageExt!;

function normExt(e: string): string {
  const t = e.trim().toLowerCase();
  return t.startsWith(".") ? t : `.${t}`;
}

/** Validate an untrusted response; anything malformed falls back field by field to the defaults. */
export function parseUploadLimits(raw: unknown): UploadLimits {
  const o = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const num = (v: unknown, d: number) => (typeof v === "number" && Number.isFinite(v) && v > 0 ? v : d);
  const list = (v: unknown, d: string[]) =>
    Array.isArray(v) && v.length && v.every((x) => typeof x === "string") ? [...new Set((v as string[]).map(normExt))] : d;
  return {
    maxBytes: num(o.maxBytes, DEFAULT_UPLOAD_LIMITS.maxBytes),
    imageMaxBytes: num(o.imageMaxBytes, DEFAULT_UPLOAD_LIMITS.imageMaxBytes),
    docExt: list(o.docExt, DEFAULT_UPLOAD_LIMITS.docExt),
    imageExt: list(o.imageExt, DEFAULT_IMAGE_EXT),
  };
}

/** The `accept` attribute for a file input. Images are included unless `images: false` (e.g. the documents panel). */
export function acceptFromLimits(limits: UploadLimits, opts: { images?: boolean } = {}): string {
  const exts = [...limits.docExt.map(normExt), ...(opts.images === false ? [] : (limits.imageExt ?? DEFAULT_IMAGE_EXT).map(normExt))];
  return [...new Set(exts)].join(",");
}

/** "25 MB", "1.5 MB", "800 KB". */
export function formatLimit(bytes: number): string {
  if (bytes >= MB) {
    const v = bytes / MB;
    return `${Number.isInteger(v) ? v : v.toFixed(1)} MB`;
  }
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export function fileExt(name: string): string {
  const i = name.lastIndexOf(".");
  return i > 0 ? name.slice(i).toLowerCase() : "";
}

/** Why a file can't be uploaded (short, for a chip), or null when it's fine. */
export function rejectReason(
  file: { name: string; size: number },
  limits: UploadLimits,
  opts: { images?: boolean } = {},
): string | null {
  const ext = fileExt(file.name);
  const isImage = opts.images !== false && (limits.imageExt ?? DEFAULT_IMAGE_EXT).includes(ext);
  if (!isImage && !limits.docExt.includes(ext)) return ext ? `${ext} not supported` : "no file type";
  if (file.size === 0) return "empty file";
  const cap = isImage ? limits.imageMaxBytes : limits.maxBytes;
  if (file.size > cap) return `over ${formatLimit(cap)}`;
  return null;
}

/** Short label for the panel header: ".pdf · .docx · .xlsx …". */
export function extSummary(limits: UploadLimits, max = 6): string {
  const shown = limits.docExt.filter((e) => e !== ".markdown" && e !== ".htm" && e !== ".tsv");
  return shown.slice(0, max).join(" · ") + (shown.length > max ? " …" : "");
}

let cached: Promise<UploadLimits> | null = null;

/** Fetch once per page load; never rejects (falls back to the defaults). */
export function fetchUploadLimits(fetcher: typeof fetch = fetch): Promise<UploadLimits> {
  if (!cached) {
    cached = fetcher(`${API_BASE}/v1/uploads/limits`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((j) => parseUploadLimits(j))
      .catch(() => {
        cached = null; // try again next time
        return DEFAULT_UPLOAD_LIMITS;
      });
  }
  return cached;
}

/** Test hook. */
export function resetUploadLimitsCache(): void {
  cached = null;
}
