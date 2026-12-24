"""RatchetCrawler: Ratchet's per-host failure memory in front of Crawl4AI.

Every test drives a fake crawler. Crawl4AI is never imported here and no test
opens a socket: the fake's arun() returns canned result objects shaped like
crawl4ai.models.CrawlResult (url, html, success, status_code, error_message,
response_headers, metadata).
"""

from __future__ import annotations

import asyncio
import importlib
import sys
from dataclasses import dataclass, field
from typing import Any

import pytest

from ratchet import Memory, Outcome
from ratchet.memory import PROBE_CAP_EVERY

REAL_PAGE = (
    "<html><head><title>Field guide to thylacines</title></head><body>"
    "<h1>Field guide to thylacines</h1>"
    + "<p>The thylacine was a carnivorous marsupial native to Tasmania. " * 40
    + "</p></body></html>"
)

# Served with status 200. Crawl4AI's own is_blocked() is not consulted by the
# fake, so this is exactly the case where a caller sees success=True and a
# challenge page.
BLOCK_PAGE_200 = (
    "<html><head><title>Just a moment...</title></head><body>"
    "<div id='cf-challenge-running'>Checking your browser before accessing "
    "example.com.</div><script src='/cdn-cgi/challenge-platform/h/b/orchestrate/"
    "jsch/v1'></script></body></html>"
)


@dataclass
class FakeResult:
    url: str
    html: str = ""
    success: bool = True
    status_code: int | None = 200
    error_message: str | None = None
    response_headers: dict | None = None
    metadata: dict | None = None
    crawl_stats: dict | None = None
    cache_status: str | None = None


@dataclass
class FakeCrawler:
    """Stands in for AsyncWebCrawler. Records every URL it is asked for."""

    pages: dict[str, FakeResult] = field(default_factory=dict)
    default: FakeResult | None = None
    calls: list[str] = field(default_factory=list)

    async def arun(self, url: str, config: Any = None, **kwargs: Any) -> FakeResult:
        self.calls.append(url)
        template = self.pages.get(url, self.default)
        assert template is not None, f"fake has no page for {url}"
        return FakeResult(**{**template.__dict__, "url": url, "metadata": None})


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mem(tmp_path):
    m = Memory(tmp_path / "memory.db")
    yield m
    m.close()


def blocked_crawler() -> FakeCrawler:
    return FakeCrawler(default=FakeResult(url="", html=BLOCK_PAGE_200, status_code=200))


def cap_host(rc, host: str = "https://blocked.example") -> None:
    """Lose the host twice through the middleware, which is what caps it."""
    for i in range(2):
        run(rc.arun(f"{host}/page/{i}"))


# ---------------------------------------------------------------- import


def test_module_imports_and_skips_without_crawl4ai(monkeypatch, tmp_path):
    # None in sys.modules makes `import crawl4ai` raise ImportError, which is
    # what a machine without the extra sees.
    monkeypatch.setitem(sys.modules, "crawl4ai", None)
    monkeypatch.setitem(sys.modules, "crawl4ai.models", None)
    monkeypatch.delitem(sys.modules, "ratchet.integrations.crawl4ai", raising=False)
    mod = importlib.import_module("ratchet.integrations.crawl4ai")

    fake = blocked_crawler()
    with mod.RatchetCrawler(fake, memory_path=tmp_path / "m.db") as rc:
        cap_host(rc)
        out = run(rc.arun("https://blocked.example/next"))
    assert out.success is False
    assert out.metadata["ratchet"]["action"] == "skipped"
    assert len(fake.calls) == 2


def test_launch_without_crawl4ai_raises_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "crawl4ai", None)
    from ratchet.integrations.crawl4ai import RatchetCrawler

    with pytest.raises(ImportError, match=r"ratchet\[crawl4ai\]"):
        RatchetCrawler.launch()


# ---------------------------------------------------------------- skipping


