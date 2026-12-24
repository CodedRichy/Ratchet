"""Rung adapters.

Thin wrappers, on purpose. Every one of these delegates to a library that
already solved its problem properly; ratchet's contribution is deciding which
one to call, not reimplementing any of them.

Two rules hold throughout:

  * A missing dependency is not an error. `available()` returns False and the
    ladder degrades to the next installed rung. Ratchet must stay usable on a
    machine with nothing but the standard library.
  * No fetcher raises for a network or HTTP problem. Failures come back as a
    populated `RawResponse.error` so `classify` can diagnose them uniformly.
"""

from __future__ import annotations

import os
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Protocol

from . import actions, tiers

DEFAULT_TIMEOUT = 30.0

# Marker prefix for "the paid service failed, not the site". classify maps it to
# a local fault, which refuses to teach memory anything about the domain -- see
# the reasoning in classify._LOCAL_FAULT_MARKERS.
VENDOR_FAULT = "unlocker service fault:"

# Plausible desktop UA strings. Only used by rungs that do not bring their own
# coherent fingerprint -- overriding the UA on a stealth browser makes it *more*
# detectable, not less, because it desynchronises UA from the real engine.
_USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:129.0) Gecko/20100101 Firefox/129.0",
)

_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/avif,image/webp,*/*;q=0.8"
)


@dataclass
class RawResponse:
    """What a rung returns. Deliberately not any client's response object."""

    url: str
    status: int | None = None
    body: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    elapsed_ms: int = 0
    error: BaseException | str | None = None
    final_url: str | None = None
    # Browser rungs can report the real cookie jar; header parsing cannot see
    # cookies set by the challenge script, which is where clearance lives.
    cookies: list[dict[str, Any]] = field(default_factory=list)
    # Did this attempt incur a charge, independent of what ratchet thinks of
    # the page? Only the paid rung knows -- a managed unlocker that delivered
    # HTML will bill for it whether or not the HTML turns out to be a soft 404.
    # None means "no opinion", and the ladder falls back to the verdict.
    billable: bool | None = None

    @property
    def body_bytes(self) -> int:
        return len(self.body.encode("utf-8", errors="ignore")) if self.body else 0


@dataclass
class Identity:
    """One (proxy, user-agent) pairing. Rotating means swapping the whole thing.

    Rotating a UA while keeping a burned IP achieves nothing; the pairing is
    the unit that gets flagged.
    """

    proxy: str | None = None
    user_agent: str | None = None
    label: str = "default"
    # Managed unlockers and residential pools sell geography as a targeting
    # dimension (country, and below it ASN). Carrying it on the identity means
    # the paid rung can ask for the right exit without a separate concept.
    country: str | None = None


class IdentityPool:
    """Round-robin over proxies. Absent proxies still rotate the UA."""

    def __init__(self, proxies: Iterable[str] | None = None) -> None:
        self._proxies = list(proxies or [])
        self._i = 0

    @property
    def rotatable(self) -> bool:
        """Whether rotating actually changes the identity that gets flagged.

        With no proxies there is only a user-agent to swap, and a UA swap behind
        the same IP is not a new identity. The ladder needs to know this or it
        will retry a hopeless rung until it runs out of attempts.
        """
        return len(self._proxies) > 1

    def next(self) -> Identity:
        proxy = None
        if self._proxies:
            proxy = self._proxies[self._i % len(self._proxies)]
            self._i += 1
        return Identity(
            proxy=proxy,
            user_agent=random.choice(_USER_AGENTS),
            label=proxy or "direct",
        )


class Fetcher(Protocol):
    name: str

    def available(self) -> bool: ...

    def fetch(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse: ...


def accept_encoding(*, decoders: Iterable[str] | None = None) -> str:
    """What we can actually decode, in the order a browser lists it.

    Two things ride on this and they point the same way.

    Bandwidth is the bill. Brotli and zstd beat gzip on HTML by a wide enough
    margin to matter on a crawl, and on the proxy rungs bandwidth *is* the price
    -- residential pools are sold by the gigabyte, so bytes not transferred are
    money not spent.

    It is also a fingerprint. Chrome sends `gzip, deflate, br, zstd`; a request
    carrying a Chrome user agent and asking for `gzip, deflate` has told the
    server it is not Chrome, for free, before anything else is inspected.

    **Only ever advertise what this process can decode.** Asking for brotli
    without a brotli decoder gets you a body of compressed bytes that `classify`
    would read as a rendering problem and the ladder would answer by climbing to
    a browser -- an expensive way to be handed the same undecodable bytes.
    """
    have = set(decoders) if decoders is not None else _installed_decoders()
    # gzip and deflate come with the standard library, so they are never
    # genuinely unavailable -- and an empty Accept-Encoding is a malformed
    # header rather than a modest one.
    have |= {"gzip", "deflate"}
    return ", ".join(e for e in ("gzip", "deflate", "br", "zstd") if e in have)


def _installed_decoders() -> set[str]:
    have = {"gzip", "deflate"}  # stdlib
    for module, name in (("brotli", "br"), ("brotlicffi", "br"),
                         ("zstandard", "zstd")):
        try:
            __import__(module)
            have.add(name)
        except ImportError:
            pass
    return have


def _decompress(raw: bytes, encoding: str | None) -> bytes:
    """Undo Content-Encoding, or hand the bytes back untouched.

    Only the stdlib path needs this -- httpx and curl_cffi decode for us. It
    covers deflate as well as gzip because the stdlib path *advertises* both,
    and advertising an encoding you cannot undo is how a page arrives as
    binary and gets diagnosed as a rendering failure.
    """
    enc = (encoding or "").strip().lower()
    if not enc or enc == "identity":
        return raw
    try:
        if enc == "gzip":
            import gzip  # noqa: PLC0415
            return gzip.decompress(raw)
        if enc == "deflate":
            import zlib  # noqa: PLC0415
            try:
                return zlib.decompress(raw)
            except zlib.error:
                # Servers disagree about whether "deflate" means RFC 1950 or a
                # bare RFC 1951 stream. Both are common; try the other one.
                return zlib.decompress(raw, -zlib.MAX_WBITS)
    except Exception:
        # Better a body we can see is wrong than an exception that hides it.
        return raw
    return raw


# Fixed at import: installing a decoder mid-process is not a thing that happens,
# and probing on every request would cost an import lookup per fetch.
_ACCEPT_ENCODING = accept_encoding()
# The urllib fallback decodes gzip and deflate by hand and nothing else.
_ACCEPT_ENCODING_STDLIB = "gzip, deflate"
# Same bench that measured the hit rate: bench/markdown_probe.py.
_ACCEPT_MARKDOWN = "text/markdown, text/html;q=0.9"


def _base_headers(
    identity: Identity | None,
    extra: Mapping[str, str] | None,
    *,
    encodings: str | None = None,
) -> dict[str, str]:
    h = {
        "User-Agent": (identity.user_agent if identity and identity.user_agent else _USER_AGENTS[0]),
        "Accept": _ACCEPT,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": encodings or _ACCEPT_ENCODING,
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }
    if extra:
        h.update(extra)
    return h


# --------------------------------------------------------------------------
# Rung 1 -- plain HTTP
# --------------------------------------------------------------------------

class PlainFetcher:
    """httpx when present, urllib otherwise.

    The stdlib fallback matters: it means a bare `pip install ratchet` can
    still fetch the majority of the open web with zero dependencies.
    """

    name = "plain"

    def __init__(self, markdown: bool = False) -> None:
        # Prefer a site's own markdown rendition when it offers one. HTML stays
        # acceptable at q=0.9, so a site with no markdown answers as before.
        self.markdown = markdown
        # One client per proxy, kept alive between fetches.
        #
        # This used to build a fresh `httpx.Client` per request and tear it
        # down straight after, while sending `Connection: keep-alive` -- a
        # header the code was contradicting. Every page therefore paid a full
        # TCP handshake and a full TLS handshake. Measured against a static
        # public host, 6 requests each way: ~330ms per request cold against
        # ~31ms on a reused connection. That is ~290ms and two round trips
        # bought back on every page after the first on a host, and rung 1 is
        # the rung most pages are served from.
        #
        # Reuse also makes the crawl *cheaper*, not just faster: a handshake is
        # bytes and CPU on both ends, and the origin sees one connection doing
        # polite sequential work rather than a fresh connection per hit, which
        # is what an attacker looks like.
        self._clients: dict[Any, Any] = {}
        self._lock = threading.Lock()

    def available(self) -> bool:
        return True

    def close(self) -> None:
        with self._lock:
            clients, self._clients = list(self._clients.values()), {}
        for c in clients:
            try:
                c.close()
            except Exception:
                pass

    def _client(self, proxy: str | None, timeout: float) -> Any:
        import httpx  # noqa: PLC0415

        # http2 only if `h2` is installed. It is a real saving on hosts that
        # support it, and it is also the shape a browser has -- an HTTP/1.1
        # request carrying a Chrome user agent is a mismatch anyone can see.
        try:
            import h2  # noqa: F401, PLC0415
            http2 = True
        except ImportError:
            http2 = False

        key = (proxy, http2)
        with self._lock:
            client = self._clients.get(key)
            if client is None or client.is_closed:
                client = httpx.Client(
                    follow_redirects=True,
                    timeout=timeout,
                    proxy=proxy,
                    http2=http2,
                    # Sequential per domain by design, so a small pool is the
                    # right size; the point is keeping connections alive
                    # between fetches, not opening many at once.
                    limits=httpx.Limits(max_keepalive_connections=8,
                                        max_connections=16,
                                        keepalive_expiry=60.0),
                )
                self._clients[key] = client
        return client

    def fetch(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:
        started = time.perf_counter()
        hdrs = _base_headers(identity, headers)
        if self.markdown and not (headers and "Accept" in headers):
            hdrs["Accept"] = _ACCEPT_MARKDOWN
        proxy = identity.proxy if identity else None

        try:
            import httpx  # noqa: PLC0415
        except ImportError:
            # The stdlib path unpacks gzip by hand and nothing else, so it must
            # not ask for anything else.
            hdrs["Accept-Encoding"] = _ACCEPT_ENCODING_STDLIB
            return self._urllib(url, hdrs, timeout, proxy, started)

        # Connection-specific headers are illegal over HTTP/2, and httpx owns
        # connection lifetime now regardless of version.
        hdrs.pop("Connection", None)

        try:
            client = self._client(proxy, timeout)
            r = client.get(url, headers=hdrs, timeout=timeout)
            return RawResponse(
                url=url,
                status=r.status_code,
                body=r.text,
                headers=dict(r.headers),
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                final_url=str(r.url),
            )
        except Exception as exc:  # network faults are data, not exceptions
            return RawResponse(
                url=url,
                error=exc,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )

    def _urllib(
        self,
        url: str,
        hdrs: dict[str, str],
        timeout: float,
        proxy: str | None,
        started: float,
    ) -> RawResponse:
        import urllib.error
        import urllib.request

        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {})
        )
        req = urllib.request.Request(url, headers=hdrs)
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = _decompress(resp.read(), resp.headers.get("Content-Encoding"))
                return RawResponse(
                    url=url,
                    status=resp.status,
                    body=raw.decode("utf-8", errors="replace"),
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    elapsed_ms=int((time.perf_counter() - started) * 1000),
                    final_url=resp.url,
                )
        except urllib.error.HTTPError as exc:
            # An HTTP error is a response, not a transport failure. Cloudflare
            # serves its interstitials this way, so the body must survive --
            # and survive *decoded*: this branch used to skip decompression
            # entirely, so a gzipped challenge page arrived as binary and
            # classify could not read the vendor markers that are the whole
            # reason the body is kept.
            body = _decompress(
                exc.read(), exc.headers.get("Content-Encoding")
            ).decode("utf-8", errors="replace")
            return RawResponse(
                url=url,
                status=exc.code,
                body=body,
                headers={k.lower(): v for k, v in (exc.headers or {}).items()},
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )
        except Exception as exc:
            return RawResponse(
                url=url,
                error=exc,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )


# --------------------------------------------------------------------------
# Rung 2 -- TLS/HTTP2 impersonation
# --------------------------------------------------------------------------

class ImpersonateFetcher:
    """curl_cffi. Fixes layers 1 and 2 -- the JA4 handshake shape and the
    HTTP/2 SETTINGS + header ordering -- without paying for a browser.

    This is the highest-value rung by a wide margin: ~1.2x the cost of plain
    HTTP, and it clears the majority of Cloudflare deployments, which never
    get as far as serving a JS challenge.
    """

    name = "impersonate"

    def __init__(self, impersonate: str = "chrome") -> None:
        self.impersonate = impersonate
        self._sessions: dict[Any, Any] = {}
        self._lock = threading.Lock()

    def available(self) -> bool:
        try:
            import curl_cffi  # noqa: F401, PLC0415

            return True
        except ImportError:
            return False

    def _session(self, cffi_requests: Any, proxy: str | None) -> Any:
        """A kept-alive session per proxy.

        The module-level `requests.get` opens a connection and closes it, which
        on this rung throws away more than a handshake: curl_cffi negotiates
        the impersonated TLS *and* an HTTP/2 connection with browser-shaped
        SETTINGS, and reconnecting per page redoes all of it. It is also the
        less browser-like behaviour -- a browser holds its connection open.
        """
        with self._lock:
            session = self._sessions.get(proxy)
            if session is None:
                session = cffi_requests.Session(
                    proxies={"http": proxy, "https": proxy} if proxy else None
                )
                self._sessions[proxy] = session
            return session

    def close(self) -> None:
        with self._lock:
            sessions, self._sessions = list(self._sessions.values()), {}
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass

    def fetch(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:
        started = time.perf_counter()
        try:
            from curl_cffi import requests as cffi_requests  # noqa: PLC0415
        except ImportError as exc:
            return RawResponse(url=url, error=exc)

        proxy = identity.proxy if identity else None
        try:
            session = self._session(cffi_requests, proxy)
            r = session.get(
                url,
                impersonate=self.impersonate,
                timeout=timeout,
                headers=dict(headers) if headers else None,
                allow_redirects=True,
            )
            return RawResponse(
                url=url,
                status=r.status_code,
                body=r.text,
                headers=dict(r.headers),
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                final_url=str(r.url),
            )
        except Exception as exc:
            return RawResponse(
                url=url,
                error=exc,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )


# --------------------------------------------------------------------------
# Rungs 3 and 4 -- real browsers
# --------------------------------------------------------------------------

class _BrowserFetcher:
    """Shared body for the Playwright-shaped rungs.

    The browser is launched once and kept, not launched per URL. A cold Chrome
    start is three to five seconds; paying it on every fetch made the browser
    rung roughly ten times more expensive than the work it was doing. Each
    fetch still gets a fresh context, so cookies and storage do not leak
    between pages the way they would if the context were shared too.

    Call close() when finished; Ladder.close() does it for you.
    """

    name = "browser"
    wait_until = "domcontentloaded"

    def __init__(
        self,
        settle_ms: int = 1200,
        headless: bool = True,
        steps: "Iterable[actions.Step] | None" = None,
    ) -> None:
        self.settle_ms = settle_ms
        self.headless = headless
        # Run after the page settles and before its HTML is read. Validated
        # here so a typo fails at construction, not an hour into a crawl.
        self.steps = actions.validate(steps)
        self.step_failures: list[str] = []
        self._pw: Any = None
        self._browser: Any = None
        self._proxy: str | None = None

    def close(self) -> None:
        for obj, method in ((self._browser, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self._browser = self._pw = None

    def _browser_for(self, proxy: str | None) -> Any:  # pragma: no cover
        """Reuse the running browser, relaunching only if the proxy changed."""
        if self._browser is not None and proxy != self._proxy:
            self.close()
        if self._browser is None:
            self._pw = self._sync_api()().start()
            self._browser = self._launch(self._pw, proxy)
            self._proxy = proxy
        return self._browser

    def _launch(self, playwright: Any, proxy: str | None) -> Any:  # pragma: no cover
        raise NotImplementedError

    def _sync_api(self) -> Any:  # pragma: no cover
        raise NotImplementedError

    def fetch(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:  # pragma: no cover - needs a real browser
        started = time.perf_counter()
        proxy = identity.proxy if identity else None
        context = None
        try:
            browser = self._browser_for(proxy)
        except ImportError as exc:
            return RawResponse(url=url, error=exc)
        except Exception as exc:
            return RawResponse(url=url, error=exc)

        try:
            context = browser.new_context()
            if headers:
                context.set_extra_http_headers(dict(headers))
            page = context.new_page()
            resp = page.goto(
                url, wait_until=self.wait_until, timeout=int(timeout * 1000)
            )
            # Challenge pages often resolve themselves a beat after load.
            page.wait_for_timeout(self.settle_ms)
            self.step_failures = actions.run(page, self.steps)
            body = page.content()
            status = resp.status if resp else None
            hdrs = dict(resp.headers) if resp else {}
            final = page.url
            # The whole reason a browser rung is worth 25x is that it can pass
            # a challenge. The proof it passed is a cookie, and it is set by
            # the challenge script, so it never appears in response headers.
            # Handing it back is what lets the cheap rungs reuse the win.
            try:
                jar = context.cookies()
            except Exception:
                jar = []
            return RawResponse(
                url=url,
                status=status,
                body=body,
                headers=hdrs,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                final_url=final,
                cookies=list(jar),
            )
        except Exception as exc:
            return RawResponse(
                url=url,
                error=exc,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass


class ChromeFetcher(_BrowserFetcher):
    """Patchright: Playwright with the CDP leaks patched at startup.

    First rung that executes JavaScript, and roughly 25x the cost of plain
    HTTP. Do not come here without a classified reason.
    """

    name = "chrome"

    def available(self) -> bool:
        try:
            import patchright  # noqa: F401, PLC0415

            return True
        except ImportError:
            return False

    def _sync_api(self) -> Any:  # pragma: no cover
        from patchright.sync_api import sync_playwright  # noqa: PLC0415

        return sync_playwright

    def _launch(self, playwright: Any, proxy: str | None) -> Any:  # pragma: no cover
        return playwright.chromium.launch(
            headless=self.headless,
            channel="chrome",  # real Chrome, not bundled Chromium, for real TLS
            proxy={"server": proxy} if proxy else None,
        )


class StealthFetcher(_BrowserFetcher):
    """Camoufox: Firefox fork spoofing canvas, WebGL and navigator at the C++
    level rather than by injecting JavaScript.

    Last resort, ~60x plain. Worth noting that this rung and a clean residential
    IP are multiplicative -- Camoufox from a flagged datacentre range routinely
    loses to plain curl_cffi from a clean one.
    """

    name = "stealth"

    def available(self) -> bool:
        try:
            import camoufox  # noqa: F401, PLC0415

            return True
        except ImportError:
            return False

    def fetch(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:  # pragma: no cover - needs a real browser
        started = time.perf_counter()
        try:
            from camoufox.sync_api import Camoufox  # noqa: PLC0415
        except ImportError as exc:
            return RawResponse(url=url, error=exc)

        proxy = identity.proxy if identity else None
        try:
            with Camoufox(
                headless=self.headless,
                humanize=True,
                proxy={"server": proxy} if proxy else None,
                geoip=bool(proxy),
            ) as browser:
                page = browser.new_page()
                resp = page.goto(
                    url, wait_until=self.wait_until, timeout=int(timeout * 1000)
                )
                page.wait_for_timeout(self.settle_ms)
                self.step_failures = actions.run(page, self.steps)
                body = page.content()
                status = resp.status if resp else None
                hdrs = dict(resp.headers) if resp else {}
                final = page.url
                # The whole reason a browser rung is worth 60x is that it can
                # pass a challenge, and the proof is a cookie the challenge
                # script sets, so it never appears in response headers. Read it
                # while the browser is still open: this used to name a
                # `context` that did not exist here, the NameError was caught,
                # and the stealth rung quietly handed back no clearance at all.
                try:
                    jar = page.context.cookies()
                except Exception:
                    jar = []
            return RawResponse(
                url=url,
                status=status,
                body=body,
                headers=hdrs,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                final_url=final,
                cookies=list(jar),
            )
        except Exception as exc:
            return RawResponse(
                url=url,
                error=exc,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )


class UnlockerFetcher:
    """A managed unlocking service, as the last rung.

    Bright Data's Web Unlocker, ScraperAPI, Zyte and the rest all expose the
    same shape: POST a URL, get HTML back, pay per success. They are very good
    at this -- 72 million residential IPs and a CAPTCHA pipeline is not
    something you reproduce -- and they are expensive, which is the entire
    reason the four rungs below exist.

    Ratchet's contribution is not competing with them. It is arriving at this
    rung only when the cheap ones have provably failed, and remembering the
    domains where even this loses, so you stop buying attempts on them.

    Configure with environment variables and nothing happens until you do::

        RATCHET_UNLOCKER_URL   endpoint that accepts {"url": ...}
        RATCHET_UNLOCKER_KEY   bearer token
        RATCHET_UNLOCKER_FIELD JSON field holding the HTML (default: body)

    Unconfigured, `available()` is False and the ladder simply stops at the
    rung below -- the same way it degrades when Camoufox is not installed.
    """

    name = "unlocker"

    _HINTS = {
        401: "key rejected",
        402: "balance exhausted",
        403: "key rejected or plan does not allow this",
        429: "your account is rate limited",
    }

    def __init__(
        self,
        endpoint: str | None = None,
        api_key: str | None = None,
        *,
        body_field: str | None = None,
    ) -> None:
        self.endpoint = endpoint or os.environ.get("RATCHET_UNLOCKER_URL") or ""
        self._key = api_key or os.environ.get("RATCHET_UNLOCKER_KEY") or ""
        self.body_field = (body_field
                           or os.environ.get("RATCHET_UNLOCKER_FIELD") or "body")

    def available(self) -> bool:
        if not (self.endpoint and self._key):
            return False
        try:
            import httpx  # noqa: F401, PLC0415
        except ImportError:
            return False
        return True

    def fetch(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:
        started = time.perf_counter()
        if not self.available():
            return RawResponse(
                url=url,
                error="unlocker rung is not configured (RATCHET_UNLOCKER_URL/KEY)",
                elapsed_ms=0,
            )
        import httpx  # noqa: PLC0415

        payload: dict[str, Any] = {"url": url}
        if identity is not None and identity.country:
            payload["country"] = identity.country
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                resp = client.post(
                    self.endpoint,
                    json=payload,
                    headers={"Authorization": f"Bearer {self._key}",
                             "Content-Type": "application/json"},
                )
            elapsed = int((time.perf_counter() - started) * 1000)

            # The service's own failures are not the target's. A bad key, an
            # exhausted balance or a rate limit on *our account* arrives as
            # 401/402/403/429 from the endpoint, and taking that at face value
            # would report it as the site refusing us -- so running out of
            # credit mid-crawl would quietly mark every remaining hard domain
            # forbidden and cap it, persistently and exportably. Reported as a
            # local fault instead, which teaches memory nothing.
            if resp.status_code in (401, 402, 403, 429) or resp.status_code >= 500:
                return RawResponse(
                    url=url,
                    error=f"{VENDOR_FAULT} endpoint returned {resp.status_code}"
                          f" ({self._HINTS.get(resp.status_code, 'service fault')})",
                    elapsed_ms=elapsed,
                )

            body: str | None
            billable: bool | None = None
            try:
                data = resp.json()
                body = data.get(self.body_field) if isinstance(data, dict) else None
                # Services report the target's status separately from their own.
                status = int(data.get("status", resp.status_code)) \
                    if isinstance(data, dict) else resp.status_code
            except Exception:
                body, status = resp.text, resp.status_code

            if body is None:
                # The service answered, and the configured field was not in the
                # answer. That is our configuration, not the site: every vendor
                # names this differently (`body`, `browserHtml`,
                # `httpResponseBody`), and blaming the domain for it is how a
                # typo in an env var caps a hundred hosts.
                return RawResponse(
                    url=url,
                    error=f"{VENDOR_FAULT} no '{self.body_field}' field in the"
                          f" response; set RATCHET_UNLOCKER_FIELD",
                    elapsed_ms=elapsed,
                )

            # The vendor delivered a page, so the vendor will bill for it --
            # whatever ratchet goes on to think of the contents. Keying the
            # charge off our own verdict understated every bill where the
            # unlocker succeeded and the page turned out to be a soft 404.
            billable = True
            return RawResponse(
                url=url,
                status=status,
                body=body,
                headers={k.lower(): v for k, v in resp.headers.items()},
                elapsed_ms=elapsed,
                final_url=str(resp.url),
                billable=billable,
            )
        except Exception as exc:
            return RawResponse(
                url=url,
                error=exc,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )


def build_fetchers() -> dict[str, Fetcher]:
    """A fresh set, one per Ladder.

    Browser fetchers hold a live Playwright, and Playwright's sync API refuses
    to be driven from a thread other than the one that started it. Sharing one
    instance across `FetchPool` workers therefore let exactly one worker reach
    a browser rung; every other worker got `greenlet.error: cannot switch to a
    different thread`, which the ladder read as the *site* failing. Sharing
    also meant one Ladder's close() stopped the browser the others were using.

    So: instances are never shared. The cost is the one the README already
    quotes -- eight workers can mean eight Chromes, so size a pool against RAM.
    """
    return {
        "plain": PlainFetcher(),
        "impersonate": ImpersonateFetcher(),
        "chrome": ChromeFetcher(),
        "stealth": StealthFetcher(),
        "unlocker": UnlockerFetcher(),
    }


# Availability probes only -- `available()` is a stateless import check. Do not
# fetch through these; use build_fetchers(), or let Ladder do it for you.
DEFAULT_FETCHERS: dict[str, Fetcher] = build_fetchers()


def installed() -> list[str]:
    """Which rungs this machine can actually run."""
    return [name for name, f in DEFAULT_FETCHERS.items() if f.available()]


def report() -> str:
    """Human-readable rung availability, for the CLI and for bug reports."""
    lines = []
    for rung in tiers.RUNGS:
        f = DEFAULT_FETCHERS.get(rung.name)
        mark = "OK     " if f and f.available() else "MISSING"
        deps = ", ".join(rung.requires)
        lines.append(f"  {mark} {rung.level}. {rung.name:<12} {rung.cost:>5.1f}x  ({deps})")
    return "\n".join(lines)
