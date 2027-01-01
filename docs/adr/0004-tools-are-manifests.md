# ADR 0004 — Tools are data: one manifest drives prompt, UI and policy

**Status:** accepted · **Source:** §5.1 P4, §5.4

Each capability is `skills/<name>.yaml`: schema, risk tier, scopes, idempotency, compensation, redaction,
latency/cost hints. The model's tool schemas (per-turn scoped), the Skills screen and the policy gate are all
generated from it. Adding a skill never edits the agent.
