/** Small in-repo primitives (shadcn-style: owned here, styled with tokens). */
import type { ButtonHTMLAttributes, ReactNode } from "react";
import type { RiskTier } from "../contracts/events";

export function cx(...c: (string | false | null | undefined)[]): string {
  return c.filter(Boolean).join(" ");
}

export function Panel({
  title,
  meta,
  children,
  className,
  actions,
  id,
}: {
  title?: ReactNode;
  meta?: ReactNode;
  children: ReactNode;
  className?: string;
  actions?: ReactNode;
  id?: string;
}) {
  return (
    <section
      aria-labelledby={id && title ? `${id}-h` : undefined}
      className={cx("min-w-0 rounded-[14px] border border-line bg-panel p-5 shadow-[var(--shadow-card)]", className)}
    >
      {(title || actions) && (
        <header className="mb-3 flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-baseline gap-3">
            {title && (
              <h2 id={id ? `${id}-h` : undefined} className="label-caps">
                {title}
              </h2>
            )}
            {meta && <span className="truncate text-caption text-muted">{meta}</span>}
          </div>
          {actions}
        </header>
      )}
      {children}
    </section>
  );
}

type BtnVariant = "primary" | "ghost" | "danger" | "subtle" | "success";
export function Button({
  variant = "subtle",
  size = "md",
  className,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: BtnVariant; size?: "sm" | "md" }) {
  const v: Record<BtnVariant, string> = {
    primary: "bg-ink text-bg hover:opacity-90 font-medium",
    success: "bg-ink text-bg hover:opacity-90 font-medium",
    danger: "border border-danger/60 text-danger hover:bg-danger/10",
    ghost: "text-muted hover:text-ink hover:bg-raised",
    subtle: "border border-line bg-panel text-ink hover:bg-raised",
  };
  return (
    <button
      type="button"
      {...rest}
      className={cx(
        "inline-flex shrink-0 items-center justify-center gap-2 rounded-control transition-[background,border-color,color,filter] duration-[120ms] ease-[cubic-bezier(.2,.8,.2,1)] disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "h-8 px-2.5 text-caption" : "h-10 px-3.5 text-body",
        v[variant],
        className,
      )}
    />
  );
}

export function Switch({
  checked,
  onChange,
  label,
  disabled,
  showText = true,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  disabled?: boolean;
  showText?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="inline-flex min-h-10 shrink-0 items-center gap-2 disabled:opacity-50"
    >
      <span
        className={cx(
          "relative inline-block h-5 w-9 rounded-full border transition-colors duration-[120ms]",
          checked ? "border-ink bg-ink" : "border-line bg-raised",
        )}
      >
        <span
          className={cx(
            "absolute top-[2px] h-3.5 w-3.5 rounded-full transition-[left,background] duration-[120ms] ease-[cubic-bezier(.2,.8,.2,1)]",
            checked ? "left-[18px] bg-bg" : "left-[2px] bg-dim",
          )}
        />
      </span>
      {showText && <span className="w-7 text-left text-caption text-muted">{checked ? "On" : "Off"}</span>}
    </button>
  );
}

const TIER: Record<RiskTier, { label: string; cls: string }> = {
  0: { label: "read-only", cls: "border-accent-alt/50 text-accent-alt" },
  1: { label: "reversible", cls: "border-accent/50 text-accent" },
  2: { label: "external", cls: "border-attention/60 text-attention" },
  3: { label: "high risk", cls: "border-danger/60 text-danger" },
};

export const tierLabel = (t: RiskTier) => (TIER[t] ?? TIER[3]).label;

/** Risk tier — always text, never colour-only. */
export function RiskBadge({ tier, compact = false }: { tier: RiskTier; compact?: boolean }) {
  const t = TIER[tier] ?? TIER[3];
  return (
    <span
      className={cx("inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-[1px] font-mono text-[11px] leading-4", t.cls)}
      title={`Risk tier ${tier} · ${t.label}`}
    >
      {compact ? `R${tier}` : `Risk ${tier}`}
      {!compact && <span className="font-sans">· {t.label}</span>}
    </span>
  );
}

export type Tone = "muted" | "accent" | "ok" | "warn" | "danger" | "think";
export function Badge({ children, tone = "muted" }: { children: ReactNode; tone?: Tone }) {
  const map: Record<Tone, string> = {
    muted: "border-line text-muted",
    accent: "border-accent/50 text-accent",
    ok: "border-accent-alt/50 text-accent-alt",
    warn: "border-attention/60 text-attention",
    danger: "border-danger/60 text-danger",
    think: "border-think/60 text-think",
  };
  return (
    <span className={cx("inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-[1px] text-[11px] leading-4", map[tone])}>
      {children}
    </span>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-3 text-caption text-muted">{children}</p>;
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="py-1 text-caption text-attention">
      {children}
    </p>
  );
}

export function Stat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1.5">
      <span className="text-caption text-muted">{label}</span>
      <span className="tnum text-right text-body text-ink">
        {value}
        {sub && <span className="ml-1 text-caption text-muted">{sub}</span>}
      </span>
    </div>
  );
}

export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: { id: T; label: string }[];
  value: T;
  onChange: (v: T) => void;
  label: string;
}) {
  return (
    <div role="tablist" aria-label={label} className="flex gap-1 overflow-x-auto border-b border-line">
      {tabs.map((t) => (
        <button
          key={t.id}
          role="tab"
          type="button"
          aria-selected={value === t.id}
          tabIndex={value === t.id ? 0 : -1}
          onClick={() => onChange(t.id)}
          onKeyDown={(e) => {
            const i = tabs.findIndex((x) => x.id === value);
            if (e.key === "ArrowRight") onChange(tabs[(i + 1) % tabs.length]!.id);
            if (e.key === "ArrowLeft") onChange(tabs[(i - 1 + tabs.length) % tabs.length]!.id);
          }}
          className={cx(
            "-mb-px h-10 shrink-0 border-b-2 px-3 text-body transition-colors duration-[120ms]",
            value === t.id ? "border-ink text-ink" : "border-transparent text-muted hover:text-ink",
          )}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}
