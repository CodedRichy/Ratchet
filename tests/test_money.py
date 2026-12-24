"""Money tests.

Rung units were always a proxy for the thing people actually care about. These
pin the dollar model, the spend cap, and the pay-per-crawl outcome -- the three
places where being wrong costs the user real money rather than a bad chart.
"""

import pytest

from ratchet import Memory, tiers
from ratchet.classify import Action, Outcome, classify
from ratchet.fetchers import Identity, RawResponse, UnlockerFetcher
from ratchet.ladder import Ladder, LadderError

REAL = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"
CF = "<html><head><title>Just a moment...</title></head><body>__cf_chl</body></html>"


class FakeFetcher:
    def __init__(self, name, *, status=200, body=REAL):
        self.name = name
        self.status = status
        self.body = body
        self.calls = []

    def available(self):
        return True

    def fetch(self, url, *, identity: Identity | None = None, timeout=30.0, headers=None):
        self.calls.append(url)
        return RawResponse(url=url, status=self.status, body=self.body,
                           headers={}, elapsed_ms=10)


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


def build(mem, *, blocked_through=None, **kw):
    fetchers = {}
    for rung in tiers.ordered():
        blocked = blocked_through is not None and rung.level <= blocked_through
        fetchers[rung.name] = FakeFetcher(
            rung.name, status=403 if blocked else 200, body=CF if blocked else REAL)
    return Ladder(memory=mem, fetchers=fetchers, min_interval=0,
                  respect_backoff=False, obey_robots=False, **kw), fetchers


# -- the price model -------------------------------------------------------

def test_a_failed_local_rung_still_costs_money():
    chrome = tiers.get("chrome")
    assert chrome.spend(ok=False) == chrome.price_usd, \
        "a browser that launched and lost still burned the compute"


def test_a_failed_paid_rung_costs_nothing():
    """Managed unlockers bill per success. Modelling that wrong overstates them."""
    unlocker = tiers.get("unlocker")
    assert unlocker.spend(ok=True) == pytest.approx(0.003)
    assert unlocker.spend(ok=False) == 0.0


def test_prices_can_be_replaced_with_real_ones():
    original = tiers.get("chrome").price_usd
    try:
        tiers.set_price("chrome", 0.01)
        assert tiers.get("chrome").price_usd == 0.01
        assert tiers.js_floor().price_usd == 0.01, "helpers must see the new price"
    finally:
        tiers.set_price("chrome", original)


def test_a_negative_price_is_rejected():
    with pytest.raises(ValueError):
        tiers.set_price("plain", -1.0)


def test_the_receipt_reports_dollars(mem):
    lad, _ = build(mem, blocked_through=2)
    r = lad.fetch("https://spa.example/a")
    assert r.rung == "chrome"
    # One failed plain attempt, then straight to the browser: an interstitial
    # skips the TLS rung, which cannot render either. The bill reflects the
    # skip, which is the entire argument for classifying before climbing.
    assert r.spend_usd == pytest.approx(
        tiers.get("plain").price_usd + tiers.get("chrome").price_usd)
    assert r.spend_usd < tiers.get("unlocker").price_usd, \
        "self-hosting this page must beat buying it"


# -- the spend cap ---------------------------------------------------------

def test_the_spend_cap_stops_the_climb_before_the_money_goes(mem):
    """Checked before the attempt. A budget you find you have blown is not one."""
    lad, fetchers = build(mem, blocked_through=2, max_spend_usd=0.0001)
    with pytest.raises(LadderError):
        lad.fetch("https://spa.example/a")
    assert fetchers["chrome"].calls == [], "chrome costs more than the cap allows"
    assert lad.spent_usd <= 0.0001


def test_without_a_cap_the_climb_proceeds(mem):
    lad, fetchers = build(mem, blocked_through=2)
    lad.fetch("https://spa.example/a")
    assert fetchers["chrome"].calls


def test_spend_accumulates_across_urls(mem):
    lad, _ = build(mem)
    lad.fetch("https://easy.example/a")
    lad.fetch("https://easy.example/b")
    assert lad.spent_usd == pytest.approx(tiers.get("plain").price_usd * 2)


