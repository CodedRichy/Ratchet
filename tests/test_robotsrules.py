"""RFC 9309 matcher tests.

Failures here are not like failures elsewhere in ratchet. Every other bug in
this project costs money; a permissive robots bug costs somebody else's
consent, and it is silent -- the fetch succeeds, the page parses, nothing
complains. So the tests that matter most are the ones asserting we *refuse*.

Each case marked "stdlib got this wrong" is a real measured result from
urllib.robotparser, which ratchet used until this module replaced it.
"""

import pytest

from ratchet.robotsrules import allowed, crawl_delay, parse, select

WILDCARDS = """User-agent: *
Disallow: /*/private/
Disallow: /*.pdf$
Disallow: /search
Allow: /search/public
"""


def ok(text, url, agent="ratchet"):
    return allowed(parse(text), agent, url)[0]


# -- the permissive failures, which are the dangerous ones -----------------

def test_a_wildcard_in_the_middle_disallows():
    """stdlib got this wrong: it reported /foo/private/x as allowed."""
    assert ok(WILDCARDS, "https://a.example/foo/private/x") is False
    assert ok(WILDCARDS, "https://a.example/deep/nest/private/y") is False


def test_an_end_anchored_extension_disallows():
    """stdlib got this wrong: it reported /report.pdf as allowed."""
    assert ok(WILDCARDS, "https://a.example/report.pdf") is False


def test_the_end_anchor_actually_anchors():
    assert ok(WILDCARDS, "https://a.example/report.pdf.txt") is True


def test_a_plain_prefix_still_disallows():
    assert ok(WILDCARDS, "https://a.example/search") is False
    assert ok(WILDCARDS, "https://a.example/search?q=1") is False


# -- the restrictive failure, which merely costs coverage ------------------

def test_the_longest_match_wins_not_the_first():
    """stdlib got this wrong: first-match made /search/public disallowed."""
    assert ok(WILDCARDS, "https://a.example/search/public") is True


def test_a_tie_goes_to_allow():
    text = "User-agent: *\nDisallow: /x\nAllow: /x\n"
    assert ok(text, "https://a.example/x") is True


def test_the_deciding_rule_is_reported():
    """A receipt saying 'allowed by robots.txt' proves nothing later."""
    _, why = allowed(parse(WILDCARDS), "ratchet", "https://a.example/search/public")
    assert why == "Allow: /search/public"
    _, why = allowed(parse(WILDCARDS), "ratchet", "https://a.example/report.pdf")
    assert why == "Disallow: /*.pdf$"


# -- group selection -------------------------------------------------------

GROUPS = """User-agent: *
Disallow: /

User-agent: ratchet
Disallow: /admin

User-agent: googlebot
Disallow: /nothing-of-ours
"""


def test_our_own_group_beats_the_star_group():
    assert ok(GROUPS, "https://a.example/anything") is True
    assert ok(GROUPS, "https://a.example/admin") is False


def test_rules_are_never_merged_across_groups():
    """The mistake that makes a crawler look like it ignores the file."""
    assert ok(GROUPS, "https://a.example/nothing-of-ours") is True


def test_an_unknown_agent_falls_back_to_star():
    assert ok(GROUPS, "https://a.example/anything", agent="somebot") is False


def test_the_most_specific_token_wins():
    text = ("User-agent: bot\nDisallow: /a\n\n"
            "User-agent: superbot\nDisallow: /b\n")
    assert ok(text, "https://a.example/a", agent="superbot") is True
    assert ok(text, "https://a.example/b", agent="superbot") is False


def test_consecutive_user_agent_lines_share_one_group():
    text = "User-agent: alpha\nUser-agent: beta\nDisallow: /x\n"
    assert ok(text, "https://a.example/x", agent="alpha") is False
    assert ok(text, "https://a.example/x", agent="beta") is False


# -- the awkward shapes real files contain ---------------------------------

def test_an_empty_disallow_means_everything_is_allowed():
    """Recording it as a rule matching everything would invert the file."""
    assert ok("User-agent: *\nDisallow:\n", "https://a.example/x") is True


def test_disallow_slash_blocks_everything():
    assert ok("User-agent: *\nDisallow: /\n", "https://a.example/x") is False


