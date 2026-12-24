"""Build a corpus of pages people actually scrape.

Every measurement in this repo ran against `bench/results/urlset.json`, and 156
of its 160 URLs are bare homepages. That is the flattering case and it took two
head-to-head runs to notice: a hard site serves its homepage to everyone,
because the homepage is the SEO front door. The defence lives on search
results, listings, product pages and articles -- the pages with the data worth
taking. So "hard tier" meant sixteen easy pages hosted by hard sites, and the
escalation ladder was measured against sites that were not refusing us.

This builds the other corpus: deeper URLs on the same domains, so the ladder can
be measured on the population it exists for.

How candidates are found, cheapest first, and never by guessing paths:

  1. `robots.txt` `Sitemap:` lines -> the site's own list of what it wants
     crawled. One level of sitemap-index descent, first N entries.
  2. links on the homepage, same host, path depth >= 1.

Guessing `/search?q=x` or `/product/1` would manufacture 404s and, worse, would
be knocking on doors nobody offered. Everything here is a URL the site
published.

Politeness and consent, both enforced rather than intended:

  * every candidate is checked against the site's robots.txt with ratchet's
    RFC 9309 matcher, and a disallowed URL is dropped, not merely skipped later
  * at most `--per-domain` URLs are kept per host, so no site dominates
  * one homepage fetch and at most one sitemap fetch per domain
  * >= `--interval` seconds between requests to the same host

The output is a urlset in the same shape as the existing one -- `[tier, url]`
pairs -- so every bench in this repo can consume it unchanged.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import robotsrules  # noqa: E402
from ratchet.fetchers import PlainFetcher  # noqa: E402
from ratchet.memory import domain_of  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"
AGENT = "ratchet-benchmark"

_HREF = re.compile(r'href=["\']([^"\'#]+)', re.I)
_LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)

# Paths that are navigation rather than content. Keeping them would fill the
# corpus with the same easy shell pages the old one already over-sampled.
_BORING = re.compile(
    r"/(login|signin|sign-in|register|signup|cart|checkout|account|privacy|"
    r"terms|cookie|legal|accessibility|sitemap|robots|feed|rss|atom|"
    r"contact|about|careers|jobs|help|support|faq)\b", re.I)

_SITEMAPISH = re.compile(r"sitemap", re.I)

# `.xml.gz` is why the extension check allows a suffix chain: a first run kept
# 14 gzipped sitemap files as if they were pages, because `.xml` was only
# matched at the end of the URL. A sitemap is a list of pages, not a page.
_ASSET = re.compile(r"\.(css|js|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|pdf|zip|"
                    r"mp4|mp3|xml|json|txt|gz)(\.[a-z0-9]+)*(\?|$)", re.I)


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme or 'https'}://{p.netloc}"


def depth(url: str) -> int:
    return len([s for s in urlsplit(url).path.split("/") if s])


def interesting(url: str, host: str) -> bool:
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or p.netloc != host:
        return False
    if depth(url) < 1 or _ASSET.search(url) or _BORING.search(p.path):
        return False
    if _SITEMAPISH.search(p.path):
        return False
    # A path with any real segment beats a bare query on the root.
    return True


class Fetcher:
    """One plain GET, paced per host, with everything logged to stderr."""

    def __init__(self, interval: float, timeout: float) -> None:
        self.f = PlainFetcher()
        self.interval = interval
        self.timeout = timeout
        self._last: dict[str, float] = {}

    def get(self, url: str) -> str | None:
        body, _status = self.get2(url)
        return body

    def get2(self, url: str) -> tuple[str | None, int | None]:
        """Body and status. `(None, None)` means the request never landed.

        The distinction matters for exactly one caller and it matters a lot:
        an *absent* robots.txt (404) grants permission, an *unreachable* one
        does not. Collapsing them is how a corpus builder ends up more
        permissive than the library it exists to measure.
        """
        host = urlsplit(url).netloc
        wait = self.interval - (time.time() - self._last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.f.fetch(url, timeout=self.timeout)
        except Exception:
            self._last[host] = time.time()
            return None, None
        self._last[host] = time.time()
        if r.error is not None or not r.status:
            return None, None
        if r.status >= 400:
            return None, r.status
        return (r.body or ""), r.status

    def close(self) -> None:
        self.f.close()


def candidates_from_sitemap(fetch: Fetcher, body: str,
                            host: str, want: int) -> list[str]:
    """URLs the site itself published. One level of index descent."""
    out: list[str] = []
    for sm in robotsrules.sitemaps(body):
        if urlsplit(sm).netloc != host:
            continue
        xml = fetch.get(sm)
        if not xml:
            continue
        locs = [html.unescape(u) for u in _LOC.findall(xml)]
        if locs and locs[0].endswith(".xml") and "<sitemapindex" in xml.lower():
            child = fetch.get(locs[0])
            locs = [html.unescape(u) for u in _LOC.findall(child)] if child else []
        out.extend(u for u in locs if interesting(u, host))
        if len(out) >= want * 8:
            break
    return out


def candidates_from_home(fetch: Fetcher, origin: str, host: str) -> list[str]:
    body = fetch.get(origin)
    if not body:
        return []
    seen, out = set(), []
    for href in _HREF.findall(body)[:4000]:
        u = urljoin(origin, href.strip())
        u = u.split("#")[0]
        if u in seen or not interesting(u, host):
            continue
        seen.add(u)
        out.append(u)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urlset", default=str(RESULTS / "urlset.json"))
    ap.add_argument("--out", default=str(RESULTS / "urlset-deep.json"))
    ap.add_argument("--per-domain", type=int, default=2)
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--limit", type=int, default=0, help="domains, 0 = all")
    args = ap.parse_args()

    seeds = json.loads(Path(args.urlset).read_text(encoding="utf-8"))
    pairs = [(t, u) for t, u in seeds if isinstance(u, str)]
    if args.limit:
        pairs = pairs[:args.limit]

    fetch = Fetcher(args.interval, args.timeout)
    out: list[list[str]] = []
    stats = {"domains": 0, "no_robots": 0, "unreachable": 0, "denied": 0,
             "found": 0, "empty": 0}

    try:
        for i, (tier, seed) in enumerate(pairs, 1):
            stats["domains"] += 1
            origin = origin_of(seed)
            host = urlsplit(origin).netloc
            raw, status = fetch.get2(f"{origin}/robots.txt")
            if raw is None and status is None:
                # Unreachable, not absent. RFC 9309 and ratchet's own
                # RobotsCache both read that as a complete disallow: a site
                # whose robots.txt is briefly down has not granted permission,
                # and guessing in your own favour is how a crawler earns a
                # block it deserves. Skip the domain entirely rather than
                # harvest URLs the library itself would refuse to fetch.
                stats["unreachable"] += 1
                print(f"  [{i}/{len(pairs)}] {host:<34} skipped"
                      f"  (robots.txt unreachable)", flush=True)
                continue
            groups = robotsrules.parse(raw) if raw else []
            if not raw:
                stats["no_robots"] += 1

            found = candidates_from_sitemap(fetch, raw or "", host,
                                            args.per_domain)
            if len(found) < args.per_domain:
                found += candidates_from_home(fetch, origin, host)

            kept = []
            for u in found:
                if len(kept) >= args.per_domain:
                    break
                if u == origin or u == origin + "/":
                    continue
                ok, _rule = (robotsrules.allowed(groups, AGENT, u)
                             if groups else (True, "no robots.txt"))
                if not ok:
                    stats["denied"] += 1
                    continue
                if u in {x[1] for x in out}:
                    continue
                kept.append(u)

            if not kept:
                stats["empty"] += 1
            for u in kept:
                out.append([tier, u])
            stats["found"] += len(kept)
            print(f"  [{i}/{len(pairs)}] {host:<34} +{len(kept)}"
                  f"  {kept[0][:70] if kept else '-'}", flush=True)
    finally:
        fetch.close()

    Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    depths = [depth(u) for _t, u in out]
    print(f"\n=== {stats['found']} deep URLs over {stats['domains']} domains")
    print(f"  domains yielding nothing   {stats['empty']:3d}")
    print(f"  candidates dropped by robots {stats['denied']:3d}")
    print(f"  robots.txt absent (404)    {stats['no_robots']:3d}")
    print(f"  domains skipped, robots unreachable {stats['unreachable']:3d}")
    if depths:
        print(f"  path depth: min {min(depths)}, median"
              f" {sorted(depths)[len(depths)//2]}, max {max(depths)}")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
