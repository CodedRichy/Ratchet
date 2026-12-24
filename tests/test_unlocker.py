"""The paid rung, which has never run in anger.

Every other rung fails cheaply and loudly. This one spends real money, and it
is the only code path in ratchet that had never been exercised against anything
-- which is the worst combination to leave untested.

Two failure modes matter here and neither is a crash.

**The service's failures are not the site's.** A rejected key, an exhausted
balance or an account rate limit arrives as a 401/402/403/429 from the
*endpoint*. Taken at face value that reads as the target refusing us, so
running out of credit mid-crawl would mark every remaining hard domain
forbidden and cap it -- persistently, and exportably in a shared map.

**The bill is the vendor's opinion, not ours.** A service that delivered HTML
invoices for it whether or not ratchet then judges the page a soft 404.
"""

import json

import pytest

from ratchet import Memory, tiers
from ratchet.classify import Action, Outcome, classify
from ratchet.fetchers import UnlockerFetcher
from ratchet.ladder import Ladder, LadderError

REAL = "<html><body><article>" + ("Delivered content. " * 40) + "</article></body></html>"
SOFT_404 = "<html><body><h1>Page not found</h1></body></html>"


class FakeResponse:
    def __init__(self, status, payload, *, text=None):
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload)
        self.headers = {"content-type": "application/json"}
        self.url = "https://unlocker.example/v1"

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


@pytest.fixture()
def unlocker(monkeypatch):
    """A configured unlocker whose HTTP layer is a stub. No key, no network."""
    monkeypatch.setenv("RATCHET_UNLOCKER_URL", "https://unlocker.example/v1")
    monkeypatch.setenv("RATCHET_UNLOCKER_KEY", "test-key-not-real")
    return UnlockerFetcher()


def with_response(monkeypatch, response):
    import httpx

    class Client:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, endpoint, **kw):
            return response

    monkeypatch.setattr(httpx, "Client", Client)


# -- configuration ---------------------------------------------------------

def test_an_unconfigured_unlocker_is_simply_unavailable(monkeypatch):
    """Nothing happens until you configure it. No key is ever invented."""
    monkeypatch.delenv("RATCHET_UNLOCKER_URL", raising=False)
    monkeypatch.delenv("RATCHET_UNLOCKER_KEY", raising=False)
    assert UnlockerFetcher().available() is False


def test_an_endpoint_without_a_key_is_not_available(monkeypatch):
    monkeypatch.setenv("RATCHET_UNLOCKER_URL", "https://unlocker.example/v1")
    monkeypatch.delenv("RATCHET_UNLOCKER_KEY", raising=False)
    assert UnlockerFetcher().available() is False


def test_calling_an_unconfigured_unlocker_is_our_fault_not_the_sites(monkeypatch):
    monkeypatch.delenv("RATCHET_UNLOCKER_URL", raising=False)
    monkeypatch.delenv("RATCHET_UNLOCKER_KEY", raising=False)
    r = UnlockerFetcher().fetch("https://a.example/p")
    v = classify(status=r.status, body=r.body, headers={}, error=r.error,
                 rung="unlocker", url="https://a.example/p")
    assert v.outcome is Outcome.LOCAL_FAULT


# -- the service's failures are not the site's -----------------------------

@pytest.mark.parametrize("status,hint", [
    (401, "key rejected"),
    (402, "balance exhausted"),
    (403, "key rejected"),
    (429, "rate limited"),
    (503, "service fault"),
])
def test_a_vendor_side_failure_is_never_blamed_on_the_target(
        unlocker, monkeypatch, status, hint):
    with_response(monkeypatch, FakeResponse(status, {"error": "nope"}))
    r = unlocker.fetch("https://a.example/p")
    assert r.body is None
    assert hint in str(r.error)

    v = classify(status=r.status, body=r.body, headers={}, error=r.error,
                 rung="unlocker", url="https://a.example/p")
    assert v.outcome is Outcome.LOCAL_FAULT, (
        f"a {status} from our own vendor was read as the site's answer")
    assert v.action is Action.SKIP_RUNG


def test_a_misnamed_body_field_is_a_configuration_error(unlocker, monkeypatch):
    """Every vendor names it differently -- body, browserHtml,
    httpResponseBody. A typo in an env var must not cap a hundred hosts."""
    with_response(monkeypatch, FakeResponse(200, {"browserHtml": REAL}))
    r = unlocker.fetch("https://a.example/p")
    assert r.body is None
    assert "RATCHET_UNLOCKER_FIELD" in str(r.error)
    assert classify(status=r.status, body=r.body, headers={}, error=r.error,
                    rung="unlocker",
                    url="https://a.example/p").outcome is Outcome.LOCAL_FAULT


