import json

import pytest

from ratchet import Memory, PurposeDenied, crawl, tiers
from ratchet.fetchers import RawResponse
from ratchet.ladder import Ladder
from ratchet.purpose import gate_refusal, parse_signal, refusal

# Same markers as the live v1.28.2 sample in test_classify.py.
ANUBIS_CHALLENGE = (
    '<!doctype html><html><head><title>Making sure you&#39;re not a bot!</title>'
    '<script id="anubis_version" type="application/json">"v1.28.2"</script>'
    '<script id="anubis_challenge" type="application/json">{"rules":{}}</script>'
    '</head><body><p id="status">Loading...</p>'
    '<img src="/.within.website/x/cmd/anubis/static/img/pensive.webp"></body></html>')

REAL = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"


class Rung:
    def __init__(self, name, body=REAL, headers=None):
        self.name, self.body, self.headers, self.calls = name, body, headers or {}, 0

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        self.calls += 1
        return RawResponse(url=url, status=200, body=self.body,
                           headers=dict(self.headers), elapsed_ms=5)


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


def ladder(mem, tmp_path, *, plain=None, **kw):
    fetchers = {r.name: Rung(r.name) for r in tiers.RUNGS}
    if plain is not None:
        fetchers[tiers.LOWEST.name] = plain
    return Ladder(memory=mem, fetchers=fetchers, cache=str(tmp_path / "c.db"),
                  min_interval=0, respect_backoff=False, obey_robots=False, **kw)


def test_parse_signal_keeps_only_plain_yes_and_no():
    assert parse_signal("ai-train=no, SEARCH=yes ,ai-input=maybe, junk") == {
        "ai-train": False, "search": True}
    assert parse_signal(None) == {}


def test_refusal_needs_an_explicit_no_for_the_matching_key():
    h = {"Content-Signal": "ai-train=no, search=yes"}
    assert "ai-train=no" in refusal("train", h)
    assert refusal("search", h) is None
    assert refusal("input", h) is None          # unset is not a refusal
    assert refusal(None, h) is None
    assert refusal("train", {}) is None


def test_gate_refusal_only_for_ai_purposes_behind_an_ai_gate():
    assert "anubis" in gate_refusal("train", "anubis")
    assert gate_refusal("search", "anubis") is None
    assert gate_refusal("train", "cloudflare") is None
    assert gate_refusal(None, "anubis") is None


def test_bad_purpose_fails_at_construction(mem, tmp_path):
    with pytest.raises(ValueError):
        ladder(mem, tmp_path, purpose="scrape-everything")


def test_a_no_for_this_purpose_refuses_receipts_and_does_not_cache(mem, tmp_path):
    log = tmp_path / "r.jsonl"
    plain = Rung("plain", headers={"Content-Signal": "ai-train=no",
                                   "Cache-Control": "max-age=600"})
    lad = ladder(mem, tmp_path, plain=plain, purpose="train", receipts=str(log))
    with pytest.raises(PurposeDenied):
        lad.fetch("https://a.example/p")
    assert lad.cache.get("https://a.example/p") is None
    rec = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    rec = rec.get("body", rec)
    assert rec["ok"] is False and "purpose=train" in rec["note"]
    assert plain.calls == 1


def test_other_purposes_and_no_purpose_are_unaffected(mem, tmp_path):
    h = {"Content-Signal": "ai-train=no"}
    for purpose in (None, "search", "input"):
        lad = ladder(mem, tmp_path, plain=Rung("plain", headers=h), purpose=purpose)
        assert lad.fetch(f"https://a.example/{purpose}").body == REAL


def test_anubis_is_not_climbed_for_ai_collection(mem, tmp_path):
    chrome = Rung("chrome")
    plain = Rung("plain", body=ANUBIS_CHALLENGE)
    lad = ladder(mem, tmp_path, plain=plain, purpose="train")
    lad.fetchers["chrome"] = chrome
    with pytest.raises(PurposeDenied) as e:
        lad.fetch("https://a.example/anubis")
    assert "anubis" in e.value.reason
    assert chrome.calls == 0 and plain.calls == 1


def test_anubis_still_escalates_when_no_purpose_is_declared(mem, tmp_path):
    plain = Rung("plain", body=ANUBIS_CHALLENGE)
    lad = ladder(mem, tmp_path, plain=plain)
    assert lad.fetch("https://a.example/anubis").rung != "plain"


def test_crawl_reports_a_purpose_refusal_and_carries_on(mem, tmp_path):
    plain = Rung("plain", headers={"Content-Signal": "ai-train=no"})
    lad = ladder(mem, tmp_path, plain=plain, purpose="train")
    skipped = []
    got = list(crawl("https://a.example/", ladder=lad,
                     on_skip=lambda u, r: skipped.append(r)))
    assert got == [] and skipped and skipped[0].startswith("purpose:")
