/** #/agents — gallery of specialist agents: colour-coded categories, quick filter chips, one click to start a chat. */
import { useMemo, useRef, useState, type CSSProperties } from "react";
import { ArrowRight, ArrowUpRight, Search, X } from "lucide-react";
import type { AgentInfo } from "../contracts/rest";
import { useAgents } from "../lib/agents";
import { voice } from "../lib/voice";
import { setUi } from "../store/ui";
import { newChat } from "../app/TopNav";
import { AgentAvatar } from "../components/AgentIcon";
import { cx } from "../components/ui";
import "../styles/agents.css";

type Tone = { from: string; to: string; label: string };
const TONES: Record<string, Tone> = {
  coding:       { from: "#6366f1", to: "#8b5cf6", label: "Coding" },
  computer:     { from: "#0ea5e9", to: "#2563eb", label: "Computer control" },
  conversation: { from: "#ec4899", to: "#f43f5e", label: "Conversation" },
  creative:     { from: "#f97316", to: "#f59e0b", label: "Creative" },
  finance:      { from: "#059669", to: "#10b981", label: "Money & finance" },
  knowledge:    { from: "#0891b2", to: "#06b6d4", label: "Knowledge & research" },
  learning:     { from: "#a855f7", to: "#d946ef", label: "Learning" },
  productivity: { from: "#d97706", to: "#ea580c", label: "Productivity" },
  utilities:    { from: "#64748b", to: "#334155", label: "Utilities" },
  wellbeing:    { from: "#14b8a6", to: "#22c55e", label: "Wellbeing" },
};
const toneOf = (domain: string): Tone =>
  TONES[domain.toLowerCase()] ?? { from: "#6366f1", to: "#0ea5e9", label: domain.charAt(0).toUpperCase() + domain.slice(1) };

function start(agent: AgentInfo, prompt?: string) {
  newChat();
  setUi({ agentId: agent.id, screen: "assistant" });
  if (prompt) setTimeout(() => void voice.submitText(prompt, "text", undefined, { agentId: agent.id }), 400);
}

