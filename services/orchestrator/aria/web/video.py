"""YouTube intelligence for AYRA: video ids, caption transcripts, video facts and the trending chart.

Everything here is best-effort and voice-friendly: failures surface as `WebError` with a sentence that can be read
aloud, and optional pieces (the `youtube-transcript-api` package, a YouTube Data API key) are used only when present.
Transcript text is third-party content — callers must hand it to a model only as wrapped, untrusted DATA.
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import http
from .http import WebError

YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
CHUNK_CHARS = 12_000
WATCH_URL = "https://www.youtube.com/watch"
OEMBED_URL = "https://www.youtube.com/oembed"
DATA_API_URL = "https://www.googleapis.com/youtube/v3/videos"
_YT_HOSTS = ("youtube.com", "youtube-nocookie.com")
# skips the EU consent interstitial so the watch page carries the player JSON
_PAGE_HEADERS = {"Cookie": "CONSENT=YES+cb", "Accept-Language": "en-US,en;q=0.8"}


# ================================================================================================ ids & urls
def parse_video_id(url: str | None) -> str | None:
    """The 11-character video id from any common YouTube link shape (or a bare id). None when there isn't one."""
    s = (url or "").strip()
    if not s:
        return None
    if YT_ID.match(s):
        return s
    if "://" not in s:
        s = "https://" + s
    try:
        parts = urlsplit(s)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m.") or host.startswith("music."):
        host = host.split(".", 1)[1]
    segs = [p for p in parts.path.split("/") if p]
    cand: str | None = None
    if host == "youtu.be":
        cand = segs[0] if segs else None
    elif host in _YT_HOSTS:
        q = parse_qs(parts.query)
        if q.get("v"):
            cand = q["v"][0]
        elif len(segs) >= 2 and segs[0] in {"shorts", "embed", "v", "live", "e"}:
            cand = segs[1]
    return cand if cand and YT_ID.match(cand) else None


def watch_url(video_id: str, at_s: float | None = None) -> str:
    u = f"https://www.youtube.com/watch?v={video_id}"
    return f"{u}&t={int(at_s)}s" if at_s and at_s > 0 else u


