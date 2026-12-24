"""Spend a fixed budget on the URLs most likely to return a page.

Every scraper asks *how do I get this page?* Under a real budget the prior
question is *which of these pages should I buy at all?* — and the two answers
are different. A domain that costs 60 units and succeeds a third of the time is
worse value than one costing 1.2 that succeeds half the time, and no amount of
escalation cleverness recovers the difference once the money is gone.

Ratchet is unusual in being able to answer it, because memory already holds the
two numbers this needs per domain: what a fetch there has historically cost, and
how often it worked. So the planner is small — the asset is the history.

    plan = plan_fetches(urls, memory, budget_units=500)
    for url in plan.selected:
        ...
    print(plan.summary())

What this is *not*: an optimiser. Selection is greedy on expected pages per
unit, which is exactly optimal for the fractional knapsack and near-optimal
here because no single URL is large next to a sane budget. Chasing the true
0/1 optimum would buy a fraction of a percent for a combinatorial search, and
the estimates feeding it are far noisier than that gap.

The honest limits, up front:

  * A domain ratchet has never seen gets the corpus-wide prior, so the first
    pass over a fresh corpus cannot be better than naive ordering. This earns
    its keep on the second pass and after.
  * Estimates are per *domain*, not per URL. A domain with a mix of open and
    walled sections is averaged, and the planner will be wrong in both
    directions on it.
  * Success probability is historical. A site that changes its defences makes
    the estimate stale, which is what the cap-probe already exists to catch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import tiers
from .memory import Memory, domain_of

# Pseudo-observations of the corpus prior mixed into every domain estimate.
# Low enough that a domain with real history dominates its own number, high
# enough that one lucky fetch does not make a domain look like a sure thing.
PRIOR_STRENGTH = 3.0

# Cost gets a much weaker prior than success, and the difference is not a
# tuning knob -- the two quantities are observed differently. A success is one
# Bernoulli draw and three of them say little, so shrinking hard toward the
# corpus rate is right. A cost is measured exactly, so a single observation is
# already strong evidence. Shrinking it as hard as probability also averages
# across a bimodal distribution (a fetch costs about 1 unit or about 25, almost
# never 13), and the mean of a bimodal corpus describes no domain in it.
COST_PRIOR_STRENGTH = 1.0

# Used only when memory is empty and there is no corpus to draw a prior from.
COLD_P_SUCCESS = 0.5
COLD_COST_UNITS = 2.0


@dataclass(frozen=True)
class Estimate:
    """What one domain is expected to cost, and what it is expected to return."""

    domain: str
    p_success: float
    cost_units: float
    cost_usd: float
    observations: int          # how much evidence this rests on
    capped: bool = False

    @property
    def yield_per_unit(self) -> float:
        """Expected pages per rung unit. The number selection sorts on."""
        return self.p_success / max(self.cost_units, 1e-9)

    @property
    def yield_per_usd(self) -> float:
        return self.p_success / max(self.cost_usd, 1e-12)


@dataclass
class Plan:
    selected: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    estimates: dict[str, Estimate] = field(default_factory=dict)
    budget_units: float | None = None
    budget_usd: float | None = None
    expected_cost_units: float = 0.0
    expected_cost_usd: float = 0.0
    expected_pages: float = 0.0

    def estimate_for(self, url: str) -> Estimate | None:
        return self.estimates.get(domain_of(url))

    def summary(self) -> str:
        n = len(self.selected) + len(self.skipped)
        cap = (f"{self.budget_units:.0f} units" if self.budget_units is not None
               else f"${self.budget_usd:.4f}" if self.budget_usd is not None
               else "no budget")
        return (f"{len(self.selected)}/{n} URLs selected under {cap}; "
                f"expected {self.expected_pages:.1f} pages for "
                f"{self.expected_cost_units:.1f} units "
                f"(${self.expected_cost_usd:.4f})")


def estimate_from_history(
    domain: str,
    *,
    urls: int,
    wins: int,
    spent_units: float,
    spent_usd: float = 0.0,
    attempts: int = 0,
    prior_p: float = COLD_P_SUCCESS,
    prior_cost: float = COLD_COST_UNITS,
    prior_strength: float = PRIOR_STRENGTH,
    cost_prior_strength: float = COST_PRIOR_STRENGTH,
    ceiling_cost: float | None = None,
) -> Estimate:
    """The estimator's arithmetic, with the database taken out of it.

    Split out so an offline replay can score the *production* maths against
    recorded history instead of reimplementing it. A benchmark that grades a
    parallel copy of the algorithm grades nothing.
    """
    k = prior_strength
    urls = max(urls, 0)
    # Success is per URL attempted, not per rung attempted: three failed climbs
    # on one URL is one failure, not three.
    p = (wins + k * prior_p) / (urls + k)
    ck = cost_prior_strength
    cost = (spent_units + ck * prior_cost) / (urls + ck)

    # A cap changes the cost of the *next* fetch, and the history predates it.
    # Believing the pre-cap cost would hide the entire saving the cap buys.
    if ceiling_cost is not None:
        cost = min(cost, ceiling_cost)

    # With no dollar history the observed rate is zero, and a zero makes a
    # dollar budget unenforceable: every URL looks free, so `budget_usd`
    # selects the entire list. That is the exact opposite of what someone
    # setting a dollar budget on a cold memory is asking for, so fall back to
    # the price table instead of reporting free.
    #
    # The fallback is the cheapest rung's dollars-per-unit. With the shipped
    # prices every rung has the same rate, so this is exact; after a set_price
    # that changes one rung's ratio it becomes an approximation, which is still
    # a budget that binds rather than one that does not.
    usd_per_unit = (spent_usd / spent_units) if spent_units else (
        tiers.LOWEST.price_usd / tiers.LOWEST.cost if tiers.LOWEST.cost else 0.0)
    return Estimate(
        domain=domain,
        p_success=max(0.0, min(1.0, p)),
        cost_units=max(cost, tiers.LOWEST.cost * 0.5),
        cost_usd=max(cost * usd_per_unit, 0.0),
        observations=attempts,
        capped=ceiling_cost is not None,
    )


class Estimator:
    """Turns memory into a per-domain cost and success expectation.

    Reads the raw `fetches` log rather than the rolled-up domain row, because
    the rolled-up row records the rung that *won* and this needs the cost of
    everything that lost on the way there. Ignoring failed climbs would make
    every hard domain look cheap, which is precisely backwards.
    """

    def __init__(self, memory: Memory, *, prior_strength: float = PRIOR_STRENGTH):
        self.memory = memory
        self.prior_strength = prior_strength
        self._cache: dict[str, Estimate] = {}
        self._prior_p, self._prior_cost = self._corpus_prior()

    # -- priors ------------------------------------------------------------

    def _corpus_prior(self) -> tuple[float, float]:
        row = self.memory._conn.execute(
            "SELECT COUNT(*) AS n, SUM(ok) AS wins FROM fetches").fetchone()
        n = row["n"] or 0
        if not n:
            return COLD_P_SUCCESS, COLD_COST_UNITS
        wins = row["wins"] or 0
        # Cost has to come from the rungs actually attempted, summed per URL
        # attempt. `fetches` holds one row per attempt, so the mean attempt
        # cost times attempts-per-url is the corpus mean cost per URL.
        cost = 0.0
        for r in self.memory._conn.execute(
                "SELECT rung, COUNT(*) AS c FROM fetches GROUP BY rung"):
            rung = tiers.BY_LEVEL.get(r["rung"])
            if rung is not None:
                cost += rung.cost * r["c"]
        urls = self.memory._conn.execute(
            "SELECT COUNT(DISTINCT url) AS u FROM fetches").fetchone()["u"] or 1
        return wins / n, cost / urls

    # -- per domain --------------------------------------------------------

    def for_domain(self, url_or_domain: str) -> Estimate:
        domain = domain_of(url_or_domain)
        hit = self._cache.get(domain)
        if hit is not None:
            return hit

        rows = self.memory._conn.execute(
            "SELECT rung, ok, url FROM fetches WHERE domain = ?", (domain,)
        ).fetchall()

        attempts = len(rows)
        # Not `or 1`: a domain with no history has attempted zero URLs, and
        # counting a phantom one drags its estimate *below* the corpus prior,
        # which would make every unseen domain look better than average.
        urls = len({r["url"] for r in rows})
        wins = sum(1 for r in rows if r["ok"])
        spent_units = 0.0
        spent_usd = 0.0
        for r in rows:
            rung = tiers.BY_LEVEL.get(r["rung"])
            if rung is None:
                continue
            spent_units += rung.cost
            spent_usd += rung.spend(ok=bool(r["ok"]))

        profile = self.memory.profile(domain)
        ceiling = tiers.BY_LEVEL.get(profile.ceiling) if profile.capped else None

        est = estimate_from_history(
            domain, urls=urls, wins=wins, spent_units=spent_units,
            spent_usd=spent_usd, attempts=attempts,
            prior_p=self._prior_p, prior_cost=self._prior_cost,
            prior_strength=self.prior_strength,
            ceiling_cost=ceiling.cost if ceiling is not None else None,
        )
        self._cache[domain] = est
        return est


def plan_fetches(
    urls: Sequence[str],
    memory: Memory,
    *,
    budget_units: float | None = None,
    budget_usd: float | None = None,
    estimator: Estimator | None = None,
    min_yield: float | None = None,
) -> Plan:
    """Choose and order URLs to maximise expected pages inside a budget.

    With no budget this still reorders: best value first, so that whatever
    stops the run early — a timeout, a kill signal, a quota — stops it having
    already taken the pages worth having.
    """
    est = estimator or Estimator(memory)
    plan = Plan(budget_units=budget_units, budget_usd=budget_usd)

    scored = []
    for url in urls:
        e = est.for_domain(url)
        plan.estimates[e.domain] = e
        scored.append((e.yield_per_unit, url, e))

    # Descending value; ties broken by cheaper first so a stalled budget still
    # buys the most attempts. Stable within that, so input order survives.
    scored.sort(key=lambda t: (-t[0], t[2].cost_units))

    spent_units = 0.0
    spent_usd = 0.0
    for value, url, e in scored:
        if min_yield is not None and value < min_yield:
            plan.skipped.append(url)
            continue
        over_units = (budget_units is not None
                      and spent_units + e.cost_units > budget_units)
        over_usd = (budget_usd is not None
                    and spent_usd + e.cost_usd > budget_usd)
        if over_units or over_usd:
            plan.skipped.append(url)
            continue
        plan.selected.append(url)
        spent_units += e.cost_units
        spent_usd += e.cost_usd
        plan.expected_pages += e.p_success

    plan.expected_cost_units = spent_units
    plan.expected_cost_usd = spent_usd
    return plan


def cheapest_first(urls: Iterable[str], memory: Memory,
                   estimator: Estimator | None = None) -> list[str]:
    """Order by expected cost alone. Here as the obvious rival to beat."""
    est = estimator or Estimator(memory)
    return sorted(urls, key=lambda u: est.for_domain(u).cost_units)


__all__ = ["Estimate", "Estimator", "Plan", "plan_fetches", "cheapest_first"]