def test_the_field_name_is_configurable(monkeypatch):
    monkeypatch.setenv("RATCHET_UNLOCKER_URL", "https://unlocker.example/v1")
    monkeypatch.setenv("RATCHET_UNLOCKER_KEY", "k")
    monkeypatch.setenv("RATCHET_UNLOCKER_FIELD", "browserHtml")
    f = UnlockerFetcher()
    with_response(monkeypatch, FakeResponse(200, {"browserHtml": REAL}))
    assert f.fetch("https://a.example/p").body == REAL


def test_the_targets_status_is_reported_not_the_services(unlocker, monkeypatch):
    """A service returns 200 to say "I unlocked it"; the page's own status is
    a separate field, and it is the one classify needs."""
    with_response(monkeypatch, FakeResponse(200, {"body": REAL, "status": 404}))
    assert unlocker.fetch("https://a.example/p").status == 404


def test_a_non_json_response_still_yields_a_body(unlocker, monkeypatch):
    with_response(monkeypatch, FakeResponse(200, None, text=REAL))
    r = unlocker.fetch("https://a.example/p")
    assert r.body == REAL and r.status == 200


# -- the bill ---------------------------------------------------------------

def test_a_delivered_page_is_billed_even_when_ratchet_rejects_it(
        unlocker, monkeypatch, tmp_path):
    """The vendor charges for the unlock, not for our opinion of the HTML.
    Keying the charge off our verdict understated exactly this bill."""
    with_response(monkeypatch, FakeResponse(200, {"body": SOFT_404}))
    r = unlocker.fetch("https://a.example/p")
    assert r.billable is True

    price = tiers.get("unlocker").price_usd
    mem = Memory(tmp_path / "m.db")
    try:
        lad = Ladder(memory=mem, fetchers={"unlocker": unlocker},
                     min_interval=0, respect_backoff=False, obey_robots=False,
                     cache=False)
        with pytest.raises(LadderError):
            lad.fetch("https://a.example/p")
        assert lad.spent_usd >= price, (
            "a page the vendor delivered and billed for was recorded as free")
    finally:
        mem.close()


def test_a_vendor_fault_costs_nothing(unlocker, monkeypatch, tmp_path):
    """No page delivered, no charge -- and the reservation must come back."""
    with_response(monkeypatch, FakeResponse(402, {"error": "out of credit"}))
    mem = Memory(tmp_path / "m.db")
    try:
        lad = Ladder(memory=mem, fetchers={"unlocker": unlocker},
                     min_interval=0, respect_backoff=False, obey_robots=False,
                     cache=False)
        with pytest.raises(LadderError):
            lad.fetch("https://a.example/p")
        assert lad.spent_usd == 0.0
    finally:
        mem.close()


def test_running_out_of_credit_does_not_cap_the_domains_it_hits(
        unlocker, monkeypatch, tmp_path):
    """The scenario this whole module exists for. A crawl that exhausts its
    balance must not leave a trail of domains marked hopeless."""
    with_response(monkeypatch, FakeResponse(402, {"error": "out of credit"}))
    mem = Memory(tmp_path / "m.db")
    try:
        lad = Ladder(memory=mem, fetchers={"unlocker": unlocker},
                     min_interval=0, respect_backoff=False, obey_robots=False,
                     cache=False)
        for i in range(4):
            with pytest.raises(LadderError):
                lad.fetch(f"https://a.example/{i}")
        assert dict(mem.capped_domains()) == {}
        assert mem.stats("a.example").get("ladder_losses", 0) == 0
    finally:
        mem.close()


def test_the_key_never_reaches_a_receipt(unlocker, monkeypatch, tmp_path):
    """A receipt records that a paid rung ran, never what paid for it."""
    from ratchet.receipt import ReceiptLog

    with_response(monkeypatch, FakeResponse(200, {"body": REAL}))
    path = tmp_path / "r.jsonl"
    mem = Memory(tmp_path / "m.db")
    try:
        lad = Ladder(memory=mem, fetchers={"unlocker": unlocker},
                     min_interval=0, respect_backoff=False, obey_robots=False,
                     cache=False, receipts=str(path))
        lad.fetch("https://a.example/p")
    finally:
        mem.close()
    text = path.read_text(encoding="utf-8")
    assert "test-key-not-real" not in text
    assert "Authorization" not in text
    assert ReceiptLog(path).verify()[0] is True
