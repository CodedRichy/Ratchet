"""Does rung 1 do better lying about being Chrome, or telling the truth?

Rung 1 sends a Chrome 139 User-Agent over httpx. Every layer beneath that
string contradicts it, and this session made the contradiction more specific
rather than less: enabling HTTP/2 means the connection now negotiates with
Python h2's SETTINGS frame while claiming to be Chrome. curl_cffi impersonates
Chrome's TLS and h2 shape properly, and that is rung 2's entire job. Rung 1
pretending is the same incoherence the project criticises elsewhere, sitting in
its own code.

The argument for telling the truth is that a coherent bot beats a broken
browser, and that it makes the ladder's tiers mean something -- rung 1 honest,
rung 2 impersonation. The argument against is that it might simply cost pages.

That is a question with a number, so this measures it instead of arguing.

Method: one rung-1 GET per URL under each identity, alternating which goes
first per URL so a warming or rate-limiting effect does not always land on the
same arm, >= interval seconds between requests to a host, robots.txt obeyed via
the same matcher the library uses. Results are classified with ratchet's own
`classify`, so a challenge served as HTTP 200 does not count as a delivery.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import robotsrules  # noqa: E402
from ratchet.classify import classify  # noqa: E402
from ratchet.fetchers import Identity, PlainFetcher, _USER_AGENTS  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"

CHROME_UA = _USER_AGENTS[0]
# Honest, and contactable. A bot string with no way to reach the operator is
# only half of telling the truth.
HONEST_UA = ("ratchet/0.1 (+https://github.com/CodedRichy/Ratchet;"
             " benchmark run; contact via repo issues)")

ARMS = (("chrome-ua", CHROME_UA), ("honest-ua", HONEST_UA))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urlset", default=str(RESULTS / "urlset-deep.json"))
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(RESULTS / "honest_ua.json"))
    args = ap.parse_args()

    rows_in = json.loads(Path(args.urlset).read_text(encoding="utf-8"))
    if args.limit:
        rows_in = rows_in[:args.limit]

    fetcher = PlainFetcher()
    robots: dict[str, list] = {}
    last: dict[str, float] = {}
    rows = []

    def pace(host: str) -> None:
        wait = args.interval - (time.time() - last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)

    def allowed(url: str, host: str, ua: str) -> bool:
        origin = f"{urlsplit(url).scheme}://{host}"
        if host not in robots:
            pace(host)
            try:
                r = fetcher.fetch(f"{origin}/robots.txt", timeout=args.timeout)
            except Exception:
                r = None
            last[host] = time.time()
            if r is None or r.error is not None or not r.status:
                robots[host] = None          # unreachable -> full disallow
            elif r.status >= 500:
                robots[host] = None
            elif r.status >= 400:
                robots[host] = []            # absent -> unrestricted
            else:
                robots[host] = robotsrules.parse(r.body or "")
        groups = robots[host]
        if groups is None:
            return False
        if not groups:
            return True
        # Checked per identity: robots.txt groups are selected by user-agent,
        # so an honest bot string can genuinely be governed by a different
        # group than a browser string. Assuming otherwise would hide the most
        # interesting way this experiment could go.
        token = "ratchet" if ua is HONEST_UA else "chrome"
        return robotsrules.allowed(groups, token, url)[0]

    try:
        for i, (tier, url) in enumerate(rows_in, 1):
            host = urlsplit(url).netloc
            # Alternate which identity goes first so a warm connection or a
            # rate limit does not systematically favour one arm.
            arms = ARMS if i % 2 else tuple(reversed(ARMS))
            result = {"url": url, "tier": tier, "host": host}
            for name, ua in arms:
                if not allowed(url, host, ua):
                    result[name] = "robots"
                    continue
                pace(host)
                try:
                    r = fetcher.fetch(url, identity=Identity(user_agent=ua),
                                      timeout=args.timeout)
                except Exception as exc:                      # pragma: no cover
                    r = None
                last[host] = time.time()
                if r is None or r.error is not None:
                    result[name] = "error"
                    continue
                v = classify(status=r.status, body=r.body, headers=r.headers,
                             rung="plain", url=url)
                result[name] = "ok" if v.ok else v.outcome.value
            rows.append(result)
            if i % 10 == 0 or i == len(rows_in):
                print(f"  [{i}/{len(rows_in)}]", flush=True)
    finally:
        fetcher.close()

    print()
    judged = [r for r in rows
              if r.get("chrome-ua") not in (None, "robots")
              and r.get("honest-ua") not in (None, "robots")]

    def delivered(rs, arm):
        return sum(1 for r in rs if r.get(arm) == "ok")

    print(f"=== {len(judged)} URLs fetched under both identities")
    for name, _ua in ARMS:
        print(f"  {name:<11} delivered {delivered(judged, name):3d}"
              f"/{len(judged)}  ({100 * delivered(judged, name) / max(1, len(judged)):.1f}%)")

    only_chrome = [r for r in judged
                   if r["chrome-ua"] == "ok" and r["honest-ua"] != "ok"]
    only_honest = [r for r in judged
                   if r["honest-ua"] == "ok" and r["chrome-ua"] != "ok"]
    print(f"\n  chrome only  {len(only_chrome):3d}   <- what the lie buys")
    print(f"  honest only  {len(only_honest):3d}   <- what the lie costs")
    for r in (only_chrome + only_honest)[:20]:
        print(f"     {r['host']:<28} chrome={r['chrome-ua']:<14}"
              f" honest={r['honest-ua']}")

    print("\n  by tier (delivered chrome / honest):")
    for tier in sorted({r["tier"] for r in judged}):
        sub = [r for r in judged if r["tier"] == tier]
        print(f"    {tier:<8} {delivered(sub, 'chrome-ua'):3d} /"
              f" {delivered(sub, 'honest-ua'):3d}   of {len(sub)}")

    print("\n  outcomes where they differed:")
    diff = collections.Counter(
        (r["chrome-ua"], r["honest-ua"]) for r in judged
        if r["chrome-ua"] != r["honest-ua"])
    for (c, h), n in diff.most_common(12):
        print(f"    chrome={c:<16} honest={h:<16} x{n}")

    Path(args.out).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
