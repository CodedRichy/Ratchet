"""Our machine breaking must never be recorded as the site refusing us.

This is the worst shape a bug can take in ratchet. A local fault gets read as a
domain failure; two of them cap the domain; the cap is persistent, survives the
process, and is *exportable in a shared map*. That is our defect written into
somebody else's file and then handed to strangers.

The bug that motivated the module was real and measured. `DEFAULT_FETCHERS`
held one browser fetcher shared by every Ladder, Playwright's sync API refuses
to be driven from another thread, and under `FetchPool` every worker but one got

    greenlet.error: cannot switch to a different thread

which classify read as a transport failure and memory wrote down as a loss.
"""

import threading

import pytest

from ratchet import Memory, tiers
from ratchet.classify import Action, Outcome, classify
from ratchet.fetchers import DEFAULT_FETCHERS, RawResponse, build_fetchers
from ratchet.ladder import Ladder

GREENLET = ("Cannot switch to a different thread\n\tCurrent: <greenlet.greenlet "
            "object at 0x1 (otid=0x2) current active started main>")
REAL = "<html><body><article>" + ("Real content here. " * 40) + "</article></body></html>"


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


# -- classify --------------------------------------------------------------

def test_a_thread_error_is_our_fault_not_the_sites():
    v = classify(status=None, body=None, headers={}, error=GREENLET,
                 rung="chrome", url="https://a.example/p")
    assert v.outcome is Outcome.LOCAL_FAULT
    assert v.action is Action.SKIP_RUNG


@pytest.mark.parametrize("text", [
    "Executable doesn't exist at C:\\...\\chrome.exe",
    "No module named 'camoufox'",
    "Event loop is closed",
    "Target page, context or browser has been closed",
])
def test_the_other_local_faults(text):
    assert classify(status=None, body=None, headers={}, error=text,
                    rung="chrome", url="https://a.example/p").outcome is Outcome.LOCAL_FAULT


@pytest.mark.parametrize("text,outcome", [
    ("Connection refused", Outcome.NETWORK),
    ("Read timed out", Outcome.NETWORK),
    ("SSLError: certificate verify failed", Outcome.TLS_BLOCKED),
])
def test_a_real_transport_failure_is_still_the_sites(text, outcome):
    """The opposite error costs more: mistaking a block for a local fault means
    never learning the domain is hard, and paying the whole ladder forever."""
    v = classify(status=None, body=None, headers={}, error=text,
                 rung="plain", url="https://a.example/p")
    assert v.outcome is outcome
    assert v.action is not Action.SKIP_RUNG


# -- the ladder ------------------------------------------------------------

class Broken:
    """A rung that fails the way a cross-thread Playwright fails."""

    def __init__(self, name):
        self.name = name
        self.calls = 0

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        self.calls += 1
        return RawResponse(url=url, error=RuntimeError(GREENLET), elapsed_ms=1)


class Working:
    def __init__(self, name):
        self.name = name
        self.calls = 0

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        self.calls += 1
        return RawResponse(url=url, status=200, body=REAL, headers={}, elapsed_ms=1)


def build(mem, broken_names, **kw):
    fetchers = {}
    for r in tiers.ordered():
        fetchers[r.name] = (Broken(r.name) if r.name in broken_names
                            else Working(r.name))
    return Ladder(memory=mem, fetchers=fetchers, min_interval=0,
                  respect_backoff=False, obey_robots=False, cache=False, **kw), fetchers


def test_a_local_fault_climbs_past_the_broken_rung(mem):
    lad, fetchers = build(mem, {"plain", "impersonate"})
    r = lad.fetch("https://a.example/p")
    assert r.status == 200 and r.rung == "chrome"


def test_a_broken_rung_is_tried_once_not_max_per_rung_times(mem):
    """Retrying a rung that is broken on this machine cannot ever help."""
    lad, fetchers = build(mem, {"plain"})
    lad.fetch("https://a.example/p")
    assert fetchers["plain"].calls == 1


def test_a_broken_rung_stays_skipped_for_later_urls(mem):
    lad, fetchers = build(mem, {"plain"})
    lad.fetch("https://a.example/1")
    lad.fetch("https://b.example/2")
    assert fetchers["plain"].calls == 1, "the second URL re-tried a rung known broken"


def test_a_local_fault_teaches_memory_nothing_about_the_domain(mem):
    """The whole point. A domain must not take a step towards a cap because
    our browser would not start."""
    lad, _ = build(mem, {"plain", "impersonate"})
    lad.fetch("https://a.example/p")
    rows = [r for r in mem.recent(50) if "a.example" in str(dict(r))] \
        if hasattr(mem, "recent") else []
    stats = mem.stats("a.example")
    assert stats.get("ladder_losses", 0) == 0
    for row in rows:
        assert "local_fault" not in str(dict(row)).lower()