def test_the_cap_does_not_multiply_by_worker_count(tmp_path, monkeypatch):
    """The bug this test exists for: the cap was per-Ladder, the pool builds
    one Ladder per worker, so an $N cap permitted $N per worker. Measured at
    2.7x with four workers before the shared Budget landed."""
    from ratchet import pool as pool_module

    plain = tiers.get("plain").price_usd
    cap = plain * 3          # three fetches' worth, shared across four workers
    fetchers = {r.name: FakeFetcher(r.name) for r in tiers.ordered()}

    real_build = pool_module.FetchPool._build

    def build_fake(self):
        lad = real_build(self)
        lad.fetchers = fetchers
        return lad

    monkeypatch.setattr(pool_module.FetchPool, "_build", build_fake)

    urls = [f"https://d{i}.example/p" for i in range(16)]
    with pool_module.FetchPool(
        workers=4,
        memory=tmp_path / "m.db",
        cache=False,
        ladder_kwargs=dict(min_interval=0, respect_backoff=False,
                           obey_robots=False, max_spend_usd=cap),
    ) as p:
        list(p.run(urls))

    assert p.budget.spent <= cap + 1e-12, (
        f"pool spent ${p.budget.spent:.6f} against a ${cap:.6f} cap")
    assert p.stats.spend_usd <= cap + 1e-12
    assert p.stats.ok <= 3, "the cap must also bound how many pages got fetched"


def test_a_budget_object_can_be_shared_across_pools(tmp_path):
    from ratchet.spend import Budget

    shared = Budget(0.001)
    p1 = pool_module_budget(tmp_path, shared)
    p2 = pool_module_budget(tmp_path, shared)
    assert p1.budget is shared and p2.budget is shared


def pool_module_budget(tmp_path, shared):
    from ratchet.pool import FetchPool

    return FetchPool(memory=tmp_path / "m.db", cache=False,
                     ladder_kwargs=dict(budget=shared))


def test_a_reservation_is_refunded_when_the_rung_bills_on_success_only(mem):
    """A failed unlocker attempt costs nothing, so it must not stay reserved."""
    unlocker = tiers.get("unlocker")
    assert unlocker.spend(ok=False) == 0.0
    fetchers = {r.name: FakeFetcher(r.name, status=403, body=CF)
                for r in tiers.ordered()}
    lad = Ladder(memory=mem, fetchers=fetchers, min_interval=0,
                 respect_backoff=False, obey_robots=False,
                 max_spend_usd=unlocker.price_usd * 4)
    with pytest.raises(LadderError):
        lad.fetch("https://hard.example/a")
    # Everything the unlocker reserved came back; only the local rungs billed.
    assert lad.spent_usd < unlocker.price_usd


# -- pay per crawl ---------------------------------------------------------

def test_402_surfaces_the_price_and_refuses_to_agree_to_it():
    """Cloudflare pay-per-crawl. Never auto-accept a charge on the user's behalf."""
    v = classify(status=402, body="payment required", rung="plain",
                 headers={"crawler-price": "USD 0.01"}, url="https://paid.example/a")
    assert v.outcome is Outcome.PAYMENT_REQUIRED
    assert v.action is Action.ABORT
    assert "0.01" in v.reason
    assert not v.ok


def test_402_without_a_price_header_still_aborts():
    v = classify(status=402, body="", rung="plain", headers={}, url="https://paid.example/a")
    assert v.outcome is Outcome.PAYMENT_REQUIRED
    assert v.action is Action.ABORT


def test_a_priced_page_is_never_climbed_towards(mem):
    """Escalating at a paywall buys a more expensive way to be told the price."""
    fetchers = {r.name: FakeFetcher(r.name, status=402, body="") for r in tiers.ordered()}
    lad = Ladder(memory=mem, fetchers=fetchers, min_interval=0,
                 respect_backoff=False, obey_robots=False)
    with pytest.raises(LadderError) as exc:
        lad.fetch("https://paid.example/a")
    assert len(exc.value.attempts) == 1
    assert fetchers["chrome"].calls == []


# -- the paid rung ---------------------------------------------------------

def test_the_unlocker_rung_is_off_until_configured(monkeypatch):
    monkeypatch.delenv("RATCHET_UNLOCKER_URL", raising=False)
    monkeypatch.delenv("RATCHET_UNLOCKER_KEY", raising=False)
    assert UnlockerFetcher().available() is False


def test_an_unconfigured_unlocker_returns_an_error_not_an_exception():
    r = UnlockerFetcher(endpoint="", api_key="").fetch("https://x.example/a")
    assert r.error and r.status is None


def test_a_configured_unlocker_reports_available(monkeypatch):
    monkeypatch.setenv("RATCHET_UNLOCKER_URL", "https://unlocker.example/req")
    monkeypatch.setenv("RATCHET_UNLOCKER_KEY", "test-key-not-real")
    pytest.importorskip("httpx")
    assert UnlockerFetcher().available() is True
