import pytest

from ratchet import Memory, classify, domain_of, tiers
from ratchet.memory import DEMOTE_AFTER_FAILURES, PROBE_DOWN_AFTER_WINS

REAL_PAGE = "<html><body><article>" + ("Words that count as content. " * 40) + "</article></body></html>"
CF = "<html><head><title>Just a moment...</title></head><body>__cf_chl</body></html>"


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "t.db")
    yield m
    m.close()


def ok_verdict():
    return classify(status=200, body=REAL_PAGE)


def challenge_verdict(rung="plain"):
    return classify(status=403, body=CF, rung=rung)


# -- domain keying ---------------------------------------------------------

@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.example.com/a/b?c=1", "example.com"),
        ("http://Example.COM", "example.com"),
        ("https://user:pw@shop.example.com/x", "shop.example.com"),
        ("example.com:8080", "example.com:8080"),
    ],
)
def test_domain_of(url, expected):
    assert domain_of(url) == expected


# -- the core promise ------------------------------------------------------

def test_unknown_domain_starts_at_cheapest_rung(mem):
    assert mem.start_rung("https://never-seen.example").name == tiers.LOWEST.name


def test_success_is_remembered_and_reused(mem):
    """Run 2 starts where run 1 finished. This is the entire point."""
    mem.record("https://shop.example/p/1", "chrome", ok_verdict(), status=200)
    assert mem.start_rung("https://shop.example/p/2").name == "chrome"


def test_memory_is_per_domain_not_per_url(mem):
    mem.record("https://a.example/x", "impersonate", ok_verdict())
    assert mem.start_rung("https://a.example/totally/other").name == "impersonate"
    assert mem.start_rung("https://b.example/x").name == tiers.LOWEST.name


def test_remembered_rung_is_distrusted_after_repeated_failure(mem):
    mem.record("https://c.example/1", "chrome", ok_verdict())
    for i in range(DEMOTE_AFTER_FAILURES):
        mem.record(f"https://c.example/{i}", "chrome", challenge_verdict("chrome"))
    # Hypothesis broken -- re-probe from the bottom rather than keep paying.
    assert mem.start_rung("https://c.example/n").name == tiers.LOWEST.name


def test_failure_at_a_different_rung_does_not_burn_trust(mem):
    """Failures logged while climbing say nothing about the remembered rung."""
    mem.record("https://d.example/1", "chrome", ok_verdict())
    for i in range(DEMOTE_AFTER_FAILURES + 2):
        mem.record(f"https://d.example/{i}", "plain", challenge_verdict("plain"))
    assert mem.start_rung("https://d.example/n").name == "chrome"


def test_probes_one_rung_cheaper_after_a_long_win_streak(mem):
    """Defences come down as well as up. Never re-probing means paying
    yesterday's price forever."""
    for i in range(PROBE_DOWN_AFTER_WINS):
        mem.record(f"https://e.example/{i}", "chrome", ok_verdict())
    assert mem.start_rung("https://e.example/next").name == "impersonate"


def test_floor_overrides_memory(mem):
    mem.record("https://f.example/1", "plain", ok_verdict())
    assert mem.start_rung("https://f.example/2", floor=3).name == "chrome"


def test_forget_resets_the_hypothesis(mem):
    mem.record("https://g.example/1", "stealth", ok_verdict())
    mem.forget("https://g.example")
    assert mem.start_rung("https://g.example/2").name == tiers.LOWEST.name


def test_vendor_is_retained(mem):
    mem.record("https://h.example/1", "plain", challenge_verdict())
    assert mem.profile("https://h.example").vendor == "cloudflare"


# -- parsers ---------------------------------------------------------------

def test_parser_saved_once_and_read_back(mem):
    assert mem.parser("https://i.example", "product") is None
    mem.save_parser("https://i.example", "product", "abc123", "parsers/i.py")
    row = mem.parser("https://i.example", "product")
    assert row["parser_hash"] == "abc123"


def test_retired_parser_is_not_returned(mem):
    mem.save_parser("https://j.example", "product", "abc123")
    mem.retire_parser("https://j.example", "product")
    assert mem.parser("https://j.example", "product") is None


# -- drift -----------------------------------------------------------------

def test_field_drift_detected_after_baseline(mem):
    for _ in range(30):
        mem.observe("https://k.example", "product", {"title": "T", "price": "9.99"})
    mem.freeze_baseline("https://k.example", "product")
    assert mem.drifted("https://k.example", "product") == []

    # Price selector moves: structure still parses, data quietly rots.
    for _ in range(60):
        mem.observe("https://k.example", "product", {"title": "T", "price": None})

    drifted = dict((f, (b, c)) for f, b, c in mem.drifted("https://k.example", "product"))
    assert "price" in drifted
    assert "title" not in drifted


def test_drift_needs_enough_samples(mem):
    for _ in range(30):
        mem.observe("https://l.example", "product", {"price": "1"})
    mem.freeze_baseline("https://l.example", "product")
    assert mem.drifted("https://l.example", "product", min_samples=10_000) == []


# -- reporting -------------------------------------------------------------

def test_stats_report_cost_per_rung(mem):
    mem.record("https://m.example/1", "plain", ok_verdict(), elapsed_ms=120)
    mem.record("https://m.example/2", "stealth", ok_verdict(), elapsed_ms=4200)
    s = mem.stats("https://m.example")
    assert s["fetches"] == 2
    assert s["cost_units"] == pytest.approx(tiers.get("plain").cost + tiers.get("stealth").cost)
    assert {r["rung"] for r in s["by_rung"]} == {"plain", "stealth"}


def test_export_writes_json(mem, tmp_path):
    mem.record("https://n.example/1", "plain", ok_verdict())
    out = tmp_path / "profiles.json"
    mem.export(out)
    assert "n.example" in out.read_text(encoding="utf-8")


def test_reopening_the_db_keeps_memory(tmp_path):
    path = tmp_path / "persist.db"
    m1 = Memory(path)
    m1.record("https://o.example/1", "chrome", ok_verdict())
    m1.close()

    m2 = Memory(path)
    try:
        assert m2.start_rung("https://o.example/2").name == "chrome"
    finally:
        m2.close()
