/**
 * Duplex conversation control — what a short utterance means *for the conversation itself*, handled instantly on the
 * device (no model round-trip):
 *
 *   stop / cancel / enough / be quiet      → stop speaking, drop the answer
 *   wait / hold on / pause / one second    → pause mid-sentence (resumable)
 *   continue / go on / resume / carry on   → resume a paused answer
 *   repeat that / say that again / pardon  → say the last answer again
 *   slower / faster / louder / quieter     → adjust the voice
 *   end call / hang up / goodbye (in a call) → end voice mode
 *
 * And backchannels — "mm-hmm", "yeah", "right", "okay", "I see" said *while AYRA talks* — are listening signals in a
 * real conversation, not interruptions: they never cut AYRA off and are never sent as a prompt.
 * Only whole short phrases count, so "how do I stop my phone overheating" is still a question.
 */
export type VoiceCommand =
  | "stop" | "pause" | "resume" | "repeat" | "slower" | "faster" | "louder" | "quieter" | "endCall";

const WAKE = String.raw`(?:(?:hey|ok(?:ay)?|hi)\s+)?(?:ayra|aira|aria|eira)[,\s]+`;
const POLITE = String.raw`(?:(?:please|now|just|ok(?:ay)?|no|so)[,\s]+)*`;
const TAIL = String.raw`(?:[,\s]+(?:please|now|ayra|aira|aria))*[.!?]*`;

const PHRASES: [VoiceCommand, string][] = [
  ["stop", String.raw`stop(?: it| that| talking| speaking| there)?|cancel(?: that)?|never ?mind|enough|that'?s enough|shut up|be quiet|quiet|silence|stop stop`],
  ["pause", String.raw`wait(?: a (?:sec|second|minute|moment))?|hold on|hang on|pause|one (?:sec|second|moment)|just a (?:sec|second|moment)|give me a (?:sec|second|moment)`],
  ["resume", String.raw`continue|go on|go ahead|carry on|resume|keep going|you can continue|please continue|unpause`],
  ["repeat", String.raw`repeat(?: that| it| please)?|say (?:that|it) again|come again|pardon(?: me)?|what did you say|sorry what|can you repeat(?: that)?`],
  ["slower", String.raw`(?:speak |talk )?slower|slow down|(?:speak |talk )?more slowly`],
  ["faster", String.raw`(?:speak |talk )?faster|speed up|(?:speak |talk )?more quickly|hurry up`],
  ["louder", String.raw`(?:speak |talk )?louder|(?:volume|turn it) up|i can'?t hear you`],
  ["quieter", String.raw`(?:speak |talk )?(?:quieter|softer|more quietly)|(?:volume|turn it) down|too loud`],
  ["endCall", String.raw`end (?:the )?call|hang up|end voice(?: mode)?|stop listening|goodbye|bye(?: bye)?|that'?s all(?: for now)?`],
];
const COMPILED = PHRASES.map(([k, p]) => [k, new RegExp(`^(?:${WAKE})?${POLITE}(?:${p})${TAIL}$`, "i")] as const);

function tidy(text: string): string {
  return text.trim().toLowerCase().replace(/[“”"]/g, "").replace(/\s+/g, " ");
}

/** The conversation command a whole utterance expresses, or null for a normal request. */
export function parseVoiceCommand(text: string): VoiceCommand | null {
  const t = tidy(text);
  if (!t || t.split(" ").length > 7) return null;
  for (const [k, re] of COMPILED) if (re.test(t)) return k;
  return null;
}

const CAMERA = new RegExp(
  `^(?:${WAKE})?${POLITE}(?:look at this|look at what i'?m holding|what am i holding|what'?s (?:this )?in my hand|` +
    `(?:open|use|turn on) (?:the |your )?camera|can you see this)${TAIL}$`,
  "i",
);

/** "Look at this" / "what am I holding": open the camera sheet so the user can show AYRA something. */
export function isCameraRequest(text: string): boolean {
  const t = tidy(text);
  return !!t && t.split(" ").length <= 9 && CAMERA.test(t);
}

/** On a *live partial* while AYRA talks: react to stop/pause on the first word, before the sentence is final. */
export function partialCommand(text: string): "stop" | "pause" | null {
  const t = tidy(text);
  const words = t.split(" ").filter(Boolean);
  if (!words.length || words.length > 4) return null;
  if (/\b(stop|cancel|enough|shut up|be quiet|quiet|silence)\b/.test(t)) return "stop";
  if (/\b(wait|hold on|hang on|pause|one sec|just a sec)\b/.test(t)) return "pause";
  return null;
}

const BACKCHANNEL = /^(?:(?:mm+[- ]?h?mm+|m+h?m+|uh[- ]?huh|uh[- ]?hm+|yeah|yeh|yes|yep|yup|right|okay|ok|sure|got it|i see|aha|ah+|oh+|hmm+|nice|cool|great|true|exactly|correct|alright|all right|interesting|wow|really|indeed|totally|makes sense|fair enough|i know|go on then)[,.!?\s]*){1,3}$/i;

/** A listening signal ("mm-hmm", "yeah right", "okay okay") — never an interruption while AYRA speaks. */
export function isBackchannel(text: string): boolean {
  const t = tidy(text);
  return !!t && t.split(" ").length <= 4 && BACKCHANNEL.test(t);
}
