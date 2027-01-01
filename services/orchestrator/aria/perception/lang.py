"""Which language a piece of text is written in, judged from its script, so a reply in Hindi (or Tamil, Bengali …) is
spoken by a voice that can read it.

Script → language is a deliberate simplification: Devanagari is read as Hindi (Marathi shares the script; a caller
that knows better passes an explicit language), every other Indic block maps to its main language. The guess is
only made when one script clearly dominates the letters; mixed or letter-less text gives no language (None) and the
caller keeps its default."""
from __future__ import annotations

# (first code point, last code point, language) — the Unicode blocks of the Indian scripts we can speak.
BLOCKS: list[tuple[int, int, str]] = [
    (0x0900, 0x097F, "hi"),   # Devanagari (Hindi, Marathi, Nepali …)
    (0x0980, 0x09FF, "bn"),   # Bengali
    (0x0A00, 0x0A7F, "pa"),   # Gurmukhi
    (0x0A80, 0x0AFF, "gu"),   # Gujarati
    (0x0B80, 0x0BFF, "ta"),   # Tamil
    (0x0C00, 0x0C7F, "te"),   # Telugu
    (0x0C80, 0x0CFF, "kn"),   # Kannada
    (0x0D00, 0x0D7F, "ml"),   # Malayalam
    (0xA8E0, 0xA8FF, "hi"),   # Devanagari Extended
]
SCRIPT_NAMES = {"hi": "Devanagari", "bn": "Bengali", "pa": "Gurmukhi", "gu": "Gujarati", "ta": "Tamil",
                "te": "Telugu", "kn": "Kannada", "ml": "Malayalam", "en": "Latin"}
# BCP-47 tags used by speech engines (Gemini languageCode, browser voices) for each base language.
LOCALE = {"hi": "hi-IN", "bn": "bn-IN", "pa": "pa-IN", "gu": "gu-IN", "ta": "ta-IN", "te": "te-IN", "kn": "kn-IN",
          "ml": "ml-IN", "mr": "mr-IN", "en": "en-IN"}

MIN_LETTERS = 2          # fewer letters than this: no opinion
DOMINANCE = 0.6          # the top script must hold this share of all letters


def _script_of(ch: str) -> str | None:
    cp = ord(ch)
    if cp < 0x0250:
        return "en" if ch.isalpha() else None
    for lo, hi, lang in BLOCKS:
        if lo <= cp <= hi:
            # combining signs (matras, viramas) count with their script; digits and danda punctuation do not
            return lang if (ch.isalpha() or not ch.isdigit()) and cp not in (0x0964, 0x0965) else None
    return None


def script_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ch in text or "":
        s = _script_of(ch)
        if s:
            counts[s] = counts.get(s, 0) + 1
    return counts


def detect_script(text: str) -> str | None:
    """Base language of the dominant script ('hi', 'ta', …, or 'en' for Latin), or None when ambiguous: too few
    letters, or no script holding at least 60% of them."""
    counts = script_counts(text)
    total = sum(counts.values())
    if total < MIN_LETTERS:
        return None
    lang, n = max(counts.items(), key=lambda kv: kv[1])
    if n / total < DOMINANCE:
        return None
    return lang


def base(lang: str | None) -> str | None:
    """'hi-IN' / 'hi_IN' / 'HI' → 'hi'; '', None and 'auto' → None."""
    if not lang:
        return None
    b = lang.strip().replace("_", "-").split("-")[0].lower()
    return None if not b or b == "auto" else b


def is_english(lang: str | None) -> bool:
    return base(lang) in (None, "en")


def is_non_latin(text: str) -> bool:
    """True when the text is clearly written in an Indic script (English-only normalisation must be skipped)."""
    d = detect_script(text)
    return d is not None and d != "en"


def locale(lang: str | None) -> str | None:
    """A BCP-47 tag for a language: keeps a full tag ('mr-IN') as given, expands a bare base ('hi' → 'hi-IN')."""
    if not lang or base(lang) is None:
        return None
    tag = lang.strip().replace("_", "-")
    if "-" in tag:
        a, b = tag.split("-", 1)
        return f"{a.lower()}-{b.upper()}"
    return LOCALE.get(tag.lower(), tag.lower())


def speech_lang(text: str, requested: str | None = None) -> str | None:
    """The language the text should be spoken in: the script of the text when it is clearly Indic (a Devanagari
    reply is Hindi even if the client asked for English), otherwise what the client asked for (None = English).
    Returns a BCP-47 tag or None."""
    d = detect_script(text)
    if d and d != "en":
        req = base(requested)
        if d == "hi" and req in {"mr", "ne"}:   # Devanagari: trust the client about Marathi / Nepali
            return locale(requested)
        return LOCALE.get(d, d)
    if requested and not is_english(requested):
        return locale(requested)
    return None


__all__ = ["detect_script", "script_counts", "base", "is_english", "is_non_latin", "locale", "speech_lang", "LOCALE",
           "SCRIPT_NAMES"]