def test_known_loser_host_is_skipped_without_calling_crawl4ai(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = blocked_crawler()
    rc = RatchetCrawler(fake, memory=mem)
    cap_host(rc)
    assert mem.profile("blocked.example").capped

    result, decision = run(rc.arun_decided("https://blocked.example/another"))

    assert fake.calls == ["https://blocked.example/page/0", "https://blocked.example/page/1"]
    assert decision.action == "skipped"
    assert decision.domain == "blocked.example"
    assert "capped" in decision.reason
    assert result.success is False
    assert result.html == ""
    assert result.url == "https://blocked.example/another"
    assert result.error_message.startswith("ratchet: skipped")
    assert result.metadata["ratchet"]["action"] == "skipped"


def test_other_hosts_are_not_skipped(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = blocked_crawler()
    fake.pages["https://fine.example/"] = FakeResult(url="", html=REAL_PAGE)
    rc = RatchetCrawler(fake, memory=mem)
    cap_host(rc)

    out = run(rc.arun("https://fine.example/"))
    assert out.success is True
    assert fake.calls[-1] == "https://fine.example/"


def test_probe_run_still_fetches_a_capped_host(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = blocked_crawler()
    rc = RatchetCrawler(fake, memory=mem)
    cap_host(rc)
    before = len(fake.calls)

    actions = [run(rc.arun_decided(f"https://blocked.example/q/{i}"))[1].action
               for i in range(PROBE_CAP_EVERY + 1)]

    # Memory's own rule: capped_runs starts at 0 when the cap is set and the
    # probe fires when it reaches PROBE_CAP_EVERY.
    assert actions[:PROBE_CAP_EVERY] == ["skipped"] * PROBE_CAP_EVERY
    assert actions[PROBE_CAP_EVERY] == "probed"
    assert len(fake.calls) == before + 1


def test_probe_that_wins_lifts_the_cap(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = blocked_crawler()
    rc = RatchetCrawler(fake, memory=mem)
    cap_host(rc)
    for i in range(PROBE_CAP_EVERY):
        run(rc.arun(f"https://blocked.example/q/{i}"))

    fake.default = FakeResult(url="", html=REAL_PAGE)   # the site fixed itself
    _, decision = run(rc.arun_decided("https://blocked.example/probe"))
    assert decision.action == "probed"
    assert decision.ok is True
    assert not mem.profile("blocked.example").capped

    _, after = run(rc.arun_decided("https://blocked.example/next"))
    assert after.action == "fetched"


# ---------------------------------------------------------------- classifying


def test_200_block_page_is_recorded_as_failure_and_rejected(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = blocked_crawler()
    rc = RatchetCrawler(fake, memory=mem)

    result, decision = run(rc.arun_decided("https://blocked.example/a"))

    assert decision.action == "fetched"
    assert decision.ok is False
    assert decision.rejected is True
    assert decision.outcome == Outcome.CHALLENGE.value
    # Crawl4AI's verdict is kept for the caller; ours replaces it on the result.
    assert result.success is False
    assert result.metadata["ratchet"]["crawl4ai_success"] is True
    assert result.error_message.startswith("ratchet: rejected")

    p = mem.profile("blocked.example")
    assert p.ladder_losses == 1
    assert p.last_outcome == Outcome.CHALLENGE.value
    assert p.total_fetches == 1


def test_real_page_is_recorded_as_success_and_clears_the_streak(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = blocked_crawler()
    fake.pages["https://mixed.example/good"] = FakeResult(url="", html=REAL_PAGE)
    rc = RatchetCrawler(fake, memory=mem)

    run(rc.arun("https://mixed.example/bad"))
    assert mem.profile("mixed.example").ladder_losses == 1

    result, decision = run(rc.arun_decided("https://mixed.example/good"))

    assert decision.ok is True
    assert decision.rejected is False
    assert result.success is True
    assert result.error_message is None
    p = mem.profile("mixed.example")
    assert p.ladder_losses == 0
    assert p.last_outcome == Outcome.OK.value
    assert p.rung == 3          # recorded at the browser rung by default
    assert not p.capped


def test_a_win_between_losses_keeps_the_host_uncapped(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = blocked_crawler()
    fake.pages["https://mixed.example/good"] = FakeResult(url="", html=REAL_PAGE)
    rc = RatchetCrawler(fake, memory=mem)

    for url in ("https://mixed.example/bad1", "https://mixed.example/good",
                "https://mixed.example/bad2"):
        run(rc.arun(url))
    assert not mem.profile("mixed.example").capped


def test_local_fault_teaches_memory_nothing(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = FakeCrawler(default=FakeResult(
        url="", html="", success=False, status_code=None,
        error_message="BrowserType.launch: Executable doesn't exist at /ms-playwright"))
    rc = RatchetCrawler(fake, memory=mem)

    for i in range(3):
        _, decision = run(rc.arun_decided(f"https://site.example/{i}"))
    assert decision.outcome == Outcome.LOCAL_FAULT.value
    assert decision.recorded is False
    p = mem.profile("site.example")
    assert p.total_fetches == 0 and not p.capped


def test_robots_refusal_is_not_a_host_failure(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    # The exact shape Crawl4AI 0.9.6 returns when check_robots_txt refuses.
    fake = FakeCrawler(default=FakeResult(
        url="", html="", success=False, status_code=403,
        error_message="Access denied by robots.txt",
        response_headers={"X-Robots-Status": "Blocked by robots.txt"}))
    rc = RatchetCrawler(fake, memory=mem)

    for i in range(3):
        _, decision = run(rc.arun_decided(f"https://polite.example/{i}"))
    assert decision.action == "passthrough"
    assert decision.recorded is False
    assert not mem.profile("polite.example").capped


def test_404s_do_not_cap_a_host(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = FakeCrawler(default=FakeResult(
        url="", html="<html><body><h1>Not found</h1></body></html>",
        success=True, status_code=404))
    rc = RatchetCrawler(fake, memory=mem)

    for i in range(3):
        run(rc.arun(f"https://links.example/dead/{i}"))
    assert not mem.profile("links.example").capped


def test_raw_html_urls_bypass_memory(mem):
    from ratchet.integrations.crawl4ai import RatchetCrawler

    fake = FakeCrawler(default=FakeResult(url="", html=BLOCK_PAGE_200))
    rc = RatchetCrawler(fake, memory=mem)

    _, decision = run(rc.arun_decided("raw:<html>hi</html>"))
    assert decision.action == "passthrough"
    assert decision.recorded is False
    assert len(fake.calls) == 1
