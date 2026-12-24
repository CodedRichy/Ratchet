<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-wordmark-dark.svg">
    <img alt="ratchet" src="assets/logo-wordmark-light.svg" width="360">
  </picture>
</p>

<p align="center">A memory layer for web scrapers. It remembers which sites beat you, so the next run stops climbing for pages that never arrive.</p>

<p align="center">
    <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-yellow.svg"></a>
    <img alt="Python 3.10+" src="https://img.shields.io/badge/python-%3E%3D3.10-blue.svg">
    <img alt="tests" src="https://github.com/CodedRichy/Ratchet/actions/workflows/tests.yml/badge.svg">
    <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-orange.svg">
</p>

<h4 align="center">
    <a href="https://codedrichy.github.io/Ratchet/">Docs</a> |
    <a href="docs/benchmarks.md">Benchmarks</a> |
    <a href="CONTRIBUTING.md">Contributing</a>
</h4>

Ratchet records which domains beat your scraper. A domain that loses the whole ladder twice in a row gets capped, and the next run skips the browser rungs for it. Crawl4AI and Scrapy keep no cross-run memory of a domain that beat them, read from their source, [with line numbers](docs/rival-audit.md).

Ratchet sits underneath your scraper. It fetches the page, and you hand `r.body` to whatever parser you already use.

<p align="center"><img alt="How ratchet decides, per host: memory check, pin a capped host to its best rung, fetch, classify even on a 200, record" src="assets/how-it-works.svg" width="900"></p>

## Quickstart

Python 3.10+ and SQLite. Install from a clone, with the extras you want:

```bash
git clone https://github.com/CodedRichy/Ratchet.git
cd Ratchet
pip install -e ".[rung1]"      # httpx. Add [rung2] for curl_cffi, [all] for the browsers
python -c "import ratchet; print(ratchet.report())"
```

`ratchet.report()` lists which rungs are installed on your machine.

First scrape:

```python
from ratchet import Ladder

with Ladder() as lad:
    r = lad.fetch("https://example.com")
    print(r.status, r.rung, r.cost_units)
```

By default a `Ladder` obeys robots.txt, waits 1 second between requests to the same domain, and keeps its memory in `.ratchet/memory.db` and its HTTP cache in `.ratchet/cache.db` under the current directory. Back up the memory file. It is the part that compounds.

The fields you will use on a `Result`:

- `r.body`: the page as text
- `r.final_url`: the URL after redirects, or `None`
- `r.status`, `r.headers`
- `r.rung`, `r.cost_units`, `r.spend_usd`: how the page was obtained and what it cost

When `fetch` cannot get a page, it raises `LadderError`. Pass `raise_on_failure=False` to get `None` instead. It raises `RobotsDenied` when robots.txt disallows the URL, even with `raise_on_failure=False`, and `PurposeDenied` when you declared a `purpose` and the site said no to it.

### See it work

`examples/demo_failure_memory.py` fetches the same five URLs four times. Two of them always refuse. After two losses in a row each one is capped, and the 403 host stops climbing to the costlier rung. This is real output from 24 December 2026. The saving here is small because the demo stops at rung 2, below the browser rungs where a cap saves the most.

<p align="center"><img alt="Terminal output of four passes: the two refusing hosts are capped from pass 2 and total cost drops from 8.2 to 7.0 units" src="assets/demo.svg" width="900"></p>

### Use with Crawl4AI

`RatchetCrawler` wraps an `AsyncWebCrawler` and puts ratchet's per-host failure memory in front of it. Install the extra with `pip install -e ".[crawl4ai]"`.

```python
import asyncio
from crawl4ai import AsyncWebCrawler
from ratchet.integrations.crawl4ai import RatchetCrawler

async def main():
    async with RatchetCrawler(AsyncWebCrawler(), memory_path="crawl.ratchet.db") as rc:
        result, decision = await rc.arun_decided("https://example.com/")
        print(result.success, decision.action, decision.reason)

asyncio.run(main())
```

What it does on each call:

- If the host lost twice in a row, Crawl4AI is not called. You get a result with `success=False` and an `error_message` that starts with `ratchet: skipped`. After 10 skipped calls the next one goes through as a probe, and again every 10 calls after that. A probe that wins lifts the cap.
- Otherwise it calls `crawler.arun`, runs ratchet's `classify` on the HTML and records the outcome in memory. A block page served with status 200 counts as a failure. If Crawl4AI said `success=True` for it, the result is flipped to `success=False` with an `error_message` that starts with `ratchet: rejected`.
- `raw:` and `file:` URLs, robots.txt refusals, Crawl4AI cache hits and deep crawls pass through without touching memory. A 404 is recorded but never counts towards capping a host. A missing browser is read as a local fault and teaches memory nothing.

`decision.action` is `skipped`, `fetched`, `probed` or `passthrough`. `rc.arun(url, config)` is a drop-in for `crawler.arun` and puts the same decision in `result.metadata["ratchet"]`. It records a Crawl4AI fetch at the `chrome` rung, and `rung=` changes that. The tests run it against a fake crawler only. A fuller script is in [examples/crawl4ai_example.py](examples/crawl4ai_example.py).

## Features

