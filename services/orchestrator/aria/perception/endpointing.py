"""Context-dependent endpointing (§3.3). Endpointing is not one setting: after a yes/no question cut aggressively;
after an open question extend and tolerate pauses; when a number or spelling is expected extend further. The
orchestrator sets this per turn based on what AYRA just asked; the client's VAD/turn detector applies it.

Hard timeout: commit the turn unconditionally if the detector has not answered within ~1 s of the window."""
from __future__ import annotations

import re

WINDOWS_MS = {"yes_no": 200, "default": 500, "open": 900, "digits": 1500}
HARD_TIMEOUT_MS = 1000

_YES_NO = re.compile(r"\b(shall i|should i|do you want|would you like|is that (right|ok|okay)|confirm|"
                     r"say “yes|say \"yes|go ahead)\b", re.I)
_OPEN = re.compile(r"\b(what happened|tell me (more|about)|describe|how did|why|what would you like|"
                   r"what can i do for you|where would you like)\b", re.I)
_DIGITS = re.compile(r"\b(number|code|pin|otp|digits|spell|phone|amount|how many)\b", re.I)


def hint_for(reply: str) -> str:
    tail = reply.strip()[-220:]
    if not tail.endswith(("?", "”", "\"")) and not _YES_NO.search(tail):
        return "default"
    if _DIGITS.search(tail):
        return "digits"
    if _YES_NO.search(tail):
        return "yes_no"
    if _OPEN.search(tail):
        return "open"
    return "default"


def window_ms(hint: str) -> int:
    return WINDOWS_MS.get(hint, WINDOWS_MS["default"])
