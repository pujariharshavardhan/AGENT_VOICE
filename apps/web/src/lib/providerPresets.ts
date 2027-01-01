/** Pure helpers for the LLM provider picker (Settings → Your AI key → Thinking).
 *  The option list is built from GET /v1/providers/presets so the UI never drifts from what the back end accepts. */

export interface LlmPreset {
  id: string;
  label: string;
  base_url: string;
  local: boolean;
  needs_key: boolean;
  default_model_hint: string;
  budget: number;
}

export interface PresetsResponse {
  presets: LlmPreset[];
  slots: Record<string, string[]>;
  aliases?: Record<string, string>;
}

export interface ProviderTestResult {
  ok: boolean;
  latencyMs: number | null;
  message: string;
  models: string[];
  vision: boolean | null;
  tools: boolean | null;
}

export type LlmOptionKind = "anthropic" | "openai" | "preset" | "local";

export interface LlmOption {
  /** select value: "anthropic" | "openai" | "local" | "preset:<id>" */
  value: string;
  label: string;
  kind: LlmOptionKind;
  preset?: LlmPreset;
}

const PRESET_PREFIX = "preset:";

/** The picker's options: Claude first, then OpenAI, every OpenAI-compatible preset (local ones first), then the
 *  built-in engine. Providers the back end doesn't list for the llm slot are left out. */
export function buildLlmOptions(data: PresetsResponse | null | undefined): LlmOption[] {
  const slot = new Set(data?.slots?.llm ?? ["anthropic", "openai", "local"]);
  const out: LlmOption[] = [];
  if (slot.has("anthropic")) out.push({ value: "anthropic", label: "Anthropic Claude", kind: "anthropic" });
  if (slot.has("openai")) out.push({ value: "openai", label: "OpenAI (OPENAI_API_KEY)", kind: "openai" });
  if (slot.has("openai-compatible")) {
    const presets = [...(data?.presets ?? [])].filter((p) => p.id !== "openai");
    presets.sort((a, b) => Number(b.local) - Number(a.local));
    for (const p of presets) out.push({ value: PRESET_PREFIX + p.id, label: p.label, kind: "preset", preset: p });
  }
  if (slot.has("local")) out.push({ value: "local", label: "Built-in (offline, basic)", kind: "local" });
  return out;
}

export function findOption(options: LlmOption[], value: string): LlmOption | undefined {
  return options.find((o) => o.value === value);
}

/** Which option matches the saved slot, as /v1/providers reports it ({provider, preset?}). */
export function optionValueFor(
  current: { provider?: string; preset?: string | null } | null | undefined,
  options: LlmOption[],
  aliases: Record<string, string> = {},
): string {
  const fallback = options[0]?.value ?? "anthropic";
  if (!current?.provider) return fallback;
  const p = current.provider;
  if (p === "openai-compatible") {
    const preset = current.preset ?? "";
    if (preset === "openai" && findOption(options, "openai")) return "openai";
    if (preset && findOption(options, PRESET_PREFIX + preset)) return PRESET_PREFIX + preset;
    return findOption(options, PRESET_PREFIX + "custom") ? PRESET_PREFIX + "custom" : fallback;
  }
  const alias = aliases[p];
  if (alias && findOption(options, PRESET_PREFIX + alias)) return PRESET_PREFIX + alias;
  return findOption(options, p) ? p : fallback;
}

/** Show the base URL for every OpenAI-compatible preset (editable; custom needs one). */
export function showsBaseUrl(opt: LlmOption | undefined): boolean {
  return opt?.kind === "preset";
}

export function needsKey(opt: LlmOption | undefined): boolean {
  if (!opt) return false;
  if (opt.kind === "anthropic" || opt.kind === "openai") return true;
  if (opt.kind === "preset") return Boolean(opt.preset?.needs_key);
  return false;
}

export function defaultBaseUrl(opt: LlmOption | undefined): string {
  return opt?.kind === "preset" ? (opt.preset?.base_url ?? "") : "";
}

