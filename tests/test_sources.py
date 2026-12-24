"""Rung 0 part two: does the site already publish what we were about to take?

All offline. The HTML below is the shape real sites emit -- autodiscovery
links have been standard for twenty years, which is what makes ignoring them
across the entire scraping ecosystem so odd.
"""

import pytest

from ratchet.fetchers import RawResponse
from ratchet.sources import (
    SourceFinder,
    Sources,
    parse_json_ld,
    parse_link_tags,
    parse_robots_sitemaps,
)

PAGE = """<html><head>
<link rel="alternate" type="application/rss+xml" title="Feed" href="/feed.xml">
<link rel="alternate" type="application/atom+xml" href="https://cdn.example/atom">
<link rel="alternate" type="application/json" href="/wp-json/wp/v2/posts">
<link rel="stylesheet" href="/style.css">
<link rel="icon" href="/favicon.ico">
<script type="application/ld+json">
{"@type": "Product", "name": "Widget", "offers": {"price": "9.99"}}
</script>
</head><body>content</body></html>"""

ROBOTS = """User-agent: *
Disallow: /private

Sitemap: https://a.example/sitemap.xml
sitemap: /sitemap-news.xml
"""


# -- parsing ---------------------------------------------------------------

def test_feeds_and_apis_are_read_from_autodiscovery():
    feeds, apis = parse_link_tags(PAGE, "https://a.example/page")
    assert feeds == ["https://a.example/feed.xml", "https://cdn.example/atom"]
    assert apis == ["https://a.example/wp-json/wp/v2/posts"]


def test_stylesheets_and_icons_are_not_mistaken_for_content():
    feeds, apis = parse_link_tags(PAGE, "https://a.example/page")
    assert not any("style.css" in u or "favicon" in u for u in feeds + apis)


def test_relative_hrefs_are_resolved_against_the_page():
    feeds, _ = parse_link_tags(
        '<link rel="alternate" type="application/rss+xml" href="../feed">',
        "https://a.example/blog/post/1")
    assert feeds == ["https://a.example/blog/feed"]


def test_json_ld_is_extracted():
    blocks = parse_json_ld(PAGE)
    assert blocks == [{"@type": "Product", "name": "Widget",
                       "offers": {"price": "9.99"}}]


def test_a_json_ld_array_is_flattened():
    html = ('<script type="application/ld+json">'
            '[{"@type":"A"},{"@type":"B"}]</script>')
    assert [b["@type"] for b in parse_json_ld(html)] == ["A", "B"]


def test_broken_json_ld_is_skipped_not_raised():
    html = '<script type="application/ld+json">{not json,,}</script>'
    assert parse_json_ld(html) == []


def test_sitemap_lines_are_read_case_insensitively_and_resolved():
    assert parse_robots_sitemaps(ROBOTS, "https://a.example") == [
        "https://a.example/sitemap.xml",
        "https://a.example/sitemap-news.xml",
    ]


def test_robots_with_no_sitemap_line_yields_nothing():
    assert parse_robots_sitemaps("User-agent: *\nDisallow:", "https://a.example") == []


# -- discovery -------------------------------------------------------------

class Recorder:
    """Serves canned bodies and records every URL asked for."""

    def __init__(self, responses: dict[str, tuple[int, str]]):
        self.responses = responses
        self.asked: list[str] = []

    def __call__(self, url, timeout=10.0):
        self.asked.append(url)
        status, body = self.responses.get(url, (404, ""))
        return RawResponse(url=url, status=status, body=body, headers={})


def test_donated_documents_make_discovery_free():
    """Inside the ladder we already hold the page and robots.txt."""
    rec = Recorder({})
    finder = SourceFinder(rec, probe_well_known=False)
    found = finder.find("https://a.example/page", html=PAGE, robots_txt=ROBOTS)
    assert rec.asked == [], "must not re-fetch what it was handed"
    assert found.sitemaps and found.feeds and found.apis and found.structured


def test_the_best_channel_prefers_data_over_urls():
    s = Sources(domain="a.example",
                sitemaps=["https://a.example/sitemap.xml"],
                feeds=["https://a.example/feed.xml"],
                apis=["https://a.example/api"])
    assert s.best == "https://a.example/api"
    assert Sources(domain="x", sitemaps=["s"], feeds=["f"]).best == "f"
    assert Sources(domain="x", sitemaps=["s"]).best == "s"
    assert Sources(domain="x").best is None


def test_a_site_that_publishes_nothing_is_reported_honestly():
    finder = SourceFinder(Recorder({}), probe_well_known=False)
    found = finder.find("https://bare.example/p", html="<html></html>", robots_txt="")
    assert found.any is False
    assert "nothing published" in found.summary()


