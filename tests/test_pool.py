"""Pool tests.

The pool exists to make ratchet fast without making it rude, so the tests
that matter are the ones about the guarantee, not the throughput: one domain
is only ever touched by one worker, and one bad URL never kills a run.
"""

import threading
import time

import pytest

from ratchet import tiers
from ratchet.fetchers import Identity, RawResponse
from ratchet.pool import FetchPool, shard, shard_of

REAL = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"


# -- sharding --------------------------------------------------------------

def test_a_domain_always_lands_on_one_worker():
    urls = [f"https://a.example/{i}" for i in range(50)]
    assert len({shard_of(u, 8) for u in urls}) == 1


def test_the_shard_is_stable_across_calls():
    assert shard_of("https://a.example/1", 8) == shard_of("https://a.example/9", 8)


def test_www_does_not_split_a_domain_across_workers():
    assert shard_of("https://www.a.example/1", 8) == shard_of("https://a.example/2", 8)


def test_every_url_is_assigned_exactly_once():
    urls = [f"https://d{i}.example/p" for i in range(40)]
    buckets = shard(urls, 6)
    flat = [u for b in buckets for u in b]
    assert sorted(flat) == sorted(urls)
    assert len(flat) == len(urls)


def test_sharding_survives_a_silly_worker_count():
    assert shard_of("https://a.example/1", 0) == 0
    assert len(shard(["https://a.example/1"], 0)) == 1


# -- running ---------------------------------------------------------------

class ThreadRecordingFetcher:
    """Records which thread touched which domain."""

    name = "plain"

    def __init__(self, fail_urls=(), delay=0.0):
        self.fail_urls = set(fail_urls)
        self.delay = delay
        self.by_domain: dict[str, set[int]] = {}
        self.lock = threading.Lock()

    def available(self):
        return True

    def fetch(self, url, *, identity: Identity | None = None, timeout=30.0,
              headers=None):
        from ratchet.memory import domain_of
        with self.lock:
            self.by_domain.setdefault(domain_of(url), set()).add(
                threading.get_ident())
        if self.delay:
            time.sleep(self.delay)
        if url in self.fail_urls:
            raise RuntimeError("fetcher exploded")
        return RawResponse(url=url, status=200, body=REAL, headers={},
                           elapsed_ms=1)


def make_pool(tmp_path, fetcher, workers=4):
    return FetchPool(
        workers=workers,
        memory=tmp_path / "m.db",
        cache=False,
        ladder_kwargs=dict(
            fetchers={r.name: fetcher for r in tiers.RUNGS},
            min_interval=0, respect_backoff=False, obey_robots=False,
        ),
    )


def test_every_url_comes_back(tmp_path):
    urls = [f"https://d{i}.example/p" for i in range(20)]
    f = ThreadRecordingFetcher()
    with make_pool(tmp_path, f) as pool:
        out = pool.fetch_all(urls)
    assert len(out) == len(urls)
    assert all(o.ok for o in out)
    assert pool.stats.ok == 20


def test_ordered_results_match_input_order(tmp_path):
    urls = [f"https://d{i}.example/p" for i in range(12)]
    with make_pool(tmp_path, ThreadRecordingFetcher()) as pool:
        out = pool.fetch_all(urls)
    assert [o.url for o in out] == urls


def test_one_domain_is_never_touched_by_two_workers(tmp_path):
    """The guarantee that lets pacing work without a single lock."""
    urls = [f"https://d{i}.example/{p}" for i in range(8) for p in range(5)]
    f = ThreadRecordingFetcher(delay=0.001)
    with make_pool(tmp_path, f, workers=8) as pool:
        pool.fetch_all(urls)
    for domain, threads in f.by_domain.items():
        assert len(threads) == 1, f"{domain} was crawled by {len(threads)} workers"


def test_a_thrown_exception_does_not_kill_the_run(tmp_path):
    urls = [f"https://d{i}.example/p" for i in range(10)]
    f = ThreadRecordingFetcher(fail_urls={urls[3], urls[7]})
    with make_pool(tmp_path, f) as pool:
        out = pool.fetch_all(urls)
    assert len(out) == 10
    assert sum(1 for o in out if o.ok) == 8
    failed = [o for o in out if not o.ok]
    assert all(o.error is not None for o in failed)


def test_an_empty_input_is_not_an_error(tmp_path):
    with make_pool(tmp_path, ThreadRecordingFetcher()) as pool:
        assert pool.fetch_all([]) == []