- **Failure memory and a cap.** A domain that loses the whole ladder twice in a row is capped at the best rung that ever returned a page. Any success clears the streak. Every 10th run under a cap ignores it and probes. [Concepts](docs/concepts.md#failure-memory-and-the-cap)
- **Timeouts never cap a host.** A host that only ever times out or resets is never capped. Timeouts, DNS misses, resets and proxy faults are treated as inconclusive: the site refused nothing, so they are kept as history and cost but do not count as a loss.
- **Block detection on 200 responses.** `classify()` reads the body as well as the status and returns a typed outcome such as `challenge`, `captcha`, `empty_render`, `rate_limited`, `interstitial` or `ok_thin`, plus the action to take next. A block page served with status 200 counts as a failure. [Concepts](docs/concepts.md#typed-outcomes)
- **Vendor patterns adapted from Crawl4AI.** The block-page patterns in `ratchet/vendor_patterns.py` are adapted from Crawl4AI 0.9.6 (Apache 2.0). Credit and the list of changes are in [NOTICE](NOTICE).
- **robots.txt obeyed.** An RFC 9309 matcher runs before every fetch. An unreachable robots.txt is treated as a disallow.
- **An escalation ladder.** httpx, curl_cffi, Patchright, Camoufox and an optional paid unlocker. All are optional installs, and ratchet uses the rungs you have.

## Results

Read this before any number. 156 of the 160 URLs in the main benchmark corpus are bare homepages. Hard sites serve their homepage to everyone, because the bot defence lives on search, listing and product pages. Most figures in this repository describe an easier population than the one people build scrapers for.

On that homepage corpus, failure memory cut cost per URL by 68% at steady state against a stateless control arm, and the success rate went up with no wins lost. The measured drop was 75.4%. The 68% figure amortises the probe that re-tests a capped domain every tenth run, and it is the one to quote. [Full result and method](docs/failure-memory-verdict.html).

<p align="center"><img alt="Cost per URL over three passes: failure memory falls from 8.03 to 1.98 rung units while the stateless control stays at 8.35" src="assets/results-chart.svg" width="760"></p>

On the hard tier of that corpus, escalation above rung 1 won zero pages. A one-line httpx call delivered the same 7 real pages for 16 units that ratchet spent 218 to get. [What that run showed](docs/hard-tier-verdict.md).

The same 16 hard commercial sites were then measured on real product, listing and article pages. That is where the ladder first earned its keep:

- Ratchet delivered 25-50% more real pages than a status-code-believing script, at 3.6-11x the cost per page.
- It took zero false accepts against that script's 2 per pass.
- A third of what the script reported as success on hard pages was a block page or a soft 404.
- Against its own stateless control arm, ratchet was 57.0% cheaper per delivered page.

That run had n=16, one machine and one IP. False accepts were judged by ratchet's own `classify`, so read them as lower bounds. Whether the trade is worth taking depends on what a page is worth to you. [The run and its limits](docs/deep-tier-verdict.md).

A larger rerun on 24 December 2026, with 110 real pages from 14 hard sites, did not win. On repeat passes ratchet was 20.4% cheaper per delivered page than the stateless arm but delivered 2.3 points less, and on pass 3 it cost more than the arm with no memory. The cause is not yet measured. [The 110-page run](docs/deep110-verdict.md).

Every run is listed in [docs/benchmarks.md](docs/benchmarks.md).

## What it does not do

- Ratchet costs more than a naive script until the cap engages. The cap needs two whole-ladder losses, so a corpus crawled once pays full escalation cost and gets nothing back. In a 24-host head-to-head it cost 3.3x a one-line httpx call for two passes. [That run](docs/headtohead-verdict.md).
- It fetches bytes. There is no markdown generation, no LLM extraction and no async API.
- It has never called a paid unlocker against a real service.
- It has not been run against Crawl4AI or Scrapy on the same corpus. Both were read from source only.
- It ships no Scrapy middleware.

## Integrations

Crawl4AI gets the wrapper above. For Scrapy, fetch with ratchet first and parse with Scrapy's own selector:

```python
from scrapy import Selector
from ratchet import Ladder, RobotsDenied

urls = ["https://example.com/a", "https://example.com/b"]

with Ladder(memory="crawl.ratchet.db") as lad:
    for url in urls:
        try:
            r = lad.fetch(url, raise_on_failure=False)
        except RobotsDenied:
            continue
        if r is None:
            continue          # every rung lost; memory has recorded it
        sel = Selector(text=r.body)
        print(r.final_url or url, sel.css("title::text").get())
```

Do not call `lad.fetch` from inside a running spider. It blocks, and a Scrapy spider runs on Twisted's event loop, so one slow fetch stalls the whole crawl. Run ratchet as a separate step before Scrapy parses.

This project has not run the Scrapy or Crawl4AI examples against those libraries, and the third-party calls may differ in your version. `Ladder` is synchronous and not built to be shared across threads. For many domains at once, use `ratchet.pool.FetchPool`, which gives each domain to exactly one worker. See [docs/README-details.md](docs/README-details.md).

With no parser yet, `ratchet.scrape(url)` returns one `Scraped` (with `.page` and `.result`) or `None`, and `ratchet.crawl(start, max_pages=20, max_depth=1)` yields them.

## Contributing

Bugs and feature requests go in GitHub issues. Read [CONTRIBUTING.md](CONTRIBUTING.md) first. This project follows a [Code of Conduct](CODE_OF_CONDUCT.md), and security reports go through [SECURITY.md](SECURITY.md).

## Roadmap

Alpha. Not built yet: the DOM skeletoniser, the extract compiler, embedding-based drift repair and an async API. Not measured yet: real vendor dollar costs, and a hard-page benchmark at n of 100 or more. The full list is in [docs/roadmap.md](docs/roadmap.md).

## License

MIT. See [LICENSE](LICENSE). The patterns adapted from Crawl4AI are Apache 2.0 and are credited in [NOTICE](NOTICE).
