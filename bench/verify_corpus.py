"""Re-check a corpus against the library's own robots posture, and drop.

`deep_corpus.py` originally treated an *unreachable* robots.txt the same as an
*absent* one, and admitted candidates in both cases. That is wrong and it is
wrong in the direction that matters: RFC 9309 and ratchet's own `RobotsCache`
both read unreachable-or-5xx as a **complete disallow**, on the grounds that a
site whose robots.txt is briefly down has not granted permission. The builder
was therefore more permissive than the library it exists to measure, and a
corpus built by it can contain URLs ratchet itself would refuse to fetch.

This re-checks every host in a corpus and rewrites it with the offenders
removed. One robots.txt request per host -- the one request every crawler is
entitled to make -- and nothing else is touched.

Run it after any corpus build, and keep the report: "we checked" is worth
nothing next to "we checked, here is what it removed".
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import robotsrules  # noqa: E402
from ratchet.fetchers import PlainFetcher  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"
AGENT = "ratchet-benchmark"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urlset", default=str(RESULTS / "urlset-deep.json"))
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--write", action="store_true",
                    help="rewrite the urlset with disallowed URLs removed")
    args = ap.parse_args()

    path = Path(args.urlset)
    rows = json.loads(path.read_text(encoding="utf-8"))
    hosts: dict[str, list] = {}
    for tier, url in rows:
        hosts.setdefault(urlsplit(url).netloc, []).append((tier, url))

    f = PlainFetcher()
    keep, dropped = [], []
    try:
        for i, (host, entries) in enumerate(sorted(hosts.items()), 1):
            origin = f"https://{host}"
            try:
                r = f.fetch(f"{origin}/robots.txt", timeout=args.timeout)
            except Exception:
                r = None
            time.sleep(args.interval)

            if r is None or r.error is not None or not r.status:
                # Unreachable. Complete disallow -- drop every URL on the host.
                for tier, url in entries:
                    dropped.append((url, "robots.txt unreachable"))
                print(f"  [{i}/{len(hosts)}] {host:<34} DROP {len(entries)}"
                      f"  (unreachable)", flush=True)
                continue
            if r.status >= 500:
                for tier, url in entries:
                    dropped.append((url, f"robots.txt {r.status}"))
                print(f"  [{i}/{len(hosts)}] {host:<34} DROP {len(entries)}"
                      f"  ({r.status})", flush=True)
                continue

            groups = robotsrules.parse(r.body or "") if r.status < 400 else []
            bad = 0
            for tier, url in entries:
                if groups:
                    ok, rule = robotsrules.allowed(groups, AGENT, url)
                else:
                    ok, rule = True, "robots.txt absent (404)"
                if ok:
                    keep.append([tier, url])
                else:
                    dropped.append((url, rule))
                    bad += 1
            if bad:
                print(f"  [{i}/{len(hosts)}] {host:<34} DROP {bad}"
                      f"/{len(entries)}", flush=True)
    finally:
        f.close()

    print(f"\n=== {len(rows)} URLs checked over {len(hosts)} hosts")
    print(f"  kept     {len(keep):4d}")
    print(f"  dropped  {len(dropped):4d}")
    for url, why in dropped[:40]:
        print(f"     {url[:76]}  <- {why}")
    if len(dropped) > 40:
        print(f"     ... and {len(dropped) - 40} more")

    if args.write:
        path.write_text(json.dumps(keep, indent=1), encoding="utf-8")
        print(f"\nrewrote {path}")
    else:
        print("\n(dry run; pass --write to rewrite the urlset)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
