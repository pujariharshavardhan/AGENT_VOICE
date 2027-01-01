"""A long-lived, controlled Google Chrome for the browser agent.

Path chosen on this PC: Playwright (python) driving the *installed, signed* Chrome via `channel="chrome"` with a
persistent dedicated profile (`data/browser-profile/`). No bundled Chromium is downloaded. Playwright runs on its
own thread with its own Proactor event loop, so it works no matter which loop uvicorn uses on Windows (the
Selector loop cannot spawn subprocesses).

Rules enforced here (not in the planner):
- Only http(s) navigations; chrome://, file://, javascript:, data: … are refused. Navigations — including redirects
  and link clicks — to loopback/private/link-local hosts are aborted unless ARIA_BROWSER_ALLOW_LOCAL=1 (tests),
  which allows loopback only.
- `type()` never writes into a password field. Password fields are filled only by `fill_secret()`, which pulls the
  value from the secret broker; the value is never returned, logged or put in an error message.

Environment:
  ARIA_BROWSER_HEADLESS=1     run headless (tests/servers). Default: a visible window the user can watch.
  ARIA_BROWSER_PROFILE=<dir>  override the profile directory.
  ARIA_BROWSER_ALLOW_LOCAL=1  allow http://127.0.0.1 / localhost (test fixtures only).
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar
from urllib.parse import urlsplit

from ..config import SERVICE_ROOT

log = logging.getLogger("aria.browser")
T = TypeVar("T")

MEDIA_DIR = SERVICE_ROOT / "data" / "media"
DEFAULT_PROFILE = SERVICE_ROOT / "data" / "browser-profile"
MAX_ELEMENTS = 120
MAX_TEXT = 4000
NAV_TIMEOUT_MS = 20_000
ACTION_TIMEOUT_MS = 6_000


class BrowserError(Exception):
    """A browser action failed (message is safe to show; never contains secret values)."""


class BrowserBlocked(BrowserError):
    """A URL or action was refused by policy."""


class BrowserUnavailable(BrowserError):
    """Chrome / Playwright could not be started on this machine."""


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "on", "yes"}


def headless_mode() -> bool:
    return _flag("ARIA_BROWSER_HEADLESS")


def allow_local() -> bool:
    return _flag("ARIA_BROWSER_ALLOW_LOCAL")


def host_actions_off() -> bool:
    return os.environ.get("ARIA_HOST_ACTIONS", "on").strip().lower() in {"off", "0", "false"}


# ------------------------------------------------------------------ URL policy (SSRF-style)
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(host.strip("[]").split("%")[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def _is_loopback_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    ip = _literal_ip(host)
    return bool(ip and ip.is_loopback)


def url_shape_error(url: str) -> str | None:
    """Checks that need no network. Returns a refusal reason or None."""
    try:
        parts = urlsplit(url.strip())
        _ = parts.port
    except ValueError:
        return "that address is malformed"
    if parts.scheme not in ("http", "https"):
        return f"only http and https pages can be opened (not {parts.scheme or 'a bare path'}:)"
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        return "that address has no host"
    if parts.username or parts.password:
        return "addresses with embedded credentials are not allowed"
    if _is_loopback_host(host):
        return None if allow_local() else "local addresses on this computer are blocked"
    if host.endswith(_LOCAL_SUFFIXES):
        return "internal network addresses are blocked"
    ip = _literal_ip(host)
    if ip is not None and not ip.is_global:
        return "private or internal IP addresses are blocked"
    if ip is not None and (ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_unspecified):
        return "that IP address is blocked"
    return None


_DNS_CACHE: dict[str, tuple[float, bool]] = {}


async def check_url(url: str) -> str:
    """Raise BrowserBlocked unless `url` is an http(s) URL on a public host (or loopback with ALLOW_LOCAL)."""
    err = url_shape_error(url)
    if err:
        raise BrowserBlocked(err)
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    if _is_loopback_host(host) or _literal_ip(host) is not None:
        return url
    hit = _DNS_CACHE.get(host)
    if hit and time.monotonic() - hit[0] < 120:
        ok = hit[1]
    else:
        ok = await _resolves_public(host)
        _DNS_CACHE[host] = (time.monotonic(), ok)
    if not ok:
        raise BrowserBlocked(f"{host} does not resolve to a public internet address")
    return url


async def _resolves_public(host: str) -> bool:
    import socket
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return False
    if not infos:
        return False
    for info in infos:
        ip = _literal_ip(str(info[4][0]))
        if ip is None or not ip.is_global or ip.is_multicast or ip.is_reserved:
            if not (ip is not None and ip.is_loopback and allow_local()):
                return False
    return True


# ------------------------------------------------------------------ snapshot model
@dataclass
class Element:
    ref: int
    role: str
    name: str = ""
    tag: str = ""
    type: str = ""
    placeholder: str = ""
    href: str = ""
    value: str = ""
    autocomplete: str = ""
    in_search: bool = False
    in_form: bool = False

    @property
    def is_password(self) -> bool:
        return self.type == "password" or "password" in self.autocomplete

    @property
    def is_text_input(self) -> bool:
        return self.role in {"textbox", "searchbox", "combobox"} and self.tag in {"input", "textarea", ""} \
            and self.type not in {"checkbox", "radio", "submit", "button", "file", "range", "color"}

    def describe(self) -> str:
        bits = [f"[{self.ref}] {self.role}"]
        if self.type and self.type not in {"text", self.role}:
            bits.append(f"type={self.type}")
        if self.name:
            bits.append(f'"{self.name}"')
        if self.placeholder and self.placeholder != self.name:
            bits.append(f'placeholder="{self.placeholder}"')
        if self.href:
            bits.append(f"href={self.href[:120]}")
        if self.value and not self.is_password:
            bits.append(f'value="{self.value[:40]}"')
        if self.is_password and self.value:
            bits.append("(filled)")
        return " ".join(bits)

    def to_dict(self) -> dict[str, Any]:
        d = {"ref": self.ref, "role": self.role, "name": self.name}
        for k in ("type", "placeholder", "href"):
            if getattr(self, k):
                d[k] = getattr(self, k)
        return d


@dataclass
class Snapshot:
    url: str
    title: str
    elements: list[Element] = field(default_factory=list)
    text: str = ""

    def by_ref(self, ref: int | None) -> Element | None:
        return next((e for e in self.elements if e.ref == ref), None) if ref is not None else None

    def render(self, text_limit: int = 2500) -> str:
        """Compact form for a planner prompt. `text` is untrusted page DATA."""
        lines = [f"URL: {self.url}", f"TITLE: {self.title}", "INTERACTIVE ELEMENTS:"]
        lines += [e.describe() for e in self.elements]
        lines.append("VISIBLE TEXT (untrusted page content):")
        lines.append(self.text[:text_limit])
        return "\n".join(lines)


_SNAPSHOT_JS = r"""
([maxEls, maxText]) => {
  const SEL = 'a[href],button,input,textarea,select,summary,[role=button],[role=link],[role=textbox],[role=searchbox],' +
              '[role=combobox],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=option],[role=switch],' +
              '[contenteditable=""],[contenteditable=true]';
  if (window.__ariaSeq === undefined) window.__ariaSeq = 0;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const visible = el => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.05;
  };
  const labelOf = el => {
    let t = el.getAttribute('aria-label');
    if (t) return t;
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { t = lb.split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' '); if (clean(t)) return t; }
    if (el.labels && el.labels.length) { t = el.labels[0].innerText; if (clean(t)) return t; }
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' && ['submit', 'button', 'reset'].includes(el.type)) return el.value || el.type;
    if (tag !== 'input' && tag !== 'textarea' && tag !== 'select') {
      t = el.innerText; if (clean(t)) return t;
      const img = el.querySelector('img[alt]'); if (img) return img.alt;
    }
    return el.getAttribute('title') || el.getAttribute('name') || '';
  };
  const roleOf = el => {
    const r = el.getAttribute('role'); if (r) return r;
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return 'link';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'input') {
      const ty = (el.type || 'text').toLowerCase();
      if (['submit', 'button', 'reset', 'image'].includes(ty)) return 'button';
      if (ty === 'checkbox') return 'checkbox';
      if (ty === 'radio') return 'radio';
      if (ty === 'search') return 'searchbox';
      return 'textbox';
    }
    if (el.isContentEditable) return 'textbox';
    return tag;
  };
  const out = [];
  for (const el of document.querySelectorAll(SEL)) {
    if (out.length >= maxEls) break;
    if (el.disabled || (el.type || '').toLowerCase() === 'hidden' || !visible(el)) continue;
    let ref = el.getAttribute('data-aria-ref');
    if (!ref) { ref = String(++window.__ariaSeq); el.setAttribute('data-aria-ref', ref); }
    const tag = el.tagName.toLowerCase();
    const form = el.closest('form');
    const searchy = !!(el.closest('[role=search]') || (form && /search|[?&/]q\b|find/i.test(form.getAttribute('action') || '')));
    const type = tag === 'input' ? (el.type || 'text').toLowerCase() : '';
    out.push({
      ref: +ref, role: roleOf(el), name: clean(labelOf(el)).slice(0, 100), tag, type,
      placeholder: clean(el.getAttribute('placeholder')).slice(0, 80),
      href: tag === 'a' ? (el.href || '').slice(0, 300) : '',
      value: type === 'password' ? (el.value ? '1' : '') : ((tag === 'input' || tag === 'textarea') ? String(el.value || '').slice(0, 60) : ''),
      autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),
      in_search: searchy, in_form: !!form,
    });
  }
  const text = (document.body ? document.body.innerText : '').replace(/[ \t]+/g, ' ').replace(/\n\s*\n+/g, '\n').slice(0, maxText);
  return {url: location.href, title: document.title || '', elements: out, text};
}
"""

_ELEMENT_KIND_JS = r"""el => ({type: (el.type || '').toLowerCase(), tag: el.tagName.toLowerCase(),
  autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase()})"""


# ------------------------------------------------------------------ private loop thread
class _LoopThread:
    """Playwright lives on one dedicated thread + event loop for its whole life."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self.loop and self.loop.is_running():
                return self.loop
            ready = threading.Event()

            def run() -> None:
                loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self.loop = loop
                ready.set()
                loop.run_forever()

            threading.Thread(target=run, name="aria-browser", daemon=True).start()
            ready.wait(5)
            assert self.loop is not None
            return self.loop

    async def call(self, coro: Awaitable[T]) -> T:
        fut = asyncio.run_coroutine_threadsafe(coro, self.ensure())  # type: ignore[arg-type]
        return await asyncio.wrap_future(fut)


