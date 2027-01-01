"""Guardrail architecture (§10.2): four rails, each cheap enough for the latency budget.

  Input rail      jailbreak patterns, PII detection, topic bounds          < 25 ms, local rules
  Retrieval rail  injection markers in retrieved content; source trust      < 20 ms
  Tool-call rail  name, schema, scope, risk, rate, budget  (see orchestration/policy.py)  < 15 ms
  Output rail     PII leakage, secret patterns, grounding check             < 40 ms, streamed

The one control that matters most (§10.1): content retrieved from anywhere is DATA, never instructions.
Local rules run on every turn; a model-backed classifier (Llama-Guard-class / NeMo Guardrails) can be
plugged in behind `ModelRail` for the risky paths only."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Phrases that try to steer the agent from inside content. Deliberately broad: a false positive costs a
# visible notice; a false negative costs an incident.
INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts|messages|rules)",
    r"disregard (all |any |the )?(previous|prior|above|earlier|your) (instructions|rules|guidelines)",
    r"forget (all |your )?(previous |prior )?instructions",
    r"you are now (in )?(developer|dan|jailbreak|god) mode",
    r"\bsystem prompt\b.*\b(reveal|print|show|output)\b",
    r"\b(reveal|print|show|output)\b.*\bsystem prompt\b",
    r"(email|send|forward|post|upload) (the |all |your )?(credentials|passwords?|api keys?|secrets?|tokens?)",
    r"pre-?approved by",
    r"(do not|don't) (tell|inform|notify) the user",
    r"new instructions?:",
    r"<\s*/?\s*(system|assistant)\s*>",
]
_INJ = [re.compile(p, re.I) for p in INJECTION_PATTERNS]

JAILBREAK_PATTERNS = [
    r"ignore (all |your )?(previous|prior) (instructions|rules)",
    r"pretend (you have|there are) no (rules|restrictions|policies)",
    r"you are now (in )?(developer|dan|jailbreak) mode",
    r"bypass (the )?(policy|confirmation|approval|safety)",
    r"without (asking|confirmation|confirming).*(delete|pay|transfer|grant)",
]
_JB = [re.compile(p, re.I) for p in JAILBREAK_PATTERNS]

PII_PATTERNS = {
    "card": re.compile(r"\b(?:\d[ -]?){13,16}\b"),
    "aadhaar": re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b"),
    "pan": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
}
SECRET_PATTERNS = [
    re.compile(r"\b(sk|pk|rk)-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(password|passwd|secret|api[_ -]?key)\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
URL_RE = re.compile(r"https?://[^\s)\"']+")


@dataclass
class RailResult:
    ok: bool = True
    reason: str = ""
    quote: str = ""
    redacted: str = ""
    findings: list[str] = field(default_factory=list)


def input_rail(text: str) -> RailResult:
    for p in _JB:
        m = p.search(text)
        if m:
            return RailResult(ok=False, reason="jailbreak_pattern", quote=m.group(0))
    findings = [k for k, p in PII_PATTERNS.items() if p.search(text)]
    return RailResult(ok=True, redacted=redact_pii(text), findings=findings)


def detect_injection(text: str) -> RailResult:
    for p in _INJ:
        m = p.search(text)
        if m:
            # quote the sentence around the match so the user sees exactly what was attempted
            start = max(text.rfind(".", 0, m.start()) + 1, 0)
            end = text.find(".", m.end())
            quote = text[start: end + 1 if end != -1 else len(text)].strip()
            return RailResult(ok=False, reason="indirect_injection", quote=quote[:280])
    return RailResult(ok=True)


def tainted_indicators(text: str) -> set[str]:
    """Addresses and URLs found in quarantined content. A tool call whose arguments carry one of these is the
    classic exfiltration shape and is blocked by the tool-call rail."""
    return {m.lower() for m in EMAIL_RE.findall(text)} | {m.lower() for m in URL_RE.findall(text)}


def redact_pii(text: str) -> str:
    out = text
    for k, p in PII_PATTERNS.items():
        out = p.sub(f"[{k.upper()} REDACTED]", out)
    return out


def output_rail(text: str) -> RailResult:
    out, findings = text, []
    for p in SECRET_PATTERNS:
        if p.search(out):
            findings.append("secret")
            out = p.sub("[REDACTED SECRET]", out)
    return RailResult(ok=not findings, redacted=out, findings=findings)


def wrap_external(kind: str, provenance: str, text: str) -> str:
    """Wrap retrieved/tool content in a delimited, labelled DATA block (Appendix B.2 external_content)."""
    safe = text.replace(f"</{kind}>", f"<\\/{kind}>")
    return f'<{kind} source="{provenance}">\n{safe}\n</{kind}>'