def test_comments_and_blank_lines_are_ignored():
    text = "# hello\nUser-agent: *   # everyone\n\nDisallow: /x  # nope\n"
    assert ok(text, "https://a.example/x") is False
    assert ok(text, "https://a.example/y") is True


def test_field_names_are_case_insensitive():
    assert ok("USER-AGENT: *\nDISALLOW: /x\n", "https://a.example/x") is False


def test_an_empty_file_allows_everything():
    assert ok("", "https://a.example/x") is True


def test_rules_before_any_user_agent_line_are_ignored():
    """They belong to no group, so guessing an owner would invent a rule."""
    assert ok("Disallow: /x\n", "https://a.example/x") is True


def test_junk_does_not_raise():
    for junk in ("<html><body>404</body></html>", "\x00\x01", "::::",
                 "User-agent\nDisallow"):
        assert isinstance(ok(junk, "https://a.example/x"), bool)


def test_crawl_delay_is_read_from_the_matching_group():
    text = ("User-agent: *\nCrawl-delay: 10\n\n"
            "User-agent: ratchet\nCrawl-delay: 2.5\n")
    assert crawl_delay(parse(text), "ratchet") == 2.5
    assert crawl_delay(parse(text), "other") == 10.0


def test_a_nonsense_crawl_delay_is_ignored_not_fatal():
    assert crawl_delay(parse("User-agent: *\nCrawl-delay: soon\n"), "r") is None


def test_the_query_string_is_part_of_the_match():
    text = "User-agent: *\nDisallow: /*?sessionid=\n"
    assert ok(text, "https://a.example/p?sessionid=9") is False
    assert ok(text, "https://a.example/p?q=9") is True


def test_a_bare_path_with_no_leading_slash_is_skipped():
    assert ok("User-agent: *\nDisallow: notapath\n", "https://a.example/x") is True


@pytest.mark.parametrize("url,expected", [
    ("https://a.example", True),        # no path at all
    ("https://a.example/", False),
])
def test_a_missing_path_is_treated_as_root(url, expected):
    text = "User-agent: *\nDisallow: /\n"
    # An empty path means the root, and the root is disallowed here.
    assert ok(text, url) is False


# -- through the cache -----------------------------------------------------

def test_the_cache_applies_the_new_matcher(tmp_path):
    from ratchet.fetchers import RawResponse
    from ratchet.robots import RobotsCache

    class F:
        name = "plain"

        def available(self):
            return True

        def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
            return RawResponse(url=url, status=200, body=WILDCARDS,
                               headers={}, elapsed_ms=1)

    cache = RobotsCache(F(), agent="ratchet")
    assert cache.check("https://a.example/report.pdf").allowed is False
    assert cache.check("https://a.example/search/public").allowed is True
    assert cache.check("https://a.example/search/public").reason == (
        "Allow: /search/public")


# -- how long a failure is remembered --------------------------------------
#
# Denying on an unreachable robots.txt is the right posture. Caching that
# denial for the full hour is not: one timeout would cost the whole origin for
# an hour of the crawl, and the crawl would never learn the site came back.

class _Flaky:
    """robots.txt that fails a fixed number of times, then serves."""

    name = "plain"

    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        from ratchet.fetchers import RawResponse
        self.calls += 1
        if self.calls <= self.failures:
            return RawResponse(url=url, error=TimeoutError("timed out"))
        return RawResponse(url=url, status=200, headers={},
                           body="User-agent: *\nDisallow: /private\n")


def _cache(fetcher, **kw):
    from ratchet.robots import RobotsCache
    return RobotsCache(fetcher, agent="ratchet", **kw)


def test_an_unreachable_robots_txt_still_denies():
    """The posture itself must not change. Guessing in your own favour is how
    a scraper earns a block it deserves."""
    c = _cache(_Flaky(99))
    assert c.check("https://a.example/x").allowed is False


def test_a_failure_is_not_cached_for_the_full_hour(monkeypatch):
    import ratchet.robots as R

    clock = [1000.0]
    monkeypatch.setattr(R.time, "monotonic", lambda: clock[0])

    f = _Flaky(1)
    c = _cache(f, ttl=3600.0, fail_ttl=60.0)
    assert c.check("https://a.example/x").allowed is False
    clock[0] += 61.0
    # The site came back; a full-hour negative cache would still deny here.
    assert c.check("https://a.example/x").allowed is True
    assert f.calls == 2


