import { create } from "zustand";
import type { Providers, SystemStatus } from "../contracts/rest";

export type Screen = "assistant" | "agents" | "core" | "chat" | "approvals" | "deck" | "memory" | "skills" | "settings";
export type Theme = "dark" | "light";
export type ConnectionStatus = "booting" | "connecting" | "open" | "reconnecting" | "offline";

export interface UiState {
  screen: Screen;
  skillsTab: "skills" | "automations" | "audit";
  memoryTab: "facts" | "graph" | "corpora";

  connection: ConnectionStatus;
  connectionDetail: string | null;
  nextRetryAt: number | null;
  user: { id: string; name: string } | null;

  systemStatus: SystemStatus | null;
  systemStatusError: boolean;

  /* voice */
  muted: boolean;
  handsFree: boolean;
  requireWakePhrase: boolean;
  /** voice turn-taking: send automatically after a pause, or only when the user says "send" */
  voiceSubmit: "auto" | "keyword";
  /** how long a pause ends a spoken turn */
  voicePatience: "quick" | "normal" | "patient";
  speakReplies: boolean;
  voiceURI: string | null;
  speechRate: number;
  /** TTS engine preference: auto = server neural voice, browser fallback */
  ttsEngine: "auto" | "server" | "browser";
  serverVoice: string | null;
  /** engine that produced the most recent audio */
  activeTtsEngine: "server" | "browser" | null;
  /** hands-free follow-up window (epoch ms) — no wake word needed until then */
  followUpUntil: number;
  asrSupported: boolean;
  ttsSupported: boolean;
  micError: string | null;
  /** user is speaking / holding push-to-talk (client-side, reacts before the server does) */
  userSpeaking: boolean;
  pttHeld: boolean;
  /** the camera sheet is open (Composer, or by voice: "look at this") */
  cameraOpen: boolean;
  /** TTS is audibly playing right now */
  ttsSpeaking: boolean;
  /** set on barge-in; suppresses a stale server "speaking" until the next server state */
  speakingSuppressed: boolean;
  suggestionsDismissed: boolean;
  lastFirstAudioMs: number | null;
  /** timeline keys of dismissed "notify" proactive cards */
  dismissedNotices: string[];

  theme: Theme;
  paletteOpen: boolean;
  helpOpen: boolean;
  historyOpen: boolean;
  notificationsOpen: boolean;
  /** notification keys the user has seen (opened the centre) */
  seenNotifications: string[];
  /** Deck task drawer */
  openTaskId: string | null;
  /** screen behind the Settings modal */
  prevScreen: Screen;
  settingsSection: string;
  /** v1.4: chosen specialist agent for the next messages ("" = Auto) */
  agentId: string;
  /** canvas panel: open artifact id (null = closed) */
  canvasId: string | null;
  canvasVersion: number | null;
  sidebarOpen: boolean;
  /** text to place in the composer (message "Edit") */
  draft: string | null;
  /** session to show when the history drawer opens */
  historySessionId: string | null;
  voiceMode: boolean;
  /** show engineering surfaces (telemetry panel, tool cards, risk badges) by default */
  devView: boolean;
  menuOpen: boolean;
  /** server STT recording state for push-to-talk */
  transcribing: boolean;
  providers: Providers | null;
  /** Ambient "Now showing": key of the card the user dismissed */
  dismissedCardKey: string | null;
}

const prefs = loadPrefs();

const SCREEN_IDS: Screen[] = ["assistant", "agents", "core", "chat", "approvals", "deck", "memory", "skills", "settings"];

const THEME_KEY = "aria.theme.v1";
export const HELP_SEEN_KEY = "aria.help.seen.v1";

