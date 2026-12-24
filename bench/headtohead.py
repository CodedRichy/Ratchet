"""The comparison from docs/what-best-means.md, run for real.

The criterion is written down in that file, before any of this ran, and this
harness implements it rather than reinterpreting it. Read that first; the
thresholds there are what decide the outcome, and they include the ones that
kill the claim.

Arms are pluggable so the external ones (Crawl4AI, Scrapy) can be added without
touching the scoring. The three implemented here need no third-party install:

  ratchet     the full ladder, memory on
  stateless   the same ladder with memory disabled -- differs from `ratchet` in
              exactly one variable, which makes it the arm that actually
              isolates the mechanism
  naive       one httpx call per URL, which is what most people write

Protocol, from the criterion file and enforced here rather than trusted:

  * every arm starts cold -- fresh databases per arm, per run
  * same URLs in the same order for every arm
  * arm order alternates between passes, so drift hits both halves
  * same minimum interval per domain for every arm, robots.txt obeyed by all
    of them, including the naive one (an arm that is faster because it is ruder
    is disqualified, not ranked)
  * failures stay in the denominator for everyone

Costs for the naive arm are charged in the same rung units as ratchet's, at
rung 1, because that is what it is doing. Anything that would flatter one arm's
accounting over another's is the fastest way to produce a meaningless number.
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet import Memory, tiers  # noqa: E402
from ratchet.ladder import Ladder, LadderError, RobotsDenied  # noqa: E402
from ratchet.robots import RobotsCache  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"
AGENT = "ratchet-benchmark"


class Arm:
    """One crawler under test. Cost is always in rung units."""

    name = "arm"

    def setup(self, workdir: Path) -> None: ...

    def teardown(self) -> None: ...

    def fetch(self, url: str) -> tuple[bool, float, str]:
        """-> (delivered, cost_units, note). Never raises."""
        raise NotImplementedError


class RatchetArm(Arm):
    name = "ratchet"

    def __init__(self, *, memory: bool = True, interval: float = 1.0) -> None:
        self.name = "ratchet" if memory else "stateless"
        self.memory_on = memory
        self.interval = interval

    def setup(self, workdir: Path) -> None:
        self.dir = workdir / self.name
        self.dir.mkdir(parents=True, exist_ok=True)
        self.mem = Memory(self.dir / "memory.db")
        self.lad = Ladder(memory=self.mem, cache=False, min_interval=self.interval,
                          user_agent=AGENT, use_hints=False)

    def teardown(self) -> None:
        self.lad.close()
        self.mem.close()

    def fetch(self, url):
        try:
            r = self.lad.fetch(url)
            return True, r.cost_units, r.rung
        except RobotsDenied:
            return False, 0.0, "robots"
        except LadderError as exc:
            return False, sum(tiers.get(a.rung).cost for a in exc.attempts), "lost"
        finally:
            if not self.memory_on:
                # The control arm must not carry anything between URLs -- that
                # is the single variable under test. Wiping after each fetch is
                # what "stateless per domain" actually means for the crawlers
                # this arm stands in for.
                self.mem.close()
                for f in self.dir.glob("memory.db*"):
                    try:
                        f.unlink()
                    except OSError:
                        pass
                self.mem = Memory(self.dir / "memory.db")
                self.lad.memory = self.mem


class NaiveArm(Arm):
    """One httpx call per URL. What most people actually write.

    Obeys robots.txt anyway. Giving this arm permission ratchet does not take
    would make the comparison meaningless in ratchet's favour, which is the
    opposite of the point.
    """

    name = "naive"

    def __init__(self, interval: float = 1.0) -> None:
        self.interval = interval
        self._last: dict[str, float] = {}

    def setup(self, workdir: Path) -> None:
        import httpx
        self.client = httpx.Client(follow_redirects=True, timeout=30.0,
                                   headers={"User-Agent": AGENT})
        self.robots = RobotsCache(agent=AGENT)

    def teardown(self) -> None:
        self.client.close()

    def fetch(self, url):
        from ratchet.memory import domain_of

        if not self.robots.check(url).allowed:
            return False, 0.0, "robots"
        domain = domain_of(url)
        wait = self.interval - (time.time() - self._last.get(domain, 0.0))
        if wait > 0:
            time.sleep(wait)
        cost = tiers.get("plain").cost
        try:
            r = self.client.get(url)
            self._last[domain] = time.time()
        except Exception:
            self._last[domain] = time.time()
            return False, cost, "error"
        # No classifier, so this arm believes the status code -- which is the
        # actual behaviour being modelled, challenges served as 200 included.
        delivered = 200 <= r.status_code < 300
        note = str(r.status_code)
        if delivered:
            # Metric 3 from the criterion. Without it "delivered" means "got a
            # 200", and a vendor challenge served as 200 counts as a win --
            # which would hand this arm a delivery rate it has not earned.
            #
            # Judged by ratchet's own classifier, which is a real bias and is
            # named rather than hidden: it is the only labelled judge available
            # here, and it is the same judge ratchet grades itself with. The
            # honest reading is that a false-accept count produced this way is
            # a lower bound on the naive arm's problem, not a neutral referee.
            from ratchet.classify import classify
            v = classify(status=r.status_code, body=r.text,
                         headers=dict(r.headers), rung="plain", url=url)
            if not v.ok:
                return delivered, cost, f"false-accept:{v.outcome.value}"
        return delivered, cost, note


def urls_from(path: Path, limit: int, tier: str | None = None,
              per_host: int = 1) -> list[str]:
    """Seed URLs, up to `per_host` per host (default one).

    `limit` caps the number of distinct hosts. A deep corpus holds several
    real pages per host; raising `per_host` measures all of them, but pages on
    one host share its defences, so report per-host results next to per-URL
    ones.

    `tier` filters the benchmark urlset's own difficulty label. The first run
    of this harness took the first 24 hosts, which are almost all `easy` -- so
    nothing in it ever needed to climb, and the entire ladder above rung 1 sat
    untested while still being charged for. Selecting the tier is how that gets
    fixed rather than papered over with a bigger easy sample.
    """
    data = json.loads(path.read_text(encoding="utf-8"))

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
    if tier:
        raw = [i for i in raw
               if isinstance(i, (list, tuple)) and len(i) > 1 and i[0] == tier]
    out, per = [], {}
    for item in raw:
        u = as_url(item)
        if not u:
            continue
        host = u.split("/")[2]
        if host not in per and len(per) >= limit:
            continue
        if per.get(host, 0) >= per_host:
            continue
        per[host] = per.get(host, 0) + 1
        out.append(u)
    return out


def run_pass(arm: Arm, urls: list[str], workdir: Path, pass_no: int) -> dict:
    arm.setup(workdir)
    delivered = cost = 0.0
    denied = false_accepts = 0
    started = time.time()
    try:
        for url in urls:
            ok, c, note = arm.fetch(url)
            cost += c
            delivered += 1 if ok else 0
            if note == "robots":
                denied += 1
            if note.startswith("false-accept"):
                false_accepts += 1
    finally:
        arm.teardown()
    elapsed = time.time() - started
    return {
        "arm": arm.name, "pass": pass_no, "urls": len(urls),
        "delivered": int(delivered), "cost_units": round(cost, 2),
        "denied": denied, "false_accepts": false_accepts,
        "seconds": round(elapsed, 1),
        "cost_per_delivered": round(cost / delivered, 2) if delivered else None,
        "delivery_rate": round(100 * delivered / len(urls), 1) if urls else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urlset", default=str(RESULTS / "urlset.json"))
    ap.add_argument("--hosts", type=int, default=20)
    ap.add_argument("--tier", default=None,
                    help="easy | medium | hard | gov (urlset difficulty label)")
    ap.add_argument("--per-host", type=int, default=1,
                    help="URLs kept per host (default 1)")
    ap.add_argument("--passes", type=int, default=3)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--out", default=str(RESULTS / "headtohead.json"))
    args = ap.parse_args()

    urls = urls_from(Path(args.urlset), args.hosts, args.tier, args.per_host)
    workroot = RESULTS / "headtohead-work"
    if workroot.exists():
        shutil.rmtree(workroot, ignore_errors=True)

    arms = [RatchetArm(memory=True, interval=args.interval),
            RatchetArm(memory=False, interval=args.interval),
            NaiveArm(interval=args.interval)]

    print(f"{len(urls)} hosts, {args.passes} passes, {len(arms)} arms,"
          f" {args.interval}s per domain\n")
    rows = []
    # State that must survive between passes lives per arm, so each arm keeps
    # its own directory across the whole run -- only the *first* pass starts
    # cold. That is the point: the claim is about passes 2 and 3.
    for p in range(1, args.passes + 1):
        order = arms if p % 2 else list(reversed(arms))
        for arm in order:
            row = run_pass(arm, urls, workroot, p)
            rows.append(row)
            print(f"  pass {p}  {row['arm']:<10}"
                  f" delivered {row['delivered']:>3}/{row['urls']}"
                  f"  cost {row['cost_units']:>7}"
                  f"  per page {str(row['cost_per_delivered']):>7}"
                  f"  fa {row['false_accepts']:>2}"
                  f"  {row['seconds']:>6}s")
        print()

    print("=== passes 2+ (the claim is about repeat crawls)")
    verdict = {}
    for name in {r["arm"] for r in rows}:
        later = [r for r in rows if r["arm"] == name and r["pass"] > 1
                 and r["cost_per_delivered"] is not None]
        if not later:
            continue
        verdict[name] = {
            "cost_per_delivered": round(statistics.mean(
                r["cost_per_delivered"] for r in later), 2),
            "delivery_rate": round(statistics.mean(
                r["delivery_rate"] for r in later), 1),
            "false_accepts": sum(r.get("false_accepts", 0) for r in later),
        }
    for name, v in sorted(verdict.items(), key=lambda kv: kv[1]["cost_per_delivered"]):
        print(f"  {name:<10} {v['cost_per_delivered']:>7} units/page"
              f"   delivery {v['delivery_rate']:>5}%"
              f"   false accepts {v['false_accepts']:>3}")

    if "ratchet" in verdict and "stateless" in verdict:
        r, s = verdict["ratchet"], verdict["stateless"]
        cheaper = 100 * (1 - r["cost_per_delivered"] / s["cost_per_delivered"])
        lost = s["delivery_rate"] - r["delivery_rate"]
        print(f"\n  ratchet vs stateless: {cheaper:+.1f}% cost per delivered page,"
              f" {lost:+.1f} points of delivery")
        print("  criterion (docs/what-best-means.md): wins at >=25% cheaper and"
              " <=1 point of delivery lost")
        print(f"  -> {'WINS' if cheaper >= 25 and lost <= 1 else 'DOES NOT WIN'}"
              " on this subset")
        print("\n  Subset, not the full corpus, and no external arm ran."
              "\n  It settles nothing against Crawl4AI or Scrapy.")

    RESULTS.mkdir(exist_ok=True)
    Path(args.out).write_text(json.dumps({"rows": rows, "verdict": verdict},
                                         indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