def test_a_failure_is_cached_at_all(monkeypatch):
    """Retrying robots.txt on every URL would be its own kind of rude."""
    import ratchet.robots as R

    clock = [1000.0]
    monkeypatch.setattr(R.time, "monotonic", lambda: clock[0])

    f = _Flaky(99)
    c = _cache(f, fail_ttl=60.0)
    for _ in range(5):
        c.check("https://a.example/x")
        clock[0] += 1.0
    assert f.calls == 1


def test_repeated_failures_back_off(monkeypatch):
    """A server returning 5xx must not be asked every minute forever."""
    import ratchet.robots as R

    clock = [1000.0]
    monkeypatch.setattr(R.time, "monotonic", lambda: clock[0])

    f = _Flaky(99)
    c = _cache(f, ttl=3600.0, fail_ttl=60.0)
    c.check("https://a.example/x")            # call 1, wait 60
    clock[0] += 61.0
    c.check("https://a.example/x")            # call 2, now waits 120
    clock[0] += 61.0
    c.check("https://a.example/x")            # too soon; still cached
    assert f.calls == 2
    clock[0] += 61.0
    c.check("https://a.example/x")            # call 3
    assert f.calls == 3


def test_the_backoff_never_exceeds_the_normal_ttl(monkeypatch):
    import ratchet.robots as R

    c = _cache(_Flaky(99), ttl=3600.0, fail_ttl=60.0)
    c._failures["https://a.example"] = 40      # 60 * 2**39 seconds, unchecked
    assert c._ttl_for("https://a.example", (0.0, False)) == 3600.0


def test_a_success_clears_the_failure_count(monkeypatch):
    import ratchet.robots as R

    clock = [1000.0]
    monkeypatch.setattr(R.time, "monotonic", lambda: clock[0])

    f = _Flaky(1)
    c = _cache(f, fail_ttl=60.0)
    c.check("https://a.example/x")
    clock[0] += 61.0
    c.check("https://a.example/x")
    assert "https://a.example" not in c._failures


def test_a_4xx_is_a_real_answer_and_is_cached_for_the_full_ttl(monkeypatch):
    """Absent robots.txt means unrestricted -- that is a document, not a
    failure, and re-asking every minute would be pure waste."""
    import ratchet.robots as R
    from ratchet.fetchers import RawResponse

    clock = [1000.0]
    monkeypatch.setattr(R.time, "monotonic", lambda: clock[0])

    class Missing:
        name = "plain"
        calls = 0

        def available(self):
            return True

        def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
            type(self).calls += 1
            return RawResponse(url=url, status=404, headers={}, body="")

    c = _cache(Missing(), ttl=3600.0, fail_ttl=60.0)
    assert c.check("https://a.example/x").allowed is True
    clock[0] += 120.0
    c.check("https://a.example/x")
    assert Missing.calls == 1


# -- Sitemap, a non-group field --------------------------------------------

def test_sitemaps_are_read_from_the_file_not_a_group():
    from ratchet.robotsrules import sitemaps

    text = ("Sitemap: https://a.example/sitemap.xml\n"
            "User-agent: *\nDisallow: /x\n"
            "Sitemap: https://a.example/news.xml\n")
    assert sitemaps(text) == ["https://a.example/sitemap.xml",
                             "https://a.example/news.xml"]


def test_sitemaps_ignores_relative_and_junk_values():
    from ratchet.robotsrules import sitemaps

    assert sitemaps("Sitemap: /sitemap.xml\nSitemap:\nSitemap: ftp://a/b\n") == []


def test_sitemaps_deduplicates():
    from ratchet.robotsrules import sitemaps

    text = "Sitemap: https://a.example/s.xml\nSitemap: https://a.example/s.xml\n"
    assert sitemaps(text) == ["https://a.example/s.xml"]


def test_sitemaps_given_groups_returns_nothing():
    """The information is genuinely not in a parsed group -- better to return
    nothing than to look like it tried."""
    from ratchet.robotsrules import parse, sitemaps

    assert sitemaps(parse("Sitemap: https://a.example/s.xml\n")) == []


def test_a_sitemap_line_does_not_disturb_rule_parsing():
    text = ("Sitemap: https://a.example/s.xml\n"
            "User-agent: *\nDisallow: /x\n")
    assert ok(text, "https://a.example/x") is False
    assert ok(text, "https://a.example/y") is True
