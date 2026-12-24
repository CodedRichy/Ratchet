"""Did the old robots parser let us fetch anything we should not have?

ratchet used urllib.robotparser until the RFC 9309 matcher replaced it, and
the stdlib reports wildcard-disallowed paths as allowed. Every benchmark run
in this repo was made under that parser, so the honest thing is to check the
corpus rather than assume the bug never fired on it.

Only robots.txt is fetched -- one request per domain, which is the one request
every crawler is entitled to make -- and the seed URLs are re-judged offline
under both matchers. Nothing else is touched.

The number that matters is `WOULD NOT HAVE FETCHED`: seed URLs the old parser
called allowed and the correct matcher calls disallowed. Anything in that list
is a page ratchet fetched without permission, and it belongs in the open rather
than in a footnote.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.robotparser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import robotsrules  # noqa: E402
from ratchet.fetchers import PlainFetcher  # noqa: E402
from ratchet.memory import domain_of  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"
AGENT = "ratchet-benchmark"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urlset", default=str(RESULTS / "urlset.json"))
    ap.add_argument("--out", default=str(RESULTS / "robots_recheck.json"))
    ap.add_argument("--interval", type=float, default=1.5)
    args = ap.parse_args()

    data = json.loads(Path(args.urlset).read_text(encoding="utf-8"))
    # The urlset is a list of [tier, url] pairs; tolerate the other shapes it
    # has had rather than assuming one.
    def as_url(item):
        if isinstance(item, str):
            return item
        if isinstance(item, (list, tuple)):
            return next((x for x in item if isinstance(x, str)
                         and x.startswith("http")), None)
        if isinstance(item, dict):
            return item.get("url")
        return None

    raw_items = data if isinstance(data, list) else list(data.values())
    urls = [u for u in (as_url(i) for i in raw_items) if u]
    print(f"{len(urls)} seed URLs\n", flush=True)

    fetcher = PlainFetcher()
    cache: dict[str, str | None] = {}
    rows = []
    changed = []

    for i, url in enumerate(urls, 1):
        domain = domain_of(url)
        origin = url.split("/")[0] + "//" + url.split("/")[2]
        if domain not in cache:
            try:
                raw = fetcher.fetch(f"{origin}/robots.txt", timeout=20.0)
                cache[domain] = (raw.body or "") if (
                    raw.error is None and raw.status == 200) else None
            except Exception:
                cache[domain] = None
            time.sleep(max(1.0, args.interval))

        body = cache[domain]
        if body is None:
            # No usable robots.txt: both matchers agree there is nothing to
            # disagree about, and the ladder's own posture handles it.
            rows.append({"url": url, "domain": domain, "robots": False})
            continue

        old_parser = urllib.robotparser.RobotFileParser()
        old_parser.parse(body.splitlines())
        old = old_parser.can_fetch(AGENT, url)
        new, rule = robotsrules.allowed(robotsrules.parse(body), AGENT, url)

        row = {"url": url, "domain": domain, "robots": True,
               "old_allowed": old, "new_allowed": new, "rule": rule}
        rows.append(row)
        if old != new:
            changed.append(row)
        if i % 20 == 0:
            print(f"  [{i}/{len(urls)}] {len(changed)} disagreements so far",
                  flush=True)

    over = [r for r in changed if r["old_allowed"] and not r["new_allowed"]]
    under = [r for r in changed if not r["old_allowed"] and r["new_allowed"]]
    judged = [r for r in rows if r.get("robots")]

    print(f"\n=== {len(judged)} URLs judged against a real robots.txt")
    print(f"  disagreements                {len(changed):3d}")
    print(f"  WOULD NOT HAVE FETCHED       {len(over):3d}"
          f"   <- fetched without permission")
    for r in over:
        print(f"     {r['url']}  ({r['rule']})")
    print(f"  wrongly refused before       {len(under):3d}"
          f"   <- coverage the old parser cost us")
    for r in under[:20]:
        print(f"     {r['url']}  ({r['rule']})")

    Path(args.out).write_text(json.dumps(
        {"judged": len(judged), "over_fetched": over, "under_fetched": under},
        indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
