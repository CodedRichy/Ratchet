"""Rung 0 tests.

A cache is the one component where a bug does not look like a bug: it looks
like a fast, cheap, successful run that returns the wrong bytes. So most of
these pin what must NOT be cached, and what must NOT be served.
"""

import time

import pytest

from ratchet import Memory, tiers
from ratchet.cache import Cache
from ratchet.fetchers import Identity, RawResponse
from ratchet.ladder import Ladder

REAL = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"
FRESH = {"cache-control": "max-age=300", "content-type": "text/html"}
CF = "<html><head><title>Just a moment...</title></head><body>__cf_chl</body></html>"


@pytest.fixture()
def cache(tmp_path):
    c = Cache(tmp_path / "c.db")
    yield c
    c.close()


class CountingFetcher:
    """Counts requests and can answer 304 when given validators."""

    def __init__(self, name="plain", *, status=200, body=REAL, headers=None,
                 etag=None):
        self.name = name
        self.status = status
        self.body = body
        self.headers = dict(headers or {})
        self.etag = etag
        self.calls = []
        self.conditional_calls = []

    def available(self):
        return True

    def fetch(self, url, *, identity: Identity | None = None, timeout=30.0,
              headers=None):
        headers = dict(headers or {})
        self.calls.append(url)
        if self.etag and headers.get("If-None-Match") == self.etag:
            self.conditional_calls.append(url)
            return RawResponse(url=url, status=304, body="", headers={},
                               elapsed_ms=2)
        hdrs = dict(self.headers)
        if self.etag:
            hdrs["etag"] = self.etag
        return RawResponse(url=url, status=self.status, body=self.body,
                           headers=hdrs, elapsed_ms=10)


def ladder(mem, cache, fetcher):
    fetchers = {r.name: fetcher for r in tiers.RUNGS}
    return Ladder(memory=mem, fetchers=fetchers, cache=cache, min_interval=0,
                  respect_backoff=False, obey_robots=False)


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


# -- storing ---------------------------------------------------------------

def test_a_cacheable_page_is_kept(cache):
    assert cache.store("https://a.example/1", 200, REAL, FRESH) is True
    assert cache.get("https://a.example/1").fresh is True


def test_no_store_is_obeyed(cache):
    """Ignoring no-store means holding data the origin told us not to keep."""
    assert cache.store("https://a.example/1", 200, REAL,
                       {"cache-control": "no-store"}) is False
    assert cache.get("https://a.example/1") is None


def test_private_is_obeyed(cache):
    assert cache.store("https://a.example/1", 200, REAL,
                       {"cache-control": "private, max-age=600"}) is False


def test_non_200_is_never_stored(cache):
    for status in (204, 301, 403, 404, 500):
        assert cache.store(f"https://a.example/{status}", status, REAL, FRESH) is False


def test_a_response_with_no_freshness_and_no_validator_is_not_stored(cache):
    """It could never save a request, so it is pure disk cost."""
    assert cache.store("https://a.example/1", 200, REAL,
                       {"content-type": "text/html"}) is False


def test_a_validator_alone_is_worth_storing(cache):
    """No freshness, but an ETag still turns the next fetch into a 304."""
    assert cache.store("https://a.example/1", 200, REAL, {"etag": '"abc"'}) is True
    entry = cache.get("https://a.example/1")
    assert entry.fresh is False
    assert entry.revalidatable is True
    assert entry.validators == {"If-None-Match": '"abc"'}


def test_expiry_is_read_from_max_age(cache):
    cache.store("https://a.example/1", 200, REAL, {"cache-control": "max-age=0",
                                                   "etag": '"x"'})
    assert cache.get("https://a.example/1").fresh is False


def test_s_maxage_wins_over_max_age(cache):
    cache.store("https://a.example/1", 200, REAL,
                {"cache-control": "max-age=0, s-maxage=300"})
    assert cache.get("https://a.example/1").fresh is True


