"""Does a published channel actually deliver, on a domain that beat the ladder?

The survey answered a weaker question than it looked like. Two gaps:

  1. A `Sitemap:` line in robots.txt is a *claim*. Nothing fetched it. A
     domain can advertise a sitemap it will not serve you.
  2. A sitemap yields URLs, not content. If the pages it lists are the same
     pages the ladder already lost, the sitemap saved discovery and nothing
     else. Reporting "reachable another way" off a sitemap count would be
     exactly the rescue narrative the goal forbids.

So this fetches. For every capped domain with a candidate channel:

  * GET the channel itself at rung 1 (plain httpx, no browser) and check the
    bytes are the document type claimed -- a login wall that returns 200 is
    not a sitemap.
  * If it is a sitemap, pull sample page URLs out of it and fetch one, also
    at rung 1. That is the question that decides whether the channel is a
    content channel or only a discovery channel.

Everything runs through the Ladder with obey_robots=True and a >=1s interval,
capped at rung 1 so no browser and no paid rung can be reached.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import Ladder, Memory  # noqa: E402
from ratchet.memory import domain_of  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"

# What each channel type must actually contain to count as served.
MARKERS = {
    "sitemap": ("<urlset", "<sitemapindex"),
    "feed": ("<rss", "<feed", "<rdf:RDF"),
    "api": ("{", "["),
}

LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


def kind_of(url: str, row: dict) -> str:
    if row.get("feeds") and url in row.get("feed_urls", [url]):
        return "feed"
    if url.endswith((".json",)) or "/api" in url or "wp-json" in url:
        return "api"
    return "sitemap"


def served(body: str, kind: str) -> bool:
    """Is this the document it claims to be, rather than a wall that says 200?"""
    head = body.lstrip()[:4000].lower()
    return any(m.lower() in head for m in MARKERS[kind])


def split_locs(body: str, domain: str) -> tuple[list[str], list[str]]:
    """(child sitemaps, page URLs) on this domain, in document order."""
    children, pages = [], []
    for loc in LOC.findall(body):
        if domain_of(loc) != domain:
            continue          # stay on the domain we are testing
        (children if loc.endswith((".xml", ".xml.gz")) else pages).append(loc)
    return children, pages


def sample_pages(body: str, domain: str, fetch, n: int = 3) -> list[str]:
    """Page URLs out of a sitemap, descending one level through an index.

    Most large sites publish an index whose entries are more sitemaps. Stopping
    there and calling it "index only" would under-report the channel just as
    badly as counting an unfetched robots.txt line would over-report it, so
    this follows exactly one child -- enough to reach pages, bounded so a
    survey never turns into a crawl.
    """
    children, pages = split_locs(body, domain)
    if pages:
        return pages[:n]
    for child in children[:2]:            # two attempts, then give up honestly
        try:
            sub = fetch(child)
        except Exception:
            continue
        _, pages = split_locs(sub.body, domain)
        if pages:
            return pages[:n]
    return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", default=str(RESULTS / "sources.json"))
    ap.add_argument("--memory", default=str(RESULTS / "memory_arm.db"))
    ap.add_argument("--out", default=str(RESULTS / "alternatives.json"))
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--capped-only", action="store_true", default=True)
    args = ap.parse_args()

    rows = json.load(open(args.sources, encoding="utf-8"))
    targets = [r for r in rows if r["any"] and r["best"]
               and (r["capped"] or not args.capped_only)]
    print(f"{len(targets)} domains with a candidate channel to verify\n", flush=True)

    mem = Memory(args.memory)
    lad = Ladder(memory=mem, min_interval=max(1.0, args.interval),
                 timeout=args.timeout, obey_robots=True,
                 user_agent="ratchet-benchmark", cache=True,
                 ceiling=1)   # plain httpx only: no browser, nothing paid

    out = []
    t0 = time.perf_counter()
    try:
        for i, r in enumerate(targets, 1):
            domain, url = r["domain"], r["best"]
            kind = kind_of(url, r)
            rec = {"domain": domain, "channel": url, "kind": kind,
                   "channel_ok": False, "channel_status": None,
                   "page_tested": None, "page_ok": None, "note": ""}
            try:
                res = lad.fetch(url)
                rec["channel_status"] = res.status
                rec["channel_ok"] = served(res.body, kind)
                if not rec["channel_ok"]:
                    rec["note"] = "200 but not the document it claims to be"
                elif kind == "sitemap":
                    pages = sample_pages(res.body, domain, lad.fetch)
                    if not pages:
                        rec["note"] = "no page URLs reachable through the index"
                    else:
                        rec["page_tested"] = pages[0]
                        try:
                            p = lad.fetch(pages[0])
                            rec["page_ok"] = True
                            rec["note"] = f"page served at rung {p.rung}"
                        except Exception as exc:
                            rec["page_ok"] = False
                            rec["note"] = f"page blocked: {type(exc).__name__}"
                else:
                    rec["note"] = "content channel: the document is the content"
            except Exception as exc:
                rec["note"] = f"channel blocked: {type(exc).__name__}"
            out.append(rec)
            flag = "OK " if rec["channel_ok"] else "-- "
            print(f"  [{i:3}/{len(targets)}] {flag}{domain:28} {rec['note']}",
                  flush=True)
    finally:
        lad.close()
        mem.close()

    Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")

    n = len(out)
    chan = [r for r in out if r["channel_ok"]]
    content = [r for r in chan if r["kind"] in ("feed", "api")]
    site = [r for r in chan if r["kind"] == "sitemap"]
    unlocked = [r for r in site if r["page_ok"] is True]
    print(f"\n=== verified, {time.perf_counter()-t0:.0f}s")
    print(f"  candidates claimed                   {n:3d}")
    print(f"  channel actually served at rung 1    {len(chan):3d} "
          f"({len(chan)/n:.0%} of claims)")
    print(f"    content channels (feed/api)        {len(content):3d}  "
          f"-- these deliver the content itself")
    print(f"    sitemaps                           {len(site):3d}  "
          f"-- URLs only, unless the pages serve too")
    print(f"      whose sample page also served    {len(unlocked):3d}")
    real = len(content) + len(unlocked)
    print(f"\n  capped domains genuinely reachable at rung 1: {real} of {n} claimed")
    print(f"  wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
