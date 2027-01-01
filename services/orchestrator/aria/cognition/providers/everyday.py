"""Everyday answers the local engine gives directly (no model, no web): date countdowns, a summary of this chat,
and short curated recommendations. Pure functions; unit-tested."""
from __future__ import annotations

import random
import re
from datetime import date, datetime

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9

# fixed-date occasions (month, day)
OCCASIONS = {
    "christmas": (12, 25), "xmas": (12, 25), "christmas eve": (12, 24), "new year": (1, 1), "new years": (1, 1),
    "new year's": (1, 1), "new year's eve": (12, 31), "new years eve": (12, 31), "valentine's day": (2, 14),
    "valentines day": (2, 14), "valentine's": (2, 14), "halloween": (10, 31), "independence day": (8, 15),
    "republic day": (1, 26), "gandhi jayanti": (10, 2), "children's day": (11, 14), "childrens day": (11, 14),
    "teachers day": (9, 5), "teacher's day": (9, 5), "women's day": (3, 8), "womens day": (3, 8),
    "earth day": (4, 22), "april fools": (4, 1), "april fool's day": (4, 1),
}

COUNTDOWN = re.compile(r"^(?:how many|how much)\s+(?:days|weeks)\s+(?:are\s+)?(?:left\s+)?(?:until|till|til|to|before|"
                       r"for)\s+(.+?)(?:\s+left)?$|^(?:days|time)\s+(?:until|till|to|left (?:until|till|for))\s+(.+)$|"
                       r"^when is\s+(.+?)$")


def _target(phrase: str, today: date) -> tuple[str, date] | None:
    p = re.sub(r"^(?:the\s+|next\s+|this\s+)", "", phrase.strip(" ?.!").lower())
    p = re.sub(r"\s+(?:this|next) year$", "", p)
    if p in OCCASIONS:
        m, d = OCCASIONS[p]
        name = p.title().replace("'S", "'s")
    else:
        mm = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]+)$", p) or None
        mm2 = re.match(r"^([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?$", p) or None
        if mm and mm.group(2) in MONTHS:
            d, m = int(mm.group(1)), MONTHS[mm.group(2)]
        elif mm2 and mm2.group(1) in MONTHS:
            m, d = MONTHS[mm2.group(1)], int(mm2.group(2))
        else:
            return None
        try:
            date(today.year, m, d)
        except ValueError:
            return None
        name = f"{d} {date(2000, m, 1).strftime('%B')}"
    when = date(today.year, m, d)
    if when < today:
        when = date(today.year + 1, m, d)
    return name, when


def countdown(low: str, now: datetime) -> str | None:
    """'how many days until christmas' / 'days till 15 august' / 'when is diwali' (fixed-date occasions only)."""
    m = COUNTDOWN.match(low.strip(" ?.!"))
    if not m:
        return None
    phrase = next(g for g in m.groups() if g)
    hit = _target(phrase, now.date())
    if not hit:
        return None
    name, when = hit
    days = (when - now.date()).days
    day = when.strftime("%A")
    pretty = f"{when.day} {when.strftime('%B %Y')}"
    if days == 0:
        return f"{name} is today — {pretty}!"
    if low.startswith("when is"):
        return f"{name} is on {day}, {pretty} — {days} day{'s' if days != 1 else ''} from now."
    weeks = f" (about {round(days / 7)} weeks)" if days >= 14 else ""
    return f"{days} day{'s' if days != 1 else ''} until {name}{weeks} — it's on {day}, {pretty}."


SUMMARY = re.compile(r"^(?:can you\s+|please\s+)?(?:summari[sz]e|recap|sum up)\s+(?:our|this|the|my)?\s*"
                     r"(?:conversation|chat|discussion|talk)(?:\s+so far)?$|^what (?:did|have) we (?:talk(?:ed)?|discuss(?:ed)?) "
                     r"about(?: so far)?$")


def summarize_chat(turns: list[dict]) -> str:
    """A short recap of this chat from working memory (earlier turns of this session)."""
    asked = [t.get("user", "").strip() for t in turns if t.get("user", "").strip()]
    if not asked:
        return "We haven't talked about anything yet in this chat."
    recent = asked[-8:]
    lines = []
    for q in recent:
        q = re.sub(r"\s+", " ", q)
        lines.append("• " + (q[:90] + "…" if len(q) > 90 else q))
    head = f"So far in this chat you asked me about {len(asked)} thing{'s' if len(asked) != 1 else ''}"
    head += " — here are the latest:" if len(asked) > len(recent) else ":"
    return head + "\n" + "\n".join(lines)


RECOMMEND = re.compile(r"\b(?:recommend|suggest)(?:\s+me)?\s+(?:a|an|some|any|good|great|nice|\s)*"
                       r"(book|novel|movie|film|series|show|web series|podcast)s?\b|"
                       r"\b(?:good|great|best)\s+(book|novel|movie|film|series|show|podcast)s?\s+to\s+(?:read|watch|listen)")

_PICKS = {
    "book": ["Atomic Habits by James Clear — small, practical changes that compound",
             "Sapiens by Yuval Noah Harari — a brisk history of humankind",
             "The Alchemist by Paulo Coelho — a short, warm fable about following your path",
             "Thinking, Fast and Slow by Daniel Kahneman — how we really make decisions",
             "Wings of Fire by A. P. J. Abdul Kalam — an inspiring autobiography",
             "Project Hail Mary by Andy Weir — a fun, clever science-fiction adventure",
             "The Psychology of Money by Morgan Housel — short essays on money and behaviour",
             "Deep Work by Cal Newport — how to focus in a distracted world"],
    "movie": ["3 Idiots — funny and heartfelt", "Interstellar — big-idea science fiction",
              "Dangal — a stirring true sports story", "The Shawshank Redemption — a classic about hope",
              "Inception — a twisty heist inside dreams", "Taare Zameen Par — moving and gentle",
              "The Social Network — the founding of Facebook", "Zindagi Na Milegi Dobara — friendship and travel"],
    "series": ["Panchayat — gentle, funny village life", "Breaking Bad — an intense crime drama",
               "The Office (US) — easy comfort comedy", "Scam 1992 — a gripping true financial story",
               "Sherlock — sharp modern detective stories", "Kota Factory — student life in Kota",
               "Dark — a mind-bending time-travel mystery"],
    "podcast": ["The Ranveer Show — long conversations with Indian guests",
                "Huberman Lab — science-based health and performance",
                "Lex Fridman Podcast — deep interviews on tech and ideas",
                "How I Built This — founders tell their stories",
                "Stuff You Should Know — curious explainers on everything"],
}
_ALIASES = {"novel": "book", "film": "movie", "show": "series", "web series": "series"}


def recommend(low: str, rng: random.Random | None = None) -> str | None:
    m = RECOMMEND.search(low)
    if not m:
        return None
    kind = _ALIASES.get(m.group(1) or m.group(2), m.group(1) or m.group(2))
    picks = list(_PICKS.get(kind, []))
    if not picks:
        return None
    (rng or random).shuffle(picks)
    verb = {"book": "read", "podcast": "listen to"}.get(kind, "watch")
    lines = "\n".join(f"• {p}" for p in picks[:3])
    plural = {"book": "books", "movie": "movies", "series": "series", "podcast": "podcasts"}[kind]
    return (f"Here are three {plural} worth a {('read' if verb == 'read' else 'try')}:\n"
            f"{lines}\nTell me what you like — genre, mood, language — and I'll narrow it down.")
