/** Settings → Your AI key → Thinking (LLM): a data-driven provider picker.
 *  Options come from GET /v1/providers/presets (Claude, OpenAI, every OpenAI-compatible preset such as Ollama,
 *  LM Studio, Groq…, and the built-in engine). "Test" calls POST /v1/providers/llm/test, which lists the server's
 *  models and reports reachability plus vision / tool support. Keys are sent to the local core only, never kept
 *  in the page after saving, and never shown back (only the core's 4-character hint). */
import { useEffect, useId, useMemo, useState } from "react";
import { KeyRound, PlugZap } from "lucide-react";
import { API_BASE, ApiError, api } from "../../lib/api";
import {
  buildLlmOptions,
  defaultBaseUrl,
  describeTestResult,
  findOption,
  modelChoices,
  modelPlaceholder,
  needsKey,
  optionValueFor,
  showsBaseUrl,
  testTone,
  toPutBody,
  toTestBody,
  validationError,
  type PresetsResponse,
  type ProviderTestResult,
} from "../../lib/providerPresets";
import { setUi, useUi } from "../../store/ui";
import { cx } from "../ui";
import { SaveHint, inputCls } from "./kit";

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(API_BASE + path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "Cannot reach AYRA core");
  }
  const text = await res.text();
  let data: unknown = undefined;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? String((data as { detail: unknown }).detail) : res.statusText;
    throw new ApiError(res.status, `${res.status} ${detail}`, data);
  }
  return data as T;
}

type LlmSlotStatus = { provider?: string; preset?: string | null; model?: string; baseUrl?: string; base_url?: string; configured?: boolean; keyHint?: string | null };

