"""Markdown-first on the plain rung: the request, the cache, the receipt."""

import json
from types import SimpleNamespace

import pytest

from ratchet import Memory, tiers
from ratchet.fetchers import PlainFetcher, RawResponse
from ratchet.ladder import Ladder

HTML = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"
MD = "# Page\n\n" + ("Genuine content here. " * 40) + "\n"
CACHEABLE = {"cache-control": "max-age=600"}


class RecordingClient:
    def __init__(self):
        self.sent = []

    def get(self, url, headers, timeout):
        self.sent.append(dict(headers))
        return SimpleNamespace(status_code=200, text=HTML, headers={}, url=url)


def plain_accept(**kw):
    f = PlainFetcher(markdown=kw.pop("markdown", False))
    client = RecordingClient()
    f._client = lambda proxy, timeout: client
    f.fetch("https://a.example/", **kw)
    return client.sent[0]["Accept"]


def test_plain_rung_asks_for_markdown_only_when_told_to():
    assert "text/markdown" not in plain_accept()
    asked = plain_accept(markdown=True)
    assert asked.startswith("text/markdown") and "text/html;q=0.9" in asked


def test_a_callers_own_accept_header_wins():
    assert plain_accept(markdown=True, headers={"Accept": "application/json"}) == "application/json"


class Scripted:
    def __init__(self, name, body, headers):
        self.name, self.body, self.headers = name, body, headers
        self.markdown = False

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        return RawResponse(url=url, status=200, body=self.body,
                           headers=dict(self.headers), elapsed_ms=5)


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


def ladder(mem, tmp_path, body, headers, **kw):
    fetchers = {r.name: Scripted(r.name, body, headers) for r in tiers.RUNGS}
    return Ladder(memory=mem, fetchers=fetchers, cache=str(tmp_path / "c.db"),
                  min_interval=0, respect_backoff=False, obey_robots=False, **kw)


def test_only_the_plain_rung_is_switched_to_markdown(mem, tmp_path):
    lad = ladder(mem, tmp_path, HTML, {}, markdown=True)
    flags = {n: f.markdown for n, f in lad.fetchers.items()}
    assert flags.pop(tiers.LOWEST.name) is True
    assert not any(flags.values())
    assert not any(f.markdown for f in ladder(mem, tmp_path, HTML, {}).fetchers.values())


def test_markdown_answers_are_not_cached_but_html_still_is(mem, tmp_path):
    md = ladder(mem, tmp_path, MD,
                {"content-type": "text/markdown; charset=utf-8", **CACHEABLE})
    assert md.fetch("https://a.example/md").body == MD
    assert md.cache.get("https://a.example/md") is None

    html = ladder(mem, tmp_path, HTML, {"content-type": "text/html", **CACHEABLE})
    html.fetch("https://a.example/html")
    assert html.cache.get("https://a.example/html") is not None


def test_receipt_records_the_content_signal_and_markdown(mem, tmp_path):
    log = tmp_path / "r.jsonl"
    lad = ladder(mem, tmp_path, MD,
                 {"Content-Type": "text/markdown", "Content-Signal": "ai-train=no, search=yes"},
                 receipts=str(log))
    lad.fetch("https://a.example/signal")
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    body = rec.get("body", rec)
    assert body["content_signal"] == "ai-train=no, search=yes"
    assert body["markdown"] is True
