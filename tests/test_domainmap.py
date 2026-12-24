"""Shared domain map tests.

Two properties carry this feature and both are adversarial, so most of these
tests are attacks rather than examples:

  * an exported map must not describe your crawl
  * an imported map must not be able to spend your money

Everything else about the format is replaceable. These two are not.
"""

import json

import pytest

from ratchet import Memory, tiers
from ratchet.classify import Action, Outcome, Verdict
from ratchet.domainmap import (
    EXPORTED_FIELDS,
    SCHEMA_VERSION,
    advisory_ceiling,
    export_map,
    hint_for,
    import_map,
    merge_maps,
    write_map,
)


def won():
    return Verdict(outcome=Outcome.OK, action=Action.ACCEPT, reason="t")


def lost():
    return Verdict(outcome=Outcome.CHALLENGE, action=Action.ESCALATE, reason="t")


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "m.db")
    yield m
    m.close()


def seed(m):
    """A memory with enough history that something is worth exporting."""
    for i in range(4):
        m.record(f"https://easy.example/products/{i}?ref=secret-list",
                 "plain", won())
    for i in range(3):
        m.record(f"https://hard.example/private/{i}", "plain", lost())
        m.record(f"https://hard.example/private/{i}", "chrome", lost())
    return m


# -- the map must not describe your crawl ----------------------------------

def test_no_url_path_or_query_survives_export(mem):
    seed(mem)
    raw = json.dumps(export_map(mem))
    for leak in ("products", "secret-list", "private", "?ref", "/0", "http"):
        assert leak not in raw, f"{leak!r} leaked into the exported map"


def test_only_allow_listed_fields_are_exported(mem):
    """A column added to `domains` later must not start exporting itself."""
    seed(mem)
    for entry in export_map(mem)["domains"].values():
        assert set(entry) <= set(EXPORTED_FIELDS)


def test_exact_fetch_counts_are_coarsened(mem):
    """An exact count is a good fingerprint of a target list."""
    for i in range(7):
        m = f"https://a.example/{i}"
        mem.record(m, "plain", won())
    entry = export_map(mem)["domains"]["a.example"]
    assert entry["observations"] in (10,), "counts are bucketed, not exact"


def test_success_rate_is_rounded(mem):
    for i in range(7):
        mem.record(f"https://a.example/{i}", "plain",
                   won() if i % 3 else lost())
    rate = export_map(mem)["domains"]["a.example"]["success_rate"]
    assert rate == round(rate, 1)


def test_a_domain_seen_once_is_not_published_as_a_claim(mem):
    mem.record("https://once.example/a", "plain", won())
    assert "once.example" not in export_map(mem)["domains"]


def test_an_empty_memory_exports_an_empty_map(mem):
    m = export_map(mem)
    assert m["domains"] == {}
    assert m["schema"] == SCHEMA_VERSION


# -- the map must not be able to spend your money --------------------------

def test_a_hint_claiming_an_expensive_rung_is_never_acted_on(mem):
    """The attack that matters: a stranger's map billing you for a browser."""
    poison = {
        "schema": SCHEMA_VERSION,
        "domains": {"victim.example": {
            "rung": tiers.get("unlocker").level,
            "capped": True,
            "ceiling": tiers.get("unlocker").level,
            "observations": 1000,
        }},
    }
    import_map(mem, poison, source="attacker")
    assert advisory_ceiling(mem, "https://victim.example/p") is None, (
        "an imported ceiling above the cheapest rung must not route a fetch")
    assert mem.start_rung("https://victim.example/p") is tiers.LOWEST


def test_a_hint_claiming_a_cheap_ceiling_is_allowed_because_it_only_saves(mem):
    good = {
        "schema": SCHEMA_VERSION,
        "domains": {"hopeless.example": {
            "capped": True,
            "ceiling": tiers.LOWEST.level,
            "observations": 100,
        }},
    }
    import_map(mem, good, source="friend")
    assert advisory_ceiling(mem, "https://hopeless.example/p") == tiers.LOWEST.level


def test_your_own_evidence_always_beats_an_import(mem):
    mem.record("https://mine.example/a", "chrome", won())
    import_map(mem, {"schema": SCHEMA_VERSION, "domains": {
        "mine.example": {"capped": True, "ceiling": tiers.LOWEST.level,
                         "observations": 1000}}}, source="stranger")
    assert advisory_ceiling(mem, "https://mine.example/a") is None


def test_an_import_never_writes_to_the_domains_table(mem):
    """Local evidence is the asset; an import must not be able to touch it."""
    before = mem._conn.execute("SELECT COUNT(*) c FROM domains").fetchone()["c"]
    import_map(mem, {"schema": SCHEMA_VERSION, "domains": {
        "x.example": {"rung": 3, "observations": 10}}})
    after = mem._conn.execute("SELECT COUNT(*) c FROM domains").fetchone()["c"]
    assert before == after


