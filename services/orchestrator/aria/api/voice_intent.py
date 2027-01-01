"""Duplex voice: what did the user *mean* by what they just said, in the middle of a conversation?

The client's neural VAD has already made AYRA yield the floor (paused) the moment the user's voice was detected;
this decides what happens next — semantically, in any language, with no phrase lists:

  stop · pause · resume · repeat · slower · faster · louder · quieter · end_call   (conversation control)
  backchannel   ("mm-hmm", "haan", "go on then" — listening, not interrupting: AYRA continues)
  new_request   (a real question or instruction: AYRA drops its answer and handles this)
  noise         (cough, TV, fragments: AYRA continues)

Model: Claude Haiku 5.5 with a JSON schema (thinking off, ≈0.6 s) when an Anthropic key is set, else Gemini
Flash-Lite. With neither, the endpoint returns 503 and the client falls back to its small offline heuristic."""
from __future__ import annotations

import re
from collections import OrderedDict
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..config import get_settings
from ..db import User
from ..web import grounded
from .deps import current_user

router = APIRouter(prefix="/v1/voice", tags=["voice"])

INTENTS = ["stop", "pause", "resume", "repeat", "slower", "faster", "louder", "quieter", "end_call",
           "backchannel", "new_request", "noise"]

SYSTEM = """You are the turn-taking brain of a real-time voice assistant (AYRA). The user just spoke while the
assistant was {state}. Decide what the user MEANS for the conversation — by meaning, in any language (English,
Hindi, Hinglish, Tamil, …), with slang, politeness or filler words around it. Choose exactly one intent:
- stop: they want the assistant to stop talking / cancel this answer ("bas", "enough", "shush", "chup", "nahi rehne do")
- pause: they want it to hold on for a moment, expecting to continue later ("ek second", "hang on")
- resume: continue / carry on with what it was saying
- repeat: say the last thing again / they didn't hear it
- slower | faster: change speaking speed
- louder | quieter: change volume
- end_call: end the voice conversation / goodbye
- backchannel: a listening signal or agreement that does NOT ask for anything ("hmm", "haan", "right", "okay go on then" counts as resume)
- new_request: a real question, statement or instruction the assistant should answer or do
- noise: not meaningful speech (fragments, TV, coughs, half words)
If it contains a real question or task, it is new_request even if it starts with "wait" or "stop".
Reply with JSON only."""

SCHEMA = {"type": "OBJECT", "properties": {"intent": {"type": "STRING", "enum": INTENTS},
                                            "confidence": {"type": "NUMBER"}}, "required": ["intent"]}

_cache: "OrderedDict[tuple[str, str], dict]" = OrderedDict()
_client: httpx.AsyncClient | None = None


class IntentIn(BaseModel):
    text: str = Field(min_length=1, max_length=400)
    state: Literal["speaking", "paused", "idle"] = "speaking"
    last_reply: str | None = Field(default=None, max_length=600)


_claude = None


async def _ask_claude(system: str, prompt: str) -> dict:
    global _claude
    import json

    import anthropic

    if _claude is None:
        _claude = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key, timeout=4.0, max_retries=0)
    m = await _claude.messages.create(
        model="claude-haiku-5-5", max_tokens=60, system=system,
        messages=[{"role": "user", "content": prompt}],
        thinking={"type": "disabled"},
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": {
            "type": "object", "additionalProperties": False, "required": ["intent", "confidence"],
            "properties": {"intent": {"type": "string", "enum": INTENTS}, "confidence": {"type": "number"}}}}},
    )
    if m.stop_reason == "refusal":
        return {"intent": "new_request", "confidence": 0.5}
    return json.loads(next(b.text for b in m.content if b.type == "text"))


# ------------------------------------------------------------------------------- device audio / media fast path
# A few commands are unambiguous and must never be confused with AYRA's own voice controls: "system volume up",
# "turn the music down", "pause the music", "next song" act on the *computer* (system.volume / media.control), while a
# plain "louder" / "speak louder" said while AYRA is talking still changes AYRA's speech volume. These are decided here
# without a model round trip; the reply carries a `route` ({tool, args}) the client or turn loop can run directly.
_LEAD = r"(?:(?:hey |ok(?:ay)? |hi )?(?:ayra|aira|aria|eira)[, ]+)?(?:(?:please|can you|could you|would you|will you|" \
        r"just|now|ok(?:ay)?|so)[, ]+)*"
