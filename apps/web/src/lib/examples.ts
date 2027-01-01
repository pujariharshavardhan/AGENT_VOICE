/** Example utterances, grouped by capability — used by the help sheet and the command palette. */
export const EXAMPLES: { group: string; blurb: string; items: string[] }[] = [
  {
    group: "Look things up",
    blurb: "Answers with photos, sources and live data, shown right here.",
    items: [
      "Who is Narendra Modi? Show his photo",
      "Search the web for the latest on vLLM",
      "Latest news on ISRO",
      "What's the weather in Bengaluru?",
      "Define serendipity",
      "Convert 100 dollars to rupees",
    ],
  },
  {
    group: "Open & play",
    blurb: "Opens apps and pages in Chrome on the AYRA machine.",
    items: ["Open YouTube and play lofi music", "Open notepad", "Read https://en.wikipedia.org/wiki/Jarvis"],
  },
  {
    group: "Create",
    blurb: "Generates images inline — download or open full size.",
    items: ["Generate an image of a futuristic city at night"],
  },
  {
    group: "Calendar & day",
    blurb: "Reads your calendar; the brief summarises the day.",
    items: ["What's my first meeting tomorrow?", "Start the morning brief", "What's next on my calendar?"],
  },
  {
    group: "Knowledge & memory",
    blurb: "Answers from your documents and memory, with sources.",
    items: [
      "What did we agree with the vendor about the SLA penalty?",
      "What did we agree with Nexus on the SLA penalty?",
      "What do you remember about me?",
    ],
  },
  {
    group: "Tasks & analysis",
    blurb: "Long work runs as a task on the Deck, with charts when the answer is a shape.",
    items: ["Pull last quarter's tickets, find the top five issues and post a summary to #platform"],
  },
  {
    group: "Actions (confirmed first)",
    blurb: "Anything that leaves the system asks before it acts; high-risk ones need a tap.",
    items: ["Book the same place as last time", "Send Priya the comparison and flag the cure period"],
  },
  {
    group: "Reminders & timers",
    blurb: "Fire as spoken alerts and appear under Upcoming.",
    items: ["Remind me to call Priya at 4pm", "Set a timer for 10 minutes"],
  },
  {
    group: "Watchers",
    blurb: "Standing interests that notify, speak or go into the brief.",
    items: ["Tell me when Nexus legal replies", "Watch for P1 tickets on payments-api"],
  },
  {
    group: "Control",
    blurb: "Talk over AYRA any time to interrupt.",
    items: ["Stop", "Never mind", "Yes, send it"],
  },
];
