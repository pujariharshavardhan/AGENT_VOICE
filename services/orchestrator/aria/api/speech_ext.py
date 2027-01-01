"""Pronunciation dictionary endpoints (speech-language-lexicon).

  GET    /v1/tts/lexicon                     → {entries: [{word, sayAs, voice}], builtin: [{word, sayAs}]}
  PUT    /v1/tts/lexicon   {word, sayAs, voice?}  → the saved entry (replaces the same word, any case)
  DELETE /v1/tts/lexicon?word=…&voice=…      → {removed: bool, previous}
  POST   /v1/tts/lexicon/preview {text, voice?}   → {spoken} — the text exactly as a voice would read it

Entries apply to every voice engine on the next sentence (tts.prepare); `voice` limits an entry to one voice id."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AliasChoices, BaseModel, Field

from ..db import User
from ..perception import lexicon
from ..security import audit
from .deps import current_user

router = APIRouter(prefix="/v1/tts", tags=["speech"])


class LexiconIn(BaseModel):
    word: str = Field(min_length=1, max_length=lexicon.MAX_WORD)
    say_as: str = Field(min_length=1, max_length=lexicon.MAX_SAY, validation_alias=AliasChoices("sayAs", "say_as"))
    voice: str | None = Field(default=None, max_length=80)


class PreviewIn(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    voice: str | None = Field(default=None, max_length=80)


@router.get("/lexicon")
async def get_lexicon(user: User = Depends(current_user)) -> dict[str, Any]:
    return {"entries": lexicon.list_entries(), "builtin": lexicon.builtin_entries()}


@router.put("/lexicon")
async def put_lexicon(body: LexiconIn, user: User = Depends(current_user)) -> dict[str, Any]:
    try:
        saved = lexicon.set_entry(body.word, body.say_as, body.voice or None)
    except lexicon.LexiconError as e:
        raise HTTPException(422, str(e))
    audit.write(actor=user.id, agent="human", tool="speech.set_pronunciation",
                args={"word": saved["word"], "voice": saved["voice"]}, decision="allow", rule_id="settings_lexicon",
                ok=True, result_summary=f"{saved['word']} → {saved['sayAs']}")
    return saved


@router.delete("/lexicon")
async def delete_lexicon(word: str = Query(min_length=1, max_length=lexicon.MAX_WORD),
                         voice: str | None = Query(default=None, max_length=80),
                         user: User = Depends(current_user)) -> dict[str, Any]:
    try:
        previous = lexicon.delete_entry(word, voice or None)
    except lexicon.LexiconError as e:
        raise HTTPException(422, str(e))
    if previous is None:
        raise HTTPException(404, "no pronunciation saved for that word")
    audit.write(actor=user.id, agent="human", tool="speech.set_pronunciation",
                args={"word": word, "voice": voice, "remove": True}, decision="allow", rule_id="settings_lexicon",
                ok=True, result_summary=f"removed {word}")
    return {"removed": True, "previous": previous}


@router.post("/lexicon/preview")
async def preview(body: PreviewIn, user: User = Depends(current_user)) -> dict[str, str]:
    from ..perception import tts
    return {"spoken": tts.prepare(body.text, body.voice)}
