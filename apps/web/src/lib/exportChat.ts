/** Export the current conversation as Markdown (pure, unit-tested). */
import type { SessionState } from "../store/sessionReducer";
import { cardTitle } from "./cards";

export function chatToMarkdown(s: Pick<SessionState, "timeline" | "turns" | "artifacts">, title = "AYRA conversation", now = new Date()): string {
  const out: string[] = [`# ${title}`, "", `_Exported ${now.toISOString().slice(0, 16).replace("T", " ")}_`, ""];
  const seenTurns = new Set<string>();
  const reply = (turnId: string) => {
    const t = s.turns[turnId];
    if (!t || seenTurns.has(turnId)) return;
    seenTurns.add(turnId);
    const who = t.agent ? `AYRA · ${t.agent.name}` : "AYRA";
    if (t.answer) out.push(`**${who}:**`, "", t.answer.trim(), "");
    if (t.citations.length) {
      out.push("Sources:");
      for (const c of t.citations) out.push(`- [${c.title}](${c.uri})${c.locator ? ` — ${c.locator}` : ""}`);
      out.push("");
    }
    for (const c of t.cards) out.push(`> ${c.card.kind}: ${cardTitle(c.card)}`, "");
  };
  for (const i of s.timeline) {
    if (i.kind === "user") {
      out.push(`**You:** ${i.text}`, "");
      for (const a of i.attachments ?? []) out.push(`_Attachment: ${a.name}_`, "");
      if (i.turnId) reply(i.turnId);
    } else if (i.kind === "answer") reply(i.turnId);
    else if (i.kind === "artifact") {
      const v = s.artifacts[i.artifactId]?.versions.at(-1);
      if (v) out.push(`**Artifact — ${v.title} (v${v.version})**`, "", "```" + (v.language ?? (v.kind === "html" ? "html" : "")), v.content.replace(/\n$/, ""), "```", "");
    } else if (i.kind === "proactive" && i.channel === "speak") out.push(`**AYRA:** ${i.text}`, "");
  }
  return out.join("\n").replace(/\n{3,}/g, "\n\n").trim() + "\n";
}

export function downloadMarkdown(md: string, name = "aria-chat.md"): void {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([md], { type: "text/markdown;charset=utf-8" }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}
