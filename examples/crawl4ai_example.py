"""Crawl4AI with ratchet's per-host failure memory in front of it.

Needs the extra:  pip install -e ".[crawl4ai]"   then  crawl4ai-setup
Run:              python examples/crawl4ai_example.py

Not run by the test suite: it launches a real browser and hits the network.
Run it twice. On the second run, any host that lost both times on the first
run is skipped without launching a page for it.
"""

import asyncio

from crawl4ai import AsyncWebCrawler

from ratchet.integrations.crawl4ai import RatchetCrawler

URLS = [
    "https://example.com/",
    "https://example.org/",
]


async def main() -> None:
    async with RatchetCrawler(AsyncWebCrawler(), memory_path="crawl.ratchet.db") as rc:
        for url in URLS:
            result, decision = await rc.arun_decided(url)
            if result.success:
                print(f"ok      {url}  {len(result.markdown or '')} chars of markdown")
            else:
                # decision.action: skipped / fetched / probed / passthrough
                print(f"{decision.action:<7} {url}  {decision.outcome}: {decision.reason}")


if __name__ == "__main__":
    asyncio.run(main())
