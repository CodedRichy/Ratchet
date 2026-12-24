"""Ladder tests.

Every fetcher here is fake. The point is to prove the escalation policy without
touching the network -- which is also how you should debug a real site: capture
the body once, replay it through classify and the ladder forever.
"""

import pytest

from ratchet import Memory, tiers
from ratchet.fetchers import Identity, RawResponse
from ratchet.ladder import Ladder, LadderError

REAL = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"
CF = "<html><head><title>Just a moment...</title></head><body>__cf_chl</body></html>"
SHELL = ('<html><body><div id="root"></div>'
         "<noscript>You need to enable JavaScript to run this app.</noscript></body></html>")


class FakeFetcher:
    """Returns a scripted response. Records every call for assertions."""

    def __init__(self, name, *, status=200, body=REAL, error=None, is_available=True):
        self.name = name
        self.status = status
        self.body = body
        self.error = error
        self._available = is_available
        self.calls = []

    def available(self):
        return self._available

    def fetch(self, url, *, identity: Identity | None = None, timeout=30.0, headers=None):
        self.calls.append((url, identity.label if identity else None))
        return RawResponse(
            url=url,
            status=None if self.error else self.status,
            body=None if self.error else self.body,
            headers={},
            elapsed_ms=10,
            error=self.error,
        )


def build(mem, **per_rung):
    """Assemble a fetcher set; unspecified rungs succeed with real content."""
    fetchers = {}
    for rung in tiers.RUNGS:
        fetchers[rung.name] = per_rung.get(rung.name) or FakeFetcher(rung.name)
    return Ladder(
        memory=mem,
        fetchers=fetchers,
        min_interval=0,
        respect_backoff=False,
        max_attempts=6,
        obey_robots=False,  # covered in test_robots.py; keep this suite offline
    )


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "l.db")
    yield m
    m.close()


# -- the cheap path --------------------------------------------------------

def test_stops_at_the_cheapest_rung_that_works(mem):
    lad = build(mem)
    r = lad.fetch("https://easy.example/a")
    assert r.rung == "plain"
    assert r.cost_units == pytest.approx(tiers.get("plain").cost)
    assert not r.climbed


def test_does_not_touch_higher_rungs_when_the_first_succeeds(mem):
    chrome = FakeFetcher("chrome")
    lad = build(mem, chrome=chrome)
    lad.fetch("https://easy.example/a")
    assert chrome.calls == []


# -- escalation ------------------------------------------------------------

def test_cloudflare_challenge_jumps_straight_to_the_js_rung(mem):
    """Not one step at a time -- an interstitial means rung 2 cannot win either."""
    plain = FakeFetcher("plain", status=403, body=CF)
    imp = FakeFetcher("impersonate", status=403, body=CF)
    lad = build(mem, plain=plain, impersonate=imp)

    r = lad.fetch("https://cf.example/a")
    assert r.rung == "chrome"
    assert imp.calls == [], "should have skipped the non-JS rung entirely"
    assert r.climbed


def test_app_shell_escalates_to_a_browser(mem):
    plain = FakeFetcher("plain", status=200, body=SHELL)
    lad = build(mem, plain=plain)
    r = lad.fetch("https://spa.example/a")
    assert r.rung == "chrome"


def test_tls_reset_escalates_to_impersonation_not_a_browser(mem):
    """Cheapest fix for a handshake block is a TLS shape, not 25x of Chrome."""
    plain = FakeFetcher("plain", error=ConnectionResetError("Connection reset by peer"))
    lad = build(mem, plain=plain)
    r = lad.fetch("https://tls.example/a")
    assert r.rung == "impersonate"


def test_exhausting_the_ladder_raises_with_the_receipt(mem):
    fetchers = {r.name: FakeFetcher(r.name, status=403, body=CF) for r in tiers.RUNGS}
    lad = build(mem, **fetchers)
    with pytest.raises(LadderError) as exc:
        lad.fetch("https://hard.example/a")
    assert exc.value.attempts
    assert exc.value.attempts[-1].rung == "unlocker"


def test_raise_on_failure_false_returns_none(mem):
    fetchers = {r.name: FakeFetcher(r.name, status=403, body=CF) for r in tiers.RUNGS}
    lad = build(mem, **fetchers)
    assert lad.fetch("https://hard.example/a", raise_on_failure=False) is None


