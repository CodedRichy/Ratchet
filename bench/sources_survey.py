"""How much of the corpus did not need scraping in the first place?

Rung 0 claims that sites publish machine-readable channels which every
scraper ignores. That is either true at a rate worth building on, or it is a
nice idea. This measures it over the same 160 domains as the cost benchmark,
and reports the number that actually matters: how many of the domains that
beat the entire fetch ladder are reachable another way.

Polite by construction -- robots.txt honoured on every probe, one discovery
per domain, and the answers are persisted so this never has to run twice.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ratchet import Ladder, Memory  # noqa: E402
from ratchet.memory import domain_of  # noqa: E402

from domains import ALL  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--memory", default="bench/results/memory_arm.db",
                    help="the database from the cost benchmark, so capped "
                         "domains can be cross-referenced")
    ap.add_argument("--out", default="bench/results/sources.json")
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-probe", action="store_true",
                    help="autodiscovery only; skip well-known path probing")
    args = ap.parse_args()

    targets = [u for _, u in ALL]
    if args.limit:
        targets = targets[: args.limit]

    mem = Memory(args.memory)
    capped = {d for d, _ in mem.capped_domains()}
    print(f"{len(targets)} domains, {len(capped)} of them capped by failure memory\n",
          flush=True)

    lad = Ladder(memory=mem, min_interval=args.interval, timeout=args.timeout,
                 obey_robots=True, user_agent="ratchet-benchmark", cache=True,
                 ceiling=1)  # discovery never needs a browser
    if args.no_probe:
        lad.sources("https://example.invalid/")  # force finder construction
        if lad._finder is not None:
            lad._finder.probe_well_known = False

    rows = []
    t0 = time.perf_counter()
    try:
        for i, url in enumerate(targets, 1):
            domain = domain_of(url)
            try:
                found = lad.sources(url)
                row = {
                    "domain": domain,
                    "capped": domain in capped,
                    "sitemaps": len(found.sitemaps),
                    "feeds": len(found.feeds),
                    "apis": len(found.apis),
                    "jsonld": len(found.structured),
                    "any": found.any,
                    "best": found.best,
                }
            except Exception as exc:
                row = {"domain": domain, "capped": domain in capped,
                       "error": f"{type(exc).__name__}", "any": False,
                       "sitemaps": 0, "feeds": 0, "apis": 0, "jsonld": 0,
                       "best": None}
            rows.append(row)
            if i % 20 == 0:
                have = sum(1 for r in rows if r["any"])
                print(f"  {i}/{len(targets)}  {have} publish something "
                      f"({time.perf_counter() - t0:.0f}s)", flush=True)
    finally:
        lad.close()

    Path(args.out).write_text(json.dumps(rows, indent=2), encoding="utf-8")

    total = len(rows)
    have = [r for r in rows if r["any"]]
    capped_rows = [r for r in rows if r["capped"]]
    capped_have = [r for r in capped_rows if r["any"]]

    print(f"\n=== {total} domains")
    print(f"  publish something machine-readable   {len(have):3d}  "
          f"({len(have)/total:.0%})")
    for key, label in (("apis", "an API"), ("feeds", "a feed"),
                       ("sitemaps", "a sitemap"), ("jsonld", "JSON-LD in-page")):
        n = sum(1 for r in rows if r.get(key))
        print(f"    {label:<34} {n:3d}  ({n/total:.0%})")

    if capped_rows:
        print(f"\n=== the {len(capped_rows)} domains that beat the whole ladder")
        print(f"  reachable another way                {len(capped_have):3d}  "
              f"({len(capped_have)/len(capped_rows):.0%})")
        for r in capped_have:
            print(f"    {r['domain']:<28} -> {r['best']}")
        if not capped_have:
            print("    none -- for these, scraping really was the only route")

    print(f"\nwrote {args.out}")
    mem.close()


if __name__ == "__main__":
    main()