function AgentCard({ a, tone }: { a: AgentInfo; tone: Tone }) {
  return (
    <article
      className="agent-card group relative flex h-full flex-col overflow-hidden rounded-[18px] border border-line bg-panel p-5"
      style={{ "--tone-a": tone.from, "--tone-b": tone.to } as CSSProperties}
    >
      <span aria-hidden className="agent-card__glow" />
      <button type="button" onClick={() => start(a)} className="relative flex items-start gap-3.5 text-left" aria-label={`Chat with ${a.name}`}>
        <AgentAvatar icon={a.icon || a.id} size={44} tone={tone} />
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1 text-[16px] font-semibold tracking-[-0.01em] text-ink">
            {a.name}
            <ArrowUpRight size={15} className="text-dim opacity-0 transition-opacity duration-200 group-hover:opacity-100" aria-hidden />
          </span>
          <span className="mt-1 line-clamp-2 block text-[13.5px] leading-5 text-muted">{a.description}</span>
        </span>
      </button>
      {a.examples?.length > 0 && (
        <ul className="relative mt-4 flex flex-col gap-1.5">
          {a.examples.slice(0, 2).map((ex) => (
            <li key={ex}>
              <button
                type="button"
                onClick={() => start(a, ex)}
                className="agent-example flex w-full items-center gap-2 rounded-[11px] bg-raised px-3 py-2 text-left text-[13px] text-ink/85"
                title={`Ask: ${ex}`}
              >
                <span className="min-w-0 flex-1 truncate">{ex}</span>
                <ArrowRight size={13} className="agent-example__arrow shrink-0" aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

export default function AgentsScreen() {
  const { agents, error, loading } = useAgents();
  const [q, setQ] = useState("");
  const [only, setOnly] = useState<string | null>(null);
  const top = useRef<HTMLDivElement>(null);

  const counts = useMemo(() => {
    const m = new Map<string, number>();
    for (const a of agents) m.set(a.domain || "general", (m.get(a.domain || "general") ?? 0) + 1);
    return [...m.entries()];
  }, [agents]);

  const groups = useMemo(() => {
    const ql = q.trim().toLowerCase();
    const list = agents.filter((a) =>
      (!only || (a.domain || "general") === only) &&
      (!ql || `${a.name} ${a.description} ${a.domain} ${(a.examples ?? []).join(" ")}`.toLowerCase().includes(ql)));
    const m = new Map<string, AgentInfo[]>();
    for (const a of list) m.set(a.domain || "general", [...(m.get(a.domain || "general") ?? []), a]);
    return [...m.entries()];
  }, [agents, q, only]);

  const pick = (d: string | null) => {
    setOnly((cur) => (cur === d ? null : d));
    top.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  };

  return (
    <div className="scroll-thin h-full overflow-y-auto">
      <div className="mx-auto max-w-[1100px] px-4 pb-16 pt-6 md:px-8 md:pt-8">
        {/* hero */}
        <section className="agents-hero relative overflow-hidden rounded-[26px] border border-line px-6 py-8 md:px-10 md:py-11">
          <span aria-hidden className="agents-hero__mesh" />
          <div className="relative">
            <span className="inline-flex items-center gap-2 rounded-full border border-line bg-panel/70 px-3 py-1 text-[12px] font-medium text-muted backdrop-blur">
              <span className="h-1.5 w-1.5 rounded-full bg-accent-alt" aria-hidden />
              {agents.length ? `${agents.length} specialists · ${counts.length} categories` : "Specialists"}
            </span>
            <h1 className="mt-4 text-[34px] font-semibold leading-[40px] tracking-[-0.035em] text-ink md:text-[46px] md:leading-[52px]">
              Your team of <span className="agents-hero__accent">specialists</span>
            </h1>
            <p className="mt-3 max-w-[560px] text-[15.5px] leading-[25px] text-muted">
              Pick one for a focused chat, try an example, or type <kbd className="rounded border border-line bg-panel px-1 font-mono text-[12.5px]">@</kbd> in
              any message. AYRA also picks the right one automatically.
            </p>
            <label className="relative mt-6 block max-w-[520px]">
              <span className="sr-only">Search agents</span>
              <Search size={17} className="pointer-events-none absolute left-4 top-[15px] text-dim" aria-hidden />
              <input
                type="search"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Search agents — “debug”, “invoice”, “sleep”…"
                className="h-12 w-full rounded-[14px] border border-line bg-panel pl-11 pr-10 text-[14.5px] text-ink shadow-[0_8px_24px_-12px_rgb(0_0_0/0.15)] placeholder:text-dim focus:border-focus focus:outline-none"
              />
              {q && (
                <button type="button" onClick={() => setQ("")} aria-label="Clear search" className="absolute right-2 top-2 inline-flex h-8 w-8 items-center justify-center rounded-full text-dim hover:bg-raised hover:text-ink">
                  <X size={15} aria-hidden />
                </button>
              )}
            </label>
          </div>
        </section>

        {/* category chips */}
        <div ref={top} className="sticky top-0 z-10 -mx-4 mt-4 scroll-mt-0 bg-bg/85 px-4 py-3 backdrop-blur md:-mx-8 md:px-8">
          <div className="scroll-thin flex gap-2 overflow-x-auto pb-0.5" role="toolbar" aria-label="Filter by category">
            <button type="button" onClick={() => pick(null)} aria-pressed={only === null} className={cx("agent-chip", only === null && "agent-chip--on")}>
              All <span className="agent-chip__n">{agents.length}</span>
            </button>
            {counts.map(([d, n]) => {
              const t = toneOf(d);
              return (
                <button
                  key={d}
                  type="button"
                  onClick={() => pick(d)}
                  aria-pressed={only === d}
                  className={cx("agent-chip", only === d && "agent-chip--on")}
                  style={{ "--tone-a": t.from, "--tone-b": t.to } as CSSProperties}
                >
                  <span className="agent-chip__dot" aria-hidden />
                  {t.label}
                  <span className="agent-chip__n">{n}</span>
                </button>
              );
            })}
          </div>
        </div>

        {loading && (
          <div className="mt-8 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-hidden>
            {Array.from({ length: 6 }, (_, i) => (
              <div key={i} className="shimmer h-[176px] rounded-[18px]" />
            ))}
          </div>
        )}
        {error && !loading && <p className="mt-10 rounded-[14px] border border-dashed border-line p-6 text-center text-[14px] text-muted">The agent catalogue isn’t available yet. AYRA still routes your requests automatically.</p>}
        {!loading && !error && groups.length === 0 && (
          <p className="mt-12 text-center text-[14px] text-muted">
            No agents match “{q}”.{" "}
            <button type="button" onClick={() => { setQ(""); setOnly(null); }} className="font-medium text-accent hover:underline">Show all</button>
          </p>
        )}

        {groups.map(([domain, list]) => {
          const t = toneOf(domain);
          return (
            <section key={domain} className="mt-8">
              <h2 className="mb-4 flex items-center gap-2.5 text-[15px] font-semibold tracking-[-0.01em] text-ink">
                <span aria-hidden className="h-5 w-1.5 rounded-full" style={{ background: `linear-gradient(${t.from}, ${t.to})` }} />
                {t.label}
                <span className="text-[13px] font-normal text-dim">{list.length}</span>
              </h2>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {list.map((a) => (
                  <AgentCard key={a.id} a={a} tone={t} />
                ))}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}