# -- refusing to climb -----------------------------------------------------

def test_rate_limit_never_escalates(mem):
    """Climbing under a 429 spends more to get blocked faster."""
    plain = FakeFetcher("plain", status=429, body="slow down")
    chrome = FakeFetcher("chrome")
    lad = build(mem, plain=plain, chrome=chrome)
    lad.fetch("https://busy.example/a", raise_on_failure=False)
    assert chrome.calls == []
    assert len(plain.calls) > 1, "should have retried the same rung"


def test_404_aborts_immediately(mem):
    plain = FakeFetcher("plain", status=404, body="gone")
    imp = FakeFetcher("impersonate")
    lad = build(mem, plain=plain, impersonate=imp)
    lad.fetch("https://missing.example/a", raise_on_failure=False)
    assert len(plain.calls) == 1
    assert imp.calls == []


def test_bare_403_rotates_identity_instead_of_climbing(mem):
    plain = FakeFetcher("plain", status=403, body="<html><body>Forbidden</body></html>")
    chrome = FakeFetcher("chrome")
    lad = Ladder(
        memory=mem,
        fetchers={r.name: FakeFetcher(r.name) for r in tiers.RUNGS} | {"plain": plain, "chrome": chrome},
        proxies=["http://p1:8080", "http://p2:8080"],
        min_interval=0,
        respect_backoff=False,
        obey_robots=False,
    )
    lad.fetch("https://geo.example/a", raise_on_failure=False)
    used = {label for _, label in plain.calls}
    assert len(used) > 1, "identity should have rotated"
    assert chrome.calls == []


def test_ceiling_stops_the_climb(mem):
    plain = FakeFetcher("plain", status=403, body=CF)
    chrome = FakeFetcher("chrome", status=403, body=CF)
    stealth = FakeFetcher("stealth")
    lad = Ladder(
        memory=mem,
        fetchers={r.name: FakeFetcher(r.name) for r in tiers.RUNGS}
        | {"plain": plain, "chrome": chrome, "stealth": stealth},
        ceiling=3,
        min_interval=0,
        respect_backoff=False,
        obey_robots=False,
    )
    lad.fetch("https://capped.example/a", raise_on_failure=False)
    assert stealth.calls == [], "ceiling of 3 must not reach rung 4"


# -- degradation -----------------------------------------------------------

def test_missing_dependency_is_skipped_not_fatal(mem):
    plain = FakeFetcher("plain", status=200, body=SHELL)
    chrome = FakeFetcher("chrome", is_available=False)  # patchright not installed
    lad = build(mem, plain=plain, chrome=chrome)
    r = lad.fetch("https://spa.example/a")
    assert r.rung == "stealth", "should degrade past the uninstalled rung"
    assert chrome.calls == []


def test_no_usable_rung_raises(mem):
    fetchers = {r.name: FakeFetcher(r.name, is_available=False) for r in tiers.RUNGS}
    lad = build(mem, **fetchers)
    with pytest.raises(LadderError):
        lad.fetch("https://nothing.example/a")


# -- the compounding bit ---------------------------------------------------

def test_second_url_on_a_known_domain_skips_the_climb(mem):
    """The whole thesis: run 2 does not repeat run 1's discovery."""
    plain = FakeFetcher("plain", status=403, body=CF)
    imp = FakeFetcher("impersonate", status=403, body=CF)
    chrome = FakeFetcher("chrome")
    lad = build(mem, plain=plain, impersonate=imp, chrome=chrome)

    first = lad.fetch("https://cf.example/page/1")
    assert first.climbed
    plain_calls_after_first = len(plain.calls)

    second = lad.fetch("https://cf.example/page/2")
    assert second.rung == "chrome"
    assert not second.climbed
    assert len(plain.calls) == plain_calls_after_first, "must not re-probe rung 1"
    assert second.cost_units < first.cost_units


def test_closing_the_ladder_closes_fetchers_that_hold_processes(mem):
    """Browser rungs keep a live Chrome. Leaking one per Ladder would be worse
    than the cold start that reuse was introduced to avoid."""
    closed = []

    class ClosableFetcher(FakeFetcher):
        def close(self):
            closed.append(self.name)

    fetchers = {r.name: ClosableFetcher(r.name) for r in tiers.RUNGS}
    lad = build(mem, **fetchers)
    lad.fetch("https://easy.example/a")
    lad.close()
    assert set(closed) == {r.name for r in tiers.RUNGS}


