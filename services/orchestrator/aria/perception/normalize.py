"""Deterministic text normalisation before synthesis (§3.5): dates, currency, units, acronyms, IDs and code are
where TTS embarrasses itself. A pre-processor is cheaper than a better model. Also: clause-boundary chunking so
the first 6–10 words start playing while the model is still generating.

The acronym list is owned by the pronunciation lexicon (perception/lexicon.py); `tts.prepare` lets the lexicon
apply it (once, together with the user's own entries) and calls this module with `acronyms=False`."""
from __future__ import annotations

import re

from .lexicon import ACRONYMS

ONES = "zero one two three four five six seven eight nine".split()
SPELL_ACRONYMS: dict[str, str] = {**ACRONYMS, "AYRA": "Eye-ra"}
UNITS = {"ms": "milliseconds", "GB": "gigabytes", "MB": "megabytes", "kW": "kilowatts", "km": "kilometres"}
CLAUSE = re.compile(r"(?<=[,.;:!?])\s+")


def normalize_for_speech(text: str, *, acronyms: bool = True) -> str:
    """English-oriented clean-up. `acronyms=False` leaves acronyms to the lexicon."""
    t = text
    t = re.sub(r"₹\s?([\d,]+(?:\.\d+)?)", lambda m: f"{m.group(1)} rupees", t)
    t = re.sub(r"\$\s?([\d,]+(?:\.\d+)?)", lambda m: f"{m.group(1)} dollars", t)
    t = re.sub(r"(\d+(?:\.\d+)?)\s?%", r"\1 percent", t)
    t = re.sub(r"(\d)\s?km/h\b", r"\1 kilometres per hour", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)\s?(ms|GB|MB|kW|km)\b", lambda m: f"{m.group(1)} {UNITS[m.group(2)]}", t)
    t = re.sub(r"\b([A-Z]{2,8})-(\d{2,6})\b",       # ticket keys: PAY-1042 → "PAY 1 0 4 2"
               lambda m: f"{m.group(1)} " + " ".join(ONES[int(d)] for d in m.group(2)), t)
    if acronyms:
        for k, v in SPELL_ACRONYMS.items():
            t = re.sub(rf"\b{re.escape(k)}\b", v, t)
    t = re.sub(r"`([^`]+)`", r"\1", t)
    t = re.sub(r"https?://\S+", "a link on screen", t)
    t = re.sub(r"[*_#>]+", "", t)
    return re.sub(r"\s+", " ", t).strip()


def normalize_light(text: str) -> str:
    """Script-neutral clean-up for text in a non-Latin script (Hindi, Tamil …): drop code ticks, markdown marks and
    links, collapse spacing. The English-only rules (rupees / percent / units / ticket keys) are skipped."""
    t = re.sub(r"`([^`]+)`", r"\1", text)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"[*_#>]+", "", t)
    return re.sub(r"\s+", " ", t).strip()


def clause_chunks(text: str, first_min_words: int = 4) -> list[str]:
    """Split on clause boundaries; merge a too-short first clause so the opener sounds natural."""
    parts = [p for p in CLAUSE.split(text.strip()) if p]
    if len(parts) > 1 and len(parts[0].split()) < first_min_words:
        parts = [parts[0] + " " + parts[1], *parts[2:]]
    return parts
