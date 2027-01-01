/** Human summaries of a turn's tool work — one quiet line instead of engineering cards (pure, tested). */

export interface ToolLike {
  tool: string;
  status: "running" | "ok" | "failed";
}

const VERBS: [RegExp, string, string][] = [
  // [pattern, done, in-progress]
  [/^web\.(fetch|read|page)|reader|browse\.read/i, "Read a page", "Reading the page"],
  [/^web\.answer$/i, "Looked it up", "Looking it up"],
  [/^web\.|search\.web|^search$/i, "Searched the web", "Searching the web"],
  [/^images?\.(search|find)|photo/i, "Found images", "Finding images"],
  [/wiki|entity|knowledge_graph|kg\./i, "Looked it up", "Looking it up"],
  [/^code\.(run|exec)|sandbox|python/i, "Prepared code to run", "Preparing code"],
  [/^documents?\.|^docs?\.|knowledge|rag/i, "Searched your documents", "Searching your documents"],
  [/image|imagine|dalle|sdxl/i, "Created an image", "Creating an image"],
  [/^(browser|actions?|apps?|system)\.(open|launch|play)|open_url|launch/i, "Opened it on your computer", "Opening"],
  [/youtube|video/i, "Found videos", "Finding videos"],
  [/weather/i, "Checked the weather", "Checking the weather"],
  [/news/i, "Checked the news", "Checking the news"],
  [/calendar/i, "Checked your calendar", "Checking your calendar"],
  [/mail|email/i, "Worked on email", "Working on email"],
  [/memory/i, "Looked in memory", "Looking in memory"],
  [/define|dictionary/i, "Looked up the definition", "Looking it up"],
  [/convert|currency|fx/i, "Converted it", "Converting"],
  [/ticket/i, "Queried tickets", "Querying tickets"],
];

export function toolVerb(tool: string, running = false): string {
  for (const [re, done, doing] of VERBS) if (re.test(tool)) return running ? doing : done;
  const nice = tool.replace(/[._]/g, " ");
  return running ? `Using ${nice}` : `Used ${nice}`;
}

/** e.g. "Searched the web · Read a page · 3 sources" (deduplicated, in call order). */
export function activitySummary(tools: ToolLike[], sources: number): string {
  const parts: string[] = [];
  for (const t of tools) {
    const v = toolVerb(t.tool, t.status === "running");
    if (!parts.includes(v)) parts.push(v);
  }
  const failed = tools.filter((t) => t.status === "failed").length;
  if (failed) parts.push(`${failed} step${failed === 1 ? "" : "s"} failed`);
  if (sources) parts.push(`${sources} source${sources === 1 ? "" : "s"}`);
  return parts.join(" · ");
}

/** "Good morning" / "Good afternoon" / "Good evening". */
export function greeting(date = new Date()): string {
  const h = date.getHours();
  if (h < 5) return "Good evening";
  if (h < 12) return "Good morning";
  if (h < 17) return "Good afternoon";
  return "Good evening";
}

/** Routing reasons that read like internals ("planned tool news.search") stay out of the default view. */
export function isTechnicalReason(reason: string | null | undefined): boolean {
  if (!reason) return true;
  return /[a-z]+[._][a-z_]+|planned tool|code block|regex|score|tier|keyword|fallback|default route|build request|follow-up|explicit|mention|research question/i.test(reason);
}
