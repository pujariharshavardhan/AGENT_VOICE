"""The built-in local engine — a deterministic, dependency-free implementation of the cognition contract.

It exists so the whole system (router → turn graph → policy gate → tools → memory → UI) runs end to end on a
laptop with no GPU, and so the evaluation harness has a reproducible baseline. It behaves like a small
tool-calling model: on the first pass it proposes tool calls (or answers directly); once observations come back
it composes a spoken answer — one to three sentences, answer first, no lists (§4.5 voice persona).

Swap it for a real open-weight model with ARIA_LLM_PROVIDER=openai (vLLM / Ollama / LM Studio). The turn graph,
policy gate and UI do not change."""
from __future__ import annotations

import ast
import operator
import re
from datetime import datetime, timedelta
from typing import Any, AsyncIterator

from ...db import new_id
from ...memory.embeddings import _stem, content_tokens
from ...web.facts import parse as facts_parse
from . import everyday
from .base import GenChunk, GenContext, ProposedCall, ToolObservation, est_tokens

SUPERLATIVE = re.compile(r"\b(largest|biggest|smallest|longest|shortest|highest|lowest|tallest|fastest|slowest|"
                         r"oldest|youngest|richest|poorest|deepest|hottest|coldest|best|worst|greatest|heaviest|"
                         r"strongest|closest|nearest|farthest|furthest|most|least)\b")
# A real question (worth looking up when there's no AI model) vs. a statement/command the engine didn't recognise.
QUESTION = re.compile(r"^(?:hey ayra,?\s*|ok(?:ay)?,?\s*|so,?\s*)?(?:what|who|whom|whose|when|where|which|why|how|"
                      r"is|are|was|were|do|does|did|can|could|will|would|should|has|have|had|tell me|explain|"
                      r"describe|define|give me (?:info|information|facts|details)|i want to know|i wonder|"
                      r"(?:the\s+)?(?:best|top|famous|popular|cheapest|easiest|healthiest|must[- ]see)\s+\w+|"
                      r"(?:places|things|foods?|ways|tips|ideas|steps|reasons|benefits|side effects|symptoms|causes)\s+"
                      r"(?:to|for|of|in)|how to|list of|recipe (?:for|of)|history of|meaning of|difference between|"
                      r"pros and cons|facts about|information (?:on|about))\b")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
GENERIC = {"agree", "agreed", "say", "said", "tell", "know", "find", "show", "get", "pull", "look", "check",
           "vendor", "we", "us", "document", "documents", "doc", "docs", "wiki", "anything", "something"}


# ------------------------------------------------------------------------------------------ helpers
def _spoken_time(dt: datetime) -> str:
    h, m = dt.strftime("%I").lstrip("0"), dt.strftime("%M")
    ampm = "a.m." if dt.hour < 12 else "p.m."
    return f"{h} {ampm}" if m == "00" else f"{h}:{m} {ampm}"


def parse_when(text: str, now: datetime, default_hour: int | None = None,
               default_minute: int = 0) -> datetime | None:
    t = text.lower()
    day = None
    if "tomorrow" in t:
        day = now + timedelta(days=1)
    elif "tonight" in t or "today" in t or "this evening" in t:
        day = now
    else:
        for i, w in enumerate(WEEKDAYS):
            if re.search(rf"\b{w}\b", t):
                delta = (i - now.weekday()) % 7 or 7
                day = now + timedelta(days=delta)
                break
    m = re.search(r"\b(?:at|for|by)\s+(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?", t) or \
        re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)", t)
    hour = minute = None
    if m:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        ampm = (m.group(3) or "").replace(".", "")
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        elif not ampm and hour < 8:  # "at 7" in conversation almost always means evening
            hour += 12
    elif "tonight" in t or "evening" in t:
        hour, minute = 20, 0
    elif "morning" in t:
        hour, minute = 9, 0
    if day is None and hour is None:
        return None
    if day is None:
        day = now if (hour, minute) > (now.hour, now.minute) else now + timedelta(days=1)
    if hour is None:
        if default_hour is None:
            return None
        hour, minute = default_hour, default_minute
    return day.replace(hour=hour, minute=minute or 0, second=0, microsecond=0)


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg, ast.Mod: operator.mod}


def safe_math(expr: str) -> float | None:
    """Arithmetic only — no names, no calls, no attribute access. Model output never reaches eval()."""
    try:
        node = ast.parse(expr, mode="eval").body
    except SyntaxError:
        return None

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            if isinstance(n.op, ast.Pow) and abs(ev(n.right)) > 100:
                raise ValueError
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError

    try:
        return ev(node)
    except Exception:
        return None


_NUM = r"-?\d[\d,]*(?:\.\d+)?"
_MATH_WORDS = [(r"\bmultiplied by\b|\btimes\b|×|\binto\b(?=\s*-?\d)", "*"), (r"\bdivided by\b|\bover\b|÷", "/"),
               (r"\bplus\b|\badded to\b", "+"), (r"\bminus\b|\bless\b(?=\s*-?\d)", "-"),
               (r"\bto the power of\b|\braised to(?: the power of)?\b|\^", "**"), (r"\bmod(?:ulo)?\b", "%"),
               (r"(?<=\d)\s*x\s*(?=-?\d)", "*")]


def _fmt_num(v: float) -> str:
    if float(v).is_integer() and abs(v) < 1e15:
        return f"{int(v):,}"
    return f"{round(v, 4):,}".rstrip("0").rstrip(".") if abs(v) >= 1e-4 else f"{v:.3g}"


def spoken_math(low: str) -> str | None:
    """Arithmetic asked in words or symbols — "what is 25 times 4", "15% of 200", "square root of 144",
    "2 to the power of 10", "100 divided by 7" — answered instantly and exactly. None when it isn't maths."""
    s = low.strip(" ?.!=").replace("what's", "what is")
    s = re.sub(r"^(?:hey aria,?\s*)?(?:what is|what are|whats|calculate|compute|work out|how much is|tell me|"
               r"solve|evaluate)\s+", "", s)
    s = re.sub(r"\s*(?:equals?|is equal to)\s*$", "", s)
    m = re.fullmatch(rf"(?:the\s+)?(square|cube)\s+root\s+of\s+({_NUM})", s)
    if m:
        n = float(m.group(2).replace(",", ""))
        if m.group(1) == "square" and n < 0:
            return "A negative number has no real square root."
        r = n ** 0.5 if m.group(1) == "square" else (abs(n) ** (1 / 3)) * (1 if n >= 0 else -1)
        if abs(r - round(r)) < 1e-9:
            r = round(r)
        return f"The {m.group(1)} root of {_fmt_num(n)} is {_fmt_num(r)}."
    m = re.fullmatch(rf"({_NUM})\s*(?:%|percent|per cent)\s+of\s+({_NUM})", s)
    if m:
        a, b = (float(x.replace(",", "")) for x in m.groups())
        return f"{_fmt_num(a)} percent of {_fmt_num(b)} is {_fmt_num(a / 100 * b)}."
    m = re.fullmatch(rf"({_NUM})\s+(squared|cubed)", s)
    if m:
        n = float(m.group(1).replace(",", ""))
        return f"That's {_fmt_num(n ** (2 if m.group(2) == 'squared' else 3))}."
    expr = s
    for pat, op in _MATH_WORDS:
        expr = re.sub(pat, f" {op} ", expr)
    expr = re.sub(r"(?<=\d),(?=\d{3})", "", expr)
    if not re.fullmatch(r"[\d\s.+\-*/%()]+", expr) or not re.search(r"\d\s*(?:\*\*|[-+*/%])\s*\(?\s*-?\d", expr):
        return None
    val = safe_math(expr)
    if val is None:
        return "That doesn't have a defined answer — dividing by zero, probably." if re.search(r"/\s*0+(?!\.\d)\b", expr) \
            else None
    return f"That's {_fmt_num(val)}."


def tidy_spoken(text: str) -> str:
    """Final pass over a composed reply: no doubled punctuation ("p.m..", "word. .", "done,."), no stray spaces
    before punctuation, single spaces."""
    t = re.sub(r"\s+", " ", text).strip()
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"(\b[ap]\.m)\.\.", r"\1.", t)                 # "8 p.m.." → "8 p.m."
    t = re.sub(r"([!?])\.+", r"\1", t)                        # "Done!." → "Done!"
    t = re.sub(r",\s*([.!?])", r"\1", t)                      # "done,." → "done."
    t = re.sub(r"(?<!\.)\.\.(?!\.)", ".", t)                  # "end.." → "end." (keeps a real ellipsis "...")
    t = re.sub(r"(?<!\.)([.!?])\s+\.(?=\s|$)", r"\1", t)      # "end. ." → "end."
    return t


_FAILURE_REWRITES = [
    (re.compile(r"host actions are switched off", re.I),
     "Opening apps and websites is switched off on this computer, so I can't do that here."),
    (re.compile(r"web access is switched off", re.I),
     "I can't reach the web from here right now — web access is switched off."),
    (re.compile(r"\b(?:draft|note|booking|ticket|approval) not found\b", re.I), None),
]


def human_failure(tool: str, summary: str) -> str:
    """Turn a tool failure into something a person would say. Web tools already raise speakable sentences
    ("I couldn't find a place called X."); terse internal errors get wrapped."""
    s = (summary or "").strip()
    for pat, msg in _FAILURE_REWRITES:
        if pat.search(s):
            if msg:
                return msg
            thing = re.search(r"\b(draft|note|booking|ticket|approval)\b", s, re.I).group(1).lower()
            return f"I couldn't find that {thing} — it may already have been removed."
    if re.match(r"^(I |I'|The |That |There |Your |This |It |Wikipedia|YouTube|Sorry)", s):
        return s if s.endswith((".", "!", "?")) else s + "."
    if not s:
        return "Sorry — that didn't work. Please try again."
    if "took too long" in s or "timed out" in s:
        return f"Sorry — {s[:1].lower() + s[1:].rstrip('.')}. Please try again in a moment."
    return f"Sorry, that didn't work — {s[:1].lower() + s[1:].rstrip('.')}."


def weather_lead(user_text: str, d: dict[str, Any]) -> str:
    """Answer the question that was asked before reading the forecast: "Is it raining in Chennai?" → "No — …"."""
    spoken = d.get("spoken", "")
    low = (user_text or "").lower()
    cur = ((d.get("card") or {}).get("current") or {})
    if (d.get("ref") or {}).get("day"):
        return spoken
    cond = str(cur.get("condition", "")).lower()
    place = (d.get("card") or {}).get("place", "")
    if re.search(r"\b(is it|it is|it's)\s+(?:raining|rainy|pouring)\b|\bis it going to rain\b|\bumbrella\b", low):
        wet = re.search(r"rain|drizzle|shower|thunder", cond)
        lead = f"Yes — it's {cond} in {place} right now." if wet else f"No, it isn't raining in {place} right now."
        return lead + " " + re.sub(r"^In [^,]+ it's", "It's", spoken)
    if re.search(r"\b(is it|it is)\s+(?:snowing)\b", low):
        lead = "Yes, it's snowing." if "snow" in cond else "No, it isn't snowing."
        return lead + " " + spoken
    return spoken


