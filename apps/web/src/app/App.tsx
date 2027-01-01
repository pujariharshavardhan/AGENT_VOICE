import { Component, lazy, Suspense, useEffect, type ReactNode } from "react";
import { connection } from "../lib/connection";
import { voice } from "../lib/voice";
import { api } from "../lib/api";
import { setUi, useUi } from "../store/ui";
import { LiveRegion, Notices, OfflineBanner } from "./Shell";
import { TopNav } from "./TopNav";
import { Sidebar } from "./Sidebar";
import AssistantScreen from "../screens/Assistant";
import { AmbientScreen } from "../screens/Ambient";
import { ConversationScreen } from "../screens/Conversation";
import { CommandPalette, HelpSheet, HistoryDrawer } from "../components/Overlays";
import { TaskDrawer } from "../components/TaskDrawer";
import { SettingsModal } from "../components/settings/SettingsModal";
import { SecretPrompt } from "../components/SecretPrompt";
import { newChat } from "./TopNav";
import { closeSettings, openSettings } from "../store/ui";

// Less-used screens load on demand.
const DeckScreen = lazy(() => import("../screens/Deck"));
const MemoryScreen = lazy(() => import("../screens/Memory"));
const SkillsScreen = lazy(() => import("../screens/Skills"));
const ApprovalsScreen = lazy(() => import("../screens/Approvals"));
const AgentsScreen = lazy(() => import("../screens/Agents"));
const Canvas = lazy(() => import("../components/canvas/Canvas"));
const VoiceMode = lazy(() => import("../components/VoiceMode"));

/** A screen that throws shows an explanation and a retry — never a blank app. */
class ScreenBoundary extends Component<{ children: ReactNode; name: string }, { error: Error | null }> {
  override state: { error: Error | null } = { error: null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  override componentDidUpdate(prev: { name: string }) {
    if (prev.name !== this.props.name && this.state.error) this.setState({ error: null });
  }
  override render() {
    if (!this.state.error) return this.props.children;
    return (
      <div role="alert" className="m-6 max-w-[640px] rounded-card border border-danger/50 bg-panel p-5">
        <p className="text-title text-ink">This screen hit an error.</p>
        <p className="mt-1 font-mono text-caption text-muted">{this.state.error.message}</p>
        <button
          type="button"
          onClick={() => this.setState({ error: null })}
          className="mt-4 inline-flex h-10 items-center rounded-control border border-line bg-raised px-3.5 text-body text-ink hover:border-focus"
        >
          Try again
        </button>
      </div>
    );
  }
}

/** ⌘/Ctrl+K opens the command palette from anywhere (including text fields). */
function usePaletteKey() {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      const k = e.key.toLowerCase();
      if (mod && !e.altKey && !e.shiftKey && k === "k") {
        e.preventDefault();
        setUi({ paletteOpen: !useUi.getState().paletteOpen, notificationsOpen: false });
      } else if (mod && !e.shiftKey && e.key === ",") {
        e.preventDefault();
        if (useUi.getState().screen === "settings") closeSettings();
        else openSettings();
      } else if (e.ctrlKey && e.shiftKey && k === "n") {
        e.preventDefault();
        newChat();
      } else if (e.ctrlKey && e.shiftKey && k === "h") {
        e.preventDefault();
        void voice.setHandsFree(!useUi.getState().handsFree);
      } else if (e.key === "Escape" && !e.defaultPrevented) {
        const u = useUi.getState();
        const dialogOpen = u.paletteOpen || u.helpOpen || u.historyOpen || u.openTaskId || u.notificationsOpen || u.menuOpen || u.screen === "settings";
        if (!dialogOpen && voice.isOutputActive) voice.stopSpeaking();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

function isTypingTarget(t: EventTarget | null): boolean {
  if (!(t instanceof HTMLElement)) return false;
  const tag = t.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || tag === "BUTTON" || t.isContentEditable || t.getAttribute("role") === "switch";
}

/** Hold Space to talk anywhere outside a text field / control. */
function usePushToTalkKey() {
  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      if (e.code !== "Space" || e.repeat || isTypingTarget(e.target)) return;
      const u = useUi.getState();
      if (u.paletteOpen || u.helpOpen || u.historyOpen || u.openTaskId || u.screen === "settings" || u.menuOpen) return; // a dialog owns the keyboard
      e.preventDefault();
      void voice.pttDown();
    };
    const up = (e: KeyboardEvent) => {
      if (e.code !== "Space" || !useUi.getState().pttHeld) return;
      e.preventDefault();
      voice.pttUp();
    };
    const blur = () => useUi.getState().pttHeld && voice.pttUp();
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", blur);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
      window.removeEventListener("blur", blur);
    };
  }, []);
}

