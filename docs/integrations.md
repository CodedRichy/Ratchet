# Integrations

## Crawl4AI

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

`decision.action` is `skipped`, `fetched`, `probed` or `passthrough`. `rc.arun(url, config)` is a drop-in for `crawler.arun` and puts the same decision in `result.metadata["ratchet"]`. It records a Crawl4AI fetch at the `chrome` rung, and `rung=` changes that. The tests run it against a fake crawler only. A fuller script is in `examples/crawl4ai_example.py` in the repository.

## Scrapy

For Scrapy, fetch with ratchet first and parse with Scrapy's own selector:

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

This project has not run the Scrapy or Crawl4AI examples against those libraries, and the third-party calls may differ in your version. `Ladder` is synchronous and not built to be shared across threads. For many domains at once, use `ratchet.pool.FetchPool`, which gives each domain to exactly one worker. See [design notes](README-details.md).

With no parser yet, `ratchet.scrape(url)` returns one `Scraped` (with `.page` and `.result`) or `None`, and `ratchet.crawl(start, max_pages=20, max_depth=1)` yields them.

