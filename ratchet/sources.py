"""Rung 0, part two: ask whether you should be scraping this at all.

Every scraper starts from the assumption that the way to get a site's data is
to take it from the HTML. Sites keep saying otherwise -- in their robots.txt,
in a `<link rel="alternate">`, in an OpenAPI document, in a bulk dump -- and
no scraper on GitHub reads any of it. Ratchet's own README has said "check for
an API first" since the first commit and then didn't automate it either.

This module automates it. Given a URL it reports the channels the site
publishes deliberately:

  * sitemaps, from robots.txt and the conventional locations
  * RSS/Atom feeds, from `<link rel="alternate">` autodiscovery
  * an API, from an OpenAPI/Swagger document or a `<link rel="alternate">`
    pointing at JSON
  * structured data already embedded in the page (JSON-LD)

Why this belongs in a cost model rather than a politeness lecture: a published
channel is free, is not rate-limited into a browser climb, does not break when
the DOM is restyled, and cannot be blocked by a bot-management vendor because
it was put there to be read. It beats every rung on every axis at once. The
one thing it costs is a lookup, and the lookup is cached.

Discovery is best-effort by construction. A site with nothing published gets a
`Sources` with everything empty, the ladder proceeds exactly as before, and the
negative result is remembered so the next run does not look again.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping
from urllib.parse import urljoin, urlsplit

# Conventional locations. Cheap to try, and a hit removes an entire scraping
# problem, so the asymmetry is heavily in favour of looking.
WELL_KNOWN_SITEMAPS = ("/sitemap.xml", "/sitemap_index.xml", "/sitemap-index.xml")
WELL_KNOWN_APIS = (
    "/openapi.json", "/swagger.json", "/api/openapi.json",
    "/.well-known/openapi.json", "/api-docs", "/api/v1/openapi.json",
)

_LINK_TAG = re.compile(r"<link\b[^>]*>", re.I)
_ATTR = re.compile(r'(\w[\w-]*)\s*=\s*["\']([^"\']*)["\']')
_JSON_LD = re.compile(
    r'<script\b[^>]*type\s*=\s*["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)
_SITEMAP_LINE = re.compile(r"^\s*sitemap\s*:\s*(\S+)", re.I | re.M)

FEED_TYPES = (
    "application/rss+xml",
    "application/atom+xml",
    "application/feed+json",
    "application/json+oembed",
)
API_TYPES = ("application/json", "application/ld+json", "application/vnd.api+json")


@dataclass
class Sources:
    """What a site publishes on purpose, for this URL's host."""

    domain: str
    sitemaps: list[str] = field(default_factory=list)
    feeds: list[str] = field(default_factory=list)
    apis: list[str] = field(default_factory=list)
    structured: list[dict[str, Any]] = field(default_factory=list)
    checked: bool = False

    @property
    def any(self) -> bool:
        return bool(self.sitemaps or self.feeds or self.apis or self.structured)

    @property
    def best(self) -> str | None:
        """The channel to prefer, most structured first.

        An API returns data. A feed returns recent items with dates. A sitemap
        returns URLs and nothing else -- useful for discovery, useless for
        content. Ranking them means the caller does not have to.
        """
        for candidate in (self.apis, self.feeds, self.sitemaps):
            if candidate:
                return candidate[0]
        return None

    def summary(self) -> str:
        if not self.any:
            return f"{self.domain}: nothing published; scraping is the only route"
        bits = []
        for label, items in (("api", self.apis), ("feed", self.feeds),
                             ("sitemap", self.sitemaps)):
            if items:
                bits.append(f"{len(items)} {label}{'s' if len(items) > 1 else ''}")
        if self.structured:
            bits.append(f"{len(self.structured)} JSON-LD block"
                        f"{'s' if len(self.structured) > 1 else ''} in-page")
        return f"{self.domain}: {', '.join(bits)}"


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def parse_link_tags(html: str, base: str) -> tuple[list[str], list[str]]:
    """(feeds, apis) declared by `<link rel="alternate">` autodiscovery.

    This is the mechanism every browser and feed reader has used for twenty
    years. It is a stable, intentional, machine-readable statement by the site
    about where its content lives, and scrapers ignore it universally.
    """
    feeds: list[str] = []
    apis: list[str] = []
    for tag in _LINK_TAG.findall(html or ""):
        attrs = {k.lower(): v for k, v in _ATTR.findall(tag)}
        rel = (attrs.get("rel") or "").lower()
        if "alternate" not in rel and "service" not in rel:
            continue
        href = attrs.get("href")
        if not href:
            continue
        mime = (attrs.get("type") or "").lower()
        full = urljoin(base, href)
        if mime in FEED_TYPES:
            feeds.append(full)
        elif mime in API_TYPES:
            apis.append(full)
    return feeds, apis


