"""A failure only counts against a host when the host refused us.

Crawlee draws this line for its rendering predictor: a timeout, a proxy error
or a dropped connection says nothing about the page, while a block or an error
status does. Ratchet's version matters more, because what it feeds is a cap
that persists and gets exported in a shared map. A flaky Wi-Fi evening must not
mark a domain as unreachable for everyone who imports the file.
"""

import pytest

from ratchet import Memory, classify, tiers
from ratchet.ladder import LadderError
from ratchet.memory import CAP_AFTER_LOSSES

from test_ladder import CF, FakeFetcher, build

CF_PAGE = "<html><head><title>Just a moment...</title></head><body>__cf_chl</body></html>"

TRANSPORT_ERRORS = [
    TimeoutError("timed out"),
    OSError("[Errno 11001] getaddrinfo failed"),
    ConnectionResetError("[Errno 104] Connection reset by peer"),
    OSError("ProxyError('Unable to connect to proxy')"),
]


@pytest.fixture()
def mem(tmp_path):
    m = Memory(tmp_path / "i.db")
    yield m
    m.close()


def _remember_plain(mem, url):
    mem.record(url, "plain", classify(status=200, body="<html><body><p>"
                                       + "Real words here. " * 60
                                       + "</p></body></html>"))
    assert mem.profile(url).rung == tiers.get("plain").level


@pytest.mark.parametrize("err", TRANSPORT_ERRORS, ids=lambda e: type(e).__name__)
def test_transport_error_is_marked_inconclusive(err):
    assert classify(error=err, rung="plain").inconclusive


def test_refusals_are_evidence():
    assert not classify(status=403, body=CF_PAGE, rung="plain").inconclusive
    assert not classify(status=429, body="slow down", rung="plain").inconclusive
    assert not classify(status=200, body=CF_PAGE, rung="plain").inconclusive


@pytest.mark.parametrize("err", TRANSPORT_ERRORS, ids=lambda e: type(e).__name__)
def test_timeout_does_not_advance_the_failure_streak(mem, err):
    url = "https://flaky.example/a"
    _remember_plain(mem, url)
    for _ in range(5):
        mem.record(url, "plain", classify(error=err, rung="plain"))
    p = mem.profile(url)
    assert p.consecutive_fails == 0
    assert p.trusted
    assert p.total_fetches == 6, "the attempt is still history, and still cost"


def test_real_block_advances_the_failure_streak(mem):
    url = "https://blocks.example/a"
    _remember_plain(mem, url)
    mem.record(url, "plain", classify(status=403, body=CF_PAGE, rung="plain"))
    assert mem.profile(url).consecutive_fails == 1


def test_inconclusive_losses_do_not_cap(mem):
    url = "https://flaky.example/a"
    for _ in range(CAP_AFTER_LOSSES + 2):
        mem.record(url, "plain", classify(error=TimeoutError("timed out"), rung="plain"))
        mem.note_ladder(url, ok=False)
    p = mem.profile(url)
    assert p.ladder_losses == 0
    assert not p.capped


def test_one_refusal_in_the_run_makes_the_loss_count(mem):
    url = "https://mixed.example/a"
    for _ in range(CAP_AFTER_LOSSES):
        mem.record(url, "plain", classify(error=TimeoutError("timed out"), rung="plain"))
        mem.record(url, "chrome", classify(status=403, body=CF_PAGE, rung="chrome"))
        mem.note_ladder(url, ok=False)
    assert mem.profile(url).capped


def test_note_ladder_alone_still_counts(mem):
    """Callers that never record attempts keep the old behaviour."""
    for _ in range(CAP_AFTER_LOSSES):
        mem.note_ladder("https://direct.example/a", ok=False)
    assert mem.profile("direct.example").capped


# -- through the real Ladder -----------------------------------------------

@pytest.mark.parametrize("err", TRANSPORT_ERRORS, ids=lambda e: type(e).__name__)
def test_ladder_that_only_times_out_never_caps(mem, err):
    lad = build(mem, **{r.name: FakeFetcher(r.name, error=err) for r in tiers.RUNGS})
    for _ in range(CAP_AFTER_LOSSES + 1):
        with pytest.raises(LadderError):
            lad.fetch("https://flaky.example/a")
    p = mem.profile("flaky.example")
    assert p.ladder_losses == 0
    assert not p.capped


def test_ladder_that_is_refused_still_caps(mem):
    lad = build(mem, **{r.name: FakeFetcher(r.name, status=403, body=CF) for r in tiers.RUNGS})
    for _ in range(CAP_AFTER_LOSSES):
        with pytest.raises(LadderError):
            lad.fetch("https://dead.example/a")
    assert mem.profile("dead.example").capped
