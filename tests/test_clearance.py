"""Clearance-cookie tests.

The expensive event in scraping is passing a challenge. Doing it once and
keeping the receipt is the only optimisation here that makes the cheap rungs
*more likely to succeed* rather than merely cheaper -- so the failure modes
matter: a jar replayed under the wrong fingerprint, or a dead jar re-sent
forever, both leave you worse off than not having one.
"""

import pytest

from ratchet import Memory, tiers
from ratchet.clearance import (
    cookie_header,
    from_browser_cookies,
    is_clearance,
    merge,
    parse_set_cookie,
)
from ratchet.fetchers import Identity, RawResponse
from ratchet.ladder import Ladder

REAL = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"
CF = "<html><head><title>Just a moment...</title></head><body>__cf_chl</body></html>"


# -- recognising what is worth keeping -------------------------------------

def test_vendor_clearance_cookies_are_recognised():
    for name in ("cf_clearance", "datadome", "_abck", "reese84", "incap_ses_123"):
        assert is_clearance(name)


def test_ordinary_cookies_are_ignored():
    """A general jar would hoard analytics IDs: useless, and a privacy problem."""
    for name in ("_ga", "session_id", "csrftoken", "PHPSESSID"):
        assert not is_clearance(name)


def test_set_cookie_is_parsed():
    jar = parse_set_cookie({"Set-Cookie": "cf_clearance=abc123; Path=/; Secure"})
    assert jar == {"cf_clearance": "abc123"}


def test_an_expires_date_comma_does_not_split_the_header():
    """Flattened Set-Cookie headers are comma-joined, and dates contain commas."""
    header = ("cf_clearance=abc; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Path=/, "
              "datadome=xyz; Path=/")
    assert parse_set_cookie({"set-cookie": header}) == {
        "cf_clearance": "abc", "datadome": "xyz"}


def test_missing_set_cookie_is_empty_not_an_error():
    assert parse_set_cookie({"content-type": "text/html"}) == {}


def test_browser_jars_are_read():
    """cf_clearance is set by the challenge script, so headers never see it."""
    jar = from_browser_cookies([
        {"name": "cf_clearance", "value": "won"},
        {"name": "_ga", "value": "noise"},
    ])
    assert jar == {"cf_clearance": "won"}


def test_merge_never_blanks_an_existing_cookie():
    assert merge({"cf_clearance": "old"}, {"cf_clearance": ""}) == {"cf_clearance": "old"}
    assert merge({"cf_clearance": "old"}, {"cf_clearance": "new"}) == {"cf_clearance": "new"}


def test_cookie_header_format():
    assert cookie_header({"a": "1", "b": "2"}) == "a=1; b=2"


# -- persistence -----------------------------------------------------------

@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


def test_a_jar_survives_with_the_user_agent_that_earned_it(mem):
    mem.save_cookies("https://cf.example/a", {"cf_clearance": "abc"},
                     user_agent="UA/1.0", rung="chrome")
    jar, ua = mem.cookies("https://cf.example/other")
    assert jar == {"cf_clearance": "abc"}
    assert ua == "UA/1.0", "replaying under a different UA reads as a stolen session"


def test_an_expired_jar_is_not_returned(mem):
    mem.save_cookies("https://cf.example/a", {"cf_clearance": "abc"}, ttl=-1)
    assert mem.cookies("https://cf.example/a") == ({}, None)


def test_an_empty_jar_is_not_stored(mem):
    mem.save_cookies("https://cf.example/a", {})
    assert mem.cookies("https://cf.example/a") == ({}, None)


# -- the ladder ------------------------------------------------------------

class ScriptedFetcher:
    """Blocks unless the right clearance cookie is presented."""

    def __init__(self, name, *, needs_cookie=None, sets_cookie=None,
                 browser_cookie=None, status_blocked=403):
        self.name = name
        self.needs_cookie = needs_cookie
        self.sets_cookie = sets_cookie
        self.browser_cookie = browser_cookie
        self.status_blocked = status_blocked
        self.seen_headers = []

    def available(self):
        return True

    def fetch(self, url, *, identity: Identity | None = None, timeout=30.0,
              headers=None):
        headers = dict(headers or {})
        self.seen_headers.append(headers)
        if self.needs_cookie and self.needs_cookie not in headers.get("Cookie", ""):
            return RawResponse(url=url, status=self.status_blocked, body=CF,
                               headers={}, elapsed_ms=5)
        return RawResponse(
            url=url, status=200, body=REAL,
            headers={"Set-Cookie": self.sets_cookie} if self.sets_cookie else {},
            elapsed_ms=5,
            cookies=[{"name": "cf_clearance", "value": self.browser_cookie}]
            if self.browser_cookie else [],
        )


def test_a_browser_win_makes_the_next_page_cheap_and_successful(mem):
    """The whole point: pay for the challenge once, then ride the cookie."""
    plain = ScriptedFetcher("plain", needs_cookie="cf_clearance=won")
    chrome = ScriptedFetcher("chrome", browser_cookie="won")
    fetchers = {r.name: (plain if r.name == "plain" else chrome)
                for r in tiers.RUNGS}
    lad = Ladder(memory=mem, fetchers=fetchers, cache=False, min_interval=0,
                 respect_backoff=False, obey_robots=False)

    first = lad.fetch("https://cf.example/1")
    assert first.rung == "chrome", "no cookie yet, so it must climb"

    second = lad.fetch("https://cf.example/2")
    assert second.rung == "plain", "the stored clearance should make rung 1 work"
    assert second.cost_units < first.cost_units
    assert "cf_clearance=won" in plain.seen_headers[-1].get("Cookie", "")


def test_the_stored_user_agent_is_replayed_with_the_jar(mem):
    mem.save_cookies("https://cf.example/x", {"cf_clearance": "won"},
                     user_agent="Pinned/9", rung="chrome")
    plain = ScriptedFetcher("plain")
    lad = Ladder(memory=mem, fetchers={r.name: plain for r in tiers.RUNGS},
                 cache=False, min_interval=0, respect_backoff=False,
                 obey_robots=False)
    lad.fetch("https://cf.example/x")
    jar, ua = mem.cookies("https://cf.example/x")
    assert ua == "Pinned/9"


def test_a_dead_jar_is_dropped_rather_than_re_sent_forever(mem):
    """Stale clearance fails silently -- you get the challenge, not an error."""
    mem.save_cookies("https://cf.example/x", {"cf_clearance": "stale"},
                     user_agent="UA/1", rung="chrome")
    blocked = {r.name: ScriptedFetcher(r.name, needs_cookie="never-matches")
               for r in tiers.RUNGS}
    lad = Ladder(memory=mem, fetchers=blocked, cache=False, min_interval=0,
                 respect_backoff=False, obey_robots=False)
    with pytest.raises(Exception):
        lad.fetch("https://cf.example/x")
    assert mem.cookies("https://cf.example/x") == ({}, None)


def test_a_cookie_from_a_challenge_page_is_never_stored(mem):
    """Only a cookie that came with a real page is proof of anything."""
    blocked = {r.name: ScriptedFetcher(r.name, needs_cookie="never",
                                       sets_cookie="cf_clearance=bait")
               for r in tiers.RUNGS}
    lad = Ladder(memory=mem, fetchers=blocked, cache=False, min_interval=0,
                 respect_backoff=False, obey_robots=False)
    with pytest.raises(Exception):
        lad.fetch("https://cf.example/x")
    assert mem.cookies("https://cf.example/x") == ({}, None)
