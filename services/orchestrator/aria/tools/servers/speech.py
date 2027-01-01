"""Speech tools — how AYRA says things.

  speech.set_pronunciation   "pronounce Koramangala as Kora-mung-ala" → a user lexicon entry, applied by every voice
                             engine from the next sentence. `remove: true` deletes the entry (also the undo path)."""
from __future__ import annotations

from ...perception import lexicon
from .base import ToolContext, ToolError, ToolResult, tool


def _strip_quotes(v: object) -> str:
    return str(v or "").strip().strip("\"'“”‘’").strip()


@tool("speech.set_pronunciation")
async def set_pronunciation(args, ctx: ToolContext) -> ToolResult:
    word = _strip_quotes(args.get("word"))
    voice = str(args.get("voice") or "").strip() or None
    if args.get("remove"):
        try:
            previous = lexicon.delete_entry(word, voice)
        except lexicon.LexiconError as e:
            raise ToolError(str(e)) from e
        if previous is None:
            return ToolResult(summary=f"no pronunciation saved for {word}",
                              data={"word": word, "removed": False,
                                    "spoken": f"I didn't have a special pronunciation for {word}."})
        return ToolResult(summary=f"pronunciation of {word} removed",
                          data={"word": word, "removed": True,
                                "spoken": f"Okay — I'll go back to saying {word} the usual way."},
                          compensation={"word": word, "say_as": previous, **({"voice": voice} if voice else {})})
    say_as = _strip_quotes(args.get("say_as"))
    try:
        saved = lexicon.set_entry(word, say_as, voice)
    except lexicon.LexiconError as e:
        raise ToolError(str(e)) from e
    prev = saved["previous"]
    comp = ({"word": saved["word"], "say_as": prev} if prev else {"word": saved["word"], "remove": True})
    if voice:
        comp["voice"] = voice
    return ToolResult(
        summary=f"pronounce {saved['word']} as {saved['sayAs']}",
        data={"word": saved["word"], "sayAs": saved["sayAs"], "voice": voice, "previous": prev,
              # spoken through the same lexicon, so the user hears the new pronunciation straight away
              "spoken": f"Got it — from now on I'll say {saved['word']}."},
        episode=f"User taught the pronunciation of {saved['word']} ({saved['sayAs']}).",
        compensation=comp)
