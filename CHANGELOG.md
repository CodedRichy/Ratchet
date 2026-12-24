# Changelog

## 0.1.0 (unreleased)

First public version. Alpha.

What exists:

- `Ladder`: fetches a URL starting at the cheapest rung memory says has worked, and climbs only when a classified failure says climbing would help. Rungs are httpx, curl_cffi, patchright, camoufox and an optional paid unlocker. All rungs are optional installs.
- Failure memory in SQLite. A domain that loses the whole ladder twice is capped. Any success on the domain clears the streak, and every tenth run under a cap ignores it.
- `classify()`: names the failure (TLS block, challenge, captcha, empty render, rate limit, soft 404 and others) and returns the action the ladder takes.
- robots.txt handling with an RFC 9309 matcher, and an unreachable robots.txt treated as a disallow.
- An HTTP cache (rung 0) that follows the origin's caching headers and never invents freshness.
- Hash-chained receipts, one JSONL line per fetch.
- Fetch budgets (`ratchet.budget`), a shared spend cap for pools (`ratchet.spend`), and `FetchPool`, which gives each domain to one worker.
- Shared domain maps (`ratchet.domainmap`). An imported hint can only hold the ladder down.
- Declared purpose (`purpose=`) that honours a site's explicit "no".
- A small stdlib page reader (`extract`) and breadth-first crawler (`crawl`, `scrape`).
- Benchmarks and their write-ups in `bench/` and `docs/`, including the thesis that failed.

Not built yet: the DOM skeletoniser, the extract compiler, and embedding-based drift repair. The paid unlocker rung is written and tested but has never been called against a real service.
