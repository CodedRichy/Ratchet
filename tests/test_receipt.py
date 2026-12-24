"""Receipt log tests.

Two things matter here and they pull in opposite directions: the log has to
record enough to answer a compliance question years later, and it must never
record a credential. Most of these tests are about the second.

The chain tests deliberately assert the *limits* as well as the guarantees. A
local hash chain detects truncation and edits; it does not stop a forger who
recomputes the tail. Asserting the weaker, true property is the point.
"""

import json

import pytest

from ratchet.receipt import (
    GENESIS,
    AttemptRecord,
    Receipt,
    ReceiptLog,
    receipt_from_error,
    receipt_from_result,
    sha256_hex,
)


def r(url="https://a.example/1", ok=True, **kw):
    return Receipt(url=url, ok=ok, ts=1_755_000_000.0, **kw)


@pytest.fixture()
def log(tmp_path):
    return ReceiptLog(tmp_path / "receipts.jsonl")


# -- the chain -------------------------------------------------------------

def test_the_first_record_links_to_genesis(log):
    log.append(r())
    assert log.records()[0]["prev"] == GENESIS


def test_each_record_links_to_the_one_before(log):
    for i in range(5):
        log.append(r(url=f"https://a.example/{i}"))
    recs = log.records()
    for prev, cur in zip(recs, recs[1:]):
        assert cur["prev"] == prev["hash"]


def test_an_intact_log_verifies(log):
    for i in range(4):
        log.append(r(url=f"https://a.example/{i}"))
    intact, bad, reason = log.verify()
    assert intact and bad is None
    assert "4 records" in reason


def test_editing_a_field_breaks_the_chain_at_that_record(log):
    for i in range(4):
        log.append(r(url=f"https://a.example/{i}", cost_units=1.0))
    lines = log.path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[2])
    rec["cost_units"] = 0.0            # make the crawl look cheaper
    lines[2] = json.dumps(rec, sort_keys=True, separators=(",", ":"))
    log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    intact, bad, reason = log.verify()
    assert not intact
    assert bad == 2
    assert "hash" in reason


def test_deleting_a_record_is_detected(log):
    for i in range(4):
        log.append(r(url=f"https://a.example/{i}"))
    lines = log.path.read_text(encoding="utf-8").splitlines()
    del lines[1]                        # drop an expensive failure
    log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    intact, bad, _ = log.verify()
    assert not intact and bad == 1


def test_reordering_two_records_is_detected(log):
    for i in range(4):
        log.append(r(url=f"https://a.example/{i}"))
    lines = log.path.read_text(encoding="utf-8").splitlines()
    lines[1], lines[2] = lines[2], lines[1]
    log.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    intact, bad, _ = log.verify()
    assert not intact and bad == 1


def test_truncating_the_file_still_verifies_and_that_is_the_honest_limit(log):
    """A prefix of a chain is a valid chain. Only an external anchor sees this.

    Documented rather than pretended away: `head()` is what you publish if you
    need truncation to be detectable.
    """
    for i in range(4):
        log.append(r(url=f"https://a.example/{i}"))
    head_before = log.head()
    lines = log.path.read_text(encoding="utf-8").splitlines()
    log.path.write_text("\n".join(lines[:2]) + "\n", encoding="utf-8")

    intact, _, _ = log.verify()
    assert intact, "a truncated prefix is internally consistent"
    assert ReceiptLog(log.path).head() != head_before, (
        "which is exactly why the head is worth anchoring somewhere else")


def test_a_reopened_log_continues_the_chain_rather_than_starting_a_new_one(tmp_path):
    p = tmp_path / "receipts.jsonl"
    first = ReceiptLog(p)
    first.append(r(url="https://a.example/1"))
    head = first.head()

    second = ReceiptLog(p)
    assert second.head() == head
    second.append(r(url="https://a.example/2"))
    intact, bad, _ = ReceiptLog(p).verify()
    assert intact and bad is None


def test_an_empty_log_verifies(log):
    intact, bad, _ = log.verify()
    assert intact and bad is None


# -- what must never be in there -------------------------------------------

