"""The built-in engine (used when the LLM is unavailable) must understand natural "open <app>" phrasing."""
from __future__ import annotations

import pytest

from aria.cognition.providers.local import LocalEngine

E = LocalEngine.__new__(LocalEngine)       # _web_intent / _app_name use only class tables


def intent(text: str):
    return E._web_intent(text, text.lower())


@pytest.mark.parametrize("text,app", [
    ("Open the Microsoft Word application on my computer.", "word"),
    ("Open Microsoft Word desktop app.", "word"),
    ("Open Microsoft Word document.", "word"),
    ("open word", "word"),
    ("Open MS Excel", "excel"),
    ("Open VS Code", "vscode"),
    ("launch the notepad app please", "notepad"),
    ("open WhatsApp application", "whatsapp"),
    ("start Spotify on my laptop", "spotify"),
    ("Open Microsoft Teams", "teams"),
])
def test_open_app(text, app):
    assert intent(text) == ("apps.open", {"app": app})


@pytest.mark.parametrize("text", ["start a timer for 5 minutes", "open the door", "run the analysis",
                                  "open youtube"])
def test_not_an_app(text):
    r = intent(text)
    assert r is None or r[0] != "apps.open"