export function LlmProviderCard() {
  const providers = useUi((s) => s.providers);
  const cur = providers?.llm as LlmSlotStatus | undefined;
  const ids = useId();
  const [presets, setPresets] = useState<PresetsResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const options = useMemo(() => buildLlmOptions(presets), [presets]);
  const [choice, setChoice] = useState<string>("");
  const [key, setKey] = useState("");
  const [model, setModel] = useState(cur?.model ?? "");
  const [baseUrl, setBaseUrl] = useState("");
  const [state, setState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [msg, setMsg] = useState<string | null>(null);
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<ProviderTestResult | null>(null);

  useEffect(() => {
    let alive = true;
    call<PresetsResponse>("GET", "/v1/providers/presets")
      .then((d) => alive && setPresets(d))
      .catch((e: Error) => alive && setLoadError(e.message));
    return () => {
      alive = false;
    };
  }, []);

  // pick the saved option once the list is known (and whenever the saved provider changes)
  useEffect(() => {
    if (!options.length) return;
    const v = optionValueFor(cur, options, presets?.aliases ?? {});
    setChoice(v);
    const opt = findOption(options, v);
    const saved = cur?.baseUrl ?? cur?.base_url ?? "";
    setBaseUrl(showsBaseUrl(opt) ? saved || defaultBaseUrl(opt) : "");
  }, [options, cur?.provider, cur?.preset]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (cur?.model) setModel(cur.model);
  }, [cur?.model]);

  const opt = findOption(options, choice);
  const form = { key, model, baseUrl };
  const invalid = validationError(opt, form);
  const tone = testTone(result);
  const models = modelChoices(result?.models ?? [], model);

  function pick(v: string) {
    setChoice(v);
    setResult(null);
    setMsg(null);
    const o = findOption(options, v);
    setBaseUrl(defaultBaseUrl(o));
    if (v !== optionValueFor(cur, options, presets?.aliases ?? {})) setModel("");
    else setModel(cur?.model ?? "");
  }

  async function save() {
    if (!opt || invalid) return;
    setState("saving");
    setMsg(null);
    try {
      await api.putProvider("llm", toPutBody(opt, form));
      setKey(""); // never keep a key in the page
      setState("saved");
      const p = await api.providers().catch(() => null);
      if (p) setUi({ providers: p });
    } catch (e) {
      setState("error");
      setMsg((e as Error).message);
    }
    setTimeout(() => setState("idle"), 2500);
  }

  async function test() {
    if (!opt || invalid) return;
    setTesting(true);
    setResult(null);
    try {
      const r = await call<ProviderTestResult>("POST", "/v1/providers/llm/test", toTestBody(opt, form));
      setResult(r);
      if (r.ok && !model.trim() && r.models.length) {
        const hint = opt.kind === "preset" ? opt.preset?.default_model_hint : opt.kind === "openai" ? "gpt-4o-mini" : "";
        setModel(hint && r.models.includes(hint) ? hint : r.models[0]!);
      }
    } catch (e) {
      setResult({ ok: false, latencyMs: null, message: (e as Error).message, models: [], vision: null, tools: null });
    } finally {
      setTesting(false);
    }
  }

  return (
    <div className="border-b border-line px-5 py-5 last:border-0">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <p className="text-[14px] font-semibold text-ink">Thinking (LLM)</p>
        <span className={cx("inline-flex items-center gap-1.5 text-[12px]", cur?.configured ? "text-accent-alt" : "text-muted")}>
          <span aria-hidden className={cx("h-2 w-2 rounded-full", cur?.configured ? "bg-accent-alt" : "bg-dim")} />
          {cur
            ? cur.configured
              ? `Connected · ${cur.preset ?? cur.provider}${cur.keyHint ? ` · ${cur.keyHint}` : ""}`
              : "Not configured"
            : "Status unavailable"}
        </span>
      </div>
      <p className="mb-3 text-[13px] text-muted">
        Answers, reasoning and tool use. Local servers (Ollama, LM Studio, llama.cpp, vLLM, Jan) keep everything on this computer.
      </p>
      {loadError && <p className="mb-2 text-[12px] text-danger">Couldn’t load the provider list: {loadError}</p>}
      <div className="grid gap-2 sm:grid-cols-2">
        <select aria-label="Thinking (LLM) provider" value={choice} onChange={(e) => pick(e.target.value)} className={cx(inputCls, "sm:w-full")} disabled={!options.length}>
          {options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
        {needsKey(opt) && (
          <input
            type="password"
            aria-label="Thinking (LLM) API key"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder={cur?.keyHint ? `Replace key (${cur.keyHint})` : "API key"}
            autoComplete="off"
            spellCheck={false}
            className={cx(inputCls, "font-mono sm:w-full")}
          />
        )}
        {showsBaseUrl(opt) && (
          <input
            aria-label="Thinking (LLM) base URL"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder={defaultBaseUrl(opt) || "Base URL, e.g. http://127.0.0.1:8080/v1"}
            spellCheck={false}
            className={cx(inputCls, "font-mono sm:w-full")}
          />
        )}
        {opt?.kind !== "local" && (
          <>
            <input
              aria-label="Thinking (LLM) model"
              list={`${ids}-models`}
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder={modelPlaceholder(opt)}
              spellCheck={false}
              className={cx(inputCls, "sm:w-full")}
            />
            <datalist id={`${ids}-models`}>
              {models.map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
          </>
        )}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => void save()}
          disabled={state === "saving" || !opt || Boolean(invalid)}
          className="inline-flex h-9 items-center gap-1.5 rounded-[10px] bg-ink px-4 text-[13px] font-semibold text-bg disabled:opacity-50"
        >
          <KeyRound size={14} aria-hidden /> Save
        </button>
        <button
          type="button"
          onClick={() => void test()}
          disabled={testing || !opt || Boolean(invalid)}
          className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-line px-4 text-[13px] text-ink hover:border-focus disabled:opacity-50"
        >
          <PlugZap size={14} aria-hidden /> {testing ? "Testing…" : "Test"}
        </button>
        <SaveHint state={state} />
        {msg && <span className="text-[12px] text-danger">{msg}</span>}
        {invalid && opt && <span className="text-[12px] text-muted">{invalid}</span>}
      </div>
      {result && (
        <p role="status" className={cx("mt-2 text-[12px]", tone === "ok" ? "text-accent-alt" : "text-danger")}>
          {describeTestResult(result)}
        </p>
      )}
    </div>
  );
}
