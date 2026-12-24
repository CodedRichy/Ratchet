"""Budget planning tests.

The measured result (bench/budget_replay.py) is that ordering by expected
*cost* captures nearly all the available gain and the yield refinement adds
almost nothing. These tests therefore pin the parts that earned their keep --
the budget ceiling, the ordering, and the estimator's arithmetic -- rather than
asserting a benefit the data did not show.
"""

import pytest

from ratchet import Memory, tiers
from ratchet.classify import Action, Outcome, Verdict
from ratchet.budget import (
    COLD_COST_UNITS,
    Estimator,
    cheapest_first,
    estimate_from_history,
    plan_fetches,
)


def won(cost_rung: str) -> Verdict:
    return Verdict(outcome=Outcome.OK, action=Action.ACCEPT, reason="test")


def lost() -> Verdict:
    return Verdict(outcome=Outcome.CHALLENGE, action=Action.ESCALATE,
                   reason="test")


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


# -- the arithmetic --------------------------------------------------------

def test_a_domain_with_no_history_gets_the_prior_not_a_guess():
    e = estimate_from_history("new.example", urls=0, wins=0, spent_units=0.0,
                              prior_p=0.6, prior_cost=4.0)
    assert e.p_success == pytest.approx(0.6)
    assert e.cost_units == pytest.approx(4.0)
    assert e.observations == 0


def test_history_outweighs_the_prior_once_there_is_enough_of_it():
    lucky = estimate_from_history("a", urls=1, wins=1, spent_units=1.0,
                                  prior_p=0.5, prior_cost=8.0)
    proven = estimate_from_history("a", urls=40, wins=40, spent_units=40.0,
                                   prior_p=0.5, prior_cost=8.0)
    assert lucky.p_success < 0.9, "one win must not read as a sure thing"
    assert proven.p_success > 0.95
    assert proven.cost_units < lucky.cost_units


def test_success_is_counted_per_url_not_per_rung():
    """Three failed climbs on one URL is one failure, not three."""
    e = estimate_from_history("a", urls=10, wins=5, spent_units=270.0,
                              attempts=30, prior_p=0.5, prior_cost=1.0)
    assert e.p_success == pytest.approx((5 + 3 * 0.5) / 13)


def test_a_cap_overrides_the_expensive_history_that_caused_it():
    """The pre-cap cost is exactly what the cap exists to stop paying."""
    uncapped = estimate_from_history("a", urls=4, wins=0, spent_units=344.0,
                                     prior_p=0.5, prior_cost=8.0)
    capped = estimate_from_history("a", urls=4, wins=0, spent_units=344.0,
                                   prior_p=0.5, prior_cost=8.0,
                                   ceiling_cost=tiers.LOWEST.cost)
    assert uncapped.cost_units > 40
    assert capped.cost_units == pytest.approx(tiers.LOWEST.cost)
    assert capped.capped is True


def test_yield_is_pages_per_unit():
    e = estimate_from_history("a", urls=10, wins=5, spent_units=20.0,
                              prior_p=0.5, prior_cost=2.0)
    assert e.yield_per_unit == pytest.approx(e.p_success / e.cost_units)


def test_cost_never_collapses_to_zero():
    """A zero divisor would rank a free-looking domain above everything."""
    e = estimate_from_history("a", urls=5, wins=5, spent_units=0.0,
                              prior_p=0.5, prior_cost=0.0)
    assert e.cost_units > 0
    assert e.yield_per_unit < float("inf")


# -- planning --------------------------------------------------------------

def test_the_budget_is_a_ceiling_not_a_target(mem):
    urls = [f"https://d{i}.example/p" for i in range(20)]
    plan = plan_fetches(urls, mem, budget_units=5.0)
    assert plan.expected_cost_units <= 5.0
    assert len(plan.selected) + len(plan.skipped) == 20


def test_nothing_is_lost_between_selected_and_skipped(mem):
    urls = [f"https://d{i}.example/p" for i in range(30)]
    plan = plan_fetches(urls, mem, budget_units=7.0)
    assert sorted(plan.selected + plan.skipped) == sorted(urls)