def test_a_receipt_records_that_clearance_was_used_never_the_jar(log):
    """An audit log that leaks session tokens is a credential dump."""
    log.append(r(used_clearance=True, clearance_rung="chrome",
                 user_agent="Mozilla/5.0 Test"))
    raw = log.path.read_text(encoding="utf-8")
    assert '"used_clearance":true' in raw.replace(" ", "")
    assert "cf_clearance" not in raw
    assert "datadome" not in raw


def test_no_receipt_field_exists_for_cookies_or_authorization():
    """Enforced by the shape of the record, not by remembering to strip it."""
    fields = set(Receipt(url="u", ok=True).payload())
    for banned in ("cookies", "cookie", "jar", "authorization", "headers",
                   "proxy", "password", "token", "body"):
        assert banned not in fields


def test_the_body_is_referenced_by_hash_not_copied(log):
    body = "<html><body>" + ("secret licensed text " * 100) + "</body></html>"

    class FakeResult:
        url = "https://a.example/1"
        status = 200
        rung = "plain"
        final_url = None
        attempts: list = []
        from_cache = False
        capped = False
        cost_units = 1.0
        spend_usd = 0.00002

        def __init__(self):
            self.body = body

            class V:
                class outcome:
                    value = "ok"
            self.verdict = V()

    rec = receipt_from_result(FakeResult())
    log.append(rec)
    raw = log.path.read_text(encoding="utf-8")
    assert "secret licensed text" not in raw
    assert rec.content_sha256 == sha256_hex(body)
    assert rec.bytes == len(body.encode("utf-8"))


# -- what must be in there -------------------------------------------------

def test_the_robots_decision_is_recorded_at_fetch_time(log):
    """'We generally respect robots' is not an answer; the rule that matched is."""
    log.append(r(robots_allowed=True, robots_rule="Allow: /public",
                 robots_agent="*", crawl_delay=2.0))
    rec = log.records()[0]
    assert rec["robots_allowed"] is True
    assert rec["robots_rule"] == "Allow: /public"
    assert rec["crawl_delay"] == 2.0


def test_a_failure_gets_a_receipt_because_that_is_where_the_money_went(log):
    class A:
        rung = "chrome"
        status = 403
        elapsed_ms = 900
        identity = "ident-1"

        class verdict:
            class outcome:
                value = "challenge"

            class action:
                value = "escalate"
            vendor = "cloudflare"
            signals = ["cf_mitigated"]
            ok = False

    rec = receipt_from_error("https://hard.example/1",
                             RuntimeError("all rungs lost"), attempts=[A()])
    log.append(rec)
    stored = log.records()[0]
    assert stored["ok"] is False
    assert stored["cost_units"] > 0, "a failed climb still cost money"
    assert "RuntimeError" in stored["error"]
    assert stored["attempts"][0]["vendor"] == "cloudflare"


def test_totals_add_up_across_the_log(log):
    log.append(r(ok=True, cost_units=1.0, spend_usd=0.00002))
    log.append(r(ok=False, cost_units=26.0, spend_usd=0.00052))
    log.append(r(ok=True, cost_units=1.0, spend_usd=0.00002))
    t = log.totals()
    assert t == {"receipts": 3, "ok": 2, "cost_units": 28.0,
                 "spend_usd": 0.00056, "cost_per_page": 14.0}


def test_records_survive_unicode_intact(log):
    log.append(r(url="https://例え.example/ページ", note="café — naïve"))
    assert log.verify()[0]
    assert log.records()[0]["note"] == "café — naïve"


# -- concurrency -----------------------------------------------------------