def test_a_ladder_lost_entirely_to_local_faults_is_not_a_domain_loss(mem):
    """Every rung broken: the site was never contacted at all, so two runs of
    this must not cap it."""
    from ratchet.ladder import LadderError

    lad, _ = build(mem, {r.name for r in tiers.ordered()})
    for i in range(3):
        with pytest.raises(LadderError):
            lad.fetch(f"https://a.example/{i}")
    assert mem.stats("a.example").get("ladder_losses", 0) == 0
    assert "a.example" not in dict(mem.capped_domains())


# -- the cause -------------------------------------------------------------

def test_two_ladders_never_share_a_fetcher_instance(mem, tmp_path):
    """Browser fetchers hold a live Playwright that belongs to one thread."""
    other = Memory(tmp_path / "n.db")
    try:
        a = Ladder(memory=mem, obey_robots=False, cache=False)
        b = Ladder(memory=other, obey_robots=False, cache=False)
        for name in ("plain", "chrome", "stealth"):
            assert a.fetchers[name] is not b.fetchers[name], name
            assert a.fetchers[name] is not DEFAULT_FETCHERS[name], name
    finally:
        other.close()


def test_closing_one_ladder_cannot_disturb_another(mem, tmp_path):
    """close() stops browsers. Shared instances meant one Ladder's exit made
    every other Ladder pay a cold start -- or fail outright."""
    other = Memory(tmp_path / "n.db")
    try:
        a = Ladder(memory=mem, obey_robots=False, cache=False)
        b = Ladder(memory=other, obey_robots=False, cache=False)
        touched = []
        b.fetchers["chrome"].close = lambda: touched.append("chrome")
        a.close()
        assert touched == []
    finally:
        other.close()


def test_build_fetchers_returns_new_objects_every_call():
    one, two = build_fetchers(), build_fetchers()
    assert all(one[k] is not two[k] for k in one)


def test_pool_workers_get_their_own_browser_fetcher(tmp_path):
    """The measured failure: shared Playwright, one winning thread."""
    from ratchet.pool import FetchPool

    seen: list[int] = []
    lock = threading.Lock()

    with FetchPool(workers=3, memory=tmp_path / "m.db", cache=False,
                   ladder_kwargs=dict(obey_robots=False)) as p:
        def grab():
            lad = p._build()
            with lock:
                seen.append(id(lad.fetchers["chrome"]))
        threads = [threading.Thread(target=grab) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    assert len(set(seen)) == 3, "workers shared a browser fetcher across threads"


# -- connection reuse ------------------------------------------------------

def test_the_plain_rung_keeps_one_client_per_proxy():
    """Rung 1 used to build and destroy a client per request while sending
    `Connection: keep-alive`. Measured cost of that: ~390-820ms per page."""
    from ratchet.fetchers import PlainFetcher

    f = PlainFetcher()
    a = f._client(None, 30.0)
    b = f._client(None, 30.0)
    c = f._client("http://proxy.example:8080", 30.0)
    try:
        assert a is b, "a second fetch through the same proxy reconnected"
        assert c is not a, "two proxies must not share one connection pool"
    finally:
        f.close()


def test_closing_the_plain_rung_releases_its_clients():
    from ratchet.fetchers import PlainFetcher

    f = PlainFetcher()
    client = f._client(None, 30.0)
    f.close()
    assert client.is_closed
    assert f._clients == {}


def test_a_reopened_client_replaces_a_closed_one():
    """close() then fetch() must work, not hand back a dead client."""
    from ratchet.fetchers import PlainFetcher

    f = PlainFetcher()
    first = f._client(None, 30.0)
    f.close()
    second = f._client(None, 30.0)
    try:
        assert second is not first and not second.is_closed
    finally:
        f.close()


def test_connection_header_is_dropped_before_httpx_sees_it():
    """Illegal over HTTP/2, and httpx owns connection lifetime regardless."""
    from ratchet.fetchers import PlainFetcher, _base_headers

    assert "Connection" in _base_headers(None, None), "test is watching the wrong thing"

    f = PlainFetcher()
    seen = {}

    class FakeClient:
        is_closed = False

        def get(self, url, headers=None, timeout=None):
            seen.update(headers or {})
            raise RuntimeError("stop here; the headers are what matter")

        def close(self):
            pass

    f._clients[(None, True)] = FakeClient()
    f._client = lambda proxy, timeout: f._clients[(None, True)]
    f.fetch("https://a.example/p")
    assert "Connection" not in seen
    assert "User-Agent" in seen, "the rest of the browser shape must survive"
