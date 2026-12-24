# Roadmap

What is not built, and what has not been measured. Nothing on this page has a date.

## Not built

- [ ] **DOM skeletoniser.** Not built.
- [ ] **Extract compiler.** Not built.
- [ ] **Drift repair.** Field-level drift detection exists (`Memory.observe`, `freeze_baseline`, `drifted`). Embedding-based repair of a drifted field does not.
- [ ] **Crawl4AI integration, run for real.** `RatchetCrawler` shipped in 0.1.0 but has only run against a fake crawler. It still needs a run against a real Crawl4AI and browser. See [integrations](integrations.md).
- [ ] **Async API.** `Ladder` is synchronous.

## Not measured

- [ ] **Real vendor dollar costs.** Ratchet has never called a paid unlocker against a real service. The rung 5 adapter is written and tested against fakes. The buy-versus-build figures in the [failure-memory run](failure-memory-verdict.html) are a projection at assumed prices.
- [ ] **A hard-page benchmark at n of 100 or more.** The deep-page run had 16 sites, where one URL is 6.25 points. The 1-point delivery guard in the [criterion](what-best-means.md) cannot be tested below n=100.
- [ ] **An external arm.** Crawl4AI and Scrapy have been read from source and never executed against the same corpus.
- [ ] **Probe cadence under outages.** A site that is down for two passes is capped for up to ten runs. The every-10th probe has not been tuned against a corpus with intermittent outages.
- [ ] **HTTP/2 fingerprint at rung 1.** The [honest user-agent run](honest-ua-verdict.md) measured user-agent strings only.

## Suggest something

Open a feature request on [GitHub](https://github.com/CodedRichy/Ratchet/issues). A proposal that comes with a way to measure it is easier to accept.
