# Inference serving (Blueprint §4.3–4.4)

vLLM is the default server across all tiers. ARIA talks to it through the OpenAI-compatible API, so swapping
a model is a config change plus an eval run (`python eval/run_eval.py`), never a code change.

| Tier | Script | Default model (Nov 2026 snapshot) | Notes |
|---|---|---|---|
| T1 conversational | `serve-t1.sh` | Qwen3.x-27B class, INT4/AWQ | warm + pinned; prefix cache; FP8 KV |
| T2 reasoning | `serve-t2.sh` | gpt-oss-120b class MoE | queued; acknowledge-then-answer covers its latency |
| T3 deep | — | 280B+ MoE | off the voice path only; batch/overnight |

Point the orchestrator at it:

```
ARIA_LLM_PROVIDER=openai
ARIA_LLM_BASE_URL=http://<gpu-host>:8001/v1
ARIA_MODEL_T1=<served model name>
```

On a laptop without a GPU, `ollama serve` + `ARIA_LLM_BASE_URL=http://localhost:11434/v1` uses the same code path.
If the endpoint is unreachable the orchestrator degrades to the built-in local engine and tells the user (§2.4).

Weights are pulled once per node into `/srv/models` and mounted read-only; pods never download at start.
Have counsel review each checkpoint's licence and record it in the model registry before production (§4.2).