_TAIL = r"(?:[, ]+(?:please|for me|now|a bit|ayra|aira|aria))*[.!?]*"
_SYS = r"(?:system|computer|pc|laptop|device|master|windows|speaker|speakers|music|song|songs|video|media|spotify|" \
       r"youtube|tv|movie|track|sound|audio)"
_MEDIA = r"(?:music|song|songs|track|video|playback|spotify|youtube|player|podcast|movie|gaana|gana)"
_AMOUNT = r"(?: (?:by )?\d{1,3}(?: ?%| percent| points?)?| (?:a lot|way|much more|lots)| " \
          r"(?:a (?:bit|little|tad|touch)|slightly|little))?"


def _full(pattern: str) -> "re.Pattern[str]":
    return re.compile(rf"^{_LEAD}(?:{pattern}){_TAIL}$", re.I)


_RX_SPEAK = _full(r"(?:speak|talk|say it)(?: a bit| a little)? (?:louder|up|quieter|softer|more quietly)|"
                  r"i can'?t hear you|you'?re too loud")
_RX_SET = _full(rf"(?:(?:set|turn|put|change|make|bring)(?: the)?(?: {_SYS})? volume (?:to|at) |"
                rf"(?:the )?(?:{_SYS} )?volume (?:to |at )?)(?P<lvl>\d{{1,3}})(?: ?%| percent)?")
_RX_MAX = _full(rf"(?:(?:set |turn |put )?(?:the )?(?:{_SYS} )?volume (?:to )?(?:the )?(?P<w1>max|maximum|full|half|zero)|"
                rf"(?P<w2>max|maximum|full|half) volume)")
_RX_MUTE = _full(rf"(?P<m>mute|unmute)(?: the)?(?: {_SYS}| sound| audio| volume)?(?: volume)?")
_RX_UP_DOWN = _full(
    rf"(?:turn|crank|bring|put|move)(?: the)? {_SYS}(?: volume)? (?P<d1>up|down){_AMOUNT}|"
    rf"(?:turn|crank|bring|put)(?: the)?(?: {_SYS})? volume (?P<d2>up|down){_AMOUNT}|"
    rf"(?:the )?{_SYS} volume (?P<d3>up|down){_AMOUNT}|"
    rf"(?P<v1>raise|increase|boost|lower|decrease|reduce|drop)(?: the)?(?: {_SYS})? volume{_AMOUNT}|"
    rf"make (?:the )?{_SYS} (?:a lot |a bit |a little |much |way |slightly )?(?P<v2>louder|quieter|softer){_AMOUNT}|"
    rf"(?:{_SYS} )?(?:volume )?(?:badhao|badha do|kam karo|kam kar do)")
_RX_BARE = _full(rf"(?P<b>(?:(?:a (?:bit|little|tad|touch)|slightly|much|way) )?(?:louder|quieter|softer)|"
                 rf"(?:volume|turn it) (?:up|down){_AMOUNT}|too loud)")
_RX_NEXT = _full(rf"(?:play )?(?:the )?next (?:song|track|video|one)|skip(?: this| the)? (?:song|track|video|one)|"
                 rf"skip (?:this|it)|agla gaana|agla gana|next")
_RX_PREV = _full(r"(?:play )?(?:the )?(?:previous|last|prior) (?:song|track|video|one)|go back a (?:song|track)|"
                 r"pichla gaana|pichla gana")
# No "play"/"start": "play music" / "play songs" means *pick something and play it* (media.youtube), not a
# play/pause toggle that would pause whatever is already on.
_RX_PAUSE = _full(rf"(?:pause|resume|unpause|continue)(?: the| my)? {_MEDIA}(?: again)?|"
                  rf"{_MEDIA} (?:pause|band karo|band kar do|roko|rok do)(?: karo)?|(?:gaana|gana) (?:band|roko).*")
_RX_STOP = _full(rf"stop(?: the| my)? {_MEDIA}")


def _amount(t: str) -> int:
    """Step size in points: an explicit number, 20 for "a lot", else the default 10 ("a bit", or nothing said)."""
    if n := re.search(r"\b(\d{1,3})\b", t):
        return max(1, min(100, int(n.group(1))))
    return 20 if re.search(r"\b(?:a lot|lots|much|way)\b", t) else 10