def test_no_cache_stores_but_never_serves_without_asking(cache):
    """no-cache means revalidate every time -- not 'do not store'."""
    cache.store("https://a.example/1", 200, REAL,
                {"cache-control": "no-cache", "etag": '"z"'})
    entry = cache.get("https://a.example/1")
    assert entry is not None and entry.fresh is False


def test_a_stale_entry_with_no_validator_is_dropped_on_read(cache):
    cache.store("https://a.example/1", 200, REAL, {"cache-control": "max-age=300"})
    cache._conn.execute("UPDATE entries SET fresh_until = ?", (time.time() - 1,))
    cache._conn.commit()
    assert cache.get("https://a.example/1") is None


def test_max_age_override_beats_the_origin(tmp_path):
    c = Cache(tmp_path / "c.db", max_age=3600)
    try:
        c.store("https://a.example/1", 200, REAL, {"cache-control": "max-age=1"})
        assert c.get("https://a.example/1").fresh is True
    finally:
        c.close()


# -- serving through the ladder --------------------------------------------

def test_a_fresh_hit_makes_no_request_at_all(mem, cache):
    f = CountingFetcher(headers=FRESH)
    lad = ladder(mem, cache, f)
    lad.fetch("https://a.example/1")
    assert len(f.calls) == 1

    r = lad.fetch("https://a.example/1")
    assert len(f.calls) == 1, "second fetch must not touch the network"
    assert r.from_cache is True
    assert r.rung == tiers.FREE.name
    assert r.cost_units == 0.0
    assert r.spend_usd == 0.0
    assert r.body == REAL


def test_a_stale_entry_is_revalidated_not_refetched(mem, cache):
    f = CountingFetcher(headers={"etag": '"v1"'}, etag='"v1"')
    lad = ladder(mem, cache, f)
    lad.fetch("https://a.example/1")

    r = lad.fetch("https://a.example/1")
    assert f.conditional_calls == ["https://a.example/1"], "should have sent If-None-Match"
    assert r.from_cache is True
    assert r.body == REAL, "304 carries no body; it must come from the store"
    assert r.status == 200, "report the cached response's status, not the 304"


def test_a_challenge_is_never_cached(mem, cache):
    """Caching a block would serve the block back to us for free, forever."""
    blocked = {r.name: CountingFetcher(r.name, status=403, body=CF,
                                       headers={"cache-control": "max-age=600"})
               for r in tiers.RUNGS}
    lad = Ladder(memory=mem, fetchers=blocked, cache=cache, min_interval=0,
                 respect_backoff=False, obey_robots=False)
    with pytest.raises(Exception):
        lad.fetch("https://blocked.example/1")
    assert cache.get("https://blocked.example/1") is None


def test_the_cache_can_be_turned_off(mem):
    f = CountingFetcher(headers=FRESH)
    fetchers = {r.name: f for r in tiers.RUNGS}
    lad = Ladder(memory=mem, fetchers=fetchers, cache=False, min_interval=0,
                 respect_backoff=False, obey_robots=False)
    lad.fetch("https://a.example/1")
    lad.fetch("https://a.example/1")
    assert len(f.calls) == 2
    assert lad.cache is None


def test_free_is_priced_at_zero_and_is_not_on_the_ladder():
    assert tiers.FREE.cost == 0.0
    assert tiers.FREE.price_usd == 0.0
    assert tiers.FREE not in tiers.RUNGS, "rung 0 is not something to climb from"
    assert tiers.LOWEST.name == "plain", "the ladder must still start at a fetcher"
    assert tiers.get("free") is tiers.FREE


def test_stats_count_the_fetches_that_did_not_happen(mem, cache):
    f = CountingFetcher(headers=FRESH)
    lad = ladder(mem, cache, f)
    for _ in range(4):
        lad.fetch("https://a.example/1")
    s = cache.stats()
    assert s["entries"] == 1
    assert s["hits"] == 3
    assert s["fetches_avoided"] == 3


def test_purge_removes_entries(cache):
    cache.store("https://a.example/1", 200, REAL, FRESH)
    assert cache.purge(older_than=0.0) == 1
    assert cache.get("https://a.example/1") is None
