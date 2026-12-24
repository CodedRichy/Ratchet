# Comparison

Everything on this page comes from one audit of crawl4ai 0.9.2 and scrapy 2.17.0, downloaded as wheels and read from source. Nothing was installed or executed. Every claim in the [full audit](rival-audit.md) carries a file and line number so it can be checked, and shown wrong when these libraries move.

Firecrawl was not audited. It is a hosted service and cannot be read the same way.

| | Crawl4AI 0.9.2 | Scrapy 2.17.0 | ratchet |
|---|---|---|---|
| Cross-run per-domain failure memory | No. Its database is keyed by URL, and the read path never inspects the `success` column. A per-domain fail counter exists in memory and dies with the process. | No. The dupefilter is written on enqueue, before any fetch, so a failed URL is suppressed on resume. | Yes. Two whole-ladder losses cap a domain. |
| Cost model | None. Resource accounting is RAM, and it throttles concurrency. | None. A grep for cost, price and budget finds nothing. | Rung units and dollars per attempt, with a spend cap. |
| Escalation | One user-supplied hook, `fallback_fetch_function`, with no shipped implementation. The fetch strategy is assigned once and never changed. | None. The download handler is chosen by URL scheme. Retries repeat the same request through the same handler. | A ladder of five rungs, climbed on a classified failure. |
| Block classification | Yes, and it is good. A three-tier detector naming Akamai, Cloudflare, PerimeterX, DataDome, Imperva, Sucuri and Kasada. It returns a boolean and a string, and the one decision point reads only the boolean. | None. A 403 is not in the default retry codes. | A typed `Outcome` and an `Action`. The ladder acts on the action. |

## What this audit corrected

An earlier README claimed no scraper tells you which failure you have. Crawl4AI does, and the claim was removed. An earlier note said Crawl4AI ships three-tier escalation. Its three tiers are tiers of detection.

## Where ratchet is expected to lose

From [what "best" has to mean](what-best-means.md), written before any comparison ran:

- **Extraction.** Crawl4AI ships markdown generation, LLM extraction and chunking. Ratchet hands you bytes.
- **Scale-out.** Scrapy has distributed deployment and a decade of operational tooling. Ratchet has a thread pool.
- **Async.** Ratchet has no async API.
- **Maturity.** One author, one corpus, one IP.

## Caveats

Source was read and nothing was run. A library can behave differently from how it reads. The claims most likely to go stale in the next release are the "not found" ones.
