"""Shared HTTP plumbing for AYRA's web sources: one async client, a 10-minute in-memory GET cache, the
voice-friendly `WebError`, and the SSRF guard used before fetching any user-supplied URL."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "en-IN,en;q=0.9",
}
# Wikimedia's robot policy (https://w.wiki/4wJS) rejects anonymous/browser-looking clients from scripts; it
# wants an identifying User-Agent. Override with ARIA_WIKIMEDIA_UA to add your own contact URL/email.
WIKIMEDIA_UA = os.environ.get(
    "ARIA_WIKIMEDIA_UA",
    "AYRA-VoiceAssistant/1.0 (personal voice assistant; https://www.mediawiki.org/wiki/API:Etiquette) httpx/0.28")
WIKIMEDIA_HEADERS = {"User-Agent": WIKIMEDIA_UA, "Accept": "application/json"}
TIMEOUT_S = 8.0
CACHE_TTL_S = 600.0
CACHE_MAX = 256


class WebError(Exception):
    """A failure that can be read aloud as-is ("I couldn't reach the weather service right now.")."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class Resp:
    status: int
    url: str
    content: bytes
    content_type: str
    encoding: str | None

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content)


# ---------------------------------------------------------------- client (one per running event loop)
_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def get_client() -> httpx.AsyncClient:
    """Return the shared AsyncClient, recreating it if the event loop changed (tests run one loop per test)."""
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client.is_closed or _client_loop is not loop:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(TIMEOUT_S),
            headers=DEFAULT_HEADERS,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=12, max_keepalive_connections=6),
        )
        _client_loop = loop
    return _client


async def aclose() -> None:
    """Close the shared client (call on application shutdown)."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


# ---------------------------------------------------------------- cache
_cache: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()


def cache_get(key: str) -> Any | None:
    hit = _cache.get(key)
    if hit is None:
        return None
    exp, val = hit
    if exp < time.monotonic():
        _cache.pop(key, None)
        return None
    _cache.move_to_end(key)
    return val


def cache_put(key: str, val: Any, ttl: float = CACHE_TTL_S) -> None:
    _cache[key] = (time.monotonic() + ttl, val)
    _cache.move_to_end(key)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)


def cache_clear() -> None:
    _cache.clear()


def _full_url(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urlencode(params, doseq=True)


async def get(url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
              source: str = "that service", cache: bool = True, ok_statuses: tuple[int, ...] = (200,),
              timeout: float | None = None) -> Resp:
    """GET with caching of successful responses for 10 minutes. Raises WebError naming `source`."""
    full = _full_url(url, params)
    key = "GET " + full
    if cache:
        hit = cache_get(key)
        if hit is not None:
            return hit
    try:
        r = await get_client().get(full, headers=headers, timeout=timeout or TIMEOUT_S)
        if r.status_code == 429 or r.status_code >= 500:  # one polite retry: rate limits and transient 5xx
            await asyncio.sleep(1.5 if r.status_code == 429 else 0.6)
            r = await get_client().get(full, headers=headers, timeout=timeout or TIMEOUT_S)
    except httpx.TimeoutException as e:
        raise WebError(f"{_cap(source)} took too long to respond.") from e
    except httpx.HTTPError as e:
        raise WebError(f"I couldn't reach {source} right now.") from e
    resp = Resp(status=r.status_code, url=str(r.url), content=r.content,
                content_type=r.headers.get("content-type", ""), encoding=r.charset_encoding)
    if r.status_code not in ok_statuses:
        if r.status_code == 404:
            raise WebError(f"{_cap(source)} didn't have anything for that.")
        if r.status_code == 429:
            raise WebError(f"{_cap(source)} is rate-limiting me; let's try again in a minute.")
        raise WebError(f"{_cap(source)} returned an error, so I couldn't get that.")
    if cache and r.status_code == 200:
        cache_put(key, resp)
    return resp


async def get_json(url: str, **kw: Any) -> Any:
    resp = await get(url, **kw)
    try:
        return resp.json()
    except ValueError as e:
        raise WebError(f"{_cap(kw.get('source', 'that service'))} sent back something I couldn't read.") from e


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


# ---------------------------------------------------------------- SSRF guard
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (ip.is_multicast or ip.is_reserved or ip.is_loopback
                                       or ip.is_link_local or ip.is_private or ip.is_unspecified)


def _url_shape_ok(url: str) -> tuple[str, int] | None:
    """Scheme/host/port checks that need no network. Returns (host, port) or None if rejected."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or parts.username or parts.password:
        return None
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if port not in (80, 443):
        return None
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return None
    return host, port


def _addrs_public(host: str, infos: list[Any]) -> bool:
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            return False
        if not _ip_is_public(ip):
            return False
    return True


def is_public_url(url: str) -> bool:
    """True only for http(s) URLs on port 80/443 whose host resolves exclusively to public addresses.
    Literal IPs and `localhost` are judged without any DNS lookup."""
    shape = _url_shape_ok(url)
    if shape is None:
        return False
    host, port = shape
    try:
        return _ip_is_public(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    return _addrs_public(host, infos)


async def is_public_url_async(url: str) -> bool:
    """Non-blocking variant of `is_public_url` (DNS via the event loop's resolver)."""
    shape = _url_shape_ok(url)
    if shape is None:
        return False
    host, port = shape
    try:
        return _ip_is_public(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    return _addrs_public(host, infos)
