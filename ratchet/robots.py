"""robots.txt policy.

The matcher lives in ratchet/robotsrules.py and is hand-written, which was not
the original plan. `urllib.robotparser` does prefix matching and first-match
precedence; RFC 9309 requires wildcards and longest-match precedence, so the
stdlib reported `Disallow: /*/private/` and `Disallow: /*.pdf$` as **allowed**.
Those are permissive failures -- fetching what a site disallowed, silently --
and that is the one bug class here that costs somebody else's consent rather
than money. See robotsrules.py for the measurements.

What this module adds on top: caching, a sane failure posture, and surfacing
Crawl-delay so the ladder can slow itself down instead of being told to.

Failure posture follows RFC 9309:

  * 2xx  -> parse and obey
  * 4xx  -> no restrictions; crawling is allowed
  * 5xx or unreachable -> treat as complete disallow

That last rule is the one people skip. A site whose robots.txt is briefly down
has not granted permission, and guessing in your own favour is how a scraper
earns a block it deserves.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from . import robotsrules

if TYPE_CHECKING:  # pragma: no cover
    from .fetchers import Fetcher

DEFAULT_AGENT = "ratchet"

# robots.txt is not a document that changes often; re-reading it per URL would
# cost more than the crawl it governs.
TTL_SECONDS = 3600.0

# A *failure* is not a document and must not be cached like one. Denying on an
# unreachable robots.txt is right; remembering that denial for an hour is not --
# one timeout would cost the entire origin for an hour of the crawl, and the
# crawl would never find out the site had come back.
#
# But retrying every minute against a server that is returning 5xx is the other
# error, so the retry backs off: 60s, 120s, 240s, ... capped at the normal TTL.
# A blip heals in a minute; a sustained outage is left alone.
FAIL_TTL_SECONDS = 60.0


@dataclass
class Policy:
    allowed: bool
    crawl_delay: float | None = None
    reason: str = ""


class RobotsCache:
    """Per-origin robots.txt decisions, cached with a TTL."""

    def __init__(
        self,
        fetcher: "Fetcher | None" = None,
        *,
        agent: str = DEFAULT_AGENT,
        ttl: float = TTL_SECONDS,
        fail_ttl: float = FAIL_TTL_SECONDS,
        timeout: float = 15.0,
    ) -> None:
        if fetcher is None:
            from .fetchers import PlainFetcher  # local import avoids a cycle

            fetcher = PlainFetcher()
        self.fetcher = fetcher
        self.agent = agent
        self.ttl = ttl
        self.fail_ttl = fail_ttl
        self.timeout = timeout
        self._cache: dict[str, tuple[float, list[robotsrules.Group] | bool]] = {}
        # Consecutive failed loads per origin, for the backoff.
        self._failures: dict[str, int] = {}

    def _origin(self, url: str) -> str:
        parts = urlsplit(url)
        return urlunsplit((parts.scheme or "https", parts.netloc, "", "", ""))

    def _load(self, origin: str) -> "list[robotsrules.Group] | bool":
        """Return parsed groups, or a bool meaning allow-all / deny-all."""
        raw = self.fetcher.fetch(f"{origin}/robots.txt", timeout=self.timeout)

        if raw.error is not None:
            return False  # unreachable -> complete disallow
        if raw.status is not None and 400 <= raw.status < 500:
            return True  # absent -> unrestricted
        if raw.status is not None and raw.status >= 500:
            return False
        if not raw.body:
            return True

        groups = robotsrules.parse(raw.body)
        return groups if groups else True

    def _ttl_for(self, origin: str, hit: tuple) -> float:
        """How long the cached answer stands before it is worth asking again.

        A real robots.txt stands for the full TTL. A failure stands for much
        less, doubling per consecutive failure so a blip heals in a minute and
        a sustained outage is not hammered. Never longer than the normal TTL --
        a site that has been unreachable all day still deserves to be re-asked
        as often as one that answered.
        """
        if hit[1] is not False:
            return self.ttl
        failures = max(1, self._failures.get(origin, 1))
        return min(self.ttl, self.fail_ttl * (2 ** (failures - 1)))

    def check(self, url: str) -> Policy:
        origin = self._origin(url)
        now = time.monotonic()
        hit = self._cache.get(origin)
        if hit is None or now - hit[0] > self._ttl_for(origin, hit):
            try:
                loaded = self._load(origin)
            except Exception:
                loaded = False
            if loaded is False:
                self._failures[origin] = self._failures.get(origin, 0) + 1
            else:
                self._failures.pop(origin, None)
            self._cache[origin] = (now, loaded)
        else:
            loaded = hit[1]

        if loaded is True:
            return Policy(True, None, "no robots.txt restrictions")
        if loaded is False:
            return Policy(False, None, "robots.txt unreachable or 5xx; treating as disallow")

        ok, rule = robotsrules.allowed(loaded, self.agent, url)
        delay = robotsrules.crawl_delay(loaded, self.agent)
        # The reason carries the deciding rule rather than a verdict word: a
        # receipt saying "allowed by robots.txt" proves nothing later, and
        # "Allow: /search/public" does.
        return Policy(ok, delay, rule)
