"""AYRA web: real information from free, key-less public sources, returned as contract `Card` dicts.

    entity           Wikipedia search + REST summary + Wikidata facts      -> card "entity"
    web_search       DuckDuckGo HTML (Bing HTML fallback)                  -> card "web"
    read_page        any public http(s) page, SSRF-guarded, injection rail -> card "page"
    answer           entity or search + read + extractive answer           -> cards [page|entity, web]
    news             Google News RSS                                       -> card "news"
    weather          Open-Meteo geocoding + forecast                       -> card "weather"
    youtube          youtube.com results page (ytInitialData)              -> card "video"
    images           Wikimedia Commons search                              -> card "images"
    generate_image   Pollinations.ai                                       -> card "image"
    define           dictionaryapi.dev                                     -> card "definition"
    convert_currency open.er-api.com                                       -> card "conversion"
"""
from .http import WebError, aclose, is_public_url, is_public_url_async
from .parsers import extract_sentences, wmo
from .sources import (
    answer, convert_currency, define, entity, entity_subject, generate_image, images, news, page_result, read_page,
    translate, weather,
    web_search, youtube,
)

__all__ = [
    "WebError", "aclose", "is_public_url", "is_public_url_async", "extract_sentences", "wmo", "answer",
    "convert_currency", "define", "entity", "entity_subject", "generate_image", "images", "news", "page_result",
    "read_page",
    "translate", "weather", "web_search", "youtube",
]