def thumbnail_url(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def clock(seconds: float) -> str:
    """0 → '0:00', 75 → '1:15', 3725 → '1:02:05'."""
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


# ================================================================================================ page JSON helpers
def _json_after(page: str, marker: str, opener: str) -> Any | None:
    """Decode the JSON value (starting with `opener`) that follows `"marker":` in a page. None when absent/broken."""
    key = f'"{marker}":'
    start = 0
    dec = json.JSONDecoder()
    while True:
        i = page.find(key, start)
        if i < 0:
            return None
        j = i + len(key)
        while j < len(page) and page[j] in " \t\r\n":
            j += 1
        if j < len(page) and page[j] == opener:
            try:
                return dec.raw_decode(page, j)[0]
            except ValueError:
                pass
        start = i + len(key)


def parse_caption_tracks(page: str) -> list[dict[str, Any]]:
    """The caption track list from a watch page: [{baseUrl, lang, name, auto}]."""
    raw = _json_after(page, "captionTracks", "[") or []
    out = []
    for t in raw:
        if not isinstance(t, dict) or not t.get("baseUrl"):
            continue
        name = t.get("name") or {}
        label = name.get("simpleText") or "".join(r.get("text", "") for r in name.get("runs", []) if isinstance(r, dict))
        out.append({"baseUrl": str(t["baseUrl"]), "lang": str(t.get("languageCode", "")).lower(),
                    "name": label, "auto": t.get("kind") == "asr"})
    return out


def _lang_matches(code: str, want: str) -> bool:
    code, want = code.lower(), want.lower()
    return code == want or code.split("-")[0] == want.split("-")[0]


def pick_track(tracks: list[dict[str, Any]], lang: str | None = "en") -> dict[str, Any] | None:
    """Preference: human captions in the user's language → human English → auto captions in the user's language →
    auto English → any human track → anything."""
    if not tracks:
        return None
    want = (lang or "en").strip() or "en"
    order = [(False, want), (False, "en"), (True, want), (True, "en")]
    for auto, code in order:
        for t in tracks:
            if bool(t.get("auto")) == auto and _lang_matches(t.get("lang", ""), code):
                return t
    return next((t for t in tracks if not t.get("auto")), tracks[0])


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()


def parse_caption_body(body: str) -> list[dict[str, Any]]:
    """Caption payload → [{start, dur, text}] (seconds). Understands json3 and the classic timedtext XML."""
    b = (body or "").lstrip()
    segs: list[dict[str, Any]] = []
    if b.startswith("{"):
        try:
            data = json.loads(b)
        except ValueError:
            data = {}
        for ev in data.get("events", []) or []:
            pieces = ev.get("segs") or []
            text = _clean("".join(str(p.get("utf8", "")) for p in pieces if isinstance(p, dict)))
            if text:
                segs.append({"start": round(float(ev.get("tStartMs", 0)) / 1000, 2),
                             "dur": round(float(ev.get("dDurationMs", 0) or 0) / 1000, 2), "text": text})
        return segs
    for m in re.finditer(r'<text\b([^>]*)>(.*?)</text>', b, re.S):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
        text = _clean(re.sub(r"<[^>]+>", "", html.unescape(m.group(2))))
        if text:
            segs.append({"start": round(float(attrs.get("start", 0) or 0), 2),
                         "dur": round(float(attrs.get("dur", 0) or 0), 2), "text": text})
    if not segs:   # srv3 format: <p t="ms" d="ms">…</p>
        for m in re.finditer(r'<p\b([^>]*)>(.*?)</p>', b, re.S):
            attrs = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
            text = _clean(re.sub(r"<[^>]+>", "", m.group(2)))
            if text:
                segs.append({"start": round(float(attrs.get("t", 0) or 0) / 1000, 2),
                             "dur": round(float(attrs.get("d", 0) or 0) / 1000, 2), "text": text})
    return segs


def chunk_segments(segments: list[dict[str, Any]], max_chars: int = CHUNK_CHARS) -> list[dict[str, Any]]:
    """Group timestamped lines ('[m:ss] text') into chunks of about `max_chars`: [{start, end, text}]."""
    chunks: list[dict[str, Any]] = []
    lines: list[str] = []
    size = 0
    first = last = 0.0
    for s in segments:
        line = f"[{clock(s['start'])}] {s['text']}"
        if lines and size + len(line) + 1 > max_chars:
            chunks.append({"start": first, "end": last, "text": "\n".join(lines)})
            lines, size = [], 0
        if not lines:
            first = float(s["start"])
        lines.append(line)
        size += len(line) + 1
        last = float(s["start"]) + float(s.get("dur") or 0)
    if lines:
        chunks.append({"start": first, "end": last, "text": "\n".join(lines)})
    return chunks


# ================================================================================================ transcripts
def _transcript_via_library(video_id: str, lang: str) -> dict[str, Any] | None:
    """youtube-transcript-api when installed (both its 0.x static and 1.x instance APIs). None when unavailable."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore[import-not-found]
    except Exception:
        return None
    try:
        api: Any = YouTubeTranscriptApi()
        listing = api.list(video_id) if hasattr(api, "list") else YouTubeTranscriptApi.list_transcripts(video_id)
        tracks = [{"lang": str(t.language_code).lower(), "auto": bool(t.is_generated), "name": str(t.language),
                   "obj": t} for t in listing]
        chosen = pick_track(tracks, lang)
        if chosen is None:
            return None
        fetched = chosen["obj"].fetch()
        rows = fetched.to_raw_data() if hasattr(fetched, "to_raw_data") else list(fetched)
        segs = [{"start": round(float(r["start"]), 2), "dur": round(float(r.get("duration", 0) or 0), 2),
                 "text": _clean(str(r["text"]))} for r in rows if _clean(str(r.get("text", "")))]
        if not segs:
            return None
        return {"language": chosen["lang"], "auto": chosen["auto"], "segments": segs, "via": "library"}
    except Exception:
        return None


async def watch_page(video_id: str) -> str:
    resp = await http.get(WATCH_URL, params={"v": video_id, "hl": "en"}, headers=_PAGE_HEADERS, source="YouTube")
    return resp.text


def _is_youtube_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (host == "youtube.com" or host.endswith(".youtube.com"))


async def _transcript_via_page(video_id: str, lang: str) -> dict[str, Any] | None:
    page = await watch_page(video_id)
    track = pick_track(parse_caption_tracks(page), lang)
    if track is None:
        return None
    base = html.unescape(track["baseUrl"]).replace("\\u0026", "&")
    if base.startswith("/"):
        base = "https://www.youtube.com" + base
    if not _is_youtube_url(base):         # only ever follow caption links back to YouTube itself
        return None
    segs: list[dict[str, Any]] = []
    for fmt in ("json3", None):
        url = base if fmt is None else base + ("&" if "?" in base else "?") + "fmt=json3"
        try:
            body = (await http.get(url, source="YouTube captions")).text
        except WebError:
            continue
        segs = parse_caption_body(body)
        if segs:
            break
    if not segs:
        return None
    return {"language": track["lang"], "auto": track["auto"], "segments": segs, "via": "watch_page"}


async def video_transcript(video_id: str, lang: str | None = "en", *, max_chars: int = CHUNK_CHARS) -> dict[str, Any]:
    """{videoId, language, auto, via, segments:[{start,dur,text}], chunks:[{start,end,text}], chars, duration}.
    Raises WebError when the video has no readable captions."""
    if not YT_ID.match(video_id or ""):
        raise WebError("That doesn't look like a YouTube video.")
    want = (lang or "en").strip() or "en"
    res = await asyncio.to_thread(_transcript_via_library, video_id, want)
    if res is None:
        res = await _transcript_via_page(video_id, want)
    if res is None:
        raise WebError("That video has no captions I can read, so I can't go through what's said in it.")
    segs = res["segments"]
    chunks = chunk_segments(segs, max_chars)
    end = segs[-1]["start"] + (segs[-1].get("dur") or 0)
    return {"videoId": video_id, **res, "chunks": chunks, "chars": sum(len(c["text"]) for c in chunks),
            "duration": round(end, 1)}


# ================================================================================================ info
def parse_chapters(description: str) -> list[dict[str, Any]]:
    """Creator chapters from a description ('0:00 Intro' lines). Needs ≥2 stamps starting at 0:00 to count."""
    out = []
    for line in (description or "").splitlines():
        m = re.match(r"^\s*[\(\[]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\)\]]?\s*[-–—:|]?\s*(.+?)\s*$", line)
        if not m:
            continue
        parts = [int(p) for p in m.group(1).split(":")]
        secs = parts[-1] + parts[-2] * 60 + (parts[-3] * 3600 if len(parts) == 3 else 0)
        out.append({"start": secs, "title": m.group(2)[:120]})
    if len(out) < 2 or out[0]["start"] != 0:
        return []
    return out


def parse_watch_details(page: str) -> dict[str, Any]:
    """Views, publish date, length, channel and description from a watch page's player JSON."""
    out: dict[str, Any] = {}
    micro = _json_after(page, "playerMicroformatRenderer", "{") or {}
    details = _json_after(page, "videoDetails", "{") or {}
    title = (micro.get("title") or {}).get("simpleText") or details.get("title")
    if title:
        out["title"] = str(title)
    channel = micro.get("ownerChannelName") or details.get("author")
    if channel:
        out["channel"] = str(channel)
    views = micro.get("viewCount") or details.get("viewCount")
    if views and str(views).isdigit():
        out["views"] = int(views)
    secs = micro.get("lengthSeconds") or details.get("lengthSeconds")
    if secs and str(secs).isdigit():
        out["lengthSeconds"] = int(secs)
        out["duration"] = clock(int(secs))
    published = micro.get("publishDate") or micro.get("uploadDate")
    if published:
        out["published"] = str(published)[:10]
    desc = (micro.get("description") or {}).get("simpleText") or details.get("shortDescription") or ""
    if desc:
        out["chapters"] = parse_chapters(desc)
        out["description"] = desc[:400] + ("…" if len(desc) > 400 else "")
    if details.get("isLiveContent") is True:
        out["live"] = True
    return out


async def video_info(url_or_id: str) -> dict[str, Any]:
    """{videoId, url, title, channel, thumbnail, views?, published?, duration?, description?, chapters?}."""
    vid = parse_video_id(url_or_id)
    if not vid:
        raise WebError("That doesn't look like a YouTube link.")
    url = watch_url(vid)
    info: dict[str, Any] = {"videoId": vid, "url": url, "thumbnail": thumbnail_url(vid)}
    try:
        o = await http.get_json(OEMBED_URL, params={"url": url, "format": "json"}, source="YouTube")
        info["title"] = str(o.get("title", ""))
        info["channel"] = str(o.get("author_name", ""))
        if o.get("thumbnail_url"):
            info["thumbnail"] = str(o["thumbnail_url"])
    except WebError:
        pass
    try:
        for k, v in parse_watch_details(await watch_page(vid)).items():
            if k in {"title", "channel"} and info.get(k):
                continue          # oEmbed's title/channel are authoritative
            info[k] = v
    except WebError:
        pass
    if not info.get("title"):
        raise WebError("I couldn't find that video on YouTube.")
    return info


# ================================================================================================ trending
def youtube_api_key() -> str:
    key = os.environ.get("YOUTUBE_API_KEY") or os.environ.get("ARIA_YOUTUBE_API_KEY") or ""
    if not key:
        try:
            from ..config import get_settings
            key = str(getattr(get_settings(), "youtube_api_key", "") or "")
        except Exception:
            key = ""
    return key.strip()


def _iso_duration(d: str) -> str | None:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return None
    days, h, mi, s = (int(x or 0) for x in m.groups())
    return clock(days * 86400 + h * 3600 + mi * 60 + s)


async def trending(region: str = "IN", limit: int = 8) -> dict[str, Any]:
    """The most-popular chart via the YouTube Data API. Without a key: {available: False, reason}."""
    region = (region or "IN").strip().upper()[:2] or "IN"
    key = youtube_api_key()
    if not key:
        return {"available": False, "region": region,
                "reason": "Trending needs a YouTube Data API key (set YOUTUBE_API_KEY)."}
    try:
        data = await http.get_json(DATA_API_URL, params={
            "part": "snippet,statistics,contentDetails", "chart": "mostPopular", "regionCode": region,
            "maxResults": max(1, min(int(limit), 25)), "key": key}, source="the YouTube API")
    except WebError as e:
        return {"available": False, "region": region, "reason": e.message}
    items = []
    for it in data.get("items", []) or []:
        sn = it.get("snippet") or {}
        vid = str(it.get("id", ""))
        if not YT_ID.match(vid):
            continue
        thumbs = sn.get("thumbnails") or {}
        thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url")
        row: dict[str, Any] = {"videoId": vid, "url": watch_url(vid), "title": str(sn.get("title", "")),
                               "channel": str(sn.get("channelTitle", "")), "thumbnail": thumb or thumbnail_url(vid)}
        views = (it.get("statistics") or {}).get("viewCount")
        if views and str(views).isdigit():
            row["views"] = int(views)
        dur = _iso_duration((it.get("contentDetails") or {}).get("duration", ""))
        if dur:
            row["duration"] = dur
        items.append(row)
    return {"available": True, "region": region, "items": items}