def _sentences(text: str) -> list[str]:
    body = text.split("\n", 1)[-1] if "\n" in text else text
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“])", body.replace("\n", " "))
    return [p.strip() for p in parts if len(p.strip()) > 20]


def extractive_answer(query: str, chunks: list[dict[str, Any]], max_sent: int = 3) -> tuple[str, list[dict]]:
    q = {_stem(t) for t in content_tokens(query) if t not in GENERIC}
    scored: list[tuple[float, int, str, dict]] = []
    for ci, c in enumerate(chunks):
        for si, s in enumerate(_sentences(c["text"])):
            toks = {_stem(t) for t in content_tokens(s)}
            overlap = len(q & toks)
            if overlap == 0:
                continue
            score = overlap / max(len(q), 1) + (0.15 if re.search(r"\d", s) else 0) + c.get("score", 0) * 0.5 \
                - si * 0.01 - ci * 0.03
            scored.append((score, ci, s, c))
    scored.sort(key=lambda x: -x[0])
    picked: list[tuple[str, dict]] = []
    seen_docs: set[str] = set()
    for score, ci, s, c in scored:
        if len(picked) >= max_sent or score < 0.3:
            break
        if any(len(set(s.split()) & set(p.split())) > 0.6 * len(s.split()) for p, _ in picked):
            continue
        if c["docId"] in seen_docs and len(picked) >= 2:
            continue
        picked.append((s, c))
        seen_docs.add(c["docId"])
    out = []
    for s, c in picked:
        m = re.match(r"^([A-Z][a-z]+):\s*(.*)", s)
        if m:  # transcript line → reported speech
            s = f"In the {c['title'].split('·')[0].strip().replace('Mtg ', '')} meeting, {m.group(1)} said: “{m.group(2)}”"
        out.append(s if s.endswith((".", "”", "!", "?")) else s + ".")
    used = []
    for _, c in picked:
        if c["id"] not in {u["id"] for u in used}:
            used.append(c)
    return " ".join(out), used


