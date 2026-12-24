"""The front door: start at a URL, follow links, get pages back.

`Ladder` decides how each page is fetched; `extract` reads it. This module only
decides which pages come next. It is a breadth-first walk with a page cap and a
depth cap, because a crawl without both is a bill you did not agree to.

Concurrency stays above this layer, same as `Ladder.fetch_all`: pacing and
memory are per-domain, and one sequential walk respects both for free.
"""

from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urldefrag, urlsplit

from .extract import Page, extract
from .ladder import Ladder, LadderError, Result, RobotsDenied
from .purpose import PurposeDenied


@dataclass
class Scraped:
    """One page of a crawl: what was read, and how it was obtained."""

    page: Page
    result: Result
    depth: int


def _key(url: str) -> str:
    return urldefrag(url)[0].rstrip("/")


def crawl(
    start: str,
    *,
    ladder: Ladder | None = None,
    max_pages: int = 20,
    max_depth: int = 1,
    same_site: bool = True,
    follow: Callable[[str], bool] | None = None,
    on_skip: Callable[[str, str], None] | None = None,
    **ladder_kwargs: Any,
) -> Iterator[Scraped]:
    """Yield pages breadth-first from `start`.

    Pass a `Ladder` to share its memory, cache and budget across crawls. With
    none given, one is built from `ladder_kwargs` and closed when the iterator
    finishes. A page that the ladder cannot fetch, or robots forbids, is
    reported to `on_skip(url, reason)` and the crawl carries on.
    """
    if max_pages < 1:
        return
    owned = ladder is None
    lad = ladder if ladder is not None else Ladder(**ladder_kwargs)
    host = urlsplit(start).netloc.lower()
    seen = {_key(start)}
    done: set[str] = set()
    queue: deque[tuple[str, int]] = deque([(start, 0)])
    yielded = 0
    try:
        while queue and yielded < max_pages:
            url, depth = queue.popleft()
            try:
                result = lad.fetch(url, raise_on_failure=False)
            except RobotsDenied as e:
                if on_skip:
                    on_skip(url, f"robots: {e}")
                continue
            except PurposeDenied as e:
                if on_skip:
                    on_skip(url, f"purpose: {e.reason}")
                continue
            except LadderError as e:
                if on_skip:
                    on_skip(url, f"ladder: {e}")
                continue
            if result is None:
                if on_skip:
                    on_skip(url, "no page")
                continue
            ctype = next((v for k, v in result.headers.items()
                          if k.lower() == "content-type"), None)
            page = extract(result.body, result.final_url or url, ctype)
            # Two URLs, one document: `/` and `/index.html`, tracking params,
            # a canonical that points elsewhere. Seen-URL dedupe cannot catch
            # these because the URLs genuinely differ, so key the page itself.
            identity = _key(page.canonical) if page.canonical else (
                hashlib.sha1(f"{page.title}\n{page.text}".encode()).hexdigest()
                if page.text else None)
            if identity is not None:
                if identity in done:
                    if on_skip:
                        on_skip(url, "duplicate page")
                    continue
                done.add(identity)
            yielded += 1
            yield Scraped(page=page, result=result, depth=depth)
            if depth >= max_depth:
                continue
            for link in page.links:
                if same_site and urlsplit(link).netloc.lower() != host:
                    continue
                if follow is not None and not follow(link):
                    continue
                k = _key(link)
                if k in seen:
                    continue
                seen.add(k)
                queue.append((link, depth + 1))
    finally:
        if owned:
            lad.close()


def scrape(url: str, **kwargs: Any) -> Scraped | None:
    """One page, or None when it could not be had."""
    kwargs.setdefault("max_pages", 1)
    kwargs.setdefault("max_depth", 0)
    return next(crawl(url, **kwargs), None)


__all__ = ["Scraped", "crawl", "scrape"]