function readFlag(key: string): string | null {
  try {
    return globalThis.localStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}
export function writeFlag(key: string, value: string): void {
  try {
    globalThis.localStorage?.setItem(key, value);
  } catch {
    /* storage blocked: preference lasts for this tab only */
  }
}

/** Stored choice first; otherwise dark. Blueprint §7.1: "the dark theme is the product" — light is the opt-in
 *  alternate, so the OS light preference does not override it. */
export type ThemePref = Theme | "system";

function systemTheme(): Theme {
  try {
    return globalThis.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function themePref(): ThemePref {
  const stored = readFlag(THEME_KEY);
  return stored === "light" || stored === "dark" || stored === "system" ? stored : "light";
}

/** Light unless the user chose otherwise ("system" follows the OS). */
function initialTheme(): Theme {
  const p = themePref();
  return p === "system" ? systemTheme() : p;
}

export function setThemePref(p: ThemePref): void {
  writeFlag(THEME_KEY, p);
  const t = p === "system" ? systemTheme() : p;
  useUi.setState({ theme: t });
  applyTheme(t);
}

export function applyTheme(theme: Theme): void {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#FFFFFF" : "#0A0A0A");
}

export function setTheme(theme: Theme): void {
  useUi.setState({ theme });
  writeFlag(THEME_KEY, theme);
  applyTheme(theme);
}
function hashParts(): [string, string | undefined] {
  const [a = "", b] = (globalThis.location?.hash ?? "").replace(/^#\/?/, "").split("/");
  return [a, b];
}
function screenFromHash(): Screen {
  const h = hashParts()[0] as Screen;
  return SCREEN_IDS.includes(h) ? h : "assistant";
}
function sectionFromHash(): string {
  const [a, b] = hashParts();
  return a === "settings" && b ? b : "general";
}
function hashFor(s: { screen: Screen; settingsSection: string }): string {
  if (s.screen === "assistant") return "#/";
  if (s.screen === "settings") return `#/settings/${s.settingsSection}`;
  return `#/${s.screen}`;
}

/** Open the Settings modal over the current screen (optionally at a section). */
export function openSettings(section?: string): void {
  const st = useUi.getState();
  useUi.setState({
    prevScreen: st.screen === "settings" ? st.prevScreen : st.screen,
    screen: "settings",
    settingsSection: section ?? st.settingsSection ?? "general",
    menuOpen: false,
    paletteOpen: false,
  });
}
export function closeSettings(): void {
  const st = useUi.getState();
  useUi.setState({ screen: st.prevScreen && st.prevScreen !== "settings" ? st.prevScreen : "assistant" });
}

export const useUi = create<UiState>(() => ({
  screen: screenFromHash(),
  prevScreen: "assistant",
  settingsSection: sectionFromHash(),
  skillsTab: "skills",
  memoryTab: "facts",
  connection: "booting",
  connectionDetail: null,
  nextRetryAt: null,
  user: null,
  systemStatus: null,
  systemStatusError: false,
  muted: prefs.muted ?? false,
  handsFree: false,
  requireWakePhrase: prefs.requireWakePhrase ?? true,
  voiceSubmit: prefs.voiceSubmit ?? "auto",
  voicePatience: prefs.voicePatience ?? "normal",
  speakReplies: prefs.speakReplies ?? true,
  voiceURI: prefs.voiceURI ?? null,
  speechRate: prefs.speechRate ?? 1.0,
  ttsEngine: prefs.ttsEngine ?? "auto",
  serverVoice: prefs.serverVoice ?? null,
  activeTtsEngine: null,
  followUpUntil: 0,
  asrSupported: false,
  ttsSupported: false,
  micError: null,
  userSpeaking: false,
  pttHeld: false,
  cameraOpen: false,
  ttsSpeaking: false,
  speakingSuppressed: false,
  suggestionsDismissed: false,
  lastFirstAudioMs: null,
  dismissedNotices: [],
  theme: initialTheme(),
  paletteOpen: false,
  // the empty state already shows suggestions; the help sheet opens on demand (menu, palette)
  helpOpen: false,
  historyOpen: false,
  notificationsOpen: false,
  seenNotifications: [],
  openTaskId: null,
  dismissedCardKey: null,
  devView: prefs.devView ?? false,
  agentId: "",
  canvasId: null,
  canvasVersion: null,
  sidebarOpen: typeof window === "undefined" ? true : window.matchMedia?.("(min-width: 1024px)").matches ?? true,
  voiceMode: false,
  historySessionId: null,
  draft: null,
  menuOpen: false,
  transcribing: false,
  providers: null,
}));

export const setUi = (patch: Partial<UiState>) => useUi.setState(patch);

type Prefs = Partial<Pick<UiState, "muted" | "requireWakePhrase" | "voiceSubmit" | "voicePatience" | "speakReplies" | "voiceURI" | "speechRate" | "ttsEngine" | "serverVoice" | "devView">>;
const PREFS_KEY = "aria.prefs.v1";

function loadPrefs(): Prefs {
  try {
    const raw = globalThis.localStorage?.getItem(PREFS_KEY);
    return raw ? (JSON.parse(raw) as Prefs) : {};
  } catch {
    return {};
  }
}

useUi.subscribe((s, prev) => {
  if (
    s.muted === prev.muted &&
    s.requireWakePhrase === prev.requireWakePhrase &&
    s.voiceSubmit === prev.voiceSubmit &&
    s.voicePatience === prev.voicePatience &&
    s.speakReplies === prev.speakReplies &&
    s.voiceURI === prev.voiceURI &&
    s.speechRate === prev.speechRate &&
    s.ttsEngine === prev.ttsEngine &&
    s.serverVoice === prev.serverVoice &&
    s.devView === prev.devView
  )
    return;
  try {
    const p: Prefs = {
      muted: s.muted,
      requireWakePhrase: s.requireWakePhrase,
      voiceSubmit: s.voiceSubmit,
      voicePatience: s.voicePatience,
      speakReplies: s.speakReplies,
      voiceURI: s.voiceURI,
      speechRate: s.speechRate,
      ttsEngine: s.ttsEngine,
      serverVoice: s.serverVoice,
      devView: s.devView,
    };
    globalThis.localStorage?.setItem(PREFS_KEY, JSON.stringify(p));
  } catch {
    /* storage unavailable: prefs are per-tab only */
  }
});

/* Deep links: #/chat, #/deck … (kept in sync both ways). */
if (typeof window !== "undefined") {
  useUi.subscribe((s, prev) => {
    if (s.screen === prev.screen && s.settingsSection === prev.settingsSection) return;
    const h = hashFor(s);
    if (globalThis.location.hash !== h && !(h === "#/" && !globalThis.location.hash)) history.replaceState(null, "", h);
  });
  window.addEventListener("hashchange", () => {
    const sc = screenFromHash();
    const st = useUi.getState();
    if (sc === "settings") {
      if (st.screen !== "settings") openSettings(sectionFromHash());
      else if (st.settingsSection !== sectionFromHash()) useUi.setState({ settingsSection: sectionFromHash() });
    } else if (sc !== st.screen) useUi.setState({ screen: sc });
  });
}

if (typeof document !== "undefined") {
  applyTheme(useUi.getState().theme);
  try {
    globalThis.matchMedia?.("(prefers-color-scheme: light)").addEventListener("change", () => {
      if (themePref() === "system") setThemePref("system");
    });
  } catch {
    /* ignore */
  }
}

// Dev builds only: drive the UI from the console / screenshot scripts (window.__ayraUi.setUi({ ttsSpeaking: true })).
if (import.meta.env.DEV && typeof window !== "undefined") {
  (window as unknown as { __ayraUi: unknown }).__ayraUi = { setUi, useUi };
}
