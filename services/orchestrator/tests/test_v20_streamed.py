"""v2.0 — titled blocks in an answer become saved, versioned canvas artifacts (streamed live in the client)."""
from __future__ import annotations

from aria.code import artifacts, streamed

SITE = "Here's your page:\n\n```html title=\"Coffee shop\"\n<!doctype html><h1>Brew</h1>\n```\n\nIt has a hero section."
CODE_IN_FENCE = "```markdown\nExample:\n```html title=\"Not real\"\n<p>x</p>\n```\n"


def test_blocks_are_found_with_kind_title_and_order():
    b = streamed.blocks(SITE + "\n```python title=\"Price calculator\"\nprint(1)\n```")
    assert [(x["index"], x["title"], x["kind"]) for x in b] == [(0, "Coffee shop", "html"), (1, "Price calculator", "code")]
    assert b[0]["content"] == "<!doctype html><h1>Brew</h1>"


def test_unfinished_or_plain_blocks_are_not_artifacts():
    assert streamed.blocks("```html title=\"Half\"\n<div>") == []          # still streaming / cut off
    assert streamed.blocks("```python\nprint(1)\n```") == []               # a normal snippet stays in the chat


def test_same_title_in_the_same_chat_becomes_a_new_version(client):
    artifacts.ensure_schema()
    first = streamed.save(SITE, user_id="u_harsha", session_id="s_v20", turn_id="t1")
    assert first[0]["streamKey"] == "t1:0" and first[0]["artifact"]["version"] == 1
    again = streamed.save(SITE.replace("Brew", "Brew & Bean"), user_id="u_harsha", session_id="s_v20", turn_id="t2")
    assert again[0]["artifact"]["id"] == first[0]["artifact"]["id"] and again[0]["artifact"]["version"] == 2
    assert "Brew & Bean" in again[0]["artifact"]["content"]
