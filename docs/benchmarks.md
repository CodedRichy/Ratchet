# Benchmarks

Every run this repository has published, in the order it was made. Dates are from each write-up or from the commit that added it. A thesis that failed stays on the list.

The rules for counting a win were fixed before the head-to-head runs, in [what "best" has to mean](what-best-means.md): at least 25% cheaper per delivered page than a stateless arm, no more than 1 point of delivery lost, zero disallowed fetches, and no more false accepts.

!!! warning "Read this before any number: most of these are bare homepages"
    156 of the 160 URLs in the main benchmark corpus are bare homepages. Hard sites serve their homepage to everyone, because the bot defence lives on search, listing and product pages. Most figures in this repository describe an easier population than the one people build scrapers for.

    The rung-memory and failure-memory runs (1.5%, 75.4%, 68.0%) used that homepage corpus. The hard-tier homepage run (54.0%) used the homepages of 16 hard sites. The [16-URL deep-page run](deep-tier-verdict.md) (57.0%) and the [110-URL rerun](deep110-verdict.md) (does not win) asked for product, listing and article URLs.

<div class="rt-runs" markdown>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-14</span> <span class="rt-stamp rt-stamp--dead">killed</span></p>

**[Rung memory, homepage corpus, 160 domains](validation-verdict.html)**. Remembering which rung won made cost per URL 1.0% worse. The ceiling on any saving was 1.5%. 80.1% of cost went to URLs that failed.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-15</span> <span class="rt-stamp">supported</span></p>

**[Failure memory, homepage corpus, 160 domains](failure-memory-verdict.html)**. On bare homepages, cost per URL fell 75.4% measured, 68.0% with the probe amortised. Success rate up, zero wins lost.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-16</span> <span class="rt-stamp rt-stamp--dead">not supported</span></p>

**[Published sources on capped domains](published-sources-verdict.html)**. 26 of 43 capped domains advertised a sitemap, feed or API. 12 served it. 2 delivered content.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-16</span> <span class="rt-stamp rt-stamp--plain">criterion</span></p>

**[What "best" has to mean](what-best-means.md)**. The win and loss thresholds, written before any comparison ran.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-16</span> <span class="rt-stamp rt-stamp--plain">audit</span></p>

**[Rival source audit](rival-audit.md)**. Neither Crawl4AI 0.9.2 nor Scrapy 2.17.0 keeps cross-run per-domain failure memory. Crawl4AI has a real block classifier.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-16</span> <span class="rt-stamp">wins control</span></p>

**[Head-to-head, 24 hosts](headtohead-verdict.md)**. 34% cheaper than its stateless control with identical delivery. Tied a one-line httpx script on real pages and cost 3.3x it for two passes.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-16</span> <span class="rt-stamp rt-stamp--dead">does not win</span></p>

**[Hard tier, homepages of 16 hard sites](hard-tier-verdict.md)**. 54.0% cheaper than stateless but 3.1 points of delivery lost. Escalation above rung 1 won zero pages.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-16</span> <span class="rt-stamp">wins</span></p>

**[Hard tier, deep pages on the same 16 sites](deep-tier-verdict.md)**. 57.0% cheaper per delivered page than stateless, +3.2 points of delivery. 25-50% more real pages than a naive script at 3.6-11x the cost per page.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-08-16</span> <span class="rt-stamp rt-stamp--dead">proposal dropped</span></p>

**[Honest user-agent at rung 1](honest-ua-verdict.md)**. Identifying as a bot cost 8.5 points of delivery on 199 deep URLs. Rung 1 keeps the browser user-agent.

</div>

<div class="rt-run" markdown>
<p class="rt-run-meta"><span class="rt-date">2026-12-24</span> <span class="rt-stamp rt-stamp--dead">does not win</span></p>

**[110 deep pages on 14 hard sites](deep110-verdict.md)**. The larger rerun of the 16-URL win. On passes 2 and 3, 20.4% cheaper per delivered page than stateless but 2.3 points less delivery, so it fails both halves of the criterion. Pass 3 cost more than the arm with no memory; the cause is not yet measured.

</div>

</div>

## Limits that apply to all of them

- One machine and one IP. IP reputation is uncontrolled.
- Every number was produced by the person who wrote the code being measured.
- No external arm has been executed. Crawl4AI and Scrapy were read from source, never run.
- The hard-tier runs have n=16, where one URL is 6.25 points. The 1-point delivery threshold cannot be resolved until a run reaches n of 100 or more.
- False accepts were judged by ratchet's own `classify`. Read them as lower bounds.

## Reproduce

The scripts are in `bench/`. They obey robots.txt for every arm and wait at least one second between requests to the same host. Raw rows and reports are written to `bench/results/`, which is gitignored. See [contributing](contributing.md) for the politeness rules any new script must follow.
