---
title: ratchet
hide:
  - navigation
---

<div class="rt-hero" markdown>

<p class="rt-kicker">ratchet &middot; alpha</p>

# Your scraper forgets every site that beat it. Ratchet writes it down.

Ratchet is a memory layer for web scrapers. It records which domains beat your scraper, so the next run stops climbing to a browser for a page that has never arrived.
{ .rt-lede }

<p class="rt-chips">
  <span>MIT</span>
  <span>Python 3.10+</span>
  <span>SQLite, one file</span>
  <span>Tests never touch the network</span>
</p>

[Getting started](getting-started.md){ .md-button .md-button--primary }
[How it works](concepts.md){ .md-button }
[Every benchmark](benchmarks.md){ .md-button }

</div>

## Read this before any number

156 of the 160 URLs in the main benchmark corpus are bare homepages. Hard sites serve their homepage to everyone, because the bot defence lives on search, listing and product pages. Most figures in this repository describe an easier population than the one people build scrapers for.

<div class="rt-ledger" markdown>

<div class="rt-entry" markdown>
<span class="rt-label">Homepage corpus, 160 domains</span>
<span class="rt-figure">68%</span>

Failure memory cut cost per URL by 68% at steady state, against a stateless control arm that did not move. The measured drop was 75.4%. The 68% figure amortises the probe that re-tests a capped domain every tenth run, and it is the one the write-up says to quote. The success rate went up and no wins were lost. [The run](failure-memory-verdict.html)
</div>

<div class="rt-entry" markdown>
<span class="rt-label">16 hard sites, real pages</span>
<span class="rt-figure">57%</span>

On product, listing and article pages from 16 hard commercial sites, ratchet was 57.0% cheaper per delivered page than its stateless control arm, and delivery went up by 3.2 points. The cap did not cost a page. That run had n=16, one machine and one IP. [The run and its limits](deep-tier-verdict.md). A larger rerun on 110 pages from 14 hard sites, on 24 December 2026, did not win: 20.4% cheaper but 2.3 points less delivery, and pass 3 cost more than no memory at all. [That run](deep110-verdict.md).
</div>

</div>

Ratchet also costs more than a naive script until the cap engages. The cap needs two whole-ladder losses, so a corpus crawled once pays full escalation cost and gets nothing back. In a 24-host head-to-head it cost 3.3x a one-line httpx call for two passes and reached parity on the third. [That run](headtohead-verdict.md).

## Quickstart

```bash
git clone https://github.com/CodedRichy/Ratchet.git
cd Ratchet
pip install -e ".[rung1]"
python -c "import ratchet; print(ratchet.report())"
```

```python
from ratchet import Ladder

with Ladder() as lad:
    r = lad.fetch("https://example.com")
    print(r.status, r.rung, r.cost_units)
```

Hand `r.body` to whatever parser you already use. [The full first run](getting-started.md).

## What it does

- **Failure memory.** A domain that loses the whole ladder twice in a row is capped at the best rung that ever returned a page. Any success clears the streak, and every tenth run under a cap ignores it. [Concepts](concepts.md#failure-memory-and-the-cap)
- **Classified failures.** `classify()` names what happened (challenge, captcha, empty render, rate limit, soft 404 and others) and returns the action the ladder takes next. [Concepts](concepts.md#typed-outcomes)
- **An escalation ladder.** httpx, curl_cffi, Patchright, Camoufox and an optional paid unlocker. All optional installs. Ratchet uses the rungs you have.
- **Rung 0.** An HTTP cache that follows the origin's caching headers and never invents freshness.
- **Receipts and budgets.** A hash-chained JSONL line per fetch, a spend cap checked before each attempt, and a pool that gives each domain to one worker.
- **Consent.** robots.txt with an RFC 9309 matcher. An unreachable robots.txt is treated as a disallow.

## What it does not do

Ratchet fetches bytes. It ships no markdown generation, no LLM extraction and no async API. It has never called a paid unlocker against a real service. [What is not built](roadmap.md).

## Integrations

Ratchet sits under Crawl4AI, Scrapy or a plain parser. Crawl4AI users get `RatchetCrawler`, a wrapper shipped in 0.1.0 and tested against a fake crawler only. There is no Scrapy middleware. [Integrations](integrations.md).

## Contributing and licence

Bug reports, fixes and new benchmark cases are welcome. [Contributing](contributing.md). Released under the MIT licence.
