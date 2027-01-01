#!/usr/bin/env bash
# T2 reasoning tier: 120B-class MoE, low active parameters. Shared, queued; never blocks the T1 voice path.
set -euo pipefail
MODEL="${ARIA_MODEL_T2:-openai/gpt-oss-120b}"
exec vllm serve "$MODEL" --port "${PORT:-8002}" --enable-prefix-caching \
  --gpu-memory-utilization "${GPU_UTIL:-0.85}" --max-model-len 32768 \
  --enable-auto-tool-choice --tool-call-parser openai