def test_no_budget_still_reorders(mem):
    """So that a run killed early has already taken the pages worth having."""
    mem.record("https://cheap.example/a", "plain", won("plain"))
    mem.record("https://dear.example/a", "stealth", won("stealth"))
    urls = ["https://dear.example/p", "https://cheap.example/p"]
    plan = plan_fetches(urls, mem)
    assert plan.selected[0] == "https://cheap.example/p"
    assert not plan.skipped


def test_an_empty_budget_selects_nothing_rather_than_raising(mem):
    plan = plan_fetches(["https://a.example/p"], mem, budget_units=0.0)
    assert plan.selected == []
    assert plan.skipped == ["https://a.example/p"]


def test_no_urls_is_not_an_error(mem):
    plan = plan_fetches([], mem, budget_units=100.0)
    assert plan.selected == [] and plan.skipped == []
    assert "0/0" in plan.summary()


def test_a_min_yield_floor_refuses_bad_value_even_with_budget_left(mem):
    mem.record("https://hopeless.example/a", "stealth", lost())
    urls = ["https://hopeless.example/p"]
    plan = plan_fetches(urls, mem, budget_units=1000.0, min_yield=1.0)
    assert plan.selected == [], "budget remaining is not a reason to spend it"


def test_the_expensive_domain_is_the_one_dropped(mem):
    for i in range(3):
        mem.record(f"https://cheap.example/{i}", "plain", won("plain"))
        mem.record(f"https://dear.example/{i}", "stealth", won("stealth"))
    urls = ["https://dear.example/p", "https://cheap.example/p"]
    plan = plan_fetches(urls, mem, budget_units=10.0)
    assert plan.selected == ["https://cheap.example/p"]
    assert plan.skipped == ["https://dear.example/p"]


def test_cheapest_first_is_available_because_it_is_the_rival_to_beat(mem):
    mem.record("https://dear.example/a", "stealth", won("stealth"))
    mem.record("https://cheap.example/a", "plain", won("plain"))
    order = cheapest_first(["https://dear.example/p", "https://cheap.example/p"],
                           mem)
    assert order[0] == "https://cheap.example/p"


# -- the estimator against a real memory file ------------------------------

def test_the_estimator_reads_failed_climbs_not_just_the_winning_rung(mem):
    """Counting only the win would make every hard domain look cheap."""
    mem.record("https://hard.example/a", "plain", lost())
    mem.record("https://hard.example/a", "chrome", won("chrome"))
    e = Estimator(mem).for_domain("https://hard.example/a")
    assert e.cost_units > tiers.get("plain").cost * 2, (
        "the failed climb is part of what this domain costs")


def test_an_empty_memory_falls_back_to_the_cold_prior(mem):
    e = Estimator(mem).for_domain("https://unknown.example/p")
    assert e.cost_units == pytest.approx(COLD_COST_UNITS)
    assert e.observations == 0


def test_a_dollar_budget_binds_even_on_a_cold_memory(mem):
    """The footgun: with no dollar history every URL priced at zero, so a
    dollar budget selected the entire list -- no protection at all, in exactly
    the case where someone sets one to be protected."""
    urls = [f"https://d{i}.example/p" for i in range(50)]
    plan = plan_fetches(urls, mem, budget_usd=0.0001)
    assert plan.selected, "a budget that stops everything is not the fix either"
    assert len(plan.selected) < len(urls), "the budget must actually bind"
    assert plan.expected_cost_usd <= 0.0001


def test_a_cold_estimate_is_priced_from_the_rung_table(mem):
    e = Estimator(mem).for_domain("https://unknown.example/p")
    assert e.cost_usd > 0
    assert e.cost_usd == pytest.approx(
        e.cost_units * tiers.LOWEST.price_usd / tiers.LOWEST.cost)


def test_observed_dollars_still_win_over_the_fallback(mem):
    mem.record("https://a.example/1", "chrome", won("chrome"))
    e = Estimator(mem).for_domain("https://a.example/1")
    assert e.cost_usd > 0