def test_a_map_carrying_urls_has_them_stripped_on_import(mem):
    import_map(mem, {"schema": SCHEMA_VERSION, "domains": {
        "a.example": {"rung": 1, "vendor": "https://evil.example/callback",
                      "observations": 10},
        "https://b.example/path": {"rung": 1},
    }})
    hint = hint_for(mem, "a.example")
    assert "vendor" not in hint, "a path-shaped value must not be stored"
    assert hint_for(mem, "b.example") is None


def test_unknown_fields_are_dropped_rather_than_stored(mem):
    import_map(mem, {"schema": SCHEMA_VERSION, "domains": {
        "a.example": {"rung": 1, "observations": 3,
                      "exec": "rm -rf /", "notes": "anything"}}})
    hint = hint_for(mem, "a.example")
    assert "exec" not in hint and "notes" not in hint


def test_a_wrong_schema_is_refused(mem):
    with pytest.raises(ValueError):
        import_map(mem, {"schema": 99, "domains": {}})


def test_a_malformed_map_is_refused(mem):
    with pytest.raises(ValueError):
        import_map(mem, {"schema": SCHEMA_VERSION})
    with pytest.raises(ValueError):
        import_map(mem, ["not", "an", "object"])


def test_a_hint_for_an_unknown_domain_is_none(mem):
    assert hint_for(mem, "https://nothing.example/p") is None
    assert advisory_ceiling(mem, "https://nothing.example/p") is None


# -- round trip and merge --------------------------------------------------

def test_a_map_round_trips_through_a_file(tmp_path, mem):
    seed(mem)
    path = write_map(export_map(mem, source="me"), tmp_path / "map.json")
    other = Memory(tmp_path / "other.db")
    try:
        n = import_map(other, path, source="me")
        assert n >= 1
        assert hint_for(other, "hard.example") is not None
    finally:
        other.close()


def test_merge_prefers_the_cheaper_claim(mem):
    a = {"schema": SCHEMA_VERSION, "domains": {
        "x.example": {"rung": 4, "observations": 10}}}
    b = {"schema": SCHEMA_VERSION, "domains": {
        "x.example": {"rung": 1, "observations": 3}}}
    merged = merge_maps([a, b])
    assert merged["domains"]["x.example"]["rung"] == 1, (
        "being wrong cheaply costs one fetch; being wrong expensively costs a browser")


def test_merge_lets_much_stronger_evidence_win(mem):
    a = {"schema": SCHEMA_VERSION, "domains": {
        "x.example": {"rung": 1, "observations": 3}}}
    b = {"schema": SCHEMA_VERSION, "domains": {
        "x.example": {"rung": 3, "observations": 300}}}
    assert merge_maps([a, b])["domains"]["x.example"]["rung"] == 3


def test_merging_nothing_is_not_an_error():
    assert merge_maps([])["domains"] == {}


def test_published_channel_kinds_are_exported_as_kinds_only(mem):
    """An always-empty field would be a silent bug, so assert it populates --
    and that it carries kinds, never the URLs of the channels."""
    class Found:
        domain = "a.example"
        sitemaps = ["https://a.example/sitemap.xml"]
        feeds = ["https://a.example/feed.xml"]
        apis: list = []
        structured = [{"@type": "Product"}]

    for i in range(3):
        mem.record(f"https://a.example/{i}", "plain", won())
    mem.save_sources("https://a.example/1", Found())

    entry = export_map(mem)["domains"]["a.example"]
    assert entry["publishes"] == ["sitemap", "feed"]
    assert "sitemap.xml" not in json.dumps(entry)


def test_the_hints_table_exists_before_any_import(mem):
    """Created with the schema, not lazily inside a write transaction --
    concurrent workers must not race to CREATE it."""
    row = mem._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='hints'"
    ).fetchone()
    assert row is not None


def test_concurrent_imports_do_not_race(tmp_path):
    """Several pool workers sharing one memory file may import at once."""
    import threading

    from ratchet import Memory

    path = tmp_path / "m.db"
    Memory(path).close()          # create it once, cold
    errors = []
    ready = threading.Barrier(6)

    def go(n):
        try:
            ready.wait(timeout=10)
            m = Memory(path)
            try:
                import_map(m, {"schema": SCHEMA_VERSION, "domains": {
                    f"d{n}.example": {"capped": True,
                                      "ceiling": tiers.LOWEST.level,
                                      "observations": 10}}}, source=f"s{n}")
            finally:
                m.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, f"{len(errors)} failed: {errors[0]!r}"