def parse_json_ld(html: str) -> list[dict[str, Any]]:
    """Structured data the page already contains.

    When this is present the extraction problem is frequently over before it
    started: the site has handed you typed fields, and no selector you write
    will be more durable than the schema.org contract it is publishing.
    """
    out: list[dict[str, Any]] = []
    for blob in _JSON_LD.findall(html or ""):
        try:
            data = json.loads(blob.strip())
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            out.append(data)
        elif isinstance(data, list):
            out.extend(d for d in data if isinstance(d, dict))
    return out


def parse_robots_sitemaps(robots_txt: str, base: str) -> list[str]:
    """`Sitemap:` lines. Global directives, valid regardless of user-agent."""
    return [urljoin(base, m.strip()) for m in _SITEMAP_LINE.findall(robots_txt or "")]


class SourceFinder:
    """Discovers published channels, once per domain, and remembers the answer.

    Takes a `fetch` callable rather than a fetcher object so it can be driven
    by the ladder's cheapest rung, by a test, or by a saved fixture. Nothing
    here needs a browser: a site that requires JavaScript to tell you it has an
    API has not really told you.
    """

    def __init__(
        self,
        fetch: Any,
        *,
        probe_well_known: bool = True,
        timeout: float = 10.0,
    ) -> None:
        self._fetch = fetch
        # Probing costs a handful of requests per domain, once. Turn it off
        # for a corpus of thousands of domains you will each touch once.
        self.probe_well_known = probe_well_known
        self.timeout = timeout
        self._seen: dict[str, Sources] = {}

    def _get(self, url: str) -> tuple[int | None, str]:
        try:
            raw = self._fetch(url, timeout=self.timeout)
        except Exception:
            return None, ""
        return raw.status, (raw.body or "")

    def find(self, url: str, *, html: str | None = None,
             robots_txt: str | None = None) -> Sources:
        """Everything this host publishes deliberately.

        `html` and `robots_txt` let the caller donate documents it already
        fetched, which is the common case inside the ladder and makes the whole
        thing free.
        """
        origin = _origin(url)
        domain = urlsplit(url).netloc.lower()
        if domain in self._seen:
            return self._seen[domain]

        found = Sources(domain=domain, checked=True)

        if robots_txt is None:
            _, robots_txt = self._get(urljoin(origin + "/", "robots.txt"))
        found.sitemaps.extend(parse_robots_sitemaps(robots_txt, origin))

        if html is None:
            status, html = self._get(url)
            if status is not None and status >= 400:
                html = ""
        feeds, apis = parse_link_tags(html, url)
        found.feeds.extend(feeds)
        found.apis.extend(apis)
        found.structured.extend(parse_json_ld(html))

        if self.probe_well_known:
            if not found.sitemaps:
                for path in WELL_KNOWN_SITEMAPS:
                    status, body = self._get(origin + path)
                    if status == 200 and ("<urlset" in body
                                          or "<sitemapindex" in body):
                        found.sitemaps.append(origin + path)
                        break
            if not found.apis:
                for path in WELL_KNOWN_APIS:
                    status, body = self._get(origin + path)
                    if status == 200 and _looks_like_openapi(body):
                        found.apis.append(origin + path)
                        break

        found.sitemaps = _dedupe(found.sitemaps)
        found.feeds = _dedupe(found.feeds)
        found.apis = _dedupe(found.apis)
        self._seen[domain] = found
        return found


def _looks_like_openapi(body: str) -> bool:
    head = (body or "")[:2000].lower()
    return ('"openapi"' in head or '"swagger"' in head) and '"paths"' in head


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


__all__ = [
    "Sources", "SourceFinder", "parse_link_tags", "parse_json_ld",
    "parse_robots_sitemaps",
]
