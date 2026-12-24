"""Under a fixed budget, does choosing what to fetch beat fetching in order?

Replayed offline against the recorded 160-domain benchmark, so no site is
touched twice to answer a question the first visit already answered.

The replay is exact rather than simulated. Each row records what one URL
actually cost and whether it actually returned a page, and ordering does not
change either of those, so "what would policy P have bought for B units" is
arithmetic over recorded facts, not a model of them.

**Train/test split, which is the part that makes this honest.** Estimates are
built from passes 1 and 2 only, and every policy is scored on pass 3. Fitting
the estimates on the pass being scored would let the planner pick winners it
had already seen win, and the result would be meaningless. The cost of doing
it properly is visible in the output: the planner's advantage on a corpus it
has never crawled is zero, because it has nothing to plan with.

Four policies, including two the planner has to beat rather than one:

  naive           input order until the budget runs out -- what everyone does
  cheapest        cheapest expected cost first -- the obvious rival, and a
                  genuinely strong one, since cheap and likely correlate
  budget-first    expected pages per unit, descending -- the proposal
  oracle          knows every outcome in advance -- not achievable, included
                  because a policy that cannot be read against the ceiling
                  cannot be judged
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import tiers  # noqa: E402
from ratchet.budget import estimate_from_history  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"


def load(path: Path, arm: str):
    rows = [json.loads(l) for l in open(path, encoding="utf-8")]
    return [r for r in rows if r["arm"] == arm]


def build_estimates(train, prior_p, prior_cost, capped_ceiling):
    """Per-domain estimates from the training passes only."""
    agg = defaultdict(lambda: {"urls": 0, "wins": 0, "units": 0.0})
    for r in train:
        a = agg[r["domain"]]
        a["urls"] += 1
        a["wins"] += 1 if r["ok"] else 0
        a["units"] += r["cost"]
    return {
        d: estimate_from_history(
            d, urls=a["urls"], wins=a["wins"], spent_units=a["units"],
            attempts=a["urls"], prior_p=prior_p, prior_cost=prior_cost,
            ceiling_cost=capped_ceiling.get(d),
        )
        for d, a in agg.items()
    }


def run_policy(order, test_by_url, budget):
    """Spend `budget` down the given order. Returns (pages, units, fetched)."""
    pages = units = 0.0
    fetched = 0
    for url in order:
        row = test_by_url[url]
        if units + row["cost"] > budget:
            continue          # skip, don't stop: a later URL may still fit
        units += row["cost"]
        fetched += 1
        pages += 1 if row["ok"] else 0
    return pages, units, fetched


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", default=str(RESULTS / "rows.jsonl"))
    ap.add_argument("--arm", default="memory")
    ap.add_argument("--out", default=str(RESULTS / "budget_replay.json"))
    args = ap.parse_args()

    rows = load(Path(args.rows), args.arm)
    train = [r for r in rows if r["pass"] in (1, 2)]
    test = [r for r in rows if r["pass"] == 3]
    if not train or not test:
        print("need passes 1, 2 and 3 in the rows file")
        return 2

    test_by_url = {r["url"]: r for r in test}
    urls = list(test_by_url)

    prior_p = sum(1 for r in train if r["ok"]) / len(train)
    prior_cost = sum(r["cost"] for r in train) / len(train)
    capped_ceiling = {r["domain"]: tiers.LOWEST.cost
                      for r in train if r.get("capped")}

    est = build_estimates(train, prior_p, prior_cost, capped_ceiling)
    fallback = estimate_from_history("?", urls=0, wins=0, spent_units=0.0,
                                     prior_p=prior_p, prior_cost=prior_cost)

    def e(url):
        return est.get(test_by_url[url]["domain"], fallback)

    orders = {
        "naive": list(urls),
        "cheapest": sorted(urls, key=lambda u: e(u).cost_units),
        "budget-first": sorted(urls, key=lambda u: -e(u).yield_per_unit),
        "oracle": sorted(urls, key=lambda u: (
            -(1.0 if test_by_url[u]["ok"] else 0.0) / max(test_by_url[u]["cost"], 1e-9))),
    }

    full_cost = sum(r["cost"] for r in test)
    total_pages = sum(1 for r in test if r["ok"])
    budgets = [round(full_cost * f) for f in (0.10, 0.25, 0.50, 0.75, 1.00)]

    print(f"arm={args.arm}  train=passes 1-2  test=pass 3")
    print(f"pass 3 in full: {total_pages} pages for {full_cost:.0f} units "
          f"({full_cost/max(total_pages,1):.2f} per page)\n")
    header = f"{'budget':>8}  " + "  ".join(f"{k:>13}" for k in orders)
    print(header)
    print("-" * len(header))

    out = []
    for b in budgets:
        line = f"{b:>8}  "
        rec = {"budget_units": b, "policies": {}}
        for name, order in orders.items():
            pages, units, fetched = run_policy(order, test_by_url, b)
            rec["policies"][name] = {"pages": pages, "units": units,
                                     "fetched": fetched}
            line += f"  {pages:>6.0f} pages "
        print(line)
        out.append(rec)

    print("\npages delivered, and the lift over the better of the two rivals:")
    print(f"{'budget':>8} {'naive':>7} {'cheapest':>9} {'budget-1st':>11}"
          f" {'lift':>8} {'oracle':>8} {'% of max':>9}")
    for rec in out:
        p = rec["policies"]
        rival = max(p["naive"]["pages"], p["cheapest"]["pages"])
        bf = p["budget-first"]["pages"]
        lift = (bf - rival) / rival if rival else 0.0
        orc = p["oracle"]["pages"]
        print(f"{rec['budget_units']:>8} {p['naive']['pages']:>7.0f}"
              f" {p['cheapest']['pages']:>9.0f} {bf:>11.0f}"
              f" {lift:>7.1%} {orc:>8.0f} {bf/orc if orc else 0:>8.1%}")
        rec["lift_over_best_rival"] = lift

    Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