def test_close_survives_a_fetcher_that_raises_on_close(mem):
    class BadCloser(FakeFetcher):
        def close(self):
            raise RuntimeError("browser already gone")

    lad = build(mem, plain=BadCloser("plain"))
    lad.fetch("https://easy.example/a")
    lad.close()  # must not propagate


def test_a_rung_is_not_repeated_past_its_budget(mem):
    """Regression, pilot benchmark 2026-08-13.

    scrapethissite.com climbed to the browser rung, returned an app shell, and
    was retried at 25x three more times for a total cost of 76 and 32 seconds.
    Repeating an identical request is the most expensive way to learn nothing,
    and hammering a site with a browser is also just rude.
    """
    plain = FakeFetcher("plain", status=200, body=SHELL)
    chrome = FakeFetcher("chrome", status=200, body=SHELL)
    stealth = FakeFetcher("stealth", status=200, body=SHELL)
    lad = Ladder(
        memory=mem,
        fetchers={r.name: FakeFetcher(r.name) for r in tiers.RUNGS}
        | {"plain": plain, "chrome": chrome, "stealth": stealth},
        min_interval=0,
        respect_backoff=False,
        obey_robots=False,
        max_attempts=8,
        max_per_rung=1,
    )
    lad.fetch("https://spa.example/a", raise_on_failure=False)
    assert len(chrome.calls) == 1, "browser rung must not be repeated"
    assert len(stealth.calls) == 1


def test_max_per_rung_allows_a_genuine_retry(mem):
    plain = FakeFetcher("plain", status=502, body="bad gateway")
    lad = Ladder(
        memory=mem,
        fetchers={r.name: FakeFetcher(r.name) for r in tiers.RUNGS} | {"plain": plain},
        min_interval=0,
        respect_backoff=False,
        obey_robots=False,
        max_per_rung=2,
    )
    lad.fetch("https://flaky.example/a", raise_on_failure=False)
    assert len(plain.calls) == 2, "one retry, then move on"


def test_rotate_without_a_proxy_pool_climbs_instead_of_spinning(mem):
    """Regression, live run 2026-08-13.

    en.wikipedia.org returned a bare 403 to the default client. The verdict was
    ROTATE, there was no proxy pool, so the ladder swapped a user agent and
    retried rung 1 five times over 39 seconds without ever climbing -- while
    rung 2 sends a real Chrome UA and TLS shape and would likely have passed.
    A UA swap behind the same IP is not a new identity.
    """
    plain = FakeFetcher("plain", status=403, body="<html><body>Forbidden</body></html>")
    imp = FakeFetcher("impersonate")
    lad = build(mem, plain=plain, impersonate=imp)  # no proxies configured

    r = lad.fetch("https://wiki.example/a")
    assert r.rung == "impersonate"
    assert len(plain.calls) == 2, "one identity swap, then climb"


def test_rotate_with_a_proxy_pool_keeps_rotating(mem):
    """With real proxies, rotating is the right move and must not be skipped."""
    plain = FakeFetcher("plain", status=403, body="<html><body>Forbidden</body></html>")
    imp = FakeFetcher("impersonate")
    lad = Ladder(
        memory=mem,
        fetchers={r.name: FakeFetcher(r.name) for r in tiers.RUNGS}
        | {"plain": plain, "impersonate": imp},
        proxies=["http://p1:8080", "http://p2:8080", "http://p3:8080"],
        min_interval=0,
        respect_backoff=False,
        max_attempts=4,
        obey_robots=False,
    )
    lad.fetch("https://geo.example/a", raise_on_failure=False)
    assert len(plain.calls) == 4, "should spend its attempts rotating, not climbing"
    assert imp.calls == []


def test_cost_accounting_counts_failed_climbs(mem):
    plain = FakeFetcher("plain", status=403, body=CF)
    lad = build(mem, plain=plain)
    r = lad.fetch("https://cf.example/a")
    assert r.cost_units == pytest.approx(
        tiers.get("plain").cost + tiers.get("chrome").cost
    )
    assert lad.stats("cf.example")["fetches"] == 2