def device_fast_intent(text: str, state: str = "idle") -> dict | None:
    """The device-audio / media meaning of a whole short utterance, or None when it isn't one.
    Returns {"intent", "confidence", "route"?}; `route` = {"tool", "args"} for the computer's volume or player."""
    t = " ".join(text.replace("’", "'").replace("“", "").replace("”", "").split()).strip().lower()
    if not t or len(t) > 120:
        return None

    def route(tool: str, **args) -> dict:
        return {"intent": "new_request", "confidence": 0.97, "route": {"tool": tool, "args": args}}

    if _RX_SPEAK.match(t):                    # always about AYRA's own voice
        quiet = re.search(r"quiet|soft|too loud", t)
        return {"intent": "quieter" if quiet else "louder", "confidence": 0.95}
    if m := _RX_SET.match(t):
        return route("system.volume", mode="set", level=max(0, min(100, int(m.group("lvl")))))
    if m := _RX_MAX.match(t):
        w = m.group("w1") or m.group("w2")
        return route("system.volume", mode="set", level={"half": 50, "zero": 0}.get(w, 100))
    if m := _RX_MUTE.match(t):
        bare = t.strip(" .!?") in {"mute", "unmute"}
        if bare and state != "idle":          # "mute!" over AYRA's voice is a request to stop talking: the model decides
            return None
        return route("system.volume", mode=m.group("m"))
    if m := _RX_UP_DOWN.match(t):
        word = (m.group("d1") or m.group("d2") or m.group("d3") or m.group("v1") or m.group("v2") or "").lower()
        up = word in {"up", "raise", "increase", "boost", "louder"} or bool(re.search(r"badh", t))
        return route("system.volume", mode="change", delta=_amount(t) * (1 if up else -1))
    if m := _RX_BARE.match(t):
        up = bool(re.search(r"louder|up\b", t))
        if state in {"speaking", "paused"}:   # AYRA is talking: plain "louder" is about her voice
            return {"intent": "louder" if up else "quieter", "confidence": 0.9}
        return route("system.volume", mode="change", delta=_amount(t) * (1 if up else -1))
    if _RX_NEXT.match(t):
        if t.strip(" .!?") in {"next", "skip this", "skip it"} and state != "idle":
            return None                       # mid-answer "next"/"skip it" is about AYRA's answer
        return route("media.control", action="next")
    if _RX_PREV.match(t):
        return route("media.control", action="previous")
    if _RX_STOP.match(t):
        return route("media.control", action="stop")
    if _RX_PAUSE.match(t):
        return route("media.control", action="play_pause")
    return None


@router.post("/intent")
async def intent(body: IntentIn, user: User = Depends(current_user)):
    fast = device_fast_intent(body.text, body.state)
    if fast is not None:                       # deterministic, no model needed (works offline too)
        return fast
    use_claude = bool(get_settings().anthropic_api_key)
    key = grounded.key()
    if not use_claude and (not key or not grounded.available()):
        raise HTTPException(503, "no intent model configured — the client uses its offline fallback")
    text = " ".join(body.text.split())[:400]
    ck = (text.lower(), body.state)
    if ck in _cache:
        _cache.move_to_end(ck)
        return _cache[ck]
    state = {"speaking": "speaking an answer", "paused": "paused mid-answer", "idle": "silent"}[body.state]
    prompt = f'User said: "{text}"'
    if body.last_reply:
        prompt += f'\n(The assistant was saying: "{body.last_reply[-300:]}")'
    if use_claude:
        try:
            out = await _ask_claude(SYSTEM.format(state=state), prompt)
            return _remember(ck, out)
        except Exception as e:                       # Claude unavailable: Gemini, if there is a key
            if not key:
                raise HTTPException(502, f"intent model unavailable: {type(e).__name__}") from e
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(4.0, connect=2.0))
    try:
        r = await _client.post(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
            headers={"x-goog-api-key": key},
            json={"systemInstruction": {"parts": [{"text": SYSTEM.format(state=state)}]},
                  "contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {"temperature": 0, "maxOutputTokens": 40, "responseMimeType": "application/json",
                                       "responseSchema": SCHEMA}})
        r.raise_for_status()
        import json
        raw = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        out = json.loads(raw)
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
        raise HTTPException(502, f"intent model unavailable: {type(e).__name__}") from e
    return _remember(ck, out)


