"""Does ratchet's memory actually make repeat crawling cheaper?

The experiment, stated so it can fail:

  arm MEMORY   one persistent database across every pass
  arm CONTROL  a fresh database each pass -- i.e. exactly what every other
               scraper does, rediscovering each domain from scratch

Both arms fetch the identical URL set, in the same order, on the same machine,
alternating pass by pass so network drift hits both equally.

The thesis predicts MEMORY's cost-per-URL falls after pass 1 and CONTROL's
stays flat. If MEMORY is flat too, the thesis is dead and this script is how
we find out. The control arm is what makes that a real finding rather than a
story about network variance.

Cost is measured in ratchet's rung units: plain 1.0, impersonate 1.2,
chrome 25.0, stealth 60.0. It counts failed climbs, because those are exactly
what memory is supposed to stop paying for.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import urljoin, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import Ladder, Memory, tiers  # noqa: E402
from ratchet.ladder import LadderError, RobotsDenied  # noqa: E402
from ratchet.memory import domain_of  # noqa: E402

from domains import ALL  # noqa: E402

HREF = re.compile(r'href=["\']([^"\'#?]+)["\']', re.I)
SKIP_EXT = re.compile(r"\.(pdf|jpg|jpeg|png|gif|svg|zip|mp4|css|js|ico|woff2?)$", re.I)


def internal_links(base: str, html: str, want: int) -> list[str]:
    """Pick a couple of same-host links. Mirrors how real crawling proceeds."""
    host = urlsplit(base).netloc
    out, seen = [], {base.rstrip("/")}
    for href in HREF.findall(html or ""):
        if href.startswith(("mailto:", "javascript:", "tel:")):
            continue
        full = urljoin(base, href)
        parts = urlsplit(full)
        if parts.scheme not in ("http", "https") or parts.netloc != host:
            continue
        if SKIP_EXT.search(parts.path or ""):
            continue
        key = full.rstrip("/")
        if key in seen or len(parts.path.strip("/")) < 2:
            continue
        seen.add(key)
        out.append(full)
        if len(out) >= want:
            break
    return out


def make_ladder(db: Path, args) -> Ladder:
    return Ladder(
        memory=Memory(db),
        min_interval=args.interval,
        timeout=args.timeout,
        max_attempts=args.max_attempts,
        max_per_rung=args.max_per_rung,
        ceiling=args.ceiling,
        obey_robots=True,
        user_agent="ratchet-benchmark",
    )


def run_pass(urls, db: Path, args, label: str) -> list[dict]:
    """One sweep over the URL set. Returns a record per URL."""
    lad = make_ladder(db, args)
    rows = []
    try:
        for i, (tier, url) in enumerate(urls, 1):
            t0 = time.perf_counter()
            row = {"tier": tier, "url": url, "domain": domain_of(url)}
            try:
                r = lad.fetch(url)
                row.update(
                    ok=True,
                    rung=r.rung,
                    cost=r.cost_units,
                    attempts=len(r.attempts),
                    outcome=r.verdict.outcome.value,
                    vendor=r.verdict.vendor,
                    climbed=r.climbed,
                    bytes=len(r.body),
                    capped=r.capped,
                )
            except RobotsDenied:
                row.update(ok=False, cost=0.0, attempts=0, outcome="robots_denied",
                           rung=None, vendor=None, climbed=False, bytes=0,
                           capped=False)
            except LadderError as e:
                cost = sum(tiers.get(a.rung).cost for a in e.attempts)
                last = e.attempts[-1] if e.attempts else None
                row.update(
                    ok=False,
                    rung=last.rung if last else None,
                    cost=cost,
                    attempts=len(e.attempts),
                    outcome=last.verdict.outcome.value if last else "no_rung",
                    vendor=last.verdict.vendor if last else None,
                    climbed=len({a.rung for a in e.attempts}) > 1,
                    bytes=0,
                    capped=e.capped,
                )
            except Exception as e:  # never let one URL kill a 2000-fetch run
                row.update(ok=False, rung=None, cost=0.0, attempts=0,
                           outcome=f"harness_error:{type(e).__name__}",
                           vendor=None, climbed=False, bytes=0, capped=False)
            row["seconds"] = round(time.perf_counter() - t0, 2)
            rows.append(row)
            if i % 25 == 0:
                print(f"    {label}: {i}/{len(urls)}", flush=True)
    finally:
        lad.close()
    return rows


def summarise(rows: list[dict]) -> dict:
    ok = [r for r in rows if r["ok"]]
    cost = sum(r["cost"] for r in rows)
    rung_mix: dict[str, int] = defaultdict(int)
    outcome_mix: dict[str, int] = defaultdict(int)
    for r in rows:
        if r.get("rung"):
            rung_mix[r["rung"]] += 1
        outcome_mix[r["outcome"]] += 1
    # The whole point of failure memory: how much of the bill is for pages we
    # never got. If this share does not fall, the cap is not working.
    failed_cost = sum(r["cost"] for r in rows if not r["ok"])
    return {
        "urls": len(rows),
        "ok": len(ok),
        "capped_urls": sum(1 for r in rows if r.get("capped")),
        "cost_on_failures": round(failed_cost, 2),
        "failure_cost_share": round(failed_cost / cost, 4) if cost else 0.0,
        "success_rate": round(len(ok) / len(rows), 4) if rows else 0.0,
        "total_cost": round(cost, 2),
        "cost_per_url": round(cost / len(rows), 4) if rows else 0.0,
        "cost_per_success": round(cost / len(ok), 4) if ok else None,
        "attempts_per_url": round(sum(r["attempts"] for r in rows) / len(rows), 4) if rows else 0,
        "climb_rate": round(sum(1 for r in rows if r["climbed"]) / len(rows), 4) if rows else 0,
        "rung_mix": dict(rung_mix),
        "outcome_mix": dict(outcome_mix),
    }


def by_tier(rows: list[dict]) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["tier"]].append(r)
    return {t: summarise(rs) for t, rs in groups.items()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--passes", type=int, default=3)
    ap.add_argument("--per-domain", type=int, default=2, help="URLs per domain")
    ap.add_argument("--limit", type=int, default=0, help="cap domains (0 = all)")
    ap.add_argument("--interval", type=float, default=1.5)
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--max-attempts", type=int, default=4)
    ap.add_argument("--max-per-rung", type=int, default=1)
    ap.add_argument("--ceiling", type=int, default=3)
    ap.add_argument("--out", default="bench/results")
    ap.add_argument("--reseed", action="store_true",
                    help="discover a fresh URL set instead of reusing "
                         "urlset.json. Changing the corpus makes a run "
                         "incomparable to earlier ones, so this is opt-in")
    ap.add_argument("--resume", action="store_true",
                    help="continue a run that was interrupted, keeping the "
                         "memory arm's database and completed passes")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # ---- resume ---------------------------------------------------------
    # A full sweep takes over an hour, and losing it to a closed terminal has
    # already happened twice. Completed passes are on disk; keep them.
    report: dict = {"config": vars(args), "url_count": 0, "passes": []}
    all_rows: list[dict] = []
    done_passes = 0
    resumed_urls: list[tuple[str, str]] | None = None

    if args.resume and (out / "report.json").exists():
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        report["config"] = vars(args)
        done_passes = len(report.get("passes", []))
        rows_path = out / "rows.jsonl"
        if rows_path.exists():
            all_rows = [json.loads(line) for line in
                        rows_path.read_text(encoding="utf-8").splitlines() if line]
            # Drop any partial pass beyond the last completed one.
            all_rows = [r for r in all_rows if r.get("pass", 0) <= done_passes]
        if (out / "urlset.json").exists():
            resumed_urls = [tuple(x) for x in
                            json.loads((out / "urlset.json").read_text(encoding="utf-8"))]
        print(f"resuming: {done_passes} pass(es) already complete, "
              f"{len(all_rows)} rows kept", flush=True)
        if done_passes >= args.passes:
            print("nothing left to do")
            return

    # Reuse the corpus by default. The whole value of this harness is that a
    # later run can be compared to an earlier one; a re-seeded URL set silently
    # destroys that comparison.
    if resumed_urls is None and not args.reseed and (out / "urlset.json").exists():
        resumed_urls = [tuple(x) for x in
                        json.loads((out / "urlset.json").read_text(encoding="utf-8"))]
        print(f"reusing urlset.json ({len(resumed_urls)} urls) -- pass --reseed "
              f"to discover a new corpus", flush=True)

    targets = ALL[: args.limit] if args.limit else list(ALL)
    if resumed_urls is None:
        print(f"seeding URL set from {len(targets)} domains "
              f"({args.per_domain} URLs each)...", flush=True)

    # ---- seed -----------------------------------------------------------
    # Discover the URL set once, into a throwaway database, so seeding costs
    # never contaminate either arm. On resume the set is reused verbatim --
    # a different URL set would make the passes incomparable.
    urls: list[tuple[str, str]] = []
    if resumed_urls is not None:
        urls = resumed_urls
    else:
        seed_db = out / "seed.db"
        if seed_db.exists():
            seed_db.unlink()
        seed_lad = make_ladder(seed_db, args)
        try:
            for n, (tier, home) in enumerate(targets, 1):
                urls.append((tier, home))
                if args.per_domain > 1:
                    try:
                        r = seed_lad.fetch(home)
                        for link in internal_links(home, r.body, args.per_domain - 1):
                            urls.append((tier, link))
                    except Exception:
                        pass  # homepage-only for this domain
                if n % 20 == 0:
                    print(f"  seeded {n}/{len(targets)} domains, "
                          f"{len(urls)} urls", flush=True)
        finally:
            seed_lad.close()
        (out / "urlset.json").write_text(json.dumps(urls, indent=2), encoding="utf-8")

    print(f"URL set: {len(urls)}\n", flush=True)

    # ---- arms -----------------------------------------------------------
    mem_db = out / "memory_arm.db"
    if mem_db.exists() and not done_passes:
        mem_db.unlink()  # a resumed run must keep what it learned

    report["url_count"] = len(urls)

    for p in range(done_passes + 1, args.passes + 1):
        print(f"=== pass {p}/{args.passes}", flush=True)

        ctrl_db = out / f"control_p{p}.db"
        if ctrl_db.exists():
            ctrl_db.unlink()

        # Alternate which arm goes first. Running memory first every pass hands
        # it the coldest DNS and TLS state in pass 1 and a fully warmed network
        # by the last one, which inflates its apparent improvement. The first
        # run of this benchmark did exactly that, and the placebo cohort in
        # report.py caught it: memory "improved" 27% on domains it cannot act
        # on. Alternating removes the cause rather than measuring around it.
        memory_first = p % 2 == 1

        def _memory() -> tuple[list[dict], float]:
            t = time.perf_counter()
            rows_ = run_pass(urls, mem_db, args, f"memory p{p}")
            return rows_, round(time.perf_counter() - t, 1)

        def _control() -> tuple[list[dict], float]:
            t = time.perf_counter()
            rows_ = run_pass(urls, ctrl_db, args, f"control p{p}")
            return rows_, round(time.perf_counter() - t, 1)

        if memory_first:
            (mem_rows, mem_secs), (ctrl_rows, ctrl_secs) = _memory(), _control()
        else:
            (ctrl_rows, ctrl_secs), (mem_rows, mem_secs) = _control(), _memory()
        print(f"  (order: {'memory' if memory_first else 'control'} first)",
              flush=True)

        for r in mem_rows:
            r.update(arm="memory", **{"pass": p})
        for r in ctrl_rows:
            r.update(arm="control", **{"pass": p})
        all_rows.extend(mem_rows)
        all_rows.extend(ctrl_rows)

        entry = {
            "pass": p,
            "memory": summarise(mem_rows) | {"wall_seconds": mem_secs},
            "control": summarise(ctrl_rows) | {"wall_seconds": ctrl_secs},
            "memory_by_tier": by_tier(mem_rows),
            "control_by_tier": by_tier(ctrl_rows),
        }
        report["passes"].append(entry)

        print(f"  memory  cost/url={entry['memory']['cost_per_url']}  "
              f"ok={entry['memory']['success_rate']}  {mem_secs}s")
        print(f"  control cost/url={entry['control']['cost_per_url']}  "
              f"ok={entry['control']['success_rate']}  {ctrl_secs}s\n", flush=True)

        # Write after every pass so a long run is never lost.
        (out / "report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8")
        with (out / "rows.jsonl").open("w", encoding="utf-8") as fh:
            for r in all_rows:
                fh.write(json.dumps(r) + "\n")

    print("done. report -> " + str(out / "report.json"))


if __name__ == "__main__":
    main()
