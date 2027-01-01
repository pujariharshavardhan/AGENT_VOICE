#!/usr/bin/env bash
# T1 conversational tier (§4.1): optimised for time-to-first-token, warm and pinned (never cold-started).
# Levers from §4.4: prefix caching (byte-stable system contract), FP8 KV cache (~2x concurrency),
# chunked prefill (tail-latency stability), INT4/AWQ weights (27B fits a 24 GB card).
set -euo pipefail
MODEL="${ARIA_MODEL_T1:-Qwen/Qwen3-27B-Instruct-AWQ}"
exec vllm serve "$MODEL" \
  --port "${PORT:-8001}" \
  --enable-prefix-caching \
  --enable-chunked-prefill \
  --kv-cache-dtype fp8 \
  --gpu-memory-utilization "${GPU_UTIL:-0.40}" \
  --max-model-len 16384 \
  --enable-auto-tool-choice --tool-call-parser hermes \
  --speculative-config '{"method": "ngram", "num_speculative_tokens": 4, "prompt_lookup_max": 4}'