def test_stats_accumulate_cost_across_workers(tmp_path):
    urls = [f"https://d{i}.example/p" for i in range(6)]
    with make_pool(tmp_path, ThreadRecordingFetcher()) as pool:
        pool.fetch_all(urls)
        assert pool.stats.urls == 6
        assert pool.stats.cost_units == pytest.approx(6 * tiers.get("plain").cost)
        assert pool.stats.spend_usd == pytest.approx(6 * tiers.get("plain").price_usd)


def test_memory_is_shared_between_workers(tmp_path):
    """Separate connections, one file -- what makes the shards add up to one brain."""
    from ratchet import Memory

    urls = [f"https://d{i}.example/p" for i in range(10)]
    with make_pool(tmp_path, ThreadRecordingFetcher(), workers=5) as pool:
        pool.fetch_all(urls)
    mem = Memory(tmp_path / "m.db")
    try:
        assert mem.stats()["fetches"] == 10
    finally:
        mem.close()


def test_a_cold_database_survives_every_worker_opening_it_at_once(tmp_path):
    """The first run against a new memory file is the dangerous one.

    Switching journal mode takes an exclusive lock that SQLite refuses
    immediately rather than waiting on the busy handler, so N workers opening
    one fresh file used to lose all but one bucket to "database is locked".
    Every other test reuses a database and would never see it.

    The race is timing-dependent -- the unfixed code loses URLs on roughly two
    runs in five -- so this repeats. Eight trials puts the odds of an unfixed
    build slipping through under one in a hundred.
    """
    from ratchet import Memory
    from ratchet.cache import Cache

    for trial in range(8):
        errors = []
        ready = threading.Barrier(8)
        db = tmp_path / f"cold{trial}.db"
        cachedb = tmp_path / f"cold{trial}-cache.db"

        def open_both():
            try:
                ready.wait(timeout=10)   # collide on purpose
                m = Memory(db)
                c = Cache(cachedb)
                m.close()
                c.close()
            except Exception as exc:  # noqa: BLE001 -- the test is the assertion
                errors.append(exc)

        threads = [threading.Thread(target=open_both) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert not errors, f"trial {trial}: {len(errors)} of 8 failed: {errors[0]!r}"


def test_a_cold_pool_loses_no_urls(tmp_path):
    """End to end: a fresh memory file per trial, eight workers racing on it."""
    urls = [f"https://d{i}.example/p" for i in range(24)]
    for trial in range(8):
        run = tmp_path / f"run{trial}"
        run.mkdir()
        with make_pool(run, ThreadRecordingFetcher(), workers=8) as pool:
            out = pool.fetch_all(urls)
        bad = [o for o in out if not o.ok]
        assert not bad, f"trial {trial}: {len(bad)} lost, first: {bad[0].error!r}"


def test_callbacks_fire_as_results_land(tmp_path):
    seen = []
    urls = [f"https://d{i}.example/p" for i in range(8)]
    with make_pool(tmp_path, ThreadRecordingFetcher()) as pool:
        list(pool.run(urls, on_result=seen.append))
    assert len(seen) == 8


def test_workers_release_their_own_database_connections(tmp_path):
    """sqlite3 will only accept a close from the thread that opened it.

    FetchPool.close() runs in the main thread inside a bare except, so before
    this was fixed every worker's connection leaked in silence -- and on
    Windows the held handle also blocks deleting the file. Deleting it is
    therefore the assertion.
    """
    urls = [f"https://d{i}.example/p" for i in range(12)]
    db = tmp_path / "m.db"
    with make_pool(tmp_path, ThreadRecordingFetcher(), workers=4) as pool:
        pool.fetch_all(urls)
        assert pool._ladders == [], "each worker closes its own Ladder"

    db.unlink()          # raises PermissionError on Windows if a handle is open
    assert not db.exists()


def test_a_pool_can_be_run_twice(tmp_path):
    """Closing per run must not leave the pool unusable."""
    f = ThreadRecordingFetcher()
    with make_pool(tmp_path, f, workers=3) as pool:
        first = pool.fetch_all([f"https://d{i}.example/p" for i in range(6)])
        second = pool.fetch_all([f"https://e{i}.example/p" for i in range(6)])
    assert all(o.ok for o in first + second)
    assert pool.stats.urls == 12
