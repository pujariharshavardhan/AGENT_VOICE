import { describe, expect, it } from "vitest";
import {
  buildLlmOptions,
  describeTestResult,
  findOption,
  modelChoices,
  needsKey,
  normaliseBaseUrl,
  optionValueFor,
  showsBaseUrl,
  testTone,
  toPutBody,
  toTestBody,
  validationError,
  type LlmPreset,
  type PresetsResponse,
} from "./providerPresets";

const P = (id: string, local: boolean, base: string, needs_key = !local): LlmPreset => ({
  id,
  label: id,
  base_url: base,
  local,
  needs_key,
  default_model_hint: id === "ollama" ? "llama3.2" : "",
  budget: 8000,
});

const DATA: PresetsResponse = {
  presets: [
    P("groq", false, "https://api.groq.com/openai/v1"),
    P("ollama", true, "http://127.0.0.1:11434/v1"),
    P("lmstudio", true, "http://127.0.0.1:1234/v1"),
    P("openai", false, "https://api.openai.com/v1"),
    P("custom", false, "", true),
  ],
  slots: { llm: ["anthropic", "local", "openai", "openai-compatible"] },
  aliases: { ollama: "ollama", vllm: "vllm" },
};
const form = (o: Partial<{ key: string; model: string; baseUrl: string }> = {}) => ({ key: "", model: "", baseUrl: "", ...o });

describe("buildLlmOptions", () => {
  it("is data-driven: claude, openai, local presets first, hosted, built-in", () => {
    const v = buildLlmOptions(DATA).map((o) => o.value);
    expect(v).toEqual(["anthropic", "openai", "preset:ollama", "preset:lmstudio", "preset:groq", "preset:custom", "local"]);
  });
  it("drops providers the back end doesn't accept", () => {
    const v = buildLlmOptions({ ...DATA, slots: { llm: ["anthropic", "local"] } }).map((o) => o.value);
    expect(v).toEqual(["anthropic", "local"]);
  });
  it("survives a missing response", () => {
    expect(buildLlmOptions(null).map((o) => o.value)).toEqual(["anthropic", "openai", "local"]);
  });
});

describe("field visibility", () => {
  const opts = buildLlmOptions(DATA);
  it("shows the base URL for every openai-compatible preset", () => {
    for (const o of opts) expect(showsBaseUrl(o)).toBe(o.kind === "preset");
  });
  it("asks for a key only when needed", () => {
    expect(needsKey(findOption(opts, "preset:ollama"))).toBe(false);
    expect(needsKey(findOption(opts, "preset:groq"))).toBe(true);
    expect(needsKey(findOption(opts, "anthropic"))).toBe(true);
    expect(needsKey(findOption(opts, "local"))).toBe(false);
  });
});

describe("optionValueFor", () => {
  const opts = buildLlmOptions(DATA);
  it("maps the saved slot back to an option", () => {
    expect(optionValueFor({ provider: "openai-compatible", preset: "ollama" }, opts)).toBe("preset:ollama");
    expect(optionValueFor({ provider: "openai-compatible", preset: "openai" }, opts)).toBe("openai");
    expect(optionValueFor({ provider: "openai-compatible", preset: null }, opts)).toBe("preset:custom");
    expect(optionValueFor({ provider: "anthropic" }, opts)).toBe("anthropic");
    expect(optionValueFor({ provider: "ollama" }, opts, DATA.aliases)).toBe("preset:ollama");
    expect(optionValueFor(undefined, opts)).toBe("anthropic");
  });
});

describe("request bodies", () => {
  const opts = buildLlmOptions(DATA);
  it("sends preset + openai-compatible, omitting the default base URL", () => {
    const o = findOption(opts, "preset:ollama")!;
    expect(toPutBody(o, form({ baseUrl: "http://127.0.0.1:11434/v1", model: "qwen2.5", key: "ignored" }))).toEqual({
      provider: "openai-compatible",
      preset: "ollama",
      model: "qwen2.5",
    });
    expect(toPutBody(o, form({ baseUrl: "http://localhost:11500/v1/" })).baseUrl).toBe("http://127.0.0.1:11500/v1");
  });
  it("includes the key for hosted presets and the base URL for tests", () => {
    const g = findOption(opts, "preset:groq")!;
    expect(toPutBody(g, form({ key: " gsk_x " })).apiKey).toBe("gsk_x");
    expect(toTestBody(g, form()).baseUrl).toBe("https://api.groq.com/openai/v1");
    expect(toPutBody(findOption(opts, "anthropic")!, form())).toEqual({ provider: "anthropic" });
  });
  it("validates custom servers need a URL", () => {
    const c = findOption(opts, "preset:custom")!;
    expect(validationError(c, form())).toMatch(/base URL/);
    expect(validationError(c, form({ baseUrl: "ftp://x" }))).toMatch(/http/);
    expect(validationError(c, form({ baseUrl: "http://10.0.0.5:8000/v1" }))).toBeNull();
    expect(validationError(findOption(opts, "anthropic"), form())).toBeNull();
  });
});

describe("helpers", () => {
  it("normalises localhost", () => {
    expect(normaliseBaseUrl(" http://localhost:1234/v1/ ")).toBe("http://127.0.0.1:1234/v1");
    expect(normaliseBaseUrl("http://localhost.example.com/v1")).toBe("http://localhost.example.com/v1");
  });
  it("describes test results and picks a tone", () => {
    const ok = { ok: true, latencyMs: 40, message: "Connected to llama3.2 in 40 ms.", models: ["a", "b"], vision: false, tools: true };
    expect(describeTestResult(ok)).toBe("Connected to llama3.2 in 40 ms. text only, can use tools. 2 models available.");
    expect(testTone(ok)).toBe("ok");
    const bad = { ...ok, ok: false, message: "Can't reach it." };
    expect(describeTestResult(bad)).toBe("Can't reach it.");
    expect(testTone(bad)).toBe("error");
    expect(testTone(null)).toBe("idle");
  });
  it("merges model choices with the typed value", () => {
    expect(modelChoices(["a", "b", "a"], "custom-x")).toEqual(["custom-x", "a", "b"]);
    expect(modelChoices([], " ")).toEqual([]);
  });
});
