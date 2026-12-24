"""How often does a site answer `Accept: text/markdown` with markdown?

Cloudflare's "Markdown for Agents" (Feb 2026) lets an origin behind its edge
return `text/markdown`, with an `x-markdown-tokens` count and a `content-signal`
header, when the client asks for it. It is opt-in per zone. Whether that is
worth a step before rung 1 is a hit-rate question, so this measures the hit
rate instead of arguing about it.

Method: one rung-1 GET per URL per arm, alternating which goes first per URL.
Arm `html` sends the library's normal Accept; arm `markdown` sends
`text/markdown, text/html;q=0.9`. robots.txt is obeyed with the library's own
matcher, >= interval seconds between requests to a host. Responses are
classified with ratchet's `classify`, because the risk is not "no hits", it is
"asking for markdown costs pages on sites that dislike an unusual Accept".

Reported: hit rate, delivery in each arm, the markdown arm's lost pages, and the
size ratio on hits (bytes, a stand-in for tokens where the header is absent).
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
from ratchet.classify import classify  # noqa: E402
from ratchet.fetchers import PlainFetcher  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"
MD_ACCEPT = "text/markdown, text/html;q=0.9"
ARMS = (("html", None), ("markdown", {"Accept": MD_ACCEPT}))


def is_markdown(headers: dict[str, str]) -> bool:
    low = {k.lower(): v for k, v in headers.items()}
    return "text/markdown" in low.get("content-type", "").lower()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urlset", default=str(RESULTS / "urlset.json"))
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(RESULTS / "markdown_probe.json"))
    args = ap.parse_args()

    rows_in = json.loads(Path(args.urlset).read_text(encoding="utf-8"))
    if args.limit:
        rows_in = rows_in[:args.limit]

    fetcher = PlainFetcher()
    robots: dict[str, list | None] = {}
    last: dict[str, float] = {}
    rows = []

    def pace(host: str) -> None:
        wait = args.interval - (time.time() - last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)

    def allowed(url: str, host: str) -> bool:
        origin = f"{urlsplit(url).scheme}://{host}"
        if host not in robots:
            pace(host)
            r = fetcher.fetch(f"{origin}/robots.txt", timeout=args.timeout)
            last[host] = time.time()
            if r.error is not None or not r.status or r.status >= 500:
                robots[host] = None          # unreachable -> full disallow
            elif r.status >= 400:
                robots[host] = []            # absent -> unrestricted
            else:
                robots[host] = robotsrules.parse(r.body or "")
        groups = robots[host]
        if groups is None:
            return False
        return True if not groups else robotsrules.allowed(groups, "chrome", url)[0]

    try:
        for i, (tier, url) in enumerate(rows_in, 1):
            host = urlsplit(url).netloc
            arms = ARMS if i % 2 else tuple(reversed(ARMS))
            row: dict = {"url": url, "tier": tier, "host": host}
            if not allowed(url, host):
                row["skipped"] = "robots"
                rows.append(row)
                continue
            for name, extra in arms:
                pace(host)
                r = fetcher.fetch(url, headers=extra, timeout=args.timeout)
                last[host] = time.time()
                if r.error is not None:
                    row[name] = {"outcome": "error"}
                    continue
                v = classify(status=r.status, body=r.body, headers=r.headers,
                             rung="plain", url=url)
                low = {k.lower(): v_ for k, v_ in r.headers.items()}
                row[name] = {
                    "outcome": "ok" if v.ok else v.outcome.value,
                    "status": r.status,
                    "markdown": is_markdown(r.headers),
                    "bytes": len((r.body or "").encode("utf-8")),
                    "tokens": low.get("x-markdown-tokens"),
                    "signal": low.get("content-signal"),
                }
            rows.append(row)
            if i % 10 == 0 or i == len(rows_in):
                print(f"  [{i}/{len(rows_in)}]", flush=True)
    finally:
        fetcher.close()

    judged = [r for r in rows if "html" in r and "markdown" in r
              and "outcome" in r["html"] and "outcome" in r["markdown"]]
    hits = [r for r in judged if r["markdown"]["markdown"]]
    ok = lambda r, a: r[a]["outcome"] == "ok"  # noqa: E731

    print(f"\n=== {len(judged)} URLs fetched under both Accept headers"
          f" ({sum(1 for r in rows if r.get('skipped'))} skipped by robots)")
    print(f"  markdown hits     {len(hits):3d}"
          f"  ({100 * len(hits) / max(1, len(judged)):.1f}%)")
    print(f"  hosts with a hit  {len({r['host'] for r in hits}):3d}")
    print(f"  delivered html    {sum(ok(r, 'html') for r in judged):3d}")
    print(f"  delivered markdown{sum(ok(r, 'markdown') for r in judged):4d}")
    lost = [r for r in judged if ok(r, "html") and not ok(r, "markdown")]
    print(f"  lost by asking    {len(lost):3d}   <- what the header costs")
    for r in lost[:10]:
        print(f"     {r['host']:<28} markdown={r['markdown']['outcome']}")
    both = [r for r in hits if r["html"].get("bytes") and r["markdown"].get("bytes")]
    if both:
        ratio = sum(r["markdown"]["bytes"] for r in both) / sum(r["html"]["bytes"] for r in both)
        print(f"  bytes on hits     markdown is {100 * ratio:.0f}% of html")
    print(f"  content-signal    {sum(1 for r in hits if r['markdown'].get('signal'))} of"
          f" {len(hits)} hits carried one")

    Path(args.out).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
