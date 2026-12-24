import pytest

from ratchet import Memory, RobotsCache, tiers
from ratchet.fetchers import RawResponse
from ratchet.ladder import Ladder, RobotsDenied

ALLOW_ALL = "User-agent: *\nDisallow:\n"
DENY_ALL = "User-agent: *\nDisallow: /\n"
PARTIAL = "User-agent: *\nDisallow: /private/\nCrawl-delay: 7\n"

REAL = "<html><body><article>" + ("Content here. " * 40) + "</article></body></html>"


class FakeRobotsFetcher:
    """Serves a scripted robots.txt, then real pages."""

    name = "plain"

    def __init__(self, robots_body=ALLOW_ALL, robots_status=200, robots_error=None):
        self.robots_body = robots_body
        self.robots_status = robots_status
        self.robots_error = robots_error
        self.page_calls = []

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        if url.endswith("/robots.txt"):
            return RawResponse(
                url=url,
                status=None if self.robots_error else self.robots_status,
                body=None if self.robots_error else self.robots_body,
                error=self.robots_error,
            )
        self.page_calls.append(url)
        return RawResponse(url=url, status=200, body=REAL)


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "r.db")
    yield m
    m.close()


def make(mem, fetcher, **kw):
    fetchers = {r.name: fetcher for r in tiers.RUNGS}
    kw.setdefault("min_interval", 0)
    kw.setdefault("respect_backoff", False)
    return Ladder(memory=mem, fetchers=fetchers, **kw)


# -- the cache -------------------------------------------------------------

def test_allow_all_permits_fetch():
    cache = RobotsCache(FakeRobotsFetcher(ALLOW_ALL))
    assert cache.check("https://x.example/page").allowed


def test_disallow_all_blocks_fetch():
    cache = RobotsCache(FakeRobotsFetcher(DENY_ALL))
    assert not cache.check("https://x.example/page").allowed


def test_partial_disallow_is_path_specific():
    cache = RobotsCache(FakeRobotsFetcher(PARTIAL))
    assert cache.check("https://x.example/public/a").allowed
    assert not cache.check("https://x.example/private/a").allowed


def test_missing_robots_means_unrestricted():
    cache = RobotsCache(FakeRobotsFetcher("", robots_status=404))
    assert cache.check("https://x.example/page").allowed


def test_server_error_is_treated_as_disallow():
    """RFC 9309. A site whose robots.txt is down has not granted permission."""
    cache = RobotsCache(FakeRobotsFetcher("", robots_status=503))
    assert not cache.check("https://x.example/page").allowed


def test_unreachable_robots_is_treated_as_disallow():
    cache = RobotsCache(FakeRobotsFetcher(robots_error=TimeoutError("timed out")))
    assert not cache.check("https://x.example/page").allowed


def test_crawl_delay_is_surfaced():
    cache = RobotsCache(FakeRobotsFetcher(PARTIAL))
    assert cache.check("https://x.example/public/a").crawl_delay == 7.0


def test_robots_is_fetched_once_per_origin():
    f = FakeRobotsFetcher(ALLOW_ALL)
    cache = RobotsCache(f)
    calls = []
    original = f.fetch

    def counting(url, **kw):
        if url.endswith("/robots.txt"):
            calls.append(url)
        return original(url, **kw)

    f.fetch = counting
    for i in range(5):
        cache.check(f"https://x.example/page/{i}")
    assert len(calls) == 1


# -- ladder integration ----------------------------------------------------

def test_ladder_refuses_disallowed_url(mem):
    f = FakeRobotsFetcher(DENY_ALL)
    lad = make(mem, f, obey_robots=True)
    with pytest.raises(RobotsDenied):
        lad.fetch("https://x.example/page")
    assert f.page_calls == [], "must not fetch the page at all"


def test_robots_denied_is_not_a_ladder_error(mem):
    """It must never look like a fetch failure that a higher rung could fix."""
    from ratchet.ladder import LadderError

    lad = make(mem, FakeRobotsFetcher(DENY_ALL), obey_robots=True)
    with pytest.raises(RobotsDenied):
        try:
            lad.fetch("https://x.example/page")
        except LadderError:  # pragma: no cover
            pytest.fail("robots denial must not be a LadderError")


def test_ladder_proceeds_when_allowed(mem):
    f = FakeRobotsFetcher(ALLOW_ALL)
    lad = make(mem, f, obey_robots=True)
    r = lad.fetch("https://x.example/page")
    assert r.status == 200
    assert f.page_calls == ["https://x.example/page"]


def test_crawl_delay_raises_the_pacing_floor(mem):
    f = FakeRobotsFetcher(PARTIAL)
    lad = make(mem, f, obey_robots=True, min_interval=0.0)
    lad.fetch("https://x.example/public/a")
    assert lad._crawl_delay["x.example"] == 7.0


def test_obey_robots_false_skips_the_check(mem):
    f = FakeRobotsFetcher(DENY_ALL)
    lad = make(mem, f, obey_robots=False)
    r = lad.fetch("https://x.example/page")
    assert r.status == 200
