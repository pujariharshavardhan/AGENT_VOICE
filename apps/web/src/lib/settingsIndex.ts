/** Settings sections + search (pure, unit-tested). */

export type SectionId =
  | "general"
  | "account"
  | "privacy"
  | "billing"
  | "usage"
  | "capabilities"
  | "memory"
  | "personalization"
  | "notifications"
  | "keys"
  | "shortcuts"
  | "apps"
  | "about";

export interface SectionDef {
  id: SectionId;
  group: "Settings" | "Customize" | "AYRA";
  title: string;
  description: string;
  /** setting labels inside the section — searched too */
  labels: string[];
}

export const SECTIONS: SectionDef[] = [
  {
    id: "general",
    group: "Settings",
    title: "General",
    description: "Appearance, voice and listening.",
    labels: ["Theme", "Dark", "Light", "System", "Assistant name", "Voice engine", "Voice", "Speaking rate", "Preview voice", "Wake word", "Hands-free", "Language", "Speech recognition"],
  },
  { id: "account", group: "Settings", title: "Account", description: "Your name, email and time zone.", labels: ["Name", "Email", "Timezone", "Time zone"] },
  {
    id: "privacy",
    group: "Settings",
    title: "Privacy",
    description: "What AYRA may access, and your data.",
    labels: ["Allow web access", "Open apps and websites", "Save memories", "Export my data", "Delete all my data", "Audit log", "Microphone", "Transcripts"],
  },
  { id: "billing", group: "Settings", title: "Billing", description: "AYRA runs on your own API keys.", labels: ["Manage billing", "Subscription", "Payment", "Provider"] },
  { id: "usage", group: "Settings", title: "Usage", description: "What you've used in the last 30 days.", labels: ["Turns", "Tokens", "Tool calls", "Latency", "Top tools", "Voice turns"] },
  {
    id: "capabilities",
    group: "Settings",
    title: "Capabilities",
    description: "What AYRA can do, and what always needs your OK.",
    labels: ["Skills", "Tools", "Always ask", "Web & knowledge", "Media & creation", "This PC", "Work & productivity", "Home", "Enable"],
  },
  { id: "memory", group: "Settings", title: "Memory", description: "Things AYRA picked up about you from your chats.", labels: ["Memories", "Delete memory", "Manage", "Facts"] },
  {
    id: "personalization",
    group: "Settings",
    title: "Personalization",
    description: "Tell AYRA about you and how to respond.",
    labels: ["What should AYRA call you", "Nickname", "What do you do", "Occupation", "About you", "How should AYRA respond", "Instructions", "Response style", "Concise", "Balanced", "Detailed", "Assistant name", "Jarvis"],
  },
  {
    id: "notifications",
    group: "Settings",
    title: "Notifications",
    description: "When AYRA may interrupt you.",
    labels: ["Proactive interruptions", "Daily cap", "Quiet hours", "Watchers", "Channel"],
  },
  {
    id: "keys",
    group: "Customize",
    title: "Your AI key",
    description: "Bring your own providers for thinking, listening, speaking and images.",
    labels: ["API key", "LLM", "Speech-to-text", "STT", "Voice", "TTS", "Images", "Model", "Provider", "Anthropic", "OpenAI", "Deepgram", "ElevenLabs"],
  },
  {
    id: "shortcuts",
    group: "Customize",
    title: "Shortcuts",
    description: "Keyboard shortcuts.",
    labels: ["Hold Space", "Command palette", "Ctrl K", "Send", "Stop speaking", "New chat", "Settings", "Hands-free", "Keyboard"],
  },
  { id: "apps", group: "AYRA", title: "Get the apps", description: "Install AYRA on desktop, phone or a room display.", labels: ["Install", "Desktop", "Android", "iOS", "Home screen", "Room display", "Kiosk", "PWA"] },
  { id: "about", group: "AYRA", title: "About", description: "Version, providers and credits.", labels: ["Version", "Contract", "Credits", "Open source", "Licenses"] },
];

export interface SectionMatch {
  section: SectionDef;
  /** labels that matched (empty when the title/description matched) */
  hits: string[];
}

/** Every query word must appear in the title, description or one label. Empty query → all. */
export function searchSettings(query: string, sections: SectionDef[] = SECTIONS): SectionMatch[] {
  // light stemming so "memory" also finds "memories"
  const words = query
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .map((w) => (w.length > 3 && w.endsWith("y") ? w.slice(0, -1) : w));
  if (!words.length) return sections.map((section) => ({ section, hits: [] }));
  const out: SectionMatch[] = [];
  for (const section of sections) {
    const head = `${section.title} ${section.description} ${section.group}`.toLowerCase();
    const hits = section.labels.filter((l) => words.every((w) => l.toLowerCase().includes(w)));
    const all = `${head} ${section.labels.join(" ")}`.toLowerCase();
    if (hits.length || words.every((w) => all.includes(w))) out.push({ section, hits });
  }
  // title matches first
  return out.sort((a, b) => Number(words.every((w) => b.section.title.toLowerCase().includes(w))) - Number(words.every((w) => a.section.title.toLowerCase().includes(w))));
}

export function isSectionId(x: string | undefined | null): x is SectionId {
  return !!x && SECTIONS.some((s) => s.id === x);
}
