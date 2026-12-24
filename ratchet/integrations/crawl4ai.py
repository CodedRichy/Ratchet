"""Ratchet's per-host failure memory in front of Crawl4AI.

Crawl4AI keeps no memory of a host that beat it. Run 400 against a blocked
site launches the browser, waits out the anti-bot retries and loses, exactly
the way run 1 did. RatchetCrawler wraps an AsyncWebCrawler and adds the one
thing ratchet measured as paying off: once a host has lost twice running, stop
sending the browser there, and re-try it every PROBE_CAP_EVERY-th run in case
the site changed its mind.

    async with RatchetCrawler(AsyncWebCrawler(), memory_path="crawl.ratchet.db") as rc:
        result, decision = await rc.arun_decided(url)

What it relies on in Crawl4AI 0.9.6 (read from the source, not the docs):

- ``AsyncWebCrawler.arun(self, url, config=None, **kwargs)`` returns a
  ``CrawlResultContainer`` (crawl4ai/async_webcrawler.py lines 217-222). The
  container delegates attribute reads to its first result
  (crawl4ai/models.py lines 319-323) but stores its own attribute writes, so
  this module edits the inner result (``container._results[0]``, models.py
  lines 299-305).
- ``CrawlResult`` fields used: ``url``, ``html``, ``success``,
  ``status_code``, ``error_message``, ``response_headers``, ``metadata``,
  ``cache_status``, ``crawl_stats`` (crawl4ai/models.py lines 131-171).
  ``metadata`` is a plain ``Optional[dict]`` field, which is where the
  decision goes, under ``metadata["ratchet"]``.
- A robots.txt refusal comes back as ``status_code=403`` with
  ``error_message="Access denied by robots.txt"`` and an ``X-Robots-Status``
  header (async_webcrawler.py lines 393-407). The site refused nothing, so it
  is passed through and never charged as a host failure.
- ``CrawlerRunConfig.fallback_fetch_function`` (crawl4ai/async_configs.py
  line 2041) runs after every retry is blocked (async_webcrawler.py lines
  559-613), and when it returns any HTML the result is forced to
  ``success=True, status_code=200`` (lines 609-610) and the block check is
  skipped (lines 621-639). A fallback that hands back a challenge page is
  therefore reported as a success. Ratchet classifies the HTML itself, so that
  case is caught here and rejected.
- Any exception inside ``arun`` becomes ``CrawlResult(html="",
  success=False, error_message=...)`` (async_webcrawler.py lines 734-737).
  A missing Playwright browser shows up that way; ratchet's classifier reads
  it as a local fault, which teaches memory nothing.
- ``deep_crawl_strategy`` (async_configs.py line 2029) turns arun into a
  multi-page crawl. Those runs are passed through untouched: one decision per
  call cannot describe many hosts.

Memory semantics are ratchet's own (ratchet.memory): ``Profile.capped`` and
``Profile.probing_cap`` decide skip versus fetch, ``Memory.record`` stores the
attempt, ``Memory.note_ladder`` keeps the loss streak and sets the cap, and
``Memory.uncap`` lifts it when a probe wins. One deliberate difference from
the Ladder: a 404/410 is recorded but never counts towards capping the host,
because here a cap skips the whole host, and two dead links say nothing about
whether the host blocks you.

crawl4ai is an optional extra (``pip install -e ".[crawl4ai]"``). Importing
this module never imports it; only ``RatchetCrawler.launch()`` needs it.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .. import tiers
from ..classify import Outcome, Verdict, classify
from ..memory import DEFAULT_PATH, Memory, domain_of

__all__ = ["DEFAULT_RUNG", "Decision", "RatchetCrawler"]

# Crawl4AI drives a full Chromium through Playwright: ratchet's "chrome" rung.
DEFAULT_RUNG = "chrome"

# Recorded as an attempt, never as a loss against the host. See module docstring.
_NOT_A_HOST_FAILURE = frozenset({Outcome.NOT_FOUND})

_INSTALL_HINT = (
    "crawl4ai is not installed. Install the extra: pip install -e \".[crawl4ai]\" "
    "(from a clone of ratchet), i.e. ratchet[crawl4ai]."
)


@dataclass(frozen=True)
class Decision:
    """Why ratchet did what it did with one URL.

    action:
      "skipped"     -- host is capped; Crawl4AI was not called
      "probed"      -- host is capped, but this is the periodic re-try
      "fetched"     -- normal run; Crawl4AI was called and the result judged
      "passthrough" -- not ratchet's business (raw:/file: URL, robots.txt
                       refusal, cache hit, deep crawl); memory untouched
    """

    action: str
    reason: str
    domain: str
    outcome: str | None = None      # ratchet Outcome value, when judged
    ok: bool | None = None          # ratchet's verdict on the page
    rejected: bool = False          # Crawl4AI said success, ratchet said no
    recorded: bool = False          # did this call write to memory
    crawl4ai_success: bool | None = None
    signals: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _SkipResult:
    """CrawlResult-shaped stand-in, used only when crawl4ai is not importable."""

    url: str
    html: str = ""
    success: bool = False
    status_code: int | None = None
    error_message: str | None = None
    response_headers: dict | None = None
    metadata: dict | None = None
    crawl_stats: dict | None = None
    cache_status: str | None = None
    markdown: str | None = None
    cleaned_html: str | None = None
    extracted_content: str | None = None


def _skip_result(url: str, message: str) -> Any:
    try:
        from crawl4ai.models import CrawlResult
    except ImportError:
        return _SkipResult(url=url, error_message=message)
    return CrawlResult(url=url, html="", success=False, error_message=message)


def _inner(result: Any) -> Any:
    """The CrawlResult inside a CrawlResultContainer, or the object itself."""
    results = getattr(result, "_results", None)
    if isinstance(results, list) and results:
        return results[0]
    return result


def _annotate(result: Any, decision: Decision) -> None:
    target = _inner(result)
    meta = dict(getattr(target, "metadata", None) or {})
    meta["ratchet"] = decision.as_dict()
    target.metadata = meta


def _passthrough_reason(url: str, config: Any, page: Any) -> str | None:
    """Reasons a result must not teach memory anything about the host."""
    if url.startswith(("raw:", "file:")):
        return "not a web URL (raw: or file:)"
    if config is not None and getattr(config, "deep_crawl_strategy", None):
        return "deep crawl: many pages per call, one decision cannot describe them"
    if page is None:
        return None
    headers = getattr(page, "response_headers", None) or {}
    if any(k.lower() == "x-robots-status" for k in headers) or (
        getattr(page, "error_message", None) or ""
    ).startswith("Access denied by robots.txt"):
        return "Crawl4AI refused on robots.txt; the site was not asked"
    cache = getattr(page, "cache_status", None) or ""
    if cache.startswith("hit"):
        return f"served from Crawl4AI's cache ({cache})"
    return None


class RatchetCrawler:
    """Wrap a Crawl4AI crawler with ratchet's per-host failure memory.

    ``crawler`` is anything with ``async arun(url, config=None, **kwargs)``,
    normally an ``AsyncWebCrawler``. Pass ``memory`` to share an open
    ``Memory``, or ``memory_path`` to have one opened (and closed) here.
    ``rung`` is the ratchet rung a Crawl4AI fetch is recorded at.
    """

    def __init__(
        self,
        crawler: Any,
        *,
        memory: Memory | None = None,
        memory_path: str | Path = DEFAULT_PATH,
        rung: str | int = DEFAULT_RUNG,
        reject_blocked: bool = True,
    ) -> None:
        self.crawler = crawler
        self._owns_memory = memory is None
        self.memory = memory if memory is not None else Memory(memory_path)
        self.rung = tiers.get(rung)
        self.reject_blocked = reject_blocked

    @classmethod
    def launch(cls, browser_config: Any = None, **kwargs: Any) -> RatchetCrawler:
        """Build the AsyncWebCrawler too. The only place crawl4ai is imported."""
        try:
            from crawl4ai import AsyncWebCrawler
        except ImportError as exc:
            raise ImportError(_INSTALL_HINT) from exc
        return cls(AsyncWebCrawler(config=browser_config), **kwargs)

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        if self._owns_memory:
            self.memory.close()

    def __enter__(self) -> RatchetCrawler:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    async def __aenter__(self) -> RatchetCrawler:
        enter = getattr(self.crawler, "__aenter__", None)
        if enter is not None:
            await enter()
        return self

    async def __aexit__(self, *exc: object) -> None:
        try:
            leave = getattr(self.crawler, "__aexit__", None)
            if leave is not None:
                await leave(*exc)
        finally:
            self.close()

    # -- the middleware ----------------------------------------------------

    async def arun(self, url: str, config: Any = None, **kwargs: Any) -> Any:
        """Drop-in for ``crawler.arun``. The decision is in ``metadata["ratchet"]``."""
        result, _ = await self.arun_decided(url, config, **kwargs)
        return result

    async def arun_decided(
        self, url: str, config: Any = None, **kwargs: Any
    ) -> tuple[Any, Decision]:
        """Like ``arun``, but also returns the Decision explaining the result."""
        early = _passthrough_reason(url, config, None)
        if early:
            result = await self.crawler.arun(url, config=config, **kwargs)
            decision = Decision(action="passthrough", reason=early, domain="")
            _annotate(result, decision)
            return result, decision

        domain = domain_of(url)
        profile = self.memory.profile(url)
        capped = profile.capped
        if capped and not profile.probing_cap:
            # Counts as a run under the cap, which is what brings the probe
            # round. note_ladder also bumps the loss count, but a capped
            # host's loss count changes nothing until the cap is lifted, and
            # lifting it (uncap, or a winning probe) resets it.
            self.memory.note_ladder(url, ok=False, capped=True)
            reason = (
                f"host {domain} is capped: it lost every run twice in a row "
                f"(last outcome: {profile.last_outcome or 'unknown'}); "
                f"re-tried every few runs, or lift it with Memory.uncap()"
            )
            decision = Decision(action="skipped", reason=reason, domain=domain,
                                outcome=profile.last_outcome, ok=False)
            result = _skip_result(url, f"ratchet: skipped. {reason}")
            _annotate(result, decision)
            return result, decision

        started = time.perf_counter()
        result = await self.crawler.arun(url, config=config, **kwargs)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        page = _inner(result)
        action = "probed" if capped else "fetched"

        later = _passthrough_reason(url, config, page)
        if later:
            decision = Decision(action="passthrough", reason=later, domain=domain,
                                crawl4ai_success=getattr(page, "success", None))
            _annotate(result, decision)
            return result, decision

        verdict = self._judge(url, page)
        c4a_ok = bool(getattr(page, "success", False))
        recorded = verdict.outcome is not Outcome.LOCAL_FAULT
        if recorded:
            html = getattr(page, "html", None) or ""
            self.memory.record(
                url, self.rung, verdict,
                status=getattr(page, "status_code", None),
                elapsed_ms=elapsed_ms,
                body_bytes=len(html.encode("utf-8", "replace")),
            )
            if verdict.ok or verdict.outcome not in _NOT_A_HOST_FAILURE:
                self.memory.note_ladder(url, ok=verdict.ok, capped=capped)
            if capped and verdict.ok:
                # The probe won. record() only lifts a cap when the winning
                # rung is above the ceiling; here the whole host was being
                # skipped, so any win means it is fetchable again.
                self.memory.uncap(url)

        rejected = self.reject_blocked and c4a_ok and not verdict.ok
        decision = Decision(
            action=action,
            reason=verdict.reason,
            domain=domain,
            outcome=verdict.outcome.value,
            ok=verdict.ok,
            rejected=rejected,
            recorded=recorded,
            crawl4ai_success=c4a_ok,
            signals=list(verdict.signals),
        )
        if rejected:
            page.success = False
            page.error_message = f"ratchet: rejected. {verdict}"
        _annotate(result, decision)
        return result, decision

    def _judge(self, url: str, page: Any) -> Verdict:
        status = getattr(page, "status_code", None)
        html = getattr(page, "html", None) or ""
        if status is None and not html:
            # No HTTP answer at all: judge Crawl4AI's error text, which is
            # where a dead host, a timeout or a missing browser shows up.
            error = getattr(page, "error_message", None) or "crawl4ai returned no page"
            return classify(error=error, rung=self.rung.level, url=url)
        return classify(
            status=status,
            body=html,
            headers=getattr(page, "response_headers", None),
            rung=self.rung.level,
            url=url,
        )
