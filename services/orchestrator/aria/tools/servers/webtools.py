"""Web & knowledge servers: thin adapters from the `aria.web` research library to the tool contract. Every result
carries a UI card and a spoken line; fetched content is untrusted DATA and is scanned by the retrieval rail inside
`aria.web.read_page` (quarantined text is dropped and surfaced as a security notice)."""
from __future__ import annotations

import os

from ... import web
from ...config import SERVICE_ROOT
from .base import ToolContext, ToolError, ToolResult, tool
from .host import open_in_chrome

MEDIA_DIR = SERVICE_ROOT / "data" / "media"


def _wrap(res: dict, summary: str) -> ToolResult:
    data = {"card": res.get("card"), "cards": res.get("cards"), "spoken": res.get("spoken", ""),
            "sources": res.get("sources", [])}
    if res.get("ref"):     # what the answer was about — the local engine keeps it for follow-ups ("his wife", "there")
        data["ref"] = res["ref"]
    if res.get("answer") or res.get("summary"):
        # a Google-grounded write-up of the results: the model answers from it (and cites the sources)
        data["findings"] = (res.get("answer") or res.get("summary") or "")[:4000]
    security = []
    if res.get("injection"):
        security.append({"kind": "injection", "detail": "A fetched page contained instructions aimed at AYRA. "
                                                        "That text was removed and ignored.", "quote": res["injection"]})
    return ToolResult(summary=summary, data=data, security=security,
                      citations=[{"id": s.get("url", ""), "title": s.get("title", ""), "locator": "web",
                                  "uri": s.get("url", ""), "snippet": ""} for s in res.get("sources", [])[:5]])


async def _call(fn, *a, **kw) -> dict:
    if os.environ.get("ARIA_WEB_OFFLINE", "").lower() in {"1", "true", "on"}:
        raise ToolError("web access is switched off in this environment")
    try:
        return await fn(*a, **kw)
    except web.WebError as e:
        raise ToolError(str(e)) from e


@tool("knowledge.entity")
async def entity(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.entity, args["query"])
    return _wrap(r, f"profile · {r['card'].get('title', args['query'])}")


@tool("web.search")
async def search(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.web_search, args["query"])
    return _wrap(r, f"{len(r['card'].get('results', []))} web results")


@tool("web.read")
async def read(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.read_page, args["url"])
    return _wrap(r, f"read · {r['card'].get('site', '')}")


@tool("web.answer")
async def answer(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.answer, args["question"])
    return _wrap(r, f"researched · {len(r.get('sources', []))} sources")


@tool("news.search")
async def news(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.news, args["query"])
    return _wrap(r, f"{len(r['card'].get('items', []))} headlines")


@tool("weather.current")
async def weather(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.weather, args["place"], int(args.get("day", 0) or 0))
    c = r["card"]["current"]
    return _wrap(r, f"{r['card'].get('place')} · {round(c['tempC'])}°C {c['condition']}")


@tool("media.youtube")
async def youtube(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.youtube, args["query"], args.get("kind", "video"))
    items = r["card"].get("items", [])
    if not items:
        raise ToolError("no videos found")
    if args.get("play", True):
        try:
            open_in_chrome(items[0]["url"])
            r["card"]["playing"] = items[0]["url"]
            r["spoken"] = f"Playing {items[0]['title']} on YouTube in Chrome."
        except ToolError:
            # spoken text never carries a URL (TTS would read it out); the card has the links
            r["spoken"] = f"I found {items[0]['title']} — tap it on the card to play."
    try:   # "summarise the one you just played" → media.youtube_summary with no arguments
        from .videotools import remember_last
        remember_last(ctx.session_id, items[0]["url"], items[0].get("title"), ctx.user_id)
    except Exception:  # pragma: no cover
        pass
    return _wrap(r, f"youtube · {items[0]['title'][:60]}")


@tool("images.search")
async def images(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.images, args["query"])
    return _wrap(r, f"{len(r['card'].get('items', []))} images")


@tool("image.generate")
async def generate(args, ctx: ToolContext) -> ToolResult:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    from ... import providers
    if providers.image()["provider"] == "openai" and providers.image()["configured"]:
        import hashlib
        from ...perception.cloud import generate_image_openai
        w, h = int(args.get("width", 1024)), int(args.get("height", 1024))
        try:
            data = await generate_image_openai(args["prompt"], w, h)
        except Exception as e:
            raise ToolError(f"image generation failed ({type(e).__name__})") from e
        name = hashlib.sha1(data).hexdigest() + ".png"
        (MEDIA_DIR / name).write_bytes(data)
        return _wrap({"card": {"kind": "image", "prompt": args["prompt"], "url": f"/v1/media/{name}", "width": w,
                               "height": h, "provider": providers.image()["model"]},
                      "spoken": f"Here's the image of {args['prompt'][:80]}.", "sources": []}, "image generated")
    r = await _call(web.generate_image, args["prompt"], int(args.get("width", 1024)), int(args.get("height", 1024)),
                    MEDIA_DIR)
    return _wrap(r, "image generated")


@tool("dictionary.define")
async def define(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.define, args["word"])
    return _wrap(r, f"definition · {args['word']}")


@tool("currency.convert")
async def convert(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.convert_currency, float(args["amount"]), args["from"], args["to"])
    c = r["card"]
    return _wrap(r, f"{c['amount']:g} {c['from']} = {c['result']:,.2f} {c['to']}")


@tool("translate.text")
async def translate(args, ctx: ToolContext) -> ToolResult:
    r = await _call(web.translate, args["text"], args["to"], args.get("from", "en"))
    return _wrap(r, f"translated · {r.get('translation', '')[:60]}")