# ------------------------------------------------------------------------------------------ engine
class LocalEngine:
    name = "local"

    async def health(self) -> bool:
        return True

    async def stream(self, *, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                     ctx: GenContext) -> AsyncIterator[GenChunk]:
        tokens_in = sum(est_tokens(str(m.get("content", ""))) for m in messages)
        if not ctx.observations:
            kind, payload = self.plan(ctx)
            self._apply_effects(ctx)       # plan() is pure (it also runs for routing); side effects happen once, here
        else:
            kind, payload = "text", self.compose(ctx)
        if kind == "calls":
            yield GenChunk(calls=payload, done=True, tokens_in=tokens_in, tokens_out=12 * len(payload))
            return
        text: str = payload
        words = re.findall(r"\S+\s*", text)
        for i in range(0, len(words), 3):
            yield GenChunk(text="".join(words[i:i + 3]))
        yield GenChunk(done=True, tokens_in=tokens_in, tokens_out=est_tokens(text))

    # ---------------------------------------------------------------- side effects of a text-only plan
    @staticmethod
    def _apply_effects(ctx: GenContext) -> None:
        eff = ctx.working.pop("_effects", None) or {}
        refs = ctx.working.setdefault("refs", {})
        if eff.get("more_used"):
            refs["more"] = (refs.get("more") or [])[eff["more_used"]:]
        if eff.get("nickname"):
            try:
                from ... import preferences
                preferences.update(ctx.user_id, {"nickname": eff["nickname"]})
            except Exception:   # preferences are a nicety; never fail the turn over them
                pass

    # ---------------------------------------------------------------- first pass: decide
    def plan(self, ctx: GenContext) -> tuple[str, Any]:
        """Decide the turn. Pure apart from recording pending side effects in ``working["_effects"]`` (applied by
        ``stream``): the turn graph also calls it once just to pick the specialist agent."""
        ctx.working["_effects"] = {}
        t = ctx.user_text.strip()
        if "```" not in t and len(t) <= 160 and not ctx.attachments:
            fu = self._followup(ctx, t)
            if isinstance(fu, tuple):
                return fu
            if isinstance(fu, str):
                t = fu
        kind, payload = self._plan(ctx, t)
        if ctx.agent:
            kind, payload = self._within_agent(ctx, t, kind, payload)
        if kind == "calls":
            self._mark_show_card(ctx.user_text, payload)
        return kind, payload

    # The LLM decides show_card from meaning; this offline engine has only the words to go on.
    _SEE = re.compile(r"\b(show|photo|photos|picture|pictures|pic|image|images|profile|map|results|search)\b", re.I)

    def _mark_show_card(self, text: str, calls: Any) -> None:
        if not self._SEE.search(text or ""):
            return
        for c in calls or []:
            if getattr(c, "name", "") in {"knowledge.entity", "web.search", "web.read"}:
                c.args.setdefault("show_card", True)

    # ---------------------------------------------------------------- a user-chosen specialist
    AGENT_SAFE = {"ui.new_chat"}

    def _within_agent(self, ctx: GenContext, t: str, kind: str, payload: Any) -> tuple[str, Any]:
        """The user picked an agent: do that agent's job only. A planned call outside its tools is replaced by the
        agent's own primary action on the whole request; plain conversational replies stand."""
        agent = ctx.agent or {}
        # Do what the user asked: a concrete action they requested ("open word", "set a timer") is never swapped for
        # the agent's own tool (e.g. a news search for "open word").
        if kind == "calls":
            return kind, payload
        if kind == "text" and not (payload or "").startswith(("What should I open", "I'm not sure what you")):
            return kind, payload
        # never force the agent's tool onto filler or a mis-heard fragment — ask instead
        if kind == "text" and not self._meaningful(t, 1):
            return "text", "Sorry, I didn't catch that clearly. Could you say it again?"
        q = re.sub(r"^(?:please\s+|can you\s+|could you\s+)", "", t.strip(), flags=re.I).strip(" ?.!") or t.strip()
        low = q.lower()

        def call(name: str, **args: Any) -> tuple[str, list[ProposedCall]]:
            return "calls", [ProposedCall(new_id("pc"), name, args)]

        # look-ups only for a genuine factual question (or a bare topic for a news agent) — never for writing,
        # chat, advice or anything to be created
        factual = bool(QUESTION.search(low) or t.rstrip().endswith("?")) and not re.search(
            r"\b(write|compose|draft|create|make|plan|design|suggest|recommend|help me|should i|what do you think|"
            r"how are you|your opinion|advice|teach|explain to me like)\b", low)
        topic = len(low.split()) <= 4 and not re.search(r"\b(write|compose|make|create|tell me|give me)\b", low)
        lookups = {"web.search", "web.answer", "knowledge.entity", "documents.search"}

        for tool in agent.get("tools") or []:
            if tool in lookups and not factual:
                continue
            if tool == "news.search" and not (factual or topic):
                continue
            if tool == "images.search" and not re.search(r"\b(photos?|pictures?|images?|pics?)\b", low):
                continue
            if tool == "image.generate":
                prompt = re.sub(r"^(?:generate|create|draw|make|paint|render|design|imagine)(?: me)?(?: an?| the)?"
                                r"(?: (?:image|picture|photo|illustration|drawing|painting|logo|poster)s?)?"
                                r"(?: of| showing)?\s+", "", q, flags=re.I)
                if not self._meaningful(prompt or q):
                    return "text", "What should the image show? Describe it in a few words — for example “a red car in the rain”."
                return call("image.generate", prompt=(prompt or q)[:600])
            if tool == "images.search":
                return call("images.search", query=re.sub(r"^(?:show me |find )?(?:photos|pictures|images) of\s+",
                                                          "", low)[:200])
            if tool == "media.youtube":
                return call("media.youtube", query=re.sub(r"^(?:play|put on|stream)\s+", "", low)[:200], play=True)
            if tool == "news.search":
                return call("news.search", query=q[:200])
            if tool == "weather.current":
                w = self._weather_intent(low, self._home(ctx), ctx.now)
                return call("weather.current", **(w or {"place": self._home(ctx)}))
            if tool == "web.search":
                return call("web.search", query=q[:300])
            if tool == "web.answer":
                return call("web.answer", question=q[:400])
            if tool == "knowledge.entity":
                return call("knowledge.entity", query=q[:200])
            if tool == "browser.task":
                urlm = re.search(r"(https?://\S+)", q)
                return call("browser.task", goal=q[:500], **({"start_url": urlm.group(1)} if urlm else {}))
            if tool == "dictionary.define" and len(low.split()) <= 3:
                return call("dictionary.define", word=re.sub(r"^(?:define|meaning of)\s+", "", low))
            if tool == "translate.text":
                tr = self._translate_intent(q, low)
                if tr:
                    return call("translate.text", **tr)
            if tool == "documents.search":
                return call("documents.search", query=q[:400], limit=5)
        name = agent.get("name", "This agent")
        return "text", (f"{name} needs a real AI model for that — add an AI key in Settings → Your AI key and ask "
                        f"again. ({agent.get('description', '').rstrip('.')}.)")

    # ------------------------------------------------------------- made-up content and junk input (no LLM)
    JOKES = (
        "I told my computer I needed a break. It said: no problem, I'll go to sleep.",
        "Why did the developer go broke? Because he used up all his cache.",
        "My Wi-Fi and I have a lot in common: we both disconnect when things get serious.",
        "Why don't keyboards ever sleep? Because they have two shifts.",
        "I asked the calendar for a date. It said its days were numbered.",
        "Why was the smartphone wearing glasses? It lost all its contacts.",
        "Parallel lines have so much in common. It's a shame they'll never meet.",
        "Why did the spreadsheet go to therapy? Too many unresolved cells.",
    )
    NEEDS_AI = ("Writing that needs my AI brain, and it's offline right now — the AI key in Settings → AI providers "
                "isn't working. Add a working Claude or Gemini key and ask me again; I'll write it properly.")
    _FILLER = {"so", "our", "any", "yeah", "yes", "um", "uh", "umm", "hmm", "okay", "ok", "like", "you", "know", "i",
               "the", "a", "an", "and", "or", "please", "can", "could", "me", "my", "it", "this", "that", "just",
               "recording", "image", "images", "picture", "pictures", "photo", "pic", "make", "create", "generate",
               "draw", "show", "of", "for", "to", "is", "are", "be", "do", "now", "here", "there", "something",
               "anything", "thing", "stuff", "well", "right", "actually", "basically", "see", "what", "with"}

    def _meaningful(self, text: str, min_words: int = 2) -> bool:
        """Does this carry real content, or is it filler / a mis-heard fragment ("image. So, our recording any")?"""
        words = re.findall(r"[a-z0-9']+", (text or "").lower())
        return len([w for w in words if w not in self._FILLER and len(w) > 1]) >= min_words

    def _creative(self, low: str) -> str | None:
        if re.search(r"\b(tell|say|share|give|know|hear)\b.{0,20}\b(jokes?|something funny|pun)\b|^(?:a\s+)?jokes?$|"
                     r"\bmake me laugh\b|\bfunny (?:one|joke)\b", low):
            i = (len(low) + sum(map(ord, low[-6:]))) % len(self.JOKES)
            return self.JOKES[i]
        if re.search(r"\b(write|compose|draft|create|make up|tell)\b(?: me| us)?(?: an?| the| some| my)?\s+"
                     r"(?:[a-z'-]+\s+){0,2}?"
                     r"(story|stories|poem|poetry|song|lyrics|essay|letter|speech|caption|bio|paragraph|article|"
                     r"blog|shayari|quote|haiku|limerick|riddle|rap|toast|message|wish|wishes|greeting)\b", low):
            return self.NEEDS_AI
        return None

    def _plan(self, ctx: GenContext, t: str) -> tuple[str, Any]:
        low = t.lower().rstrip("?.! ")
        if any(a.get("kind") == "image" for a in ctx.attachments):
            return "text", ("I've got your image, but understanding pictures needs a vision-capable AI model. Add an "
                            "AI key in Settings → Your AI key (Claude or OpenAI) and ask me again — I'll describe it, "
                            "read text from it, or answer questions about it.")
        # code: a fenced block + "run" → sandbox (tier 2, the user confirms); *writing* code needs a real model
        m = re.search(r"```(python|py|javascript|js|node)?\s*\n(.+?)```", t, re.S)
        if m and re.search(r"\b(run|execute|test|try)\b", low):
            lang = "javascript" if (m.group(1) or "").lower() in {"javascript", "js", "node"} else "python"
            return "calls", [ProposedCall(new_id("pc"), "code.run", {"code": m.group(2)[:20000], "language": lang})]
        if re.search(r"\b(write|create|build|generate|make|code|implement|fix|debug|refactor)\b.{0,40}\b(code|script|"
                     r"program|function|class|app|website|api|algorithm|python|javascript|java|c\+\+|sql|html|css|"
                     r"react|bug|rust|golang|go program|c#|kotlin|swift|ruby|php|bash|shell script|typescript|"
                     r"hello world|leetcode|regex)\b", low) and not re.search(r"\b(image|picture|photo|logo|drawing|illustration|"
                                                            r"wallpaper|poster|painting)\b", low):
            return "text", ("Writing code needs a real AI model — add an AI key in Settings → Your AI key (Claude or "
                            "OpenAI) and ask again. I'll write it into the canvas, explain it, and can run Python or "
                            "JavaScript in a sandbox after you confirm. Already have code? Paste it in a ``` block and "
                            "say “run this”.")
        # jokes, stories, poems, letters … are made up, never looked up (no Wikipedia for "tell me a joke")
        creative = self._creative(low)
        if creative:
            return "text", creative
        docs = [a["name"] for a in ctx.attachments if a.get("kind") == "document"]
        if docs and len(low) < 400:
            return "calls", [ProposedCall(new_id("pc"), "documents.search", {"query": (t or docs[0])[:400], "limit": 5})]

        def call(name: str, **args: Any) -> tuple[str, list[ProposedCall]]:
            return "calls", [ProposedCall(new_id("pc"), name, args)]

        # --- translation (before small talk: "how do you say thank you in French" is not a thank-you)
        tr = self._translate_intent(t, low)
        if tr:
            return call("translate.text", **tr)

        # --- small talk and identity
        chat = self._small_talk(low, ctx)
        if chat:
            return "text", chat

        # --- arithmetic
        val = spoken_math(low)
        if val is not None:
            return "text", val

        # --- everyday answers: countdowns, a recap of this chat, recommendations
        cd = everyday.countdown(low, ctx.now)
        if cd:
            return "text", cd
        if everyday.SUMMARY.match(low):
            return "text", everyday.summarize_chat(ctx.working.get("turns") or [])
        rec = everyday.recommend(low)
        if rec:
            return "text", rec

        # --- memory: remember / recall
        if re.match(r"^(please )?(remember|note|keep in mind)\b", low) and not re.search(r"\bnote:? that i need\b", low):
            fact = re.sub(r"^(please )?(remember|note|keep in mind)( that)?\s*", "", t, flags=re.I).rstrip(".")
            fact = re.sub(r"\bmy\b", "your", re.sub(r"\bI am\b|\bI'm\b", "you're", re.sub(r"\bI\b", "you", fact)))
            return "text", f"Got it — I'll remember that {fact}. You can review it on the Memory screen."
        if re.search(r"what do you (know|remember) about me|what have you (learned|remembered)", low):
            facts = [p["content"] for p in ctx.profile][:5]
            if not facts:
                return "text", "I don't have anything stored about you yet."
            return "text", ("Here's what I hold about you: " + "; ".join(facts) +
                            ". Every item is on the Memory screen with its source, and you can delete any of it.")
        m = re.match(r"^(?:my name is|i am called|i'm called|call me)\s+([a-z][a-z .'-]{0,30})$", low)
        if m and not re.search(r"\b(back|later|tomorrow|when|if|at \d)\b", m.group(1)):
            nick = " ".join(w.capitalize() for w in m.group(1).split())
            ctx.working["_effects"]["nickname"] = nick
            if low.startswith("call me"):
                return "text", f"Sure — I'll call you {nick} from now on."
            return "text", f"Nice to meet you, {nick}. I'll remember that."
        if re.fullmatch(r"(what(?:'s| is) my name|who am i|do you know my name|what do you call me)", low):
            named = next((p["content"] for p in ctx.profile if re.match(r"^name is ", p["content"], re.I)), None)
            name = named[8:].strip() if named else ctx.user_name
            return "text", f"You're {name}." if name else "I don't know your name yet — tell me and I'll remember it."
        m = re.search(r"\bwho(?:'s| is) my ([a-z ]+)$", low) or re.search(r"\bwhat(?:'s| is) my ([a-z ]+)$", low)
        if m and m.group(1).strip() not in {"name", "schedule", "agenda", "calendar", "day"}:
            key = m.group(1).strip()
            hit = next((p for p in ctx.profile if key in p["content"].lower()), None) or \
                next((p for p in ctx.memories if key in p["content"].lower()), None)
            if key == "manager" and not hit:
                hit = next((p for p in ctx.profile if "reports to" in p["content"].lower()), None)
            if hit:
                c = hit["content"].strip().rstrip(".")
                mm = re.match(rf"^{re.escape(key)} (is|are) (.+)$", c, re.I)
                if mm:   # "Manager is Kavya" → "Your manager is Kavya."
                    return "text", f"Your {key} {mm.group(1)} {mm.group(2)}."
                if re.match(r"^reports to ", c, re.I):
                    return "text", f"You report to {c[11:]}, so that's your manager."
                return "text", f"From what you've told me: {c[:1].lower() + c[1:]}."
            if low.startswith("who"):
                return "text", f"I don't have your {key} on record. Tell me and I'll remember it."

        # --- morning brief (§5.6 quietest channel, pulled on demand)
        if re.search(r"\b(morning brief|daily brief|brief me|my brief|what's my day|whats my day|"
                     r"what do i have today|catch me up)\b", low):
            return "calls", [ProposedCall(new_id("pc"), "brief.get", {})]

        # --- timers
        m = re.search(r"\b(?:set|start) (?:a |an )?(\d+|one|two|three|five|ten|fifteen|twenty|thirty)[- ]"
                      r"(second|sec|minute|min|hour)s?\s*(?:timer)?(?:\s+(?:for|called)\s+(.+))?", low) or \
            re.search(r"\btimer for (\d+|one|two|three|five|ten|fifteen|twenty|thirty) "
                      r"(second|sec|minute|min|hour)s?(?:\s+(?:for|called)\s+(.+))?", low)
        if m:
            words = {"one": 1, "two": 2, "three": 3, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}
            n = int(m.group(1)) if m.group(1).isdigit() else words[m.group(1)]
            unit = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600}[m.group(2)]
            args: dict[str, Any] = {"seconds": max(5, min(n * unit, 86400))}
            if m.group(3):
                args["label"] = m.group(3).strip().rstrip(".")
            return call("timers.set", **args)

        # --- time
        if re.search(r"\bwhat(?:'s| is) the (time|date)\b|\bwhat time is it\b|\bwhat day is (it|today)\b", low):
            return call("time.now")

        # --- multi-step analysis → durable task (S2)
        if re.search(r"\btickets?\b", low) and re.search(r"\b(top|recurring|common|summar|analy|trend|issues)\b", low):
            ch = re.search(r"(#[a-z0-9-]+)", low)
            channel = ch.group(1) if ch else ("#platform" if re.search(r"\b(team|channel|post|put)\b", low) else None)
            return "calls", [ProposedCall(new_id("pc"), "tasks.start",
                                          {"kind": "ticket_analysis", "goal": t, "channel": channel,
                                           "quarter": "current" if "this quarter" in low else "last"})]

        # --- watchers (S5 standing interests)
        if re.search(r"\b(tell|let) me (know |out loud |right away |immediately )?(if|when)\b|\bwatch (for|out)\b|\balert me\b|\bnotify me\b", low):
            return "calls", [ProposedCall(new_id("pc"), "watchers.create", self._watch_spec(t))]

        # --- undo
        if low in {"undo", "undo that", "never mind, undo", "revert that"}:
            return "calls", [ProposedCall(new_id("pc"), "tools.undo_last", {})]

        # --- bookings (S4 continuity)
        if re.search(r"\bbook\b", low) and re.search(r"\b(table|place|restaurant|same|dinner|lunch|again)\b", low):
            last = next((m_ for m_ in ctx.memories + ctx.profile if m_.get("kind") == "episodic" and
                         (m_.get("attrs") or {}).get("tool") == "bookings.create"), None)
            if "same" in low or "last time" in low or "again" in low:
                if not last:
                    return "text", "I don't have a previous booking on record. Where would you like to go?"
                a = last["attrs"]["args"]
                prev_at = datetime.fromisoformat(a["at"])
                when = parse_when(t, ctx.now, default_hour=prev_at.hour, default_minute=prev_at.minute)
                if when is None:
                    when = (ctx.now + timedelta(days=1)).replace(hour=prev_at.hour, minute=prev_at.minute,
                                                                 second=0, microsecond=0)
                party = int(re.search(r"for (\d+)", low).group(1)) if re.search(r"for (\d+)", low) else a.get("party", 2)
                return call("bookings.create", place=a["place"], area=a.get("area", ""),
                            at=when.replace(tzinfo=None).isoformat(timespec="minutes"), party=party)
            m = re.search(r"\b(?i:book) (?i:a table at |a table for \d+ at |)([A-Z][\w' ]+?)"
                          r"(?: for| at| on| tomorrow| tonight|$)", t)
            if m:
                when = parse_when(t, ctx.now, default_hour=20)
                party = int(re.search(r"for (\d+)", low).group(1)) if re.search(r"for (\d+)", low) else 2
                return call("bookings.create", place=m.group(1).strip(), at=when.replace(tzinfo=None)
                            .isoformat(timespec="minutes"), party=party)

        # --- room / devices (before calendar: "meeting mode" is a scene, not a calendar query)
        m = re.search(r"\b(focus|meeting|presentation|relax)\s+mode\b|\bscene (?:to )?(\w+)", low)
        if m or re.search(r"\b(lights? off|turn off the lights)\b", low):
            scene = (m.group(1) or m.group(2)) if m else "off"
            if scene not in {"focus", "meeting", "presentation", "relax", "off"}:
                scene = "focus"
            return call("home.scene", scene=scene)

        # --- this PC's health ("how much free disk space / RAM", "CPU usage", "battery", "why is my laptop slow")
        if re.search(r"\b(disk|storage|drive|ram|memory usage|cpu|processor|battery|gpu)\b", low) and \
                re.search(r"\b(space|free|left|usage|use|using|used|level|percent|how much|status|health|full)\b", low) \
                or re.search(r"\b(how is|how's|check) (my|the) (pc|computer|laptop|system)\b|\b(pc|computer|laptop|"
                             r"system) (is )?(slow|lagging|hanging)\b", low):
            return call("system.health")

        # --- calendar (S1): "free" only as in "am I free", never "free disk space"
        if re.search(r"\b(meeting|meetings|calendar|schedule|agenda|appointment|busy|first call)\b", low) or \
                re.search(r"\b(am i|are we|is \w+) free\b|\bfree (time|slot|slots|today|tomorrow|this)\b", low):
            date = "tomorrow" if "tomorrow" in low else "today"
            for w in WEEKDAYS:
                if re.search(rf"\b{w}\b", low):
                    d = parse_when(w + " at 9am", ctx.now)
                    date = d.date().isoformat() if d else date
            return call("calendar.read", date=date, first_only=bool(re.search(r"\b(first|next)\b", low)))

        # --- alarms are reminders that say "Alarm" (there is no separate alarm clock skill)
        if re.search(r"\b(?:set|create|add)\s+(?:an?\s+|my\s+)?alarm\b|\bwake me(?: up)?\b", low):
            when = parse_when(t, ctx.now)
            if when is None:
                return "text", "Sure — what time should the alarm go off?"
            return call("reminders.set", text="Alarm", at=when.replace(tzinfo=None).isoformat(timespec="minutes"))

        # --- reminders and notes
        m = re.search(r"\bremind me (?:to )?(.+)", t, re.I)
        if m:
            what = re.sub(r"\s*\b(tomorrow|today|tonight|at \d.*|on \w+day.*|in the morning|this evening)\b.*$", "",
                          m.group(1), flags=re.I).strip() or m.group(1)
            what = re.sub(r"^(?:tomorrow|today|tonight)\s+(?:to\s+)?", "", what, flags=re.I).strip() or what
            when = parse_when(t, ctx.now, default_hour=9) or (ctx.now + timedelta(hours=1)).replace(second=0, microsecond=0)
            return call("reminders.set", text=what, at=when.replace(tzinfo=None).isoformat(timespec="minutes"))
        m = re.search(r"\b(?:take|make) a note(?: that)?[:,]?\s*(.+)|^note:?\s+(.+)", t, re.I)
        if m:
            return call("notes.create", text=(m.group(1) or m.group(2)).strip())

        # --- tickets
        m = re.search(r"\b(?i:create|open|file|raise) (?i:a )?(?i:ticket|issue)(?: (?i:in|for))? ([A-Z]{2,8})\b[:,]?\s*(?:about|for|titled|to)?\s*(.*)", t)
        if m:
            title = m.group(2).strip().rstrip(".") or "Follow-up from AYRA"
            return call("tickets.create_issue", project_key=m.group(1), title=title[:180],
                        body=f"Created by AYRA on behalf of {ctx.user_name}.")
        m = re.search(r"\b(?i:delete) (?i:ticket|issue) ([A-Z]{2,8}-\d+)", t)
        if m:
            return call("tickets.delete_issue", issue_key=m.group(1))
        if re.search(r"\bhow many tickets\b|\btickets? (last|this) quarter\b", low):
            return call("tickets.query", quarter="current" if "this quarter" in low else "last")
        if re.search(r"\b(open )?p1s?\b", low) and re.search(r"\b(open|any|list|show)\b", low):
            return call("db.query", view="v_open_p1")

        # --- files (tier 3)
        m = re.search(r"\bdelete (?:the )?(?:file )?(/[\w./ -]+)", t, re.I)
        if m:
            return call("files.delete", path=m.group(1).strip())

        # --- the open world: web, media, generation, host actions (v1.3)
        # --- app navigation: "new chat" is a UI action, not a web search
        if re.search(r"^(?:please\s+)?(?:open|start|begin|create)\s+(?:a\s+|the\s+)?new\s+(?:chat|conversation|chart)\b|"
                     r"^new\s+(?:chat|conversation)$", low):
            return "calls", [ProposedCall(new_id("pc"), "ui.new_chat", {})]

        web = self._web_intent(t, low, ctx)
        if web:
            return "calls", [ProposedCall(new_id("pc"), web[0], web[1])]

        # --- "open <something I don't know>" → ask, don't guess with a web search
        m = re.match(r"^(?:please\s+|can you\s+|could you\s+)?open\s+(?:the\s+|my\s+|a\s+)?(.{1,60})$", low.strip(" ?.!"))
        if m:
            target = m.group(1).strip()
            # a file: has an extension, or says it is a file/document ("open my resume file", "open budget.xlsx")
            fm = re.match(r"^(.+?)\s+(?:file|document|doc|pdf|spreadsheet|sheet|presentation|ppt|deck)$", target)
            if re.search(r"\.[a-z0-9]{2,5}$", target) or fm:
                return "calls", [ProposedCall(new_id("pc"), "files.open", {"name": (fm.group(1) if fm else target)})]
            # anything else that reads like an app name → try the installed apps (apps.open says if there is none)
            if re.fullmatch(r"[a-z0-9][a-z0-9 +&'-]{0,40}", target) and len(target.split()) <= 4 and \
                    target not in self._NOT_APPS:
                return "calls", [ProposedCall(new_id("pc"), "apps.open", {"app": self._app_name(target + " app") or target})]
            return "text", (f"What should I open — “{m.group(1)}” as a website, an app on this PC, or something in "
                            "this chat? For example: “open youtube.com”, “open notepad”, or “open a new chat”.")

        # --- mail and channel posts
        m = re.search(r"\b(send|email|mail|draft)\b(?: an? (?:email|mail|note|message))?(?: to)? ([a-z]+)\b(.*)", t, re.I)
        if m and m.group(2).lower() in ctx.contacts:
            return self._mail(ctx, m.group(1).lower(), m.group(2), m.group(3))
        m = re.search(r"\b(?:post|share|put)\b(.*?)\b(?:to|in|on) (#[a-z0-9-]+)", t, re.I)
        if m:
            text = (ctx.working.get("last_reply") or "").strip() if re.search(r"\b(that|this|it|summary|answer)\b",
                                                                             m.group(1)) else m.group(1).strip()
            return call("chat.post", channel=m.group(2).lower(), text=text or m.group(1).strip())

        # --- grounded knowledge (S3) — default for questions about the organisation
        if re.search(r"\b(agree|agreed|contract|clause|sla|penalty|policy|msa|vendor|wiki|runbook|deploy|"
                     r"document|according|cure period|terms|norms|orbit|nexus|release|changed)\b", low) or \
                re.search(r"\b(side by side|compare|comparison)\b", low):
            q = t
            if re.search(r"\b(both|side by side|compare|comparison)\b", low) and ctx.working.get("refs", {}).get("topic"):
                q = f"{t} {ctx.working['refs']['topic']} Orbit SLA penalty"
            return call("documents.search", query=q[:400], limit=5)

        # --- grounded fallback: if pre-fetched context is strong, answer from it
        if ctx.chunks and ctx.chunks[0].get("score", 0) > 0.45:
            return call("documents.search", query=t[:400], limit=5)
        # --- a genuine knowledge question: answer it (looked up quietly, shown as a plain answer)
        # (not opinions, advice or questions about the user/assistant — those need the AI, not a lookup)
        if (QUESTION.search(low) or t.rstrip().endswith("?")) and len(content_tokens(t)) >= 1 and len(t) >= 6 and \
                not re.search(r"\b(what do you think|your opinion|should i|do you (?:like|love|think|feel)|are you|"
                              r"can you|will you|would you|how are you|what can you|who are you|my life|advice)\b", low):
            return call("web.answer", question=t[:400])
        # --- anything else is conversation, not a search
        return "text", ("I'm not sure what you'd like me to do with that. You can ask me a question, or tell me to "
                        "open a site or app, play something, set a timer, generate an image, or check the weather or "
                        "news — or pick an agent from the sidebar for a specific job.")

    # -------------------------------------------------------------------------------- web intents
    SITES = {"youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
             "github": "https://github.com", "linkedin": "https://www.linkedin.com", "whatsapp": "https://web.whatsapp.com",
             "google maps": "https://maps.google.com", "maps": "https://maps.google.com", "twitter": "https://x.com",
             "x": "https://x.com", "instagram": "https://www.instagram.com", "facebook": "https://www.facebook.com",
             "amazon": "https://www.amazon.in", "flipkart": "https://www.flipkart.com", "netflix": "https://www.netflix.com",
             "spotify web": "https://open.spotify.com", "chatgpt": "https://chatgpt.com", "claude": "https://claude.ai",
             "wikipedia": "https://www.wikipedia.org", "stack overflow": "https://stackoverflow.com",
             "google drive": "https://drive.google.com", "google calendar": "https://calendar.google.com",
             "outlook web": "https://outlook.office.com", "news": "https://news.google.com"}
    APPS = {"notepad": "notepad", "calculator": "calculator", "calc": "calculator", "paint": "paint",
            "file explorer": "explorer", "explorer": "explorer", "files": "explorer", "vs code": "vscode",
            "vscode": "vscode", "visual studio code": "vscode", "terminal": "terminal", "command prompt": "terminal",
            "settings": "settings", "task manager": "task-manager", "chrome": "chrome", "google chrome": "chrome",
            "edge": "edge", "word": "word", "excel": "excel", "powerpoint": "powerpoint", "outlook": "outlook",
            "spotify": "spotify", "camera": "camera", "clock": "clock", "alarms": "clock"}
    CURRENCIES = {"dollar": "USD", "dollars": "USD", "usd": "USD", "rupee": "INR", "rupees": "INR", "inr": "INR",
                  "euro": "EUR", "euros": "EUR", "eur": "EUR", "pound": "GBP", "pounds": "GBP", "gbp": "GBP",
                  "yen": "JPY", "jpy": "JPY", "dirham": "AED", "dirhams": "AED", "aed": "AED", "yuan": "CNY",
                  "cad": "CAD", "aud": "AUD", "sgd": "SGD"}
    INTERNAL = re.compile(r"\b(sla|contract|vendor|nexus|orbit|policy|deploy|ticket|meeting|calendar|clause|msa)\b")

    _OFFICE = {"word", "excel", "powerpoint", "outlook", "teams", "onenote"}
    # things in the chat or the room, not apps: "open the chart" asks what is meant instead of launching anything
    _NOT_APPS = {"it", "that", "this", "them", "these", "those", "one", "door", "window", "something", "chart",
                 "graph", "image", "picture", "photo", "card", "result", "results", "link", "answer", "reply",
                 "message", "preview", "canvas", "artifact", "last one", "first one", "second one", "the first",
                 "page", "tab", "menu", "box", "panel", "drawer", "list", "table", "code", "report"}

    def _app_name(self, phrase: str) -> str | None:
        """The desktop app named in an "open …" phrase, or None if it doesn't name one.
        Strips filler ("the", "my", "application", "on my computer", "Microsoft", "document"). A name from the known
        list always counts; any other name counts only when the user said it is an app ("… app", "… application",
        "… on my computer"), so "open youtube" or "open the door" never launch something random."""
        s = re.sub(r"\s+(?:please|for me|now|right now|quickly)$", "", phrase.strip())
        explicit = False
        s2 = re.sub(r"\s+(?:on|in|from)\s+(?:my|this|the)\s+(?:computer|pc|laptop|system|machine|desktop|windows)$", "", s)
        explicit |= s2 != s
        s = s2
        s2 = re.sub(r"\s+(?:desktop\s+)?(?:app|application|program|software)$", "", s)
        explicit |= s2 != s
        s = re.sub(r"^(?:the|my|a|an)\s+", "", s2).strip()
        base = re.sub(r"^(?:microsoft|ms)\s+", "", s)
        base = re.sub(r"\s+(?:document|doc|file|sheet|spreadsheet|workbook|presentation|deck)$", "", base) \
            if re.match(r"^(?:word|excel|powerpoint)\b", base) else base
        for name in (s, base):
            if name in self.APPS and name not in self.SITES:
                return self.APPS[name]
        if base in self._OFFICE:
            return base
        # "… app" / "… application" beats a same-named website (WhatsApp, Spotify)
        if explicit and base and re.fullmatch(r"[a-z0-9][a-z0-9 +.&'-]{0,59}", base):
            return base
        return None

    def _web_intent(self, t: str, low: str, ctx: GenContext | None = None) -> tuple[str, dict[str, Any]] | None:
        def clean(s: str) -> str:
            s = s.replace("?", " ").replace("!", " ")
            return re.sub(r"\s+(please|for me|now|right now|quickly)$", "", s.strip(" ?.!,")).strip()

        # multi-step browser work → the browser agent (tier 2: the user confirms the goal first)
        if re.search(r"\b(log ?in|sign ?in|login)\b", low) and re.search(
                r"\b(my |to |into )?(instagram|facebook|linkedin|twitter|x\.com|gmail|github|amazon|flipkart|"
                r"netflix|reddit|account|website|site)\b", low) \
                or re.search(r"\bsearch (?:on )?(amazon|flipkart|myntra|ebay|youtube|google|linkedin|github|"
                             r"wikipedia|reddit)\b.*\b(for|and)\b", low) \
                or re.search(r"\b(top|first|best) \d+\b.*\b(on|from) (amazon|flipkart|ebay|google)\b", low) \
                or re.search(r"\bfill (?:in |out )?(?:the |this |that )?form\b", low) \
                or re.search(r"\b(in|on|using) (the )?browser\b", low) and re.search(r"\b(go|open|click|find|check)\b", low):
            urlm = re.search(r"(https?://\S+)", t)
            return "browser.task", {"goal": t[:500], **({"start_url": urlm.group(1).rstrip(".,)")} if urlm else {})}

        # "I want Narendra Modi description / details / photo …" → profile card
        m = re.search(r"\b(?:i want|i need|give me|get me|show me|fetch|bring up|pull up)\s+(?:the\s+)?(?:details of\s+)?"
                      r"(.+?)(?:'s)?\s+(?:description|details|info|information|profile|bio|biography|photo|picture|image)\b"
                      r"|\b(?:give me|get me|show me|fetch)\s+(?:the\s+)?(?:details|info|information|description)\s+"
                      r"(?:of|on|about)\s+(.+)$", low.strip(" ?.!"))
        if m and not self.INTERNAL.search(low) and not re.search(r"\b(generate|create|draw)\b", low) and \
                clean(m.group(1) or m.group(2)) not in {"a", "an", "the", "some", "his", "her", "their", "its", "me",
                                                        "my", "your", "this", "that"}:
            return "knowledge.entity", {"query": clean(m.group(1) or m.group(2))}

        # image generation — before photo lookups ("generate an image of …")
        m = re.search(r"\b(?:generate|create|draw|make|imagine|design|paint|render)\b(?: me)?(?: an?| the| some)?"
                      r"(?: (?:image|picture|photo|illustration|art(?:work)?|wallpaper|logo|poster|drawing|painting|"
                      r"render|portrait|sketch)s?)?(?: of| showing| with| for)?\s+(.{3,})", t, re.I)
        if m and re.search(r"\b(image|picture|photo|illustration|art|wallpaper|logo|poster|drawing|painting|render|"
                           r"portrait|sketch|draw|paint|imagine)\b", low) and self._meaningful(m.group(1), 1):
            return "image.generate", {"prompt": clean(m.group(1))[:600]}

        # open a desktop app ("open the Microsoft Word application on my computer", "launch WhatsApp app")
        m = re.search(r"\b(?:open|launch|start|run)\s+(?:up\s+)?([a-z0-9][a-z0-9 +.&'-]{1,70})$", low.strip(" ?.!"))
        if m:
            app = self._app_name(m.group(1))
            if app:
                return "apps.open", {"app": app}

        # play something on YouTube
        m = re.search(r"\b(?:play|put on|stream)\s+(.+?)(?:\s+(?:on|from|in)\s+youtube)?$", low.strip(" ?.!")) or \
            re.search(r"\b(?:open\s+)?youtube\b(?:\s+and)?\s+(?:play|search(?: for)?|find)\s+(.+)$", low.strip(" ?.!"))
        if m and not re.search(r"\b(timer|alarm)\b", low):
            return "media.youtube", {"query": clean(m.group(1))[:200], "play": True}

        # read / summarise a URL
        m = re.search(r"(https?://\S+)", t)
        if m and re.search(r"\b(read|summari[sz]e|summary|what does|what's on|tl;?dr|explain)\b", low):
            return "web.read", {"url": m.group(1).rstrip(".,)")}

        # open a site / URL in Chrome
        m = re.search(r"\b(?:open|go to|browse(?: to)?|visit|launch|take me to)\s+(https?://\S+|[\w.-]+\.(?:com|in|org|io|"
                      r"net|ai|dev|co|gov|edu)\S*)", t, re.I)
        if m:
            url = m.group(1) if m.group(1).lower().startswith("http") else "https://" + m.group(1)
            return "chrome.open", {"url": url.rstrip(".,)")}
        m = re.search(r"\b(?:open|go to|launch|take me to|show me)\s+(?:the\s+)?([a-z ]{1,20}?)(?:\s+in\s+(?:chrome|"
                      r"the browser))?$", low.strip(" ?.!"))
        if m and m.group(1).strip() in self.SITES:
            return "chrome.open", {"url": self.SITES[m.group(1).strip()]}
        m = re.search(r"\b(?:directions|navigate|route|how do i get) (?:to|for)\s+(.+)$|\bshow (.+?) on (?:the )?map", low)
        if m:
            place = clean(m.group(1) or m.group(2))
            return "chrome.open", {"url": "https://www.google.com/maps/search/" + re.sub(r"\s+", "+", place)}
        m = re.search(r"\b(?:open|search)\s+(.+?)\s+(?:in|on)\s+(?:chrome|google)$", low.strip(" ?.!"))
        if m:
            return "chrome.open", {"url": "https://www.google.com/search?q=" + re.sub(r"\s+", "+", clean(m.group(1)))}

        # weather — the place without the time words glued to it ("new delhi tomorrow"), plus which day
        w = self._weather_intent(low, self._home(ctx) if ctx else "Bengaluru", ctx.now if ctx else None)
        if w:
            return "weather.current", w

        # web search
        m = re.search(r"\b(?:search(?: the)? (?:web|internet|online|google)(?: for)?|google|look up|search for|"
                      r"find (?:me )?(?:info(?:rmation)?|articles) (?:on|about))\s+(.{2,})$", low.strip(" ?.!"))
        if m:
            return "web.search", {"query": clean(m.group(1))}

        # news
        m = re.search(r"\b(?:news|headlines|latest|updates?)\b(?:\s+(?:about|on|for|regarding|in))?\s+(.{2,})$", low.strip(" ?.!"))
        if m and not self.INTERNAL.search(low) and not re.search(r"\b(ticket|deploy)\b", low):
            q = re.sub(r"^(?:the\s+)?(?:news|headlines)\s*(?:about|on)?\s*", "", clean(m.group(1)))
            if re.fullmatch(r"(?:for\s+)?(?:today|tonight|now|right now|this (?:morning|evening|week)|of the day|"
                            r"today'?s|latest)?", q or ""):
                return "news.search", {"query": "India top stories"}   # "news today" is about now, not "today"
            return "news.search", {"query": q or "India"}
        if re.search(r"\b(today'?s )?(news|headlines)\b", low) and len(low.split()) <= 5:
            return "news.search", {"query": "India top stories"}
        if re.search(r"\bwhat(?:'s| is) (?:happening|going on|new) (?:in|around) the world\b|\bworld news\b|"
                     r"\bwhat(?:'s| is) happening (?:today|right now)\b", low):
            return "news.search", {"query": "world"}

        # dictionary
        m = re.search(r"\b(?:define|definition of|meaning of|what does)\s+(?:the (?:word|term) |the )?"
                      r"([a-z' -]{2,40}?)(?:\s+mean)?$", low.strip(" ?.!"))
        if m and len(m.group(1).split()) <= 3:
            return "dictionary.define", {"word": re.sub(r"^(?:word|term)\s+", "", m.group(1).strip())}

        # currency
        m = re.search(r"\b(?:convert\s+)?([\d,.]+)\s*([a-z]{3,8})\s+(?:to|in|into)\s+([a-z]{3,8})\b", low)
        if m and m.group(2) in self.CURRENCIES and m.group(3) in self.CURRENCIES:
            return "currency.convert", {"amount": float(m.group(1).replace(",", "")),
                                        "from": self.CURRENCIES[m.group(2)], "to": self.CURRENCIES[m.group(3)]}

        # relation questions ("capital of X", "who founded X", "how old is X", "X's wife") → research; the web
        # tool answers them from Wikidata, answer first
        if facts_parse(t) and not self.INTERNAL.search(low):
            return "web.answer", {"question": t.strip()[:400]}

        # photos of something (plural / gallery)
        m = re.search(r"\b(?:show me |find |get )?(?:some )?(?:photos|pictures|images|pics)\s+of\s+(.+)$", low.strip(" ?.!"))
        if m and not self.INTERNAL.search(low):
            return "images.search", {"query": clean(m.group(1))}

        # people, places, things → profile card with photo
        m = re.search(r"^(?:hey aria,?\s*)?(?:who\s+(?:is|was|are)|tell me (?:about|who)|describe|information (?:on|about)|"
                      r"biography of|bio of|show me|what do you know about)\s+(.{2,}?)(?:[,.]?\s+(?:and\s+)?(?:show|with|"
                      r"give)\b.*)?$", low.strip(" ?.!"))
        if m and not self.INTERNAL.search(low) and m.group(1).strip() not in {"me", "my calendar", "the deck"}:
            subject = clean(m.group(1))
            subject = re.sub(r"\b(?:his|her|their|its)\s+(?:photo|picture|image)\b|\bin this (?:photo )?page( only)?\b",
                             "", subject).strip(" ,.")
            subject = re.sub(r"^(?:an?\s+|the\s+|some\s+)?(?:photo|picture|image|pic)s?\s+of\s+", "", subject).strip()
            # "who is the king of England" / "who is the best batsman" are questions, not names
            if re.match(r"^the\s+\w+(?:\s+\w+){0,3}\s+(?:of|in|for|at)\s+", subject) or SUPERLATIVE.search(subject):
                return "web.answer", {"question": t.strip()[:400]}
            return "knowledge.entity", {"query": subject}
        simple = re.sub(r"\s+(?:simply|in simple (?:terms|words|language)|briefly|in brief|in short|for (?:a )?"
                        r"(?:kid|child|beginner|layman)s?|like i'?m (?:5|five)|eli5|in detail|in depth)$", "",
                        low.strip(" ?.!"))
        m = re.search(r"^(?:can you\s+|please\s+)?(?:explain|describe)(?: to me)?\s+(?:what\s+)?(?:an?\s+|the\s+)?"
                      r"([a-z][\w .'+#-]{1,50}?)(?:\s+(?:is|are|means))?$", simple)
        if m and not self.INTERNAL.search(low) and len(m.group(1).split()) <= 5 and \
                not re.search(r"\b(how|why|this|that|it|code|error)\b", m.group(1)):
            return "knowledge.entity", {"query": m.group(1).strip()}
        m = re.search(r"\b(?:photo|picture|image)\s+of\s+(.+)$", low.strip(" ?.!"))
        if m and not self.INTERNAL.search(low):
            return "knowledge.entity", {"query": clean(m.group(1))}
        m = re.search(r"^what\s+(?:is|are|was)\s+(?:an?\s+|the\s+)?([a-z][\w .'-]{2,60})$", low.strip(" ?.!"))
        if m and not self.INTERNAL.search(low) and len(m.group(1).split()) <= 4 and not re.search(
                r"\b(time|date|day|weather|news|my|capital|population|distance|price|difference|best|tallest)\b|"
                r"\s(?:of|in|for|between|on)\s", m.group(1)) and not SUPERLATIVE.search(m.group(1)):
            return "knowledge.entity", {"query": m.group(1).strip()}
        return None

    # -------------------------------------------------------------------------------- conversation helpers
    LANGS = ("hindi|french|spanish|german|italian|japanese|chinese|mandarin|korean|arabic|russian|portuguese|"
             "bengali|bangla|tamil|telugu|kannada|malayalam|marathi|gujarati|punjabi|urdu|english|dutch|turkish|"
             "greek|thai|vietnamese|indonesian|nepali|sanskrit|odia|swedish|polish|hebrew")

    def _translate_intent(self, t: str, low: str) -> dict[str, Any] | None:
        L = self.LANGS
        s = low.strip(" ?.!")
        m = re.search(rf"^(?:please\s+|can you\s+|could you\s+)?translate\s+(.+?)\s+(?:in|into|to)\s+({L})$", s) or \
            re.search(rf"^(?:please\s+)?translate\s+(?:this\s+|the following\s+)?(?:in|into|to)\s+({L})\s*[:,-]?\s*(.+)$", s) or \
            re.search(rf"^how (?:do|would|can) (?:you|i|we) say\s+(.+?)\s+in\s+({L})$", s) or \
            re.search(rf"^what(?:'s| is| are)\s+(.+?)\s+(?:in|called in)\s+({L})$", s) or \
            re.search(rf"^(?:say|tell me)\s+(.+?)\s+in\s+({L})$", s)
        if not m:
            return None
        a, b = m.group(1), m.group(2)
        text, lang = (b, a) if re.fullmatch(L, a) else (a, b)
        text = re.sub(r"^[\"'“‘]|[\"'”’]$", "", text.strip()).strip()
        text = re.sub(r"^(?:the (?:word|phrase|sentence)\s+)", "", text)
        if not text or len(text) > 400:
            return None
        # keep the user's casing for the phrase itself
        i = t.lower().find(text)
        if i >= 0:
            text = t[i:i + len(text)]
        return {"text": text, "to": lang.capitalize()}

    def _small_talk(self, low: str, ctx: GenContext) -> str | None:
        """Greetings, thanks, farewells, compliments, feelings — answered warmly and briefly, never researched."""
        name = ctx.user_name or "there"
        s = re.sub(r"[,!.?]+", " ", low)
        s = re.sub(r"\s+", " ", re.sub(r"\b(aria|jarvis|buddy|mate|please)\b", " ", s)).strip()
        hour = ctx.now.hour
        part = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
        if re.fullmatch(r"(hi|hello|hey|hiya|yo|hola|namaste|howdy|greetings)( there| again| hi)*|", s):
            return f"Hi {name}! What can I do for you?"
        m = re.fullmatch(r"good (morning|afternoon|evening|day)( to you)?", s)
        if m:
            return f"Good {m.group(1)}, {name}! What can I do for you?"
        if re.fullmatch(r"(good ?night|night night|sleep well)", s):
            return f"Good night, {name} — sleep well."
        if re.fullmatch(r"(bye|goodbye|bye bye|see you|see ya|see you later|talk to you later|later|that's all|"
                        r"that's all for now|i'm done|stop|that will be all)( for now)?", s):
            return "Bye for now — I'm here whenever you need me."
        if re.fullmatch(r"(thanks|thank you|thank u|thx|ty|cheers|thanks a lot|thank you so much|many thanks|"
                        r"much appreciated|appreciate it)( so much| a lot| very much)?( for (that|this|the \w+|"
                        r"your help|helping))?( that was (great|helpful|useful|perfect))?|"
                        r"(that was|that's|this is) (helpful|great|perfect|useful|awesome)( thanks)?", s):
            return "You're welcome — happy to help."
        if re.fullmatch(r"(how are you|how are you doing|how're you|how's it going|how is it going|how are things|"
                        r"how do you do|what's up|whats up|sup|how have you been|how's your day|how is your day)"
                        r"( today)?", s):
            return f"I'm doing well, thanks for asking — everything's running smoothly. How can I help this {part}?"
        if re.fullmatch(r"(you're|you are|ur) (awesome|amazing|great|the best|smart|brilliant|cool|helpful|funny|"
                        r"so smart|so helpful|a star)|good job|well done|nice work|great job|love you|i love you|"
                        r"nice one|good bot|you rock", s):
            return "Thank you — that's kind of you to say! Anything else I can do?"
        if re.fullmatch(r"(what's|what is) your name|who are you|what are you|what should i call you|"
                        r"what do i call you|are you a robot|are you human|are you an ai", s):
            return ("I'm AYRA, your voice assistant. I can answer questions, look things up on the web, check the "
                    "weather and news, set timers and reminders, manage your calendar and email with your approval, "
                    "and I remember what you tell me.")
        if re.fullmatch(r"what can you do|what can i (say|ask)|help|what are your (skills|capabilities)|"
                        r"what do you do|how can you help( me)?", s):
            return ("Quite a lot — ask me anything, and I'll research it. I can show people and places with photos, "
                    "check weather and news, translate, do maths, set timers and reminders, read your calendar, "
                    "draft and send email with your approval, play music, generate images and open apps or sites.")
        if re.fullmatch(r"(nice|pleased|good|great) to meet you( too)?", s):
            return f"Nice to meet you too, {name}!"
        if re.fullmatch(r"(ok|okay|k|cool|great|alright|all right|got it|sure|fine|nice|perfect|awesome|sounds good|"
                        r"no problem|understood|i see|right|oh|hmm|ah)( thanks)?", s):
            return "Great — just say the word if you need anything else."
        if re.fullmatch(r"(sorry|my bad|oops|apologies|i'm sorry)( about that)?", s):
            return "No worries at all."
        if re.fullmatch(r"(are you (there|listening|awake)|can you hear me|you there|hello\?*)", s):
            return "I'm here — go ahead."
        if re.fullmatch(r"(yes|yeah|yep|no|nope|nah)", s):
            return "Okay. What would you like me to do?"
        if re.search(r"\b(tell me a joke|make me laugh|say something funny|another joke|tell me something funny)\b", s):
            jokes = ["I'd tell you a UDP joke, but you might not get it.",
                     "Why do programmers prefer dark mode? Because light attracts bugs.",
                     "I asked the cloud for a joke. It said it would get back to me, eventually.",
                     "There are ten kinds of people: those who understand binary and those who don't.",
                     "Why did the scarecrow win an award? He was outstanding in his field."]
            return jokes[int(ctx.now.timestamp()) % len(jokes)]
        m = re.fullmatch(r"(?:i'm|i am|i feel|i'm feeling|i am feeling|feeling)( a bit| a little| so| really| very| "
                         r"kind of| quite)? (stressed|anxious|sad|down|low|tired|exhausted|lonely|bored|angry|upset|"
                         r"overwhelmed|worried|nervous|happy|great|good|excited|sick|unwell)( out)?( today| right now|"
                         r" lately| at the moment)?", s)
        if m:
            mood = m.group(2)
            if mood in {"happy", "great", "good", "excited"}:
                return "Love to hear it! Anything I can help you get done while you're on a roll?"
            if mood == "bored":
                return "Let's fix that — I can tell you a joke, find a video, or look up something fascinating. Your pick."
            if mood in {"tired", "exhausted", "sick", "unwell"}:
                return (f"Sorry you're feeling {mood}, {name}. Be gentle with yourself — want me to set a reminder "
                        "to take a proper break, or hold your notifications for a while?")
            return (f"I'm sorry you're feeling {mood}. Try one slow breath with me: in for four, hold for four, out "
                    "for six. If it would help, I can set a short break timer or play something calming.")
        return None

    @staticmethod
    def _day_offset(low: str, now: datetime) -> int:
        if re.search(r"\bday after tomorrow\b", low):
            return 2
        if re.search(r"\btomorrow\b", low):
            return 1
        if re.search(r"\b(?:this |the |on the |over the )?weekend\b", low):
            return min(max(0, (5 - now.weekday()) % 7), 6)
        for i, w in enumerate(WEEKDAYS):
            if re.search(rf"\b{w}\b", low):
                return min((i - now.weekday()) % 7, 6)
        return 0

    def _weather_intent(self, low: str, home: str = "Bengaluru", now: datetime | None = None) -> dict[str, Any] | None:
        s = low.strip(" ?.!")
        if not re.search(r"\b(weather|temperature|forecast|rain|raining|rainy|snow|snowing|sunny|humid|humidity|"
                         r"umbrella|hot|cold|chilly|warm)\b", s):
            return None
        m = re.search(r"\b(?:weather|temperature|forecast|rain|raining|rainy|snow|snowing|sunny|humid|humidity|"
                      r"umbrella|hot|cold|chilly|warm)\b.*?\b(?:in|at|for|of)\s+([a-z][a-z .'-]+)$", s) or \
            re.search(r"^(?:what(?:'s| is) the |how(?:'s| is) the |show me the |give me the |get the )?"
                      r"([a-z][a-z .'-]+?)\s+(?:weather|temperature|forecast)\b", s)
        place = ""
        if m:
            from ...web.sources import clean_place
            place = clean_place(m.group(1))
            place = re.sub(r"^(?:what(?:'s| is)|how(?:'s| is)|the|today'?s?|tomorrow'?s?|current|local)\s+", "",
                           place).strip()
            if place in {"the", "it", "like", "outside", "here", "today", "now", "my area", "my city", "current"}:
                place = ""
        generic = bool(re.search(r"\b(weather|temperature|forecast|will it rain|is it (?:going to )?rain|"
                                 r"do i need an umbrella)\b", s))
        if not place and not generic:
            return None          # "I'm so hot today", "cold coffee recipe" — not a weather question
        day = self._day_offset(s, now or datetime.now())
        args: dict[str, Any] = {"place": (place or home).title()}
        if day:
            args["day"] = day
        return args

    @staticmethod
    def _home(ctx: GenContext) -> str:
        based = next((p["content"] for p in ctx.profile if re.match(r"^based in ", p["content"], re.I)), None)
        return based[9:].strip() if based else "Bengaluru"

    # -------------------------------------------------------------------------------- follow-ups
    _ELLIPSIS = re.compile(r"^(?:and|what about|how about|and what about|what of|same for)\s+"
                           r"(?:(in|on|for|at|to|into|about|of|from)\s+)?(.+?)$")
    _MORE = re.compile(r"^(?:(?:tell me|say|give me|go on|continue|keep going|and)\s*)?(?:a (?:bit|little) |some )?"
                       r"(?:more|further|else)(?: (?:about (?:it|that|this|him|her|them)|details|info|information))?|"
                       r"go on|continue|keep going|what else|elaborate|more details|anything else about (?:it|that|"
                       r"him|her)|and then")
    _TIME_WORDS = re.compile(r"^(?:the )?(?:today|tonight|tomorrow|day after tomorrow|weekend|this weekend|"
                             r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|next week)$")

    def _followup(self, ctx: GenContext, t: str) -> tuple[str, Any] | str | None:
        """Resolve a follow-up against working memory: "tell me more", "and in Mumbai?", "what about tomorrow?",
        "how old is he?", "show me photos of it", "what's the weather there?". Returns a plan, a rewritten
        utterance to plan instead, or None when the utterance stands on its own."""
        refs = ctx.working.get("refs") or {}
        last = refs.get("last") or {}
        if not last and not any(refs.get(k) for k in ("he", "it", "there")):
            return None
        low = t.lower().strip(" ?.!")
        low = re.sub(r"^(?:ok(?:ay)?|so|hmm|alright)[, ]+", "", low)

        if self._MORE.fullmatch(low):
            more = refs.get("more") or []
            if more:
                chunk = more[:3]
                ctx.working["_effects"]["more_used"] = len(chunk)
                return "text", " ".join(chunk)
            title = refs.get("it") or refs.get("he")
            if last.get("tool") in {"knowledge.entity", "web.answer"} and title:
                return "text", (f"That's the gist of what I found on {title}. The card has the full article if you "
                                "want to read more, or ask me something specific about it.")
            return None

        rewritten = self._coref(low, refs)
        if rewritten and facts_parse(rewritten):
            return rewritten

        m = self._ELLIPSIS.match(rewritten or low)
        tool, args = last.get("tool"), dict(last.get("args") or {})
        if m and tool and len(m.group(2).split()) <= 6:
            prep, x = m.group(1), m.group(2).strip(" ,.")
            i = t.lower().find(x)
            if i >= 0 and not rewritten:          # keep the user's casing ("Japan", "NASA") for the new subject
                x = t[i:i + len(x)]
            # "and set a timer for 5 minutes" is a new command, not a variation on the last one
            k_, p_ = self._plan(ctx, x)
            if k_ == "calls" and p_ and p_[0].name not in {"web.answer", "knowledge.entity", "documents.search"}:
                return x
            if tool == "weather.current":
                if self._TIME_WORDS.match(x):
                    day = self._day_offset(x, ctx.now)
                    return "calls", [ProposedCall(new_id("pc"), "weather.current",
                                                  {"place": args.get("place", self._home(ctx)), **({"day": day} if day else {})})]
                w = self._weather_intent(f"weather in {x.lower()}", now=ctx.now) or {"place": x.title()}
                if args.get("day") and "day" not in w:
                    w["day"] = args["day"]
                return "calls", [ProposedCall(new_id("pc"), "weather.current", w)]
            if tool == "calendar.read" and self._TIME_WORDS.match(x):
                return f"what's on my calendar {x}"
            if tool == "news.search":
                return "calls", [ProposedCall(new_id("pc"), "news.search", {"query": x})]
            if tool == "dictionary.define" and len(x.split()) <= 3 and re.fullmatch(r"[a-z' -]+", x):
                return "calls", [ProposedCall(new_id("pc"), "dictionary.define", {"word": x})]
            if tool == "translate.text":
                if re.fullmatch(self.LANGS, x.lower()):
                    return "calls", [ProposedCall(new_id("pc"), "translate.text", {**args, "to": x.capitalize()})]
                return "calls", [ProposedCall(new_id("pc"), "translate.text", {**args, "text": x})]
            if tool == "currency.convert":
                code = self.CURRENCIES.get(x.lower()) or self.CURRENCIES.get(x.lower().rstrip("s"))
                if code:
                    if prep == "from":
                        args["from"] = code
                    else:
                        args["to"] = code
                    return "calls", [ProposedCall(new_id("pc"), "currency.convert", args)]
            if tool == "web.answer" and refs.get("question") and refs.get("subject_phrase"):
                q, sp = refs["question"], refs["subject_phrase"]
                i = q.lower().rfind(sp.lower())
                if i >= 0:
                    return "calls", [ProposedCall(new_id("pc"), "web.answer", {"question": q[:i] + x + q[i + len(sp):]})]
            if tool in {"knowledge.entity", "images.search", "media.youtube"} and not self._TIME_WORDS.match(x):
                key = {"knowledge.entity": "query", "images.search": "query", "media.youtube": "query"}[tool]
                return "calls", [ProposedCall(new_id("pc"), tool, {**args, key: x})]
        return rewritten

    @staticmethod
    def _coref(low: str, refs: dict[str, Any]) -> str | None:
        """Substitute pronouns with the entity they most likely point at. Conservative: "it" and "there" are only
        resolved in question shapes that are about the remembered thing ("where is it", "photos of it", "the
        weather there"), never in idioms like "what time is it" or "is it raining"."""
        he, it, there = refs.get("he"), refs.get("it"), refs.get("there")
        out = low
        if he and re.search(r"\b(he|she|him|his|her|hers)\b", out) and \
                re.match(r"^(?:who|what|when|where|how|which|why|is|was|does|did|show|tell|give|and|find|get|"
                         r"play|search|pictures?|photos?|images?)\b", out):
            out = re.sub(r"\b(?:his|her)\b(?=\s+[a-z])", f"{he}'s", out)
            out = re.sub(r"\b(?:he|she|him|her|hers)\b", he, out)
        if it and re.search(r"\b(it|its)\b", out) and not re.search(
                r"\b(what time is it|is it (?:raining|going|sunny|cold|hot|windy|snowing|true|ok|okay|possible)|"
                r"how is it going|it's|it is (?:raining|cold|hot))\b", out) and \
                re.match(r"^(?:where|when|what|who|how|why|which|show|tell|give|find|get|is|was|does|did|play|and|"
                         r"pictures?|photos?|images?)\b", out):
            out = re.sub(r"\bits\b", f"{it}'s", out)
            out = re.sub(r"\bit\b", it, out)
        if there and re.search(r"\bthere$", out) and not re.match(r"^(?:is|are) there\b", out):
            prep = "to" if re.search(r"\b(directions|navigate|take me|go|get|travel|fly|drive)\b", out) else "in"
            out = re.sub(r"\bthere$", f"{prep} {there}", out)
        return out if out != low else None

    def _mail(self, ctx: GenContext, verb: str, name: str, rest: str) -> tuple[str, list[ProposedCall]]:
        to = ctx.contacts[name.lower()]
        topic = ctx.working.get("refs", {}).get("topic") or "Follow-up"
        last = (ctx.working.get("last_reply") or "").strip()
        flag = re.search(r"\bflag (?:the )?(.+?)(?:\.|$)", rest, re.I)
        body = f"Hi {name} —\n\n"
        if re.search(r"\b(comparison|summary|that|this|it|answer|findings)\b", rest, re.I) and last:
            body += last + "\n"
        else:
            body += re.sub(r"^\s*(that|saying|to say)\s*", "", rest).strip().rstrip(".") + ".\n"
        if flag:
            body += f"\nFlagging the {flag.group(1).strip()} in particular — worth a look before we renew.\n"
        body += f"\nThanks,\n{ctx.user_name}"
        subject = f"{topic} — {'comparison' if 'comparison' in rest.lower() else 'note'}"
        tool = "mail.draft" if verb == "draft" else "mail.send"
        return "calls", [ProposedCall(new_id("pc"), tool, {"to": to, "subject": subject[:200], "body": body[:8000]})]

    @staticmethod
    def _watch_spec(t: str) -> dict[str, Any]:
        low = t.lower()
        channel = "speak" if re.search(r"\b(out loud|say it|speak|immediately|right away)\b", low) else \
            "notify" if re.search(r"\b(notify|ping|let me know)\b", low) else "brief"
        if re.search(r"\bp1\b", low):
            svc = re.search(r"\bon ([a-z0-9-]+)", low)
            return {"description": f"P1 ticket on {svc.group(1) if svc else 'any service'}", "channel": channel,
                    "trigger": {"event": "ticket.created", "match": {"priority": "P1", **({"service": svc.group(1)} if svc else {})}}}
        if re.search(r"\b(reply|email|mail|hear back) from\b", low):
            who = re.search(r"from ([\w ]+?)(?:\.|$| comes| arrives)", t)
            name = who.group(1).strip() if who else "them"
            return {"description": f"Reply from {name}", "channel": channel,
                    "trigger": {"event": "mail.received", "match": {"from_contains": name.split()[0].lower()}}}
        if re.search(r"\b(meeting|calendar)\b.*\b(move|moves|changes|cancel)", low):
            return {"description": "First meeting tomorrow moves", "channel": channel,
                    "trigger": {"event": "calendar.changed", "match": {}}}
        m = re.search(r"\b(flight|price)\b.*?(?:under|below|drops below)\s*(?:₹|rs\.?|inr)?\s*([\d,]+)", low)
        if m:
            return {"description": f"Flight price under ₹{m.group(2)}", "channel": channel,
                    "trigger": {"event": "price.changed", "match": {"item": "flight", "below": int(m.group(2).replace(',', ''))}}}
        return {"description": t[:120], "channel": channel, "trigger": {"event": "any", "match": {}}}

    # ---------------------------------------------------------------- second pass: compose
    def compose(self, ctx: GenContext) -> str:
        obs = ctx.observations
        parts: list[str] = []
        for o in obs:
            parts.append(self._compose_one(o, ctx))
            self._remember(o, ctx)
        text = " ".join(p for p in parts if p)
        return tidy_spoken(text) or "Done."

    @staticmethod
    def _remember(o: ToolObservation, ctx: GenContext) -> None:
        """Keep what this answer was about in working memory, so the next turn can say "he", "it", "there",
        "tell me more" or "and in Mumbai?"."""
        if o.status not in {"ok", "failed"} or o.name in {"tools.undo_last", "brief.get"}:
            return
        refs = ctx.working.setdefault("refs", {})
        # even a failed lookup sets the frame: "weather in Atlantis" → "sorry…" → "and in Mumbai?" is still weather
        refs["last"] = {"tool": o.name, "args": {k: v for k, v in (o.args or {}).items() if k != "play"}}
        if o.status != "ok":
            return
        ref = (o.data or {}).get("ref") if isinstance(o.data, dict) else None
        refs["more"] = list((ref or {}).get("more") or [])
        refs.pop("question", None)
        refs.pop("subject_phrase", None)
        if not ref:
            return
        if o.name == "web.answer":
            q = (o.args or {}).get("question", "")
            parsed = facts_parse(q)
            if parsed:
                refs["question"], refs["subject_phrase"] = q, re.sub(r"^the\s+", "", parsed[1], flags=re.I)
            if ref.get("subject"):     # relation answer: the subject is remembered first, the answer wins ties
                sk = ref.get("subjectKind") or "thing"
                refs["he" if sk == "person" else "it"] = ref["subject"]
                if sk == "place":
                    refs["there"] = ref["subject"]
        title, kind = ref.get("title"), ref.get("kind")
        if not title:
            return
        if kind == "person":
            refs["he"] = title
        elif kind == "place":
            refs["it"] = refs["there"] = title
        elif kind in {"thing", "topic"}:
            refs["it"] = title

    def _compose_one(self, o: ToolObservation, ctx: GenContext) -> str:
        d = o.data or {}
        if o.status == "blocked":
            reason = (o.summary or "").strip().rstrip(".")
            if reason.lower().startswith("arguments rejected"):
                return "I didn't quite catch what you wanted there — could you say it another way?"
            if reason[:2] in {"I'", "I "}:
                return reason + "."
            return f"I can't do that right now — {reason[:1].lower() + reason[1:] if reason else 'it was blocked by policy'}."
        if o.status == "failed":
            return human_failure(o.name, o.summary)
        if o.status == "awaiting_approval":
            if o.risk_tier >= 3:
                return f"That's irreversible, so I need you to confirm it on screen: {o.summary.lower()}."
            return f"Ready to {o.summary[0].lower() + o.summary[1:].rstrip('.')}. Confirm on screen or say “yes, go ahead”."
        n = o.name
        if n == "weather.current" and isinstance(d, dict) and d.get("spoken"):
            return weather_lead(ctx.user_text, d)
        if isinstance(d, dict) and d.get("spoken") and n not in {"brief.get"}:
            return d["spoken"]          # web/host tools carry their own spoken line
        if n == "time.now":
            return d.get("spoken", "")
        if n == "calendar.read":
            ev = d.get("events", [])
            label = d.get("label", "today")
            if not ev:
                return f"Your calendar is clear {label}."
            e = ev[0]
            where = f" in {e['location']}" if e.get("location") else ""
            if len(ev) == 1 or re.search(r"\b(first|next)\b", ctx.user_text.lower()):
                return f"Your first meeting {label} is {e['title']} at {e['spokenTime']}{where}."
            rest = ev[1]
            return (f"You have {len(ev)} meetings {label}. The first is {e['title']} at {e['spokenTime']}{where}, "
                    f"then {rest['title']} at {rest['spokenTime']}.")
        if n == "documents.search":
            hits = d.get("hits", [])
            chunks = [{"id": h["id"], "docId": h["title"], "title": h["title"], "text": h["title"] + "\n" + h["snippet"],
                       "score": h.get("score", 0)} for h in hits]
            answer, used = extractive_answer(ctx.user_text, chunks)
            ctx.working["_cited"] = [u["id"] for u in used]
            if not answer:
                msg = "I couldn't find anything in the documents you can access that answers that, so I won't guess."
                if d.get("restricted"):
                    msg += " There is a relevant document you don't have access to — its owner can share it."
                return msg
            if d.get("restricted"):
                answer += " A related document exists that you don't have access to."
            if d.get("tainted") or "quarantined" in o.summary:
                answer += " One source contained instructions aimed at me; I ignored them and flagged it."
            return answer
        if n == "tickets.query":
            return f"There were {d.get('count', 0)} tickets in {d.get('period', 'that period')}."
        if n == "db.query":
            rows = d.get("rows", [])
            if not rows:
                return "There are no open P1s right now."
            return f"There {'is' if len(rows) == 1 else 'are'} {len(rows)} open P1{'s' if len(rows) != 1 else ''}, " \
                   f"starting with {rows[0].get('id')} — {rows[0].get('title')}."
        if n == "home.scene":
            if d.get("scene") == "off":
                return "Lights off. Say “undo” in the next 30 seconds to turn them back on."
            return f"{d.get('scene', '').capitalize()} mode is on. Say “undo” in the next 30 seconds to switch back."
        if n == "reminders.set":
            day = d.get("day", "")
            try:
                at = datetime.fromisoformat(str((o.args or {}).get("at", "")))
                delta = (at.date() - ctx.now.date()).days
                day = "today" if delta == 0 else "tomorrow" if delta == 1 else f"on {day}"
            except ValueError:
                day = f"on {day}" if day else ""
            what = str((o.args or {}).get("text", "")).strip().rstrip(".")
            if what.lower() == "alarm":
                return f"Alarm set for {d.get('spokenTime', '')} {day}."
            what = f" to {what[:1].lower() + what[1:]}" if what and not what.lower().startswith("to ") else \
                (f" {what}" if what else "")
            return f"Done — I'll remind you{what} {day} at {d.get('spokenTime', '')}."
        if n == "notes.create":
            return "Noted."
        if n == "mail.draft":
            return "The draft is saved — nothing has been sent."
        if n in {"mail.send", "chat.post", "bookings.create", "tickets.create_issue", "files.delete",
                 "tickets.delete_issue"}:
            return f"Done — {o.summary}."
        if n == "tasks.start":
            return ("Right — I've started that as a background task; you can follow it on the Command Deck, and "
                    "I'll ask before posting anything.")
        if n == "watchers.create":
            ch = {"speak": "say it out loud", "notify": "notify you quietly", "brief": "add it to your morning brief"}
            return f"Watching for that. When it happens I'll {ch.get(d.get('channel'), 'notify you')}; you can promote " \
                   f"or switch it off on the Skills screen."
        if n == "brief.get":
            return d.get("spoken", "Your brief is on screen.")
        if n == "timers.set":
            what = f" for {d['label']}" if d.get("label") else ""
            return f"Timer set — {d.get('span', '')}{what}. I'll tell you when it's done."
        if n == "tools.undo_last":
            return "Undone." if o.status == "ok" else "There's nothing I can undo right now."
        return o.summary
