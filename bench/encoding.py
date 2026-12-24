"""How many bytes does asking for brotli and zstd actually save?

Ratchet advertised `gzip, deflate` while carrying a Chrome user agent. Chrome
sends `gzip, deflate, br, zstd`, so that was two things at once: bytes paid for
that did not need to be, and a header that contradicts the identity claimed one
line above it.

Bytes are the bill on the proxy rungs -- residential pools are sold by the
gigabyte -- so this measures transfer size, not latency.

Method: one HEAD-shaped GET per host per arm, at least a second apart, reading
the compressed length off the wire rather than trusting Content-Length (which
is absent under chunked transfer). Hosts come from the benchmark urlset so this
is the same population every other measurement here uses. Anything that fails
or serves an identical size in both arms is reported rather than dropped --
a site that does not offer brotli is a real part of the answer.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RESULTS = Path(__file__).resolve().parent / "results"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36")


def wire_bytes(client, url, encodings, timeout):
    """Compressed size as it crossed the network."""
    try:
        with client.stream("GET", url, headers={
            "User-Agent": UA,
            "Accept-Encoding": encodings,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        }, timeout=timeout) as r:
            n = 0
            for chunk in r.iter_raw():
                n += len(chunk)
            return r.status_code, n, r.headers.get("content-encoding", "-")
    except Exception as exc:
        return None, None, f"error: {type(exc).__name__}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urlset", default=str(RESULTS / "urlset.json"))
    ap.add_argument("--hosts", type=int, default=25)
    ap.add_argument("--interval", type=float, default=1.2)
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--out", default=str(RESULTS / "encoding.json"))
    args = ap.parse_args()

    import httpx

    data = json.loads(Path(args.urlset).read_text(encoding="utf-8"))

    def as_url(item):
        if isinstance(item, str):
            return item
        if isinstance(item, (list, tuple)):
            return next((x for x in item if isinstance(x, str)
                         and x.startswith("http")), None)
        if isinstance(item, dict):
            return item.get("url")
        return None

    raw = data if isinstance(data, list) else list(data.values())
    urls, seen = [], set()
    for item in raw:
        u = as_url(item)
        if not u:
            continue
        host = u.split("/")[2]
        if host in seen:
            continue
        seen.add(host)
        urls.append(f"{u.split('/')[0]}//{host}/")
        if len(urls) >= args.hosts:
            break

    print(f"{len(urls)} hosts, one request per arm, {args.interval}s apart\n")
    rows = []
    with httpx.Client(follow_redirects=True) as client:
        for i, url in enumerate(urls, 1):
            s1, gz, e1 = wire_bytes(client, url, "gzip, deflate", args.timeout)
            time.sleep(args.interval)
            s2, mod, e2 = wire_bytes(client, url, "gzip, deflate, br, zstd",
                                     args.timeout)
            time.sleep(args.interval)
            row = {"url": url, "gzip_bytes": gz, "modern_bytes": mod,
                   "modern_encoding": e2, "status": s2}
            if gz and mod and s1 == s2 and s2 and s2 < 400:
                row["saved_pct"] = round(100 * (gz - mod) / gz, 1)
            rows.append(row)
            note = row.get("saved_pct")
            print(f"  [{i:2d}/{len(urls)}] {url[:48]:<50}"
                  f" {str(gz):>8} -> {str(mod):>8}  {e2:<6}"
                  f" {'' if note is None else f'{note:+.1f}%'}")

    usable = [r for r in rows if r.get("saved_pct") is not None]
    served = [r for r in usable if r["modern_encoding"] in ("br", "zstd")]
    if usable:
        total_gz = sum(r["gzip_bytes"] for r in usable)
        total_mod = sum(r["modern_bytes"] for r in usable)
        print(f"\n=== {len(usable)} hosts compared, "
              f"{len(served)} served br or zstd")
        print(f"  median saving per host   {statistics.median(r['saved_pct'] for r in usable):+6.1f}%")
        if served:
            print(f"  median where offered     "
                  f"{statistics.median(r['saved_pct'] for r in served):+6.1f}%")
        print(f"  total bytes              {total_gz:,} -> {total_mod:,}"
              f"  ({100 * (total_gz - total_mod) / total_gz:+.1f}%)")
        print("\n  Total-bytes is the number that matters for a bill: it weights"
              "\n  big pages, which is what a crawl actually pays for.")

    RESULTS.mkdir(exist_ok=True)
    Path(args.out).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
