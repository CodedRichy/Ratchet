"""Failure memory, recorded live: the same URL list fetched several times.

Run:  python examples/demo_failure_memory.py

Real network, no browser. The ladder is held to rungs 1-2 (plain HTTP, then
TLS impersonation), so the whole run needs nothing beyond the core install.
robots.txt is obeyed and the default per-host pacing is left on.

Each pass prints one line per URL: pass, host, outcome, the rung reached, the
cost units spent (failed climbs included), and a note when failure memory had
the domain capped. A temporary memory file is used and deleted afterwards.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from ratchet import Ladder, LadderError, Memory, RobotsDenied
from ratchet.ladder import Result

PASSES = 4
CEILING = 2  # rung 2 = impersonate; no browser needed
URLS = [
    "https://example.com/",
    "https://books.toscrape.com/",
    "https://quotes.toscrape.com/",
    "https://httpbin.org/status/403",
    "https://httpbin.org/status/429",
]


def one(ladder: Ladder, url: str) -> tuple[str, str, float, bool]:
    """(outcome, rung reached, cost units, capped) for one fetch."""
    try:
        r: Result = ladder.fetch(url)
        return "ok", r.rung, r.cost_units, r.capped
    except RobotsDenied:
        return "robots-denied", "-", 0.0, False
    except LadderError as e:
        from ratchet import tiers
        cost = sum(tiers.get(a.rung).cost for a in e.attempts)
        rung = e.attempts[-1].rung if e.attempts else "-"
        status = e.attempts[-1].status if e.attempts else None
        return f"failed (HTTP {status})", rung, cost, e.capped


def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        mem = Memory(str(Path(tmp) / "memory.db"))
        ladder = Ladder(mem, ceiling=CEILING, cache=False, max_backoff=3.0,
                        timeout=15.0)
        try:
            for n in range(1, PASSES + 1):
                total = 0.0
                for url in URLS:
                    host = urlsplit(url).netloc + urlsplit(url).path.rstrip("/")
                    outcome, rung, cost, capped = one(ladder, url)
                    note = "  CAPPED (climb skipped)" if capped else ""
                    print(f"pass {n}  {host:<28} {outcome:<20} rung={rung:<11} "
                          f"cost={cost:>4.1f}{note}")
                    total += cost
                print(f"pass {n}  total cost = {total:.1f} units")
        finally:
            ladder.close()
            mem.close()


if __name__ == "__main__":
    main()