def test_parallel_writers_produce_one_unbroken_chain(log):
    """The pool has many workers and one log; a torn line would break it."""
    import threading

    def write(n):
        for i in range(25):
            log.append(r(url=f"https://w{n}.example/{i}"))

    threads = [threading.Thread(target=write, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    intact, bad, reason = log.verify()
    assert intact, f"broken at {bad}: {reason}"
    assert len(log.records()) == 150


# -- wired into the ladder -------------------------------------------------
#
# The library above is easy to get right. The wiring is where an audit log
# quietly grows holes, so these check the paths that can return or raise
# without passing through the obvious one.

REAL = "<html><body><article>" + ("Genuine content here. " * 40) + "</article></body></html>"


class OK:
    name = "plain"

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        from ratchet.fetchers import RawResponse
        return RawResponse(url=url, status=200, body=REAL, headers={},
                           elapsed_ms=3)


class Blocked:
    def __init__(self, name):
        self.name = name

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        from ratchet.fetchers import RawResponse
        return RawResponse(url=url, status=403, body="<html>denied</html>",
                           headers={}, elapsed_ms=3)


def build(tmp_path, fetchers, **kw):
    from ratchet import Memory, tiers
    from ratchet.ladder import Ladder
    mem = Memory(tmp_path / "m.db")
    lad = Ladder(memory=mem, fetchers=fetchers, cache=False, min_interval=0,
                 respect_backoff=False, obey_robots=False,
                 receipts=tmp_path / "r.jsonl", **kw)
    return lad, mem


def test_a_successful_fetch_is_receipted(tmp_path):
    from ratchet import tiers
    lad, mem = build(tmp_path, {r.name: OK() for r in tiers.RUNGS})
    try:
        lad.fetch("https://a.example/1")
    finally:
        lad.close()
        mem.close()

    log = ReceiptLog(tmp_path / "r.jsonl")
    recs = log.records()
    assert len(recs) == 1
    assert recs[0]["ok"] is True
    assert recs[0]["content_sha256"] == sha256_hex(REAL)
    assert log.verify()[0]


def test_a_lost_ladder_is_receipted_because_that_is_where_the_money_went(tmp_path):
    from ratchet import tiers
    lad, mem = build(tmp_path, {r.name: Blocked(r.name) for r in tiers.RUNGS})
    try:
        with pytest.raises(Exception):
            lad.fetch("https://hard.example/1")
    finally:
        lad.close()
        mem.close()

    recs = ReceiptLog(tmp_path / "r.jsonl").records()
    assert len(recs) == 1
    assert recs[0]["ok"] is False
    assert recs[0]["cost_units"] > 0
    assert recs[0]["attempts"], "the climbs that failed are the bill"


def test_a_robots_refusal_is_the_most_important_line_in_the_log(tmp_path):
    from ratchet import Memory, tiers
    from ratchet.ladder import Ladder, RobotsDenied
    from ratchet.fetchers import RawResponse

    class RobotsFetcher:
        name = "plain"

        def available(self):
            return True

        def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
            if url.endswith("/robots.txt"):
                return RawResponse(url=url, status=200,
                                   body="User-agent: *\nDisallow: /private",
                                   headers={}, elapsed_ms=1)
            return RawResponse(url=url, status=200, body=REAL, headers={},
                               elapsed_ms=1)

    mem = Memory(tmp_path / "m.db")
    lad = Ladder(memory=mem, fetchers={r.name: RobotsFetcher() for r in tiers.RUNGS},
                 cache=False, min_interval=0, respect_backoff=False,
                 obey_robots=True, receipts=tmp_path / "r.jsonl")
    try:
        with pytest.raises(RobotsDenied):
            lad.fetch("https://a.example/private/x")
    finally:
        lad.close()
        mem.close()

    recs = ReceiptLog(tmp_path / "r.jsonl").records()
    assert len(recs) == 1
    assert recs[0]["ok"] is False
    assert recs[0]["robots_allowed"] is False
    assert "RobotsDenied" in recs[0]["error"]


class Cacheable:
    """Sends an explicit max-age, which is the only thing that makes a page
    freshly reusable -- ratchet never invents a lifetime."""

    name = "plain"

    def available(self):
        return True

    def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
        from ratchet.fetchers import RawResponse
        return RawResponse(url=url, status=200, body=REAL,
                           headers={"Cache-Control": "max-age=600"},
                           elapsed_ms=3)


def test_a_cache_hit_is_receipted_too(tmp_path):
    """Rung 0 returns without touching the fetch loop -- easy path to miss."""
    from ratchet import Memory, tiers
    from ratchet.cache import Cache
    from ratchet.ladder import Ladder

    mem = Memory(tmp_path / "m.db")
    cache = Cache(tmp_path / "c.db")
    lad = Ladder(memory=mem, fetchers={r.name: Cacheable() for r in tiers.RUNGS},
                 cache=cache, min_interval=0, respect_backoff=False,
                 obey_robots=False, receipts=tmp_path / "r.jsonl")
    try:
        lad.fetch("https://a.example/1")
        second = lad.fetch("https://a.example/1")
    finally:
        lad.close()
        cache.close()
        mem.close()

    assert second is not None and second.from_cache, (
        "without a real cache hit this test proves nothing")
    assert second.cost_units == 0.0

    recs = ReceiptLog(tmp_path / "r.jsonl").records()
    assert len(recs) == 2, "the free fetch is still a fetch worth recording"
    assert recs[1]["from_cache"] is True
    assert recs[1]["cost_units"] == 0.0
    assert recs[1]["rung"] == "free"


def test_receipts_are_off_unless_asked_for(tmp_path):
    from ratchet import Memory, tiers
    from ratchet.ladder import Ladder

    mem = Memory(tmp_path / "m.db")
    lad = Ladder(memory=mem, fetchers={r.name: OK() for r in tiers.RUNGS},
                 cache=False, min_interval=0, respect_backoff=False,
                 obey_robots=False)
    try:
        lad.fetch("https://a.example/1")
        assert lad.receipts is None
    finally:
        lad.close()
        mem.close()
    assert not list(tmp_path.glob("*.jsonl"))


def test_a_broken_log_never_breaks_the_fetch(tmp_path):
    """A logging failure that kills a crawl is worse than the missing line."""
    from ratchet import tiers

    class Exploding:
        def append(self, receipt):
            raise IOError("disk full")

    lad, mem = build(tmp_path, {r.name: OK() for r in tiers.RUNGS})
    lad.receipts = Exploding()
    try:
        r = lad.fetch("https://a.example/1")
        assert r is not None and r.status == 200
    finally:
        lad.close()
        mem.close()


# -- one chain per file ----------------------------------------------------

def test_two_logs_over_one_file_fork_the_chain(tmp_path):
    """The failure mode, demonstrated, so the fix below is not folklore.

    Both objects read the same tail when built, then both append from it. Two
    valid-looking JSONL files' worth of records, one broken chain, and nothing
    notices until verify().
    """
    p = tmp_path / "r.jsonl"
    a, b = ReceiptLog(p), ReceiptLog(p)
    a.append(r(url="https://a.example/1"))
    b.append(r(url="https://b.example/1"))
    intact, bad, _ = ReceiptLog(p).verify()
    assert not intact and bad == 1


def test_the_shared_log_gives_one_chain_per_file(tmp_path):
    from ratchet.receipt import shared_log

    p = tmp_path / "r.jsonl"
    a, b = shared_log(p), shared_log(p)
    assert a is b
    a.append(r(url="https://a.example/1"))
    b.append(r(url="https://b.example/1"))
    assert ReceiptLog(p).verify()[0]


def test_a_pool_writing_receipts_keeps_the_chain_intact(tmp_path):
    """A pool builds one Ladder per worker, which is how this broke.

    Before the fix: 20 records, chain broken at index 10.
    """
    from ratchet import tiers
    from ratchet.pool import FetchPool
    from ratchet.fetchers import RawResponse

    class F:
        name = "plain"

        def available(self):
            return True

        def fetch(self, url, *, identity=None, timeout=30.0, headers=None):
            return RawResponse(url=url, status=200, body=REAL, headers={},
                               elapsed_ms=1)

    urls = [f"https://d{i}.example/p" for i in range(20)]
    pool = FetchPool(
        workers=4, memory=tmp_path / "m.db", cache=False,
        ladder_kwargs=dict(
            fetchers={r_.name: F() for r_ in tiers.RUNGS},
            min_interval=0, respect_backoff=False, obey_robots=False,
            receipts=str(tmp_path / "r.jsonl")),
    )
    try:
        pool.fetch_all(urls)
    finally:
        pool.close()

    log = ReceiptLog(tmp_path / "r.jsonl")
    assert len(log.records()) == 20, "every fetch is on the bill"
    intact, bad, reason = log.verify()
    assert intact, f"chain forked at {bad}: {reason}"
