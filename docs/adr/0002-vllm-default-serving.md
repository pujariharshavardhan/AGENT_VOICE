# ADR 0002 — vLLM everywhere, behind an OpenAI-compatible provider

**Status:** accepted · **Source:** §4.3

The orchestrator speaks only the OpenAI-compatible chat API (`cognition/providers/openai_compat.py`). vLLM is the
default server for every tier; SGLang only if a very large MoE becomes the T2 workhorse; TensorRT-LLM only once
the model set freezes. A built-in local engine implements the same interface so development and CI never depend
on a GPU, and the portfolio degrades to it when the pool is unreachable.
