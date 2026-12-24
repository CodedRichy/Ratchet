from types import SimpleNamespace

from ratchet.ladder import LadderError, RobotsDenied
from ratchet.scrape import crawl, scrape

SITE = {
    "https://a.example/": '<a href="/x">x</a><a href="/y#f">y</a><a href="https://b.example/">out</a>',
    "https://a.example/x": '<title>X</title><a href="/z">z</a><a href="/">home</a>',
    "https://a.example/y": "<title>Y</title>",
    "https://a.example/z": "<title>Z</title>",
}


class FakeLadder:
    def __init__(self, site, fail=None):
        self.site, self.fail, self.fetched, self.closed = site, fail or {}, [], False

    def fetch(self, url, **kw):
        self.fetched.append(url)
        if url in self.fail:
            raise self.fail[url]
        body = self.site.get(url)
        if body is None:
            return None
        ctype = "text/markdown" if body.startswith(("---", "# ")) else "text/html"
        return SimpleNamespace(body=body, final_url=None, headers={"Content-Type": ctype})

    def close(self):
        self.closed = True


def urls(it):
    return [s.page.url for s in it]


def test_breadth_first_respects_depth_and_same_site():
    lad = FakeLadder(SITE)
    got = list(crawl("https://a.example/", ladder=lad, max_depth=1))
    assert urls(got) == ["https://a.example/", "https://a.example/x", "https://a.example/y"]
    assert [s.depth for s in got] == [0, 1, 1]
    assert "https://b.example/" not in lad.fetched


def test_deeper_walk_dedupes_and_never_refetches():
    lad = FakeLadder(SITE)
    got = urls(crawl("https://a.example/", ladder=lad, max_depth=2))
    assert got[-1] == "https://a.example/z"
    assert len(lad.fetched) == len(set(lad.fetched))


def test_max_pages_caps_the_crawl():
    lad = FakeLadder(SITE)
    assert len(list(crawl("https://a.example/", ladder=lad, max_depth=5, max_pages=2))) == 2


def test_failures_are_reported_and_skipped():
    skipped = []
    lad = FakeLadder(SITE, fail={
        "https://a.example/x": RobotsDenied("https://a.example/x", "disallowed"),
        "https://a.example/y": LadderError("https://a.example/y", []),
    })
    got = urls(crawl("https://a.example/", ladder=lad, on_skip=lambda u, r: skipped.append(u)))
    assert got == ["https://a.example/"]
    assert skipped == ["https://a.example/x", "https://a.example/y"]


def test_follow_filter_and_caller_owned_ladder_stays_open():
    lad = FakeLadder(SITE)
    got = urls(crawl("https://a.example/", ladder=lad, follow=lambda u: u.endswith("/y")))
    assert got == ["https://a.example/", "https://a.example/y"]
    assert not lad.closed


def test_same_document_under_two_urls_is_yielded_once():
    site = {
        "https://a.example/": '<p>Home page</p><a href="/index.html">i</a><a href="/p?utm=1">p</a>'
                              '<a href="/p">q</a>',
        "https://a.example/index.html": '<p>Home page</p><a href="/index.html">i</a>'
                                        '<a href="/p?utm=1">p</a><a href="/p">q</a>',
        "https://a.example/p?utm=1": '<link rel="canonical" href="/p"><p>Product</p>',
        "https://a.example/p": '<link rel="canonical" href="/p"><p>Product</p>',
    }
    skipped = []
    got = urls(crawl("https://a.example/", ladder=FakeLadder(site), max_depth=2,
                     on_skip=lambda u, r: skipped.append(r)))
    assert got == ["https://a.example/", "https://a.example/p?utm=1"]
    assert skipped.count("duplicate page") == 2


def test_markdown_responses_are_read_as_markdown_and_followed():
    site = {
        "https://m.example/": "# Home\n\n[docs](/docs) and [home](/)\n",
        "https://m.example/docs": "---\ntitle: Docs\n---\n\nBody\n",
    }
    got = list(crawl("https://m.example/", ladder=FakeLadder(site), max_depth=1))
    assert [s.page.title for s in got] == ["Home", "Docs"]


def test_scrape_is_one_page_or_none():
    assert scrape("https://a.example/y", ladder=FakeLadder(SITE)).page.title == "Y"
    assert scrape("https://a.example/missing", ladder=FakeLadder(SITE)) is None
