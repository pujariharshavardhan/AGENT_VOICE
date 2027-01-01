"""speech-language-lexicon: language-following voice (Hindi / Indian scripts), user pronunciation dictionary.

Covers script detection, Piper voice choice by language (installed voices mocked in tmp), Aoede staying the English
default, Gemini languageCode, lexicon layering / mtime invalidation / whole-word matching, the lexicon API and the
speech.set_pronunciation tool."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aria.perception import cloud, gemini_tts, lang, lexicon, normalize, tts
from aria.tools.servers import speech as speech_tools  # noqa: F401  (registers the handler)
from aria.tools.servers.base import HANDLERS, ToolContext, ToolError

SKILLS = Path(__file__).resolve().parent.parent / "skills"


@pytest.fixture(autouse=True)
def _no_cloud_tts(monkeypatch):
    """Never reach ElevenLabs / OpenAI from these tests, whatever the local .env configures."""
    monkeypatch.setattr(cloud.providers, "tts", lambda *a, **k: {"provider": "none", "configured": False,
                                                                  "voice": None, "model": None})


@pytest.fixture
def lex(tmp_path, monkeypatch):
    p = tmp_path / "lexicon.json"
    monkeypatch.setattr(lexicon, "LEXICON_PATH", p)
    lexicon.invalidate()
    yield p
    lexicon.invalidate()


def _write(p: Path, data: dict) -> None:
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # make sure the stamp moves even on coarse-mtime filesystems
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def _ctx() -> ToolContext:
    return ToolContext(user_id="u_test", user_name="Test", user_email="", groups=["all"], tz="Asia/Kolkata")


# ------------------------------------------------------------------------------------------ script detection
def test_detect_script_by_unicode_block():
    assert lang.detect_script("नमस्ते, आप कैसे हैं?") == "hi"
    assert lang.detect_script("வணக்கம், எப்படி இருக்கிறீர்கள்") == "ta"
    assert lang.detect_script("నమస్కారం") == "te"
    assert lang.detect_script("নমস্কার, কেমন আছেন") == "bn"
    assert lang.detect_script("ನಮಸ್ಕಾರ") == "kn"
    assert lang.detect_script("નમસ્તે") == "gu"
    assert lang.detect_script("ਸਤ ਸ੍ਰੀ ਅਕਾਲ") == "pa"
    assert lang.detect_script("നമസ്കാരം") == "ml"
    assert lang.detect_script("Hello there, how are you?") == "en"
    # a Hindi sentence with one English brand name is still Hindi
    assert lang.detect_script("मैंने आपका YouTube वीडियो खोल दिया है") == "hi"


def test_detect_script_is_none_when_ambiguous():
    assert lang.detect_script("") is None
    assert lang.detect_script("12345 ... !!!") is None
    assert lang.detect_script("a") is None
    assert lang.detect_script("hello नमस्ते") is None            # half and half: no opinion
    assert lang.detect_script("நமஸ்தே नमस्ते") is None            # two Indic scripts evenly


def test_speech_lang_prefers_script_then_request():
    assert lang.speech_lang("नमस्ते दोस्त", None) == "hi-IN"
    assert lang.speech_lang("नमस्ते दोस्त", "en-IN") == "hi-IN"   # the text wins over a stale English request
    assert lang.speech_lang("नमस्कार मित्रा", "mr-IN") == "mr-IN"  # Devanagari + Marathi request: trust the client
    assert lang.speech_lang("Kaise ho dost", "hi-IN") == "hi-IN"   # romanised Hindi: what the client asked
    assert lang.speech_lang("Hello", "en-GB") is None
    assert lang.speech_lang("Hello", "auto") is None
    assert lang.locale("hi") == "hi-IN" and lang.locale("ta_in") == "ta-IN"


# ----------------------------------------------------------------------------------------- Piper by language
@pytest.fixture
def voices_dir(tmp_path, monkeypatch):
    d = tmp_path / "voices"
    d.mkdir()

    def install(*ids: str) -> None:
        for vid in ids:
            (d / f"{vid}.onnx").write_bytes(b"x")
            (d / f"{vid}.onnx.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(tts, "VOICE_DIR", d)
    return install


def test_piper_voice_follows_language_and_keeps_gender(voices_dir):
    voices_dir("en_GB-jenny_dioco-medium", "en_GB-alan-medium", "hi_IN-pratham-medium", "hi_IN-priyamvada-medium")
    assert tts.local_voice_for("gemini:Aoede", "female", "hi-IN") == "hi_IN-priyamvada-medium"
    assert tts.local_voice_for("gemini:Charon", "male", "hi-IN") == "hi_IN-pratham-medium"
    assert tts.local_voice_for(None, "female", "hi") == "hi_IN-priyamvada-medium"
    # a chosen English Piper voice switches to the same-gender Hindi voice for Hindi text
    assert tts.local_voice_for("en_GB-jenny_dioco-medium", "female", "hi-IN") == "hi_IN-priyamvada-medium"
    # Marathi (Devanagari) can be read by the Hindi voice
    assert tts.local_voice_for(None, "female", "mr-IN") == "hi_IN-priyamvada-medium"
    # English is untouched
    assert tts.local_voice_for("gemini:Aoede", "female", "en-IN") == tts.DEFAULT_VOICE
    assert tts.local_voice_for("gemini:Aoede", "female") == tts.DEFAULT_VOICE
    assert tts.can_read("hi_IN-priyamvada-medium", "नमस्ते दोस्त")
    assert not tts.can_read(tts.DEFAULT_VOICE, "नमस्ते दोस्त")
    assert tts.can_read(tts.DEFAULT_VOICE, "Hello")


def test_piper_falls_back_to_house_voice_without_same_gender_match(voices_dir):
    voices_dir("en_GB-jenny_dioco-medium", "en_GB-alan-medium", "hi_IN-pratham-medium")   # male Hindi only
    assert tts.local_voice_for("gemini:Aoede", "female", "hi-IN") == tts.DEFAULT_VOICE      # never flips gender
    assert tts.local_voice_for(None, "female", "ta-IN") == tts.DEFAULT_VOICE                # no Tamil voice at all


def test_tts_endpoint_uses_hindi_piper_voice_and_refuses_unreadable_script(voices_dir, monkeypatch, lex):
    from aria.api import media

    voices_dir("en_GB-jenny_dioco-medium", "hi_IN-priyamvada-medium")
    monkeypatch.setattr(gemini_tts, "available", lambda: False)
    used: list[str | None] = []
    monkeypatch.setattr(tts, "synthesize", lambda text, voice=None, rate=1.0: used.append(voice) or b"RIFF....WAVE")
    app = FastAPI()
    app.include_router(media.router)
    c = TestClient(app)
    assert c.post("/v1/tts", json={"text": "नमस्ते, मैं आयरा हूँ।"}).status_code == 200
    assert c.post("/v1/tts", json={"text": "Hello there.", "lang": "hi-IN"}).status_code == 200
    assert c.post("/v1/tts", json={"text": "Hello there."}).status_code == 200
    assert used == ["hi_IN-priyamvada-medium", tts.DEFAULT_VOICE, tts.DEFAULT_VOICE]   # Latin text: house voice
    assert c.post("/v1/tts", json={"text": "x", "lang": "not a lang!"}).status_code == 422
    # Tamil text with no Tamil voice installed: 503 so the browser speaks it, not garbage from an English voice
    assert c.post("/v1/tts", json={"text": "வணக்கம் நண்பரே"}).status_code == 503


# --------------------------------------------------------------------------------- Gemini keeps Aoede + language
def test_aoede_stays_the_english_default(monkeypatch):
    monkeypatch.setattr(gemini_tts, "available", lambda: True)
    assert cloud.default_voice() == "gemini:Aoede"
    monkeypatch.setattr(gemini_tts, "available", lambda: False)
    assert cloud.default_voice() == tts.DEFAULT_VOICE == "en_GB-jenny_dioco-medium"


def test_gemini_gets_language_code_with_same_voice(monkeypatch, lex):
    monkeypatch.setattr(gemini_tts, "available", lambda: True)
    calls: list[tuple] = []

    async def fake(text, voice=None, rate=1.0, lang=None):
        calls.append((text, voice, lang))
        return b"RIFF"

    monkeypatch.setattr(gemini_tts, "synthesize", fake)
    asyncio.run(cloud.synthesize("नमस्ते, आज मौसम अच्छा है।"))
    asyncio.run(cloud.synthesize("Hello there.", None, 1.0, lang="ta-IN"))
    asyncio.run(cloud.synthesize("Hello there."))
    assert [c[1] for c in calls] == ["gemini:Aoede"] * 3                    # the same female voice throughout
    assert [c[2] for c in calls] == ["hi-IN", "ta-IN", None]
    assert gemini_tts.language_code("en-IN") is None and gemini_tts.language_code("hi") == "hi-IN"


def test_gemini_request_body_carries_language_code(monkeypatch):
    import httpx
    seen: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(500)

    monkeypatch.setattr(gemini_tts.grounded, "key", lambda: "k-test")
    monkeypatch.setattr(gemini_tts, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    gemini_tts._cache.clear()
    try:
        with pytest.raises(gemini_tts.GeminiTTSError):
            asyncio.run(gemini_tts.synthesize("नमस्ते", "gemini:Aoede", 1.0, lang="hi-IN"))
        sc = seen[0]["generationConfig"]["speechConfig"]
        assert sc["languageCode"] == "hi-IN"
        assert sc["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Aoede"
    finally:
        gemini_tts._client = None
        gemini_tts._down_until = 0.0


# --------------------------------------------------------------------------------------- normalisation by script
def test_english_only_normalisation_skipped_for_indic_script(lex):
    hi = tts.prepare("कीमत ₹500 है, देखें PAY-1042")
    assert "rupees" not in hi and "one zero" not in hi and "500" in hi
    en = tts.prepare("The price is ₹500, see PAY-1042 and the SLA.")
    assert "rupees" in en and "one zero four two" in en and "S L A" in en


def test_normalize_uses_the_lexicon_acronyms():
    assert normalize.SPELL_ACRONYMS["SLA"] == lexicon.ACRONYMS["SLA"]
    assert "S L A" in normalize.normalize_for_speech("the SLA")
    assert "SLA" in normalize.normalize_for_speech("the SLA", acronyms=False)


# --------------------------------------------------------------------------------------------------- lexicon
def test_lexicon_layers_builtin_user_voice(lex):
    _write(lex, {"entries": {"Koramangala": "Kora-mung-ala", "bengaluru": "Bengaa-luru"},
                 "voices": {"gemini:Kore": {"Koramangala": "Kora-man-gala"}}})
    assert lexicon.apply("Meet at Koramangala") == "Meet at Kora-mung-ala"
    assert lexicon.apply("Bengaluru traffic") == "Bengaa-luru traffic"          # user beats built-in
    assert lexicon.apply("Meet at Koramangala", "gemini:Kore") == "Meet at Kora-man-gala"   # voice beats user
    assert lexicon.apply("the API and the GPU") == "the A P I and the G P U"    # built-ins still there
    assert lexicon.apply("Indiranagar") == "Indira nagar"


def test_lexicon_whole_word_case_insensitive_longest_first(lex):
    _write(lex, {"entries": {"Kora": "KOH-rah", "Kora mangala": "LONG", "Ann": "Anne"}})
    assert lexicon.apply("kora mangala and KORA") == "LONG and KOH-rah"
    assert lexicon.apply("Annual report by ann") == "Annual report by Anne"    # no match inside a word
    # short built-in acronyms only match in capitals: ordinary words are left alone
    assert lexicon.apply("ai se baat karo, AI") == "ai se baat karo, A I"


def test_lexicon_cache_invalidates_on_mtime(lex):
    _write(lex, {"entries": {"Ayra": "Eye-ra"}})
    assert lexicon.apply("Hi Koramangala") == "Hi Koramangala"
    _write(lex, {"entries": {"Koramangala": "Kora-mung-ala"}})
    assert lexicon.apply("Hi Koramangala") == "Hi Kora-mung-ala"
    lex.unlink()
    assert lexicon.apply("Hi Koramangala") == "Hi Koramangala"


def test_lexicon_survives_a_corrupt_file(lex):
    lex.write_text("{not json", encoding="utf-8")
    assert lexicon.apply("the API") == "the A P I"


def test_lexicon_applied_on_every_engine(lex, monkeypatch):
    lexicon.set_entry("Koramangala", "Kora-mung-ala")
    assert "Kora-mung-ala" in tts.prepare("Going to Koramangala.")
    seen: list[str] = []

    async def fake(text, voice=None, rate=1.0, lang=None):
        seen.append(text)
        return b"RIFF"

    monkeypatch.setattr(gemini_tts, "available", lambda: True)
    monkeypatch.setattr(gemini_tts, "synthesize", fake)
    asyncio.run(cloud.synthesize("Going to Koramangala."))
    assert "Kora-mung-ala" in seen[0]


def test_lexicon_set_replaces_same_word_any_case_and_deletes(lex):
    lexicon.set_entry("koramangala", "one")
    r = lexicon.set_entry("Koramangala", "two")
    assert r["previous"] == "one"
    assert [e["word"] for e in lexicon.list_entries()] == ["Koramangala"]
    assert lexicon.delete_entry("KORAMANGALA") == "two"
    assert lexicon.delete_entry("Koramangala") is None
    with pytest.raises(lexicon.LexiconError):
        lexicon.set_entry("", "x")
    with pytest.raises(lexicon.LexiconError):
        lexicon.set_entry("word", "x" * 500)


# ------------------------------------------------------------------------------------------- API and the tool
def test_lexicon_api_round_trip(lex, monkeypatch):
    from aria.api import deps, speech_ext

    monkeypatch.setattr(speech_ext.audit, "write", lambda **k: None)
    app = FastAPI()
    app.include_router(speech_ext.router)
    app.dependency_overrides[deps.current_user] = lambda: SimpleNamespace(id="u_test")
    c = TestClient(app)
    r = c.put("/v1/tts/lexicon", json={"word": "Koramangala", "sayAs": "Kora-mung-ala"})
    assert r.status_code == 200 and r.json()["sayAs"] == "Kora-mung-ala"
    body = c.get("/v1/tts/lexicon").json()
    assert body["entries"] == [{"word": "Koramangala", "sayAs": "Kora-mung-ala", "voice": None}]
    assert any(b["word"] == "API" for b in body["builtin"])
    assert c.post("/v1/tts/lexicon/preview", json={"text": "At Koramangala"}).json()["spoken"] == "At Kora-mung-ala"
    assert c.delete("/v1/tts/lexicon", params={"word": "koramangala"}).json()["removed"] is True
    assert c.delete("/v1/tts/lexicon", params={"word": "koramangala"}).status_code == 404
    assert c.put("/v1/tts/lexicon", json={"word": "x", "sayAs": ""}).status_code == 422


def test_tool_writes_an_entry_and_undoes(lex):
    run = lambda args: asyncio.run(HANDLERS["speech.set_pronunciation"](args, _ctx()))  # noqa: E731
    res = run({"word": "Koramangala", "say_as": "Kora-mung-ala"})
    assert json.loads(lex.read_text(encoding="utf-8"))["entries"] == {"Koramangala": "Kora-mung-ala"}
    assert res.compensation == {"word": "Koramangala", "remove": True}
    assert "Kora-mung-ala" in tts.prepare("Koramangala")
    res2 = run({"word": "koramangala", "say_as": "Kora-mangala"})
    assert res2.compensation == {"word": "koramangala", "say_as": "Kora-mung-ala"}
    run(res2.compensation)                                   # undo restores the earlier spelling
    assert lexicon.get_entry("Koramangala") == "Kora-mung-ala"
    run({"word": "Koramangala", "remove": True})
    assert lexicon.get_entry("Koramangala") is None
    with pytest.raises(ToolError):
        run({"word": "Koramangala"})                         # no say_as and not a removal


def test_manifest_matches_handler():
    m = yaml.safe_load((SKILLS / "speech.set_pronunciation.yaml").read_text(encoding="utf-8"))
    assert m["name"] in HANDLERS
    assert m["risk_tier"] == 0 and m["scopes"] == ["speech:write"]
    assert m["compensate"] == m["name"]
    assert set(m["input_schema"]["properties"]) == {"word", "say_as", "voice", "remove"}


def test_default_voice_unchanged_end_to_end(monkeypatch, lex):
    monkeypatch.setattr(gemini_tts, "available", lambda: False)
    assert tts.local_voice_for(None) == tts.DEFAULT_VOICE
    assert tts.local_voice_for("gemini:Aoede", cloud.voice_gender("gemini:Aoede")) == tts.DEFAULT_VOICE
    assert time.time() > 0
