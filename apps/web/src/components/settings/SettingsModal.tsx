/**
 * Settings — a large centred modal (full-screen sheet on phones) with a searchable sidebar.
 * Deep-linkable: #/settings/<section>.
 */
import { useMemo, useRef, useState } from "react";
import {
  AppWindow,
  Bell,
  Brain,
  ChevronLeft,
  ChevronRight,
  CreditCard,
  Info,
  KeyRound,
  Keyboard,
  Lock,
  Puzzle,
  Search,
  SlidersHorizontal,
  Sparkles,
  BarChart3,
  User,
  X,
} from "lucide-react";
import { closeSettings, setUi, useUi } from "../../store/ui";
import { isSectionId, searchSettings, type SectionId } from "../../lib/settingsIndex";
import { useMediaQuery } from "../../lib/hooks";
import { useDialogFocus } from "../Drawer";
import { cx } from "../ui";
import { AccountSection, BillingSection, GeneralSection, PrivacySection, UsageSection } from "./SectionsA";
import {
  AboutSection,
  AppsSection,
  CapabilitiesSection,
  KeysSection,
  MemorySection,
  NotificationsSection,
  PersonalizationSection,
  ShortcutsSection,
} from "./SectionsB";

const ICONS: Record<SectionId, typeof User> = {
  general: SlidersHorizontal,
  account: User,
  privacy: Lock,
  billing: CreditCard,
  usage: BarChart3,
  capabilities: Puzzle,
  memory: Brain,
  personalization: Sparkles,
  notifications: Bell,
  keys: KeyRound,
  shortcuts: Keyboard,
  apps: AppWindow,
  about: Info,
};

const BODY: Record<SectionId, () => React.JSX.Element> = {
  general: GeneralSection,
  account: AccountSection,
  privacy: PrivacySection,
  billing: BillingSection,
  usage: UsageSection,
  capabilities: CapabilitiesSection,
  memory: MemorySection,
  personalization: PersonalizationSection,
  notifications: NotificationsSection,
  keys: KeysSection,
  shortcuts: ShortcutsSection,
  apps: AppsSection,
  about: AboutSection,
};

export function SettingsModal() {
  const open = useUi((s) => s.screen === "settings");
  const rawSection = useUi((s) => s.settingsSection);
  const section: SectionId = isSectionId(rawSection) ? rawSection : "general";
  const phone = useMediaQuery("(max-width: 639px)");
  const [q, setQ] = useState("");
  // on phones the first page is the section list
  const [phonePage, setPhonePage] = useState<"list" | "section">(isSectionId(rawSection) && rawSection !== "general" ? "section" : "list");
  const ref = useRef<HTMLDivElement>(null);
  useDialogFocus(open, ref, closeSettings);
  const results = useMemo(() => searchSettings(q), [q]);

  if (!open) return null;
  const go = (id: SectionId) => {
    setUi({ settingsSection: id });
    setPhonePage("section");
    ref.current?.querySelector("[data-settings-body]")?.scrollTo({ top: 0 });
  };
  const Body = BODY[section];
  const groups = ["Settings", "Customize", "AYRA"] as const;
  const showList = !phone || phonePage === "list";
  const showBody = !phone || phonePage === "section";

  return (
    <div className="fixed inset-0 z-[55] flex items-center justify-center sm:p-6">
      <div className="scrim absolute inset-0 backdrop-blur-[2px]" onClick={closeSettings} aria-hidden />
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-label="Settings"
        className="pop-enter relative flex h-full w-full overflow-hidden bg-sheet shadow-pop sm:h-[min(680px,calc(100vh-48px))] sm:max-w-[960px] sm:rounded-[16px] sm:border sm:border-line"
      >
        {showList && (
          <nav aria-label="Settings sections" className="flex w-full shrink-0 flex-col border-line bg-sheet-side sm:w-[248px] sm:border-r">
            <div className="flex items-center gap-2 px-4 pb-2 pt-4">
              {phone && <h2 className="flex-1 text-[22px] font-semibold tracking-[-0.02em] text-ink">Settings</h2>}
              {phone && (
                <button type="button" onClick={closeSettings} aria-label="Close settings" className="inline-flex h-10 w-10 items-center justify-center rounded-full text-muted hover:bg-raised hover:text-ink">
                  <X size={18} aria-hidden />
                </button>
              )}
            </div>
            <label className="relative mx-3 mb-2 block">
              <span className="sr-only">Search settings</span>
              <Search size={15} className="pointer-events-none absolute left-3 top-2.5 text-muted" aria-hidden />
              <input
                data-autofocus={!phone || undefined}
                type="search"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Search settings"
                className="h-9 w-full rounded-[10px] border border-line bg-sheet pl-9 pr-3 text-[14px] text-ink placeholder:text-muted focus:border-focus focus:outline-none"
              />
            </label>
            <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-2 pb-4">
              {results.length === 0 && <p className="px-3 py-4 text-[13px] text-muted">No settings match “{q}”.</p>}
              {groups.map((g) => {
                const items = results.filter((r) => r.section.group === g);
                if (!items.length) return null;
                return (
                  <div key={g} className="mt-3 first:mt-1">
                    <p className="px-3 pb-1 text-[12px] font-medium text-muted">{g}</p>
                    <ul>
                      {items.map(({ section: s, hits }) => {
                        const Icon = ICONS[s.id];
                        const active = s.id === section && !phone;
                        return (
                          <li key={s.id}>
                            <button
                              type="button"
                              aria-current={active ? "page" : undefined}
                              onClick={() => go(s.id)}
                              className={cx(
                                "flex min-h-10 w-full items-center gap-3 rounded-[10px] px-3 py-2 text-left text-[14px] transition-colors duration-[120ms]",
                                active ? "bg-sheet font-medium text-ink shadow-[0_0_0_1px_var(--color-line)]" : "text-ink/85 hover:bg-sheet/70",
                              )}
                            >
                              <Icon size={16} className={cx("shrink-0", active ? "text-ink" : "text-muted")} aria-hidden />
                              <span className="min-w-0 flex-1">
                                <span className="block truncate">{s.title}</span>
                                {q && hits.length > 0 && <span className="block truncate text-[11px] text-muted">{hits.slice(0, 2).join(" · ")}</span>}
                              </span>
                              {phone && <ChevronRight size={15} className="text-muted" aria-hidden />}
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                );
              })}
            </div>
          </nav>
        )}
        {showBody && (
          <div className="relative flex min-w-0 flex-1 flex-col">
            <div className="flex h-14 shrink-0 items-center justify-between px-3 sm:absolute sm:right-3 sm:top-3 sm:z-10 sm:h-auto sm:px-0">
              {phone ? (
                <button type="button" onClick={() => setPhonePage("list")} className="inline-flex h-10 items-center gap-1 rounded-full px-2 text-[14px] text-muted hover:text-ink">
                  <ChevronLeft size={18} aria-hidden /> Settings
                </button>
              ) : (
                <span />
              )}
              <button type="button" onClick={closeSettings} aria-label="Close settings" className="inline-flex h-10 w-10 items-center justify-center rounded-full text-muted transition-colors duration-[120ms] hover:bg-raised hover:text-ink">
                <X size={18} aria-hidden />
              </button>
            </div>
            <div data-settings-body className="scroll-thin min-h-0 flex-1 overflow-y-auto px-5 pb-10 sm:px-10 sm:pt-10">
              <div className="mx-auto max-w-[620px]">
                <Body key={section} />
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