export function modelPlaceholder(opt: LlmOption | undefined): string {
  const hint = opt?.kind === "preset" ? opt.preset?.default_model_hint : opt?.kind === "anthropic" ? "claude-sonnet-5-5" : "";
  return hint ? `Model, e.g. ${hint}` : "Model (optional)";
}

/** Mirror of the back end's normalise_base_url: trim, drop trailing slash, localhost → 127.0.0.1. */
export function normaliseBaseUrl(url: string): string {
  let u = url.trim().replace(/\/+$/, "");
  u = u.replace(/^(https?:\/\/(?:[^@/]*@)?)localhost(?=[:/]|$)/i, "$1127.0.0.1");
  return u;
}

export function isValidBaseUrl(url: string): boolean {
  return /^https?:\/\/[^\s/]+/i.test(url.trim());
}

export interface ProviderFormState {
  key: string;
  model: string;
  baseUrl: string;
}

/** Body for PUT /v1/providers/llm. The base URL is sent only when it differs from the preset's own. */
export interface LlmProviderBody {
  provider: string;
  preset?: string;
  apiKey?: string;
  model?: string;
  baseUrl?: string;
}

export function toPutBody(opt: LlmOption, form: ProviderFormState): LlmProviderBody {
  const body: LlmProviderBody = { provider: opt.kind === "preset" ? "openai-compatible" : opt.kind };
  if (opt.kind === "preset") {
    body.preset = opt.preset!.id;
    const url = normaliseBaseUrl(form.baseUrl);
    if (url && url !== opt.preset!.base_url) body.baseUrl = url;
  }
  if (needsKey(opt) && form.key.trim()) body.apiKey = form.key.trim();
  if (form.model.trim()) body.model = form.model.trim();
  return body;
}

/** Body for POST /v1/providers/llm/test (same shape; the base URL is always sent for presets). */
export function toTestBody(opt: LlmOption, form: ProviderFormState): LlmProviderBody {
  const body = toPutBody(opt, form);
  if (opt.kind === "preset") {
    const url = normaliseBaseUrl(form.baseUrl) || opt.preset!.base_url;
    if (url) body.baseUrl = url;
  }
  return body;
}

/** Save is blocked only when a preset has no usable base URL. */
export function validationError(opt: LlmOption | undefined, form: ProviderFormState): string | null {
  if (!opt) return "Pick a provider.";
  if (opt.kind === "preset") {
    const url = form.baseUrl.trim() || opt.preset?.base_url || "";
    if (!url) return "Enter the server's base URL.";
    if (!isValidBaseUrl(url)) return "The base URL must start with http:// or https://";
  }
  return null;
}

function capWord(v: boolean | null | undefined, yes: string, no: string): string | null {
  return v === true ? yes : v === false ? no : null;
}

/** One line for the Test result. */
export function describeTestResult(r: ProviderTestResult): string {
  const parts = [r.message.trim()];
  if (r.ok) {
    const caps = [capWord(r.vision, "sees images", "text only"), capWord(r.tools, "can use tools", "no tool calls")].filter(Boolean);
    if (caps.length) parts.push(caps.join(", ") + ".");
    if (r.models.length) parts.push(`${r.models.length} model${r.models.length === 1 ? "" : "s"} available.`);
  }
  return parts.filter(Boolean).join(" ");
}

export function testTone(r: ProviderTestResult | null): "ok" | "error" | "idle" {
  return r ? (r.ok ? "ok" : "error") : "idle";
}

/** Models for the select: discovered ones plus the current value (free text is allowed), de-duplicated. */
export function modelChoices(discovered: string[], current: string): string[] {
  const out: string[] = [];
  const add = (m: string) => {
    const t = m.trim();
    if (t && !out.includes(t)) out.push(t);
  };
  add(current);
  discovered.forEach(add);
  return out;
}