/** One shared poll of /v1/system/status for the top bar, Ambient and Deck. */
function useSystemStatusPoll() {
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const s = await api.systemStatus();
        if (alive) setUi({ systemStatus: s, systemStatusError: false });
      } catch {
        if (alive) setUi({ systemStatusError: true });
      }
    };
    const providers = () =>
      api
        .providers()
        .then((p) => alive && setUi({ providers: p }))
        .catch(() => undefined);
    void tick();
    void providers();
    const pid = setInterval(() => document.visibilityState === "visible" && void providers(), 60_000);
    const id = setInterval(() => document.visibilityState === "visible" && void tick(), 5000);
    return () => {
      alive = false;
      clearInterval(id);
      clearInterval(pid);
    };
  }, []);
}

export function App() {
  const screen = useUi((s) => s.screen);
  const devView = useUi((s) => s.devView);
  const prevScreen = useUi((s) => s.prevScreen);
  const canvasOpen = useUi((s) => s.canvasId !== null);
  const voiceMode = useUi((s) => s.voiceMode);
  // Settings is a modal over whatever screen was showing
  const shown = screen === "settings" ? (prevScreen === "settings" ? "assistant" : prevScreen) : screen;

  useEffect(() => {
    voice.init();
    // App-lifetime singletons (idempotent, so StrictMode's double effect is harmless).
    connection.start();
  }, []);
  useEffect(
    // "open a new chat" by voice/text arrives as a UI action from the server
    () => connection.onEvent((e, { replay }) => {
      if (!replay && e.t === "ui" && e.action === "new_chat") setTimeout(() => newChat(), 1200);
    }),
    [],
  );
  usePushToTalkKey();
  usePaletteKey();
  useSystemStatusPoll();

  return (
    <div className="flex h-full">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded-control focus:bg-raised focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      <ScreenBoundary name="sidebar">
        <Sidebar />
      </ScreenBoundary>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <ScreenBoundary name="topbar">
          <TopNav />
        </ScreenBoundary>
        <OfflineBanner />
        <main id="main" className="relative min-h-0 flex-1 overflow-hidden">
          <ScreenBoundary name={shown}>
            <Suspense fallback={<p className="p-6 text-caption text-muted">Loading…</p>}>
              {shown === "assistant" && <AssistantScreen />}
              {shown === "chat" && (devView ? <ConversationScreen /> : <AssistantScreen />)}
              {shown === "core" && <AmbientScreen />}
              {shown === "agents" && <AgentsScreen />}
              {shown === "approvals" && <ApprovalsScreen />}
              {shown === "deck" && <DeckScreen />}
              {shown === "memory" && <MemoryScreen />}
              {shown === "skills" && <SkillsScreen />}
            </Suspense>
          </ScreenBoundary>
        </main>
      </div>
      {canvasOpen && (
        <ScreenBoundary name="canvas">
          <Suspense fallback={null}>
            <Canvas />
          </Suspense>
        </ScreenBoundary>
      )}
      {voiceMode && (
        <ScreenBoundary name="voice">
          <Suspense fallback={null}>
            <VoiceMode />
          </Suspense>
        </ScreenBoundary>
      )}
      <Notices />
      <LiveRegion />
      <ScreenBoundary name="overlays">
        <CommandPalette />
        <HelpSheet />
        <HistoryDrawer />
        <TaskDrawer />
        <SettingsModal />
        <SecretPrompt />
      </ScreenBoundary>
    </div>
  );
}
