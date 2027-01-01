"""Pronunciation lexicon: respellings applied to text just before any voice reads it (Piper, Gemini, ElevenLabs,
OpenAI, the speech gateway — they all go through `tts.prepare`, which calls `apply` exactly once).

Three layers, later layers win for the same word:
  1. built-in   names and acronyms the voices get wrong (house list, below)
  2. user       the user's own entries, kept in data/lexicon.json ("pronounce Koramangala as Kora-mung-ala")
  3. per-voice  overrides that only apply to one voice id (some voices already say a word right)

Matching is whole-word and case-insensitive, longest entry first, so "Wi-Fi 6" style multi-word keys beat their
parts. Short all-capital built-in acronyms ("AI", "ETA", "UI") are the one exception: they match only in capitals,
otherwise ordinary words ("ai" in Hinglish, "eta") would be spelled out letter by letter.

The compiled pattern is cached per voice and rebuilt when data/lexicon.json changes on disk (mtime/size), so edits
made by hand, by the Settings screen or by voice take effect on the next sentence without a restart.

File format:
  {"entries": {"Koramangala": "Kora-mung-ala"},
   "voices":  {"gemini:Aoede": {"Bengaluru": "Bengaluru"}}}"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

from ..config import SERVICE_ROOT

log = logging.getLogger("aria.lexicon")

LEXICON_PATH: Path = SERVICE_ROOT / "data" / "lexicon.json"
MAX_WORD = 60
MAX_SAY = 120
MAX_ENTRIES = 1000

# Acronyms spelled letter by letter (also used by normalize.py).
ACRONYMS: dict[str, str] = {
    "SLA": "S L A", "API": "A P I", "MSA": "M S A", "CDN": "C D N", "GPU": "G P U", "ETA": "E T A",
    "UI": "U I", "MCP": "M C P", "LLM": "L L M", "AI": "A I", "URL": "U R L", "vLLM": "V L L M",
    "P1": "P one", "P2": "P two", "Q1": "Q one", "Q2": "Q two", "Q3": "Q three", "Q4": "Q four",
    "INR": "rupees", "DDoS": "D-dos",
}
# Names and words the voices mispronounce.
NAMES: dict[str, str] = {
    "AYRA": "Eye-ra", "Aria": "Ahria", "Simax": "Sigh max", "Indiranagar": "Indira nagar",
    "Bengaluru": "Bengalooru", "Modi": "Modee", "ISRO": "Isro", "km/h": "kilometres per hour",
}
BUILTIN: dict[str, str] = {**NAMES, **ACRONYMS}

_lock = threading.RLock()
_cache: dict[str | None, tuple[tuple[Any, ...], re.Pattern[str] | None, dict[str, str], set[str]]] = {}


class LexiconError(ValueError):
    pass


# ----------------------------------------------------------------------------------------------- storage
def _path() -> Path:
    return Path(LEXICON_PATH)


def _stamp() -> tuple[Any, ...]:
    p = _path()
    try:
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(p), None, None)


def load() -> dict[str, Any]:
    """The user file as {"entries": {...}, "voices": {voice: {...}}}; empty layers when missing or unreadable."""
    p = _path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"entries": {}, "voices": {}}
    except (OSError, ValueError) as e:
        log.warning("lexicon file unreadable (%s): using built-ins only", type(e).__name__)
        return {"entries": {}, "voices": {}}
    if not isinstance(raw, dict):
        return {"entries": {}, "voices": {}}
    entries = raw.get("entries") if isinstance(raw.get("entries"), dict) else {}
    voices = raw.get("voices") if isinstance(raw.get("voices"), dict) else {}
    clean_e = {str(k): str(v) for k, v in entries.items() if str(k).strip() and isinstance(v, (str, int, float))}
    clean_v = {str(vid): {str(k): str(v) for k, v in m.items() if str(k).strip()}
               for vid, m in voices.items() if isinstance(m, dict)}
    return {"entries": clean_e, "voices": clean_v}


def _save(data: dict[str, Any]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".lexicon-", suffix=".json", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, p)                      # atomic: a reader never sees half a file
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    invalidate()


def invalidate() -> None:
    with _lock:
        _cache.clear()


# --------------------------------------------------------------------------------------------- editing
def clean_word(word: str) -> str:
    w = " ".join(str(word or "").split())
    if not w:
        raise LexiconError("say which word to change")
    if len(w) > MAX_WORD:
        raise LexiconError(f"that word is too long (max {MAX_WORD} characters)")
    if not re.search(r"\w", w):
        raise LexiconError("a pronunciation needs a word with letters in it")
    return w


def clean_say(say_as: str) -> str:
    s = " ".join(str(say_as or "").split())
    if not s:
        raise LexiconError("say how the word should be pronounced")
    if len(s) > MAX_SAY:
        raise LexiconError(f"that pronunciation is too long (max {MAX_SAY} characters)")
    return s


def _find_key(layer: dict[str, str], word: str) -> str | None:
    low = word.casefold()
    return next((k for k in layer if k.casefold() == low), None)


def get_entry(word: str, voice: str | None = None) -> str | None:
    data = load()
    layer = data["voices"].get(voice, {}) if voice else data["entries"]
    k = _find_key(layer, word)
    return layer[k] if k else None


def set_entry(word: str, say_as: str, voice: str | None = None) -> dict[str, Any]:
    """Add or replace one entry (case-insensitively the same word replaces the old spelling). Returns
    {word, sayAs, voice, previous}."""
    w, s = clean_word(word), clean_say(say_as)
    with _lock:
        data = load()
        layer = data["voices"].setdefault(voice, {}) if voice else data["entries"]
        old = _find_key(layer, w)
        previous = layer.pop(old) if old else None
        if previous is None and len(layer) >= MAX_ENTRIES:
            raise LexiconError(f"the pronunciation list is full ({MAX_ENTRIES} words)")
        layer[w] = s
        _save(data)
    return {"word": w, "sayAs": s, "voice": voice, "previous": previous}


def delete_entry(word: str, voice: str | None = None) -> str | None:
    """Remove a user entry; returns the spelling it had (None when there was nothing to remove)."""
    w = clean_word(word)
    with _lock:
        data = load()
        layer = data["voices"].get(voice, {}) if voice else data["entries"]
        k = _find_key(layer, w)
        if not k:
            return None
        previous = layer.pop(k)
        if voice and not layer:
            data["voices"].pop(voice, None)
        _save(data)
    return previous


def list_entries() -> list[dict[str, Any]]:
    data = load()
    out = [{"word": k, "sayAs": v, "voice": None} for k, v in sorted(data["entries"].items(), key=lambda x: x[0].lower())]
    for vid in sorted(data["voices"]):
        out += [{"word": k, "sayAs": v, "voice": vid}
                for k, v in sorted(data["voices"][vid].items(), key=lambda x: x[0].lower())]
    return out


def builtin_entries() -> list[dict[str, str]]:
    return [{"word": k, "sayAs": v} for k, v in sorted(BUILTIN.items(), key=lambda x: x[0].lower())]


# ------------------------------------------------------------------------------------------- applying
def _is_strict_acronym(key: str) -> bool:
    return key in ACRONYMS and len(key) <= 5 and key.upper() == key


def merged(voice: str | None = None) -> dict[str, str]:
    """built-in < user < per-voice, merged case-insensitively (a later layer replaces an earlier spelling)."""
    data = load()
    out: dict[str, tuple[str, str]] = {}      # casefolded key → (original key, replacement)
    strict: dict[str, tuple[str, str]] = {}   # case-sensitive built-in acronyms
    for k, v in BUILTIN.items():
        (strict if _is_strict_acronym(k) else out)[k if _is_strict_acronym(k) else k.casefold()] = (k, v)
    layers = [data["entries"]]
    if voice:
        vl = data["voices"].get(voice)
        if vl is None:
            vl = next((m for vid, m in data["voices"].items() if vid.casefold() == voice.casefold()), {})
        layers.append(vl)
    for layer in layers:
        for k, v in layer.items():
            out[k.casefold()] = (k, v)
            strict.pop(k.upper(), None)       # a user entry for "AI" overrides the built-in spelling
    res = {k: v for k, v in strict.values()}
    res.update({k: v for k, v in out.values()})
    return res


def _compiled(voice: str | None) -> tuple[re.Pattern[str] | None, dict[str, str], set[str]]:
    stamp = _stamp()
    with _lock:
        hit = _cache.get(voice)
        if hit and hit[0] == stamp:
            return hit[1], hit[2], hit[3]
        table = merged(voice)
        strict = {k for k in table if _is_strict_acronym(k) and table[k] == ACRONYMS.get(k)}
        lookup = {k.casefold(): v for k, v in table.items() if k not in strict}
        lookup.update({k: table[k] for k in strict})
        alts = []
        for k in sorted(table, key=lambda x: (-len(x), x)):
            body = re.escape(k)
            alts.append(body if k in strict else f"(?i:{body})")
        rx = re.compile(r"(?<!\w)(?:" + "|".join(alts) + r")(?!\w)") if alts else None
        _cache[voice] = (stamp, rx, lookup, strict)
        return rx, lookup, strict


def apply(text: str, voice: str | None = None) -> str:
    """Replace every whole-word occurrence of a lexicon word with its spoken form (one pass, longest first)."""
    if not text:
        return text
    rx, lookup, strict = _compiled(voice)
    if rx is None:
        return text

    def rep(m: re.Match[str]) -> str:
        w = m.group(0)
        if w in strict:
            return lookup[w]
        return lookup.get(w.casefold(), w)

    return rx.sub(rep, text)


__all__ = ["apply", "merged", "set_entry", "delete_entry", "get_entry", "list_entries", "builtin_entries", "load",
           "invalidate", "LexiconError", "ACRONYMS", "BUILTIN", "LEXICON_PATH"]