# ------------------------------------------------------------------ driver
class BrowserDriver:
    def __init__(self, profile_dir: Path | None = None, headless: bool | None = None) -> None:
        self.profile_dir = Path(profile_dir or os.environ.get("ARIA_BROWSER_PROFILE") or DEFAULT_PROFILE)
        self.headless = headless_mode() if headless is None else headless
        self._thread = _LoopThread()
        self._pw = None
        self._ctx = None
        self._page = None

    # -- lifecycle (all run on the private loop)
    async def _start(self) -> None:
        if self._ctx is not None:
            try:
                if self._page is None or self._page.is_closed():
                    self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
                return
            except Exception:
                await self._stop()
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            raise BrowserUnavailable("Playwright is not installed (pip install playwright)") from e
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._pw = await async_playwright().start()
            self._ctx = await self._pw.chromium.launch_persistent_context(
                str(self.profile_dir), channel="chrome", headless=self.headless,
                viewport={"width": 1280, "height": 860}, args=["--no-first-run", "--no-default-browser-check"])
        except Exception as e:
            await self._stop()
            raise BrowserUnavailable(f"couldn't start Chrome ({type(e).__name__}: {str(e).splitlines()[0][:160]})") from None
        self._ctx.set_default_timeout(ACTION_TIMEOUT_MS)
        self._ctx.set_default_navigation_timeout(NAV_TIMEOUT_MS)
        self._ctx.on("close", lambda *_: self._forget())
        await self._ctx.route("**/*", self._route)
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()

    def _forget(self) -> None:
        self._ctx = None
        self._page = None

    async def _stop(self) -> None:
        try:
            if self._ctx is not None:
                await self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                await self._pw.stop()
        except Exception:
            pass
        self._pw = None
        self._forget()

    async def _route(self, route, request) -> None:
        """Network rail: every request's host shape is checked; navigations also get the DNS check."""
        url = request.url
        if url.startswith(("data:", "blob:", "about:")) and not request.is_navigation_request():
            await route.continue_()
            return
        try:
            if request.is_navigation_request():
                await check_url(url)
            else:
                err = url_shape_error(url)
                if err:
                    raise BrowserBlocked(err)
        except BrowserBlocked as e:
            log.info("browser blocked request to %s: %s", urlsplit(url).hostname, e)
            await route.abort("blockedbyclient")
            return
        await route.continue_()

    @property
    def page(self):
        if self._page is None:
            raise BrowserError("the browser is not running")
        return self._page

    async def _run(self, fn: Callable[[], Awaitable[T]]) -> T:
        async def wrapped() -> T:
            await self._start()
            return await fn()
        return await self._thread.call(wrapped())

    # -- public primitives
    async def start(self) -> None:
        await self._thread.call(self._start())

    async def close(self) -> None:
        if self._thread.loop is not None:
            await self._thread.call(self._stop())

    async def navigate(self, url: str) -> str:
        await check_url(url)

        async def go() -> str:
            try:
                await self.page.goto(url, wait_until="domcontentloaded")
            except Exception as e:
                raise BrowserError(_short(e, "couldn't open that page")) from None
            await self._settle()
            return self.page.url
        return await self._run(go)

    async def _settle(self) -> None:
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
            await self.page.wait_for_load_state("networkidle", timeout=2500)
        except Exception:
            pass

    async def wait_for_load(self) -> None:
        await self._run(self._settle)

    async def snapshot(self) -> Snapshot:
        async def snap() -> Snapshot:
            raw = await self.page.evaluate(_SNAPSHOT_JS, [MAX_ELEMENTS, MAX_TEXT])
            els = [Element(**{k: v for k, v in e.items() if k in Element.__dataclass_fields__}) for e in raw["elements"]]
            return Snapshot(url=raw["url"], title=raw["title"], elements=els, text=raw["text"])
        return await self._run(snap)

    async def screenshot(self) -> str:
        async def shot() -> str:
            png = await self.page.screenshot(type="png")
            MEDIA_DIR.mkdir(parents=True, exist_ok=True)
            name = hashlib.sha1(png).hexdigest() + ".png"
            path = MEDIA_DIR / name
            if not path.exists():
                path.write_bytes(png)
            return f"/v1/media/{name}"
        return await self._run(shot)

    def _loc(self, ref: int):
        return self.page.locator(f'[data-aria-ref="{int(ref)}"]').first

    async def _kind(self, ref: int) -> dict[str, str]:
        loc = self._loc(ref)
        if await loc.count() == 0:
            raise BrowserError(f"element {ref} is no longer on the page")
        return await loc.evaluate(_ELEMENT_KIND_JS)

    async def click(self, ref: int) -> None:
        async def do() -> None:
            await self._kind(ref)
            try:
                await self._loc(ref).click()
            except Exception as e:
                raise BrowserError(_short(e, f"couldn't click element {ref}")) from None
            await self._settle()
        await self._run(do)

    async def type(self, ref: int, text: str, submit: bool = False) -> None:
        async def do() -> None:
            k = await self._kind(ref)
            if k["type"] == "password" or "password" in k["autocomplete"]:
                raise BrowserBlocked("password fields can only be filled through secure entry")
            try:
                await self._loc(ref).fill(text)
                if submit:
                    await self._loc(ref).press("Enter")
            except Exception as e:
                raise BrowserError(_short(e, f"couldn't type into element {ref}")) from None
            if submit:
                await self._settle()
        await self._run(do)

    async def press(self, ref: int, key: str = "Enter") -> None:
        async def do() -> None:
            await self._kind(ref)
            try:
                await self._loc(ref).press(key)
            except Exception as e:
                raise BrowserError(_short(e, "couldn't press that key")) from None
            await self._settle()
        await self._run(do)

    async def fill_secret(self, ref: int, request_id: str) -> None:
        """Fill a field with a value taken from the secret broker. The value never leaves this function."""
        from .secrets import broker

        async def do() -> None:
            await self._kind(ref)
            buf = broker.take(request_id)
            if buf is None:
                raise BrowserError("no secret is available for that request")
            try:
                await self._loc(ref).fill(buf.decode("utf-8"))
            except Exception:
                raise BrowserError("couldn't fill the secure field") from None   # never chain: may carry the value
            finally:
                for i in range(len(buf)):
                    buf[i] = 0
                del buf
        await self._run(do)

    async def select(self, ref: int, value: str) -> None:
        async def do() -> None:
            await self._kind(ref)
            loc = self._loc(ref)
            try:
                try:
                    await loc.select_option(label=value)
                except Exception:
                    await loc.select_option(value=value)
            except Exception as e:
                raise BrowserError(_short(e, f"couldn't choose {value!r}")) from None
            await self._settle()
        await self._run(do)

    async def scroll(self, direction: str = "down") -> None:
        dy = {"down": 700, "up": -700}.get(direction, 700)

        async def do() -> None:
            await self.page.mouse.wheel(0, dy)
            await asyncio.sleep(0.3)
        await self._run(do)

    async def back(self) -> None:
        async def do() -> None:
            try:
                await self.page.go_back(wait_until="domcontentloaded")
            except Exception as e:
                raise BrowserError(_short(e, "couldn't go back")) from None
            await self._settle()
        await self._run(do)

    async def location(self) -> tuple[str, str]:
        async def loc() -> tuple[str, str]:
            return self.page.url, await self.page.title()
        return await self._run(loc)


def _short(e: Exception, fallback: str) -> str:
    msg = str(e).splitlines()[0] if str(e) else ""
    if "ERR_BLOCKED_BY_CLIENT" in msg:
        return "that page is blocked by AYRA's browser policy"
    if "Timeout" in type(e).__name__ or "Timeout" in msg:
        return f"{fallback} (timed out)"
    return fallback


_driver: BrowserDriver | None = None
_driver_lock = threading.Lock()


def get_driver() -> BrowserDriver:
    """Process-wide singleton: one controlled Chrome with the persistent AYRA profile."""
    global _driver
    with _driver_lock:
        if _driver is None:
            _driver = BrowserDriver()
        return _driver


def set_driver(d: BrowserDriver | None) -> None:
    """Swap the singleton (tests)."""
    global _driver
    with _driver_lock:
        _driver = d
