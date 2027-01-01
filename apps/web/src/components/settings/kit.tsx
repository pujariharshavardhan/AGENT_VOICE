/** Building blocks for the Settings modal. */
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { Preferences } from "../../contracts/rest";
import { api, ApiError } from "../../lib/api";
import { cx } from "../ui";

export function SectionHeader({ title, description }: { title: string; description: ReactNode }) {
  return (
    <header className="mb-6">
      <h2 className="text-[24px] font-semibold leading-[32px] tracking-[-0.02em] text-ink">{title}</h2>
      <p className="mt-1.5 max-w-[560px] text-[14px] leading-[22px] text-muted">{description}</p>
    </header>
  );
}

export function Card({ children, className, title }: { children: ReactNode; className?: string; title?: string }) {
  return (
    <section className={cx("mb-4 rounded-[14px] border border-line bg-sheet", className)}>
      {title && <h3 className="border-b border-line px-5 py-3 text-[13px] font-semibold text-ink">{title}</h3>}
      {children}
    </section>
  );
}

/** label + description on the left, control on the right; stacks on narrow screens. */
export function Row({ label, description, children, htmlFor }: { label: ReactNode; description?: ReactNode; children?: ReactNode; htmlFor?: string }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 border-b border-line px-4 py-4 last:border-0 sm:px-5">
      <div className="min-w-[min(100%,220px)] flex-1">
        {htmlFor ? (
          <label htmlFor={htmlFor} className="text-[14px] font-medium text-ink">
            {label}
          </label>
        ) : (
          <p className="text-[14px] font-medium text-ink">{label}</p>
        )}
        {description && <p className="mt-0.5 text-[13px] leading-5 text-muted">{description}</p>}
      </div>
      {children && <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

export function EmptyCard({ children }: { children: ReactNode }) {
  return (
    <div className="mb-4 flex min-h-[160px] items-center justify-center rounded-[14px] border border-line bg-sheet px-6 py-10 text-center text-[14px] leading-[22px] text-muted">
      <div className="max-w-[420px]">{children}</div>
    </div>
  );
}

export function Unavailable({ what, error }: { what: string; error?: string | null }) {
  return (
    <p role="status" className="mb-4 rounded-[10px] border border-dashed border-line px-4 py-3 text-[13px] text-muted">
      {what} isn’t available from AYRA core right now{error && !/404|unreachable/i.test(error) ? ` (${error})` : ""}.
    </p>
  );
}

export const inputCls =
  "h-10 w-full rounded-[10px] border border-line bg-bg/40 px-3 text-[14px] text-ink placeholder:text-muted transition-colors duration-[120ms] focus:border-focus focus:outline-none sm:w-64";

export function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: { id: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex rounded-[10px] bg-raised p-0.5">
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          role="radio"
          aria-checked={value === o.id}
          onClick={() => onChange(o.id)}
          className={cx(
            "h-8 rounded-[8px] px-3 text-[13px] transition-colors duration-[120ms]",
            value === o.id ? "bg-panel font-medium text-ink shadow-[0_1px_2px_rgb(0_0_0/0.08),0_0_0_1px_var(--color-line)]" : "text-muted hover:text-ink",
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Saved-state hint next to a control. */
export function SaveHint({ state }: { state: "idle" | "saving" | "saved" | "error" }) {
  if (state === "idle") return null;
  return (
    <span role="status" className={cx("text-[12px]", state === "error" ? "text-danger" : "text-muted")}>
      {state === "saving" ? "Saving…" : state === "saved" ? "Saved" : "Couldn’t save"}
    </span>
  );
}

/** GET/PATCH /v1/me/preferences with optimistic updates. */
export function usePreferences() {
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [save, setSave] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    api
      .preferences()
      .then((p) => setPrefs(p ?? {}))
      .catch((e: Error) => setError(e instanceof ApiError && e.status === 404 ? "404" : e.message));
  }, []);

  const update = useCallback(async (patch: Partial<Preferences>) => {
    setPrefs((p) => ({ ...(p ?? {}), ...patch }));
    setSave("saving");
    try {
      const next = await api.patchPreferences(patch);
      if (next && typeof next === "object") setPrefs((p) => ({ ...(p ?? {}), ...next }));
      setSave("saved");
    } catch {
      setSave("error");
    }
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setSave("idle"), 1800);
  }, []);

  return { prefs, error, save, update };
}

/** Text input that saves on blur / Enter. */
export function SavedText({
  id,
  value,
  onSave,
  placeholder,
  multiline = false,
  maxLength = 1000,
}: {
  id: string;
  value: string;
  onSave: (v: string) => void;
  placeholder?: string;
  multiline?: boolean;
  maxLength?: number;
}) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  const commit = () => {
    if (v !== value) onSave(v.trim());
  };
  return multiline ? (
    <textarea
      id={id}
      value={v}
      maxLength={maxLength}
      rows={4}
      placeholder={placeholder}
      onChange={(e) => setV(e.target.value)}
      onBlur={commit}
      className="w-full resize-y rounded-[10px] border border-line bg-bg/40 p-3 text-[14px] leading-[22px] text-ink placeholder:text-muted focus:border-focus focus:outline-none"
    />
  ) : (
    <input
      id={id}
      value={v}
      maxLength={maxLength}
      placeholder={placeholder}
      onChange={(e) => setV(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => e.key === "Enter" && (e.currentTarget as HTMLInputElement).blur()}
      className={inputCls}
    />
  );
}