def _remember(ck: tuple[str, str], out: dict) -> dict:
    result = {"intent": out.get("intent") if out.get("intent") in INTENTS else "new_request",
              "confidence": float(out.get("confidence") or 0.8)}
    _cache[ck] = result
    if len(_cache) > 500:
        _cache.popitem(last=False)
    return result


# ---------------------------------------------------------------------------------------------- semantic endpointing
TURN_SYSTEM = """You are the end-of-turn detector of a real-time voice assistant. The user paused while speaking.
Decide if they have FINISHED their turn (the assistant should answer now) or are still mid-thought and will continue
(the assistant should keep listening). Judge by meaning, in any language (English, Hindi, Hinglish, …).
- Incomplete: trailing off mid-sentence or mid-request — "could you please", "I want to", "open the", "play a song
  on", "what about the", "so basically", a list still being built, a request without its object.
- Complete: a full question, command or statement; a greeting or thanks; and SHORT answers that reply to what the
  assistant just asked (assistant: "Which song?" → user: "Believer" is complete).
Judge by how it ENDS: polite openers don't make it incomplete — "could you please play Believer on YouTube" and
"can you open Word" are complete; only "could you please" / "can you open the" (stopping before the request) are not.
Speech-recognition text has no punctuation and may contain small errors; don't penalise that.

If complete, also write "bridge": the few words a skilled human assistant would say INSTANTLY while starting on a
request that takes a moment (writing code, searching, opening an app, planning, explaining something long) —
2 to 6 words, in the user's language, natural and specific, no promises about the result. Examples: "Sure, writing
that now.", "Let me check the weather.", "Opening Word.", "Good question — one sec.". Leave "bridge" empty for
greetings, thanks, small talk, yes/no answers and anything answerable in one short sentence. If incomplete, empty.
Reply with JSON only."""

_turn_cache: "OrderedDict[tuple[str, str], dict]" = OrderedDict()


class TurnIn(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    last_reply: str | None = Field(default=None, max_length=600)


@router.post("/turn")
async def turn_complete(body: TurnIn, user: User = Depends(current_user)):
    """Has the speaker finished? Lets the client wait through a thinking pause ("could you please …") instead of
    sending half a sentence, without a word list. 503 when no model is configured: the client keeps its timing rule."""
    global _claude
    if not get_settings().anthropic_api_key:
        raise HTTPException(503, "no end-of-turn model configured")
    import json

    import anthropic

    text = " ".join(body.text.split())[:600]
    ctx = (body.last_reply or "")[-240:]
    ck = (text.lower(), ctx.lower())
    if ck in _turn_cache:
        return _turn_cache[ck]
    prompt = (f'The assistant last said: "{ctx}"\n' if ctx else "") + f'The user has said so far: "{text}"'
    if _claude is None:
        _claude = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key, timeout=4.0, max_retries=0)
    try:
        m = await _claude.messages.create(
            model="claude-haiku-5-5", max_tokens=60, system=TURN_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            thinking={"type": "disabled"},
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": {
                "type": "object", "additionalProperties": False, "required": ["complete", "bridge"],
                "properties": {"complete": {"type": "boolean"}, "bridge": {"type": "string"}}}}},
        )
        out = json.loads(next(b.text for b in m.content if b.type == "text"))
    except Exception as e:
        raise HTTPException(502, f"end-of-turn model unavailable: {type(e).__name__}") from e
    complete = bool(out.get("complete", True))
    bridge = " ".join(str(out.get("bridge") or "").split())[:80] if complete else ""
    result = {"complete": complete, "bridge": bridge}
    _turn_cache[ck] = result
    if len(_turn_cache) > 500:
        _turn_cache.popitem(last=False)
    return result


async def prewarm() -> None:
    """Claude prepares a JSON-schema format on its first use (~8 s once): do that at startup, not on the user's
    first pause or first interruption."""
    if not get_settings().anthropic_api_key:
        return
    for coro in (turn_complete(TurnIn(text="hello there"), user=None),
                 _ask_claude(SYSTEM.format(state="speaking an answer"), 'User said: "okay"')):
        try:
            await coro
        except Exception:
            pass
