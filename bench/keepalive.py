"""What does throwing the connection away after every page cost?

Rungs 1 and 2 used to open a connection, fetch one page, and close it -- while
sending `Connection: keep-alive`, a header the code was contradicting. Every
page paid a fresh TCP handshake and a fresh TLS handshake, and on rung 2 a
fresh impersonated TLS negotiation and HTTP/2 SETTINGS exchange on top.

This measures the difference through ratchet's own fetchers rather than through
a toy httpx script, because the claim in the README is about ratchet.

Method: N sequential fetches of one static public page, at least one second
apart, run twice -- once reusing the fetcher (the fix) and once calling
`close()` between fetches (the old behaviour, exactly). Same host, same
process, alternating so drift in network conditions hits both arms. Medians
reported, because a single stalled request otherwise decides the answer.

One host and a handful of requests: this is a latency measurement, not a
crawl. Politeness is the 1s spacing, and nothing here is stored.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet.fetchers import ImpersonateFetcher, PlainFetcher  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"


def timed(fetcher, url: str, timeout: float) -> float | None:
    t = time.perf_counter()
    r = fetcher.fetch(url, timeout=timeout)
    ms = (time.perf_counter() - t) * 1000
    if r.error is not None or not r.status:
        return None
    return ms


def arm(fetcher, url, n, interval, timeout, *, reuse: bool) -> list[float]:
    out = []
    for _ in range(n):
        ms = timed(fetcher, url, timeout)
        if ms is not None:
            out.append(ms)
        if not reuse:
            # Exactly the old behaviour: the connection does not survive the
            # fetch it was opened for.
            close = getattr(fetcher, "close", None)
            if close:
                close()
        time.sleep(interval)
    return out


def report(name: str, warm: list[float], cold: list[float]) -> dict:
    if len(warm) < 2 or len(cold) < 2:
        print(f"{name}: not enough successful fetches to compare")
        return {}
    # The first warm fetch pays the handshake too -- it is the one that opens
    # the connection everything after reuses. Counting it in would understate
    # the fix on a short run and overstate it on a long one, so it is named
    # separately rather than folded in.
    w_first, w_rest = warm[0], statistics.median(warm[1:])
    c = statistics.median(cold)
    saved = c - w_rest
    print(f"\n{name}")
    print(f"  new connection each page : {c:7.0f} ms  (n={len(cold)})")
    print(f"  reused connection        : {w_rest:7.0f} ms  (n={len(warm) - 1},"
          f" first fetch {w_first:.0f} ms)")
    print(f"  saved per page after the first: {saved:6.0f} ms"
          f"  ({100 * saved / c:.0f}%)")
    return {"rung": name, "cold_median_ms": round(c), "warm_median_ms": round(w_rest),
            "warm_first_ms": round(w_first), "saved_ms": round(saved),
            "saved_pct": round(100 * saved / c), "n_cold": len(cold), "n_warm": len(warm)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://example.com/")
    ap.add_argument("-n", type=int, default=8)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--timeout", type=float, default=30.0)
    ap.add_argument("--out", default=str(RESULTS / "keepalive.json"))
    args = ap.parse_args()

    print(f"{args.n} fetches per arm, {args.interval}s apart, {args.url}")
    rows = []

    for name, make in (("rung 1 plain (httpx)", PlainFetcher),
                       ("rung 2 impersonate (curl_cffi)", ImpersonateFetcher)):
        f = make()
        if not f.available():
            print(f"\n{name}: not installed, skipped")
            continue
        # Interleaved: warm arm, then cold arm, on the same fetcher object, so
        # neither arm gets the better half of a changing network.
        warm = arm(f, args.url, args.n, args.interval, args.timeout, reuse=True)
        cold = arm(f, args.url, args.n, args.interval, args.timeout, reuse=False)
        row = report(name, warm, cold)
        if row:
            rows.append(row)
        close = getattr(f, "close", None)
        if close:
            close()

    RESULTS.mkdir(exist_ok=True)
    Path(args.out).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
