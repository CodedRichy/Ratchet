"""Re-denominate a validation run in money, and price the buy-vs-build call.

Rung units were only ever a gradient for the ladder to climb. This module
converts a finished run into dollars, and then asks the question the units
cannot: for the domains ratchet gave up on, is a managed unlocker worth buying?

Nothing here fetches. It reads rows.jsonl from a completed run, so it costs
nothing to re-run with different prices -- which is the point, because the
shipped prices are estimates and yours are not.

    python bench/money.py --rows bench/results/rows.jsonl
    python bench/money.py --chrome-price 0.002 --unlocker-price 0.005
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import tiers  # noqa: E402


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def spend_usd(rows: list[dict]) -> float:
    """Dollars for a set of rows.

    rows.jsonl stores total cost units and the rung finally reached, not a
    per-attempt breakdown. Converting through that rung's own unit->dollar
    ratio is exact when the ladder never climbed and slightly conservative
    when it did, because the cheap attempts underneath are priced at the
    expensive rung's ratio. Erring against ratchet is the right direction.
    """
    total = 0.0
    for r in rows:
        if not r.get("attempts"):
            continue
        rung = tiers.get(r["rung"]) if r.get("rung") else tiers.LOWEST
        total += r["cost"] * (rung.price_usd / rung.cost)
    return total


def arm(rows: list[dict], p: int, which: str) -> list[dict]:
    return [r for r in rows if r["pass"] == p and r["arm"] == which]


def summarise(rows: list[dict]) -> dict:
    ok = [r for r in rows if r["ok"]]
    usd = spend_usd(rows)
    units = sum(r["cost"] for r in rows)
    return {
        "urls": len(rows),
        "ok": len(ok),
        "usd": usd,
        "usd_per_1k_urls": usd * 1000 / len(rows) if rows else 0.0,
        "usd_per_1k_ok": usd * 1000 / len(ok) if ok else None,
        "units_per_url": units / len(rows) if rows else 0.0,
        "units_per_ok": units / len(ok) if ok else None,
    }


def unlocker_projection(rows: list[dict], hit_rate: float) -> dict:
    """What the capped domains would cost if routed to a paid unlocker.

    This is a projection, not a measurement: ratchet has never called a paid
    service, and `hit_rate` is an assumption about how many of the domains
    that beat every self-hosted rung a managed service would clear. Published
    vendor benchmarks claim well above this on protected targets; they also
    write their own methodology, so the default is deliberately pessimistic.

    The point is not the exact figure. It is that failure memory turns "we
    gave up on 43 domains" into "43 domains have a known price", which is a
    decision a buyer can make and a flat cost curve is not.
    """
    capped = [r for r in rows if r.get("capped")]
    unlocker = tiers.get("unlocker")
    would_win = len(capped) * hit_rate
    return {
        "capped_urls": len(capped),
        "hit_rate": hit_rate,
        "expected_pages": would_win,
        # Managed unlockers bill on success only, which is why this is not
        # simply len(capped) * price.
        "usd": would_win * unlocker.price_usd,
        "usd_per_page": unlocker.price_usd,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", default="bench/results/rows.jsonl")
    ap.add_argument("--compare", default="bench/results-rung-v1/rows.jsonl",
                    help="an earlier run to contrast against (blank to skip)")
    ap.add_argument("--hit-rate", type=float, default=0.85,
                    help="assumed unlocker success rate on capped domains")
    for rung in ("plain", "impersonate", "chrome", "stealth", "unlocker"):
        ap.add_argument(f"--{rung}-price", type=float, default=None,
                        help=f"override ${rung} price per attempt")
    args = ap.parse_args()

    for rung in ("plain", "impersonate", "chrome", "stealth", "unlocker"):
        override = getattr(args, f"{rung}_price")
        if override is not None:
            tiers.set_price(rung, override)

    print("prices in use (dollars per attempt):")
    for r in tiers.ordered():
        billing = "on success only" if not r.charged_on_failure else "win or lose"
        print(f"  {r.name:<12} ${r.price_usd:.6f}  {billing}")

    runs = [("this run", Path(args.rows))]
    if args.compare and Path(args.compare).exists():
        runs.append(("earlier run", Path(args.compare)))

    for tag, path in runs:
        rows = load(path)
        passes = sorted({r["pass"] for r in rows})
        print(f"\n=== {tag}: {path}")
        print(f"  {'':22} {'$/1k urls':>11} {'$/1k pages':>12} {'units/page':>11}")
        for p in passes:
            for which in ("memory", "control"):
                s = summarise(arm(rows, p, which))
                ok_str = f"{s['usd_per_1k_ok']:12.4f}" if s["usd_per_1k_ok"] else f"{'-':>12}"
                unit_str = f"{s['units_per_ok']:11.2f}" if s["units_per_ok"] else f"{'-':>11}"
                print(f"  pass {p} {which:<15} {s['usd_per_1k_urls']:11.4f} "
                      f"{ok_str} {unit_str}")

        last = passes[-1]
        mem, ctl = summarise(arm(rows, last, "memory")), summarise(arm(rows, last, "control"))
        if mem["usd_per_1k_ok"] and ctl["usd_per_1k_ok"]:
            drop = (ctl["usd_per_1k_ok"] - mem["usd_per_1k_ok"]) / ctl["usd_per_1k_ok"] * 100
            print(f"  -> cost per page delivered, memory vs stateless control: "
                  f"{drop:+.1f}%")

    # ---- buy-vs-build ----------------------------------------------------
    rows = load(Path(args.rows))
    last = sorted({r["pass"] for r in rows})[-1]
    mem_rows = arm(rows, last, "memory")
    proj = unlocker_projection(mem_rows, args.hit_rate)
    if not proj["capped_urls"]:
        return

    local = summarise(mem_rows)
    # Like for like, or the comparison is worthless. Both columns deliver the
    # same page count: what ratchet already got locally, plus what the unlocker
    # is assumed to win on the capped domains. Anything else compares a cheap
    # small answer against an expensive complete one and calls it a saving.
    pages = local["ok"] + proj["expected_pages"]
    unlocker_price = proj["usd_per_page"]
    buy_all = pages * unlocker_price          # billed on success only
    hybrid = local["usd"] + proj["usd"]

    print(f"\n=== the {proj['capped_urls']} domains that beat every self-hosted rung")
    print(f"  ratchet's answer today          give up: 0 pages, "
          f"${proj['capped_urls'] * tiers.LOWEST.price_usd:.5f} of plain attempts")
    print(f"  routed to a managed unlocker    ${proj['usd']:.4f} for an expected "
          f"{proj['expected_pages']:.0f} pages (assumed {proj['hit_rate']:.0%} hit rate)")

    print(f"\n  both columns deliver the same {pages:.0f} pages:")
    print(f"    buy every page                ${buy_all:.4f}")
    print(f"    ratchet, then buy the rest    ${hybrid:.4f}  "
          f"({(1 - hybrid / buy_all) * 100:.1f}% less)")
    print(f"    -> ${buy_all / pages * 1000:.2f} vs ${hybrid / pages * 1000:.2f} "
          f"per 1,000 pages delivered")
    print("\n  Projection, not a measurement: ratchet has never called a paid "
          "service.\n  The measured part is which domains belong on that list, "
          "and that part\n  cost three passes to learn and is now on disk.")


if __name__ == "__main__":
    main()