def test_the_answer_is_cached_per_domain():
    rec = Recorder({"https://a.example/robots.txt": (200, ROBOTS),
                    "https://a.example/p": (200, PAGE)})
    finder = SourceFinder(rec, probe_well_known=False)
    finder.find("https://a.example/p")
    calls = len(rec.asked)
    finder.find("https://a.example/other")
    assert len(rec.asked) == calls, "one discovery per domain, not per URL"


def test_well_known_probing_finds_an_unlisted_sitemap():
    rec = Recorder({
        "https://a.example/robots.txt": (200, "User-agent: *"),
        "https://a.example/p": (200, "<html></html>"),
        "https://a.example/sitemap.xml": (200, '<?xml?><urlset><url/></urlset>'),
    })
    finder = SourceFinder(rec)
    found = finder.find("https://a.example/p")
    assert found.sitemaps == ["https://a.example/sitemap.xml"]


def test_a_404_body_is_never_accepted_as_a_sitemap():
    """A soft-404 that happens to contain the marker must not count."""
    rec = Recorder({
        "https://a.example/robots.txt": (200, "User-agent: *"),
        "https://a.example/p": (200, "<html></html>"),
        "https://a.example/sitemap.xml": (404, "<sitemapindex>not really</sitemapindex>"),
    })
    finder = SourceFinder(rec)
    assert finder.find("https://a.example/p").sitemaps == []


def test_openapi_probing_requires_a_real_document():
    rec = Recorder({
        "https://a.example/robots.txt": (200, ""),
        "https://a.example/p": (200, "<html></html>"),
        "https://a.example/openapi.json": (200, '{"openapi":"3.0.0","paths":{}}'),
    })
    finder = SourceFinder(rec)
    assert finder.find("https://a.example/p").apis == ["https://a.example/openapi.json"]


def test_json_that_is_not_openapi_is_rejected():
    rec = Recorder({
        "https://a.example/robots.txt": (200, ""),
        "https://a.example/p": (200, "<html></html>"),
        "https://a.example/openapi.json": (200, '{"error":"not found"}'),
    })
    finder = SourceFinder(rec)
    assert finder.find("https://a.example/p").apis == []


def test_a_fetch_that_raises_does_not_break_discovery():
    def boom(url, timeout=10.0):
        raise ConnectionError("down")
    finder = SourceFinder(boom)
    found = finder.find("https://a.example/p")
    assert found.checked is True and found.any is False


# -- integration with the ladder and failure memory ------------------------

def test_the_ladder_discovers_persists_and_reuses(tmp_path):
    """Second call must not re-probe, even through a brand new Ladder."""
    from ratchet import Memory, tiers
    from ratchet.ladder import Ladder

    rec = Recorder({"https://a.example/robots.txt": (200, ROBOTS),
                    "https://a.example/p": (200, PAGE)})

    class F:
        name = "plain"
        def available(self): return True
        def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
            return rec(url, timeout=timeout)

    mem = Memory(tmp_path / "m.db")
    try:
        fetchers = {r.name: F() for r in tiers.RUNGS}
        lad = Ladder(memory=mem, fetchers=fetchers, cache=False, min_interval=0,
                     obey_robots=False, respect_backoff=False)
        found = lad.sources("https://a.example/p")
        assert found.apis == ["https://a.example/wp-json/wp/v2/posts"]
        asked = len(rec.asked)

        lad2 = Ladder(memory=mem, fetchers={r.name: F() for r in tiers.RUNGS},
                      cache=False, min_interval=0, obey_robots=False,
                      respect_backoff=False)
        again = lad2.sources("https://a.example/p")
        assert again.apis == found.apis
        assert len(rec.asked) == asked, "a persisted answer must not be re-probed"
    finally:
        mem.close()


def test_capped_domains_that_publish_a_feed_are_reported(tmp_path):
    """The join that makes both halves of rung 0 worth more than either alone."""
    from ratchet import Memory

    mem = Memory(tmp_path / "m.db")
    try:
        mem.note_ladder("https://walled.example/a", ok=False)
        mem.note_ladder("https://walled.example/a", ok=False)
        assert mem.profile("walled.example").capped

        mem.save_sources("https://walled.example/a",
                         Sources(domain="walled.example",
                                 feeds=["https://walled.example/feed.xml"]))
        # A domain that publishes but was never capped must not appear.
        mem.save_sources("https://open.example/a",
                         Sources(domain="open.example",
                                 apis=["https://open.example/api"]))

        rows = mem.unreachable_with_alternatives()
        assert [r["domain"] for r in rows] == ["walled.example"]
        assert rows[0]["use_instead"] == "https://walled.example/feed.xml"
    finally:
        mem.close()
