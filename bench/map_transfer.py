"""Does one operator's map save another operator money -- and what does it cost?

A shared map is only worth shipping if the saving survives the handover, and
only worth trusting if the price of being wrong is measured rather than
assumed. Importing a cap means agreeing not to climb on a domain you have never
tried, so the risk is precise: **pages that would have been fetched, that now
are not.**

The replay uses the recorded benchmark. The `control` arm is stateless on every
pass, which is exactly what a cold operator looks like on their first crawl, so
its pass-3 rows are the no-map baseline. The map is exported from the `memory`
arm's database -- one operator's real history -- and applied to that baseline:
a domain the map reports as capped is held to rung 1.

Both directions are counted. Saving *and* pages lost, because a cheaper crawl
that quietly drops pages is not cheaper, it is broken.

**The limit, which the headline number does not carry.** The donor map and the
cold baseline cover the same 160 domains, so this measures transfer between two
operators whose target lists *overlap completely*. That is the best case, and
it is an upper bound rather than an expected value: a map is worth exactly as
much as the intersection between the two crawls, and nothing on a domain it has
never seen. What the number does establish is that the saving survives the
handover at all -- which is the part that could have failed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import Memory, tiers  # noqa: E402
from ratchet.domainmap import advisory_ceiling, export_map, import_map  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", default=str(RESULTS / "rows.jsonl"))
    ap.add_argument("--memory", default=str(RESULTS / "memory_arm.db"))
    ap.add_argument("--out", default=str(RESULTS / "map_transfer.json"))
    args = ap.parse_args()

    rows = [json.loads(l) for l in open(args.rows, encoding="utf-8")]
    baseline = [r for r in rows if r["arm"] == "control" and r["pass"] == 3]
    if not baseline:
        print("no control pass-3 rows to use as a cold baseline")
        return 2

    donor = Memory(args.memory)
    try:
        shared = export_map(donor, source="benchmark-operator")
    finally:
        donor.close()

    # A genuinely cold operator: empty memory, the map imported, nothing else.
    import tempfile
    tmp = Path(tempfile.mkdtemp()) / "cold.db"
    cold = Memory(tmp)
    try:
        n = import_map(cold, shared, source="benchmark-operator")
        held = {}
        for r in baseline:
            lvl = advisory_ceiling(cold, "https://" + r["domain"] + "/")
            if lvl is not None:
                held[r["domain"]] = lvl
    finally:
        cold.close()

    plain = tiers.LOWEST.cost
    base_cost = sum(r["cost"] for r in baseline)
    base_pages = sum(1 for r in baseline if r["ok"])

    with_cost = 0.0
    with_pages = 0
    lost = []
    for r in baseline:
        lvl = held.get(r["domain"])
        if lvl is None:
            with_cost += r["cost"]
            with_pages += 1 if r["ok"] else 0
            continue
        # Held to the hinted ceiling: one attempt at rung 1, and the page only
        # arrives if rung 1 was what delivered it.
        with_cost += plain
        if r["ok"] and r["rung"] == tiers.LOWEST.name:
            with_pages += 1
        elif r["ok"]:
            lost.append({"domain": r["domain"], "rung": r["rung"],
                         "cost": r["cost"]})

    saving = (base_cost - with_cost) / base_cost if base_cost else 0.0
    print(f"map exported from the memory arm: {len(shared['domains'])} domains, "
          f"{n} imported")
    print(f"of the {len(baseline)} cold-baseline URLs, "
          f"{len(held)} were held down by a hint\n")
    print(f"{'':22} {'no map':>12} {'with map':>12}")
    print(f"{'cost (rung units)':22} {base_cost:>12.0f} {with_cost:>12.0f}")
    print(f"{'pages delivered':22} {base_pages:>12d} {with_pages:>12d}")
    cpp_a = base_cost / base_pages if base_pages else 0
    cpp_b = with_cost / with_pages if with_pages else 0
    print(f"{'cost per page':22} {cpp_a:>12.2f} {cpp_b:>12.2f}")
    print(f"\ncost saved on a first-ever crawl: {saving:.1%}")
    print(f"pages lost to imported caps:      {len(lost)}"
          f"  ({len(lost)/base_pages:.1%} of the baseline)")
    for entry in lost:
        print(f"   {entry['domain']:28} won at {entry['rung']} "
              f"for {entry['cost']:.0f} units")

    verdict = ("SUPPORTED" if saving > 0.20 and len(lost) <= 0.02 * base_pages
               else "NOT SUPPORTED")
    print(f"\nverdict: {verdict}  "
          f"(needs >20% saving and <=2% of pages lost)")

    out = {"domains_in_map": len(shared["domains"]), "held": len(held),
           "base_cost": base_cost, "with_cost": with_cost,
           "base_pages": base_pages, "with_pages": with_pages,
           "saving": saving, "lost": lost, "verdict": verdict}
    Path(args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
