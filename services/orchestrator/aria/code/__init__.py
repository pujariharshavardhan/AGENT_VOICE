"""Coding capability (v1.4): canvas artifacts (versioned code/documents) and sandboxed code execution.

- `artifacts` — the artifact store (tables `artifacts`, `artifact_versions`) and the contract `Artifact` shape.
- `sandbox`   — runs Python / JavaScript in a separate, resource-limited process (see its docstring for limits).
- `events`    — turns a tool result's `data` into session events (`card`, `artifact`)."""