# -- failure memory --------------------------------------------------------
# 80% of ratchet's measured cost was climbs to a browser that then lost, paid
# again on every pass because only successes were remembered. These tests pin
# the fix -- and, more importantly, pin the two cases where it must NOT fire.

def _all_blocked():
    return {r.name: FakeFetcher(r.name, status=403, body=CF) for r in tiers.RUNGS}


def test_two_total_losses_cap_the_domain(mem):
    lad = build(mem, **_all_blocked())
    for _ in range(2):
        with pytest.raises(LadderError):
            lad.fetch("https://dead.example/a")
    assert mem.profile("dead.example").ceiling == tiers.LOWEST.level
    assert mem.capped_domains() == [("dead.example", tiers.LOWEST.level)]


def test_a_capped_domain_stops_climbing(mem):
    blocked = _all_blocked()
    lad = build(mem, **blocked)
    for _ in range(2):
        with pytest.raises(LadderError):
            lad.fetch("https://dead.example/a")
    before = len(blocked["chrome"].calls)
    assert before > 0, "should have climbed while it was still learning"

    with pytest.raises(LadderError) as exc:
        lad.fetch("https://dead.example/b")
    assert len(blocked["chrome"].calls) == before, "capped domain must not reach chrome"
    assert exc.value.capped
    assert all(a.rung == "plain" for a in exc.value.attempts)


def test_one_loss_is_not_enough(mem):
    lad = build(mem, **_all_blocked())
    with pytest.raises(LadderError):
        lad.fetch("https://flaky.example/a")
    assert mem.profile("flaky.example").ceiling is None


def test_a_win_anywhere_on_the_domain_clears_the_streak(mem):
    """Two URLs on one host, one fetchable. Capping the host would steal a win."""
    calls = {"n": 0}
    plain = FakeFetcher("plain")

    def alternating(url, *, identity=None, timeout=30.0, headers=None):
        calls["n"] += 1
        losing = "/blocked" in url
        return RawResponse(
            url=url, status=403 if losing else 200,
            body=CF if losing else REAL, headers={}, elapsed_ms=10, error=None,
        )

    plain.fetch = alternating
    lad = build(mem, plain=plain, impersonate=FakeFetcher("impersonate", status=403, body=CF),
                chrome=FakeFetcher("chrome", status=403, body=CF),
                stealth=FakeFetcher("stealth", status=403, body=CF),
                unlocker=FakeFetcher("unlocker", status=403, body=CF))
    for _ in range(3):
        with pytest.raises(LadderError):
            lad.fetch("https://mixed.example/blocked")
        lad.fetch("https://mixed.example/fine")
    assert mem.profile("mixed.example").ceiling is None


def test_the_cap_is_the_best_rung_that_ever_worked(mem):
    """A domain that needs chrome and then breaks must stay capped at chrome."""
    plain = FakeFetcher("plain", status=403, body=CF)
    imp = FakeFetcher("impersonate", status=403, body=CF)
    lad = build(mem, plain=plain, impersonate=imp)
    lad.fetch("https://spa.example/a")  # wins at chrome

    blocked = _all_blocked()
    lad2 = build(mem, **blocked)
    for _ in range(2):
        with pytest.raises(LadderError):
            lad2.fetch("https://spa.example/b")
    assert mem.profile("spa.example").ceiling == tiers.get("chrome").level


def test_the_cap_is_probed_and_lifted_when_the_site_recovers(mem):
    from ratchet.memory import PROBE_CAP_EVERY

    lad = build(mem, **_all_blocked())
    for _ in range(2):
        with pytest.raises(LadderError):
            lad.fetch("https://recovers.example/a")
    assert mem.profile("recovers.example").capped

    # Burn runs until the probe comes round, then let a browser succeed.
    for _ in range(PROBE_CAP_EVERY):
        with pytest.raises(LadderError):
            lad.fetch("https://recovers.example/a")
    assert mem.ceiling_for("https://recovers.example/a") is None, "probe run"

    healed = _all_blocked()
    healed["chrome"] = FakeFetcher("chrome")
    lad3 = build(mem, **healed)
    r = lad3.fetch("https://recovers.example/a")
    assert r.rung == "chrome"
    assert mem.profile("recovers.example").ceiling is None
