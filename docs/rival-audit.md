# What the alternatives actually do

Read from source, not from documentation or memory: **crawl4ai 0.9.2** and
**scrapy 2.17.0**, downloaded as wheels and unpacked. Every claim below carries
a file and line so it can be checked, and so it can be shown wrong when these
libraries move. Nothing was installed or executed.

This exists because ratchet's central claim — "the alternatives are stateless
per domain, so they re-fight every lost battle" — is a claim *about somebody
else's code*, and asserting it from a blog post would be the same sin as
asserting a benchmark from intuition.

**One claim in this repo's README was wrong and has been corrected as a result.**
See the last section.

## The premise holds: no cross-run per-domain failure memory

Neither library keeps a record, surviving process exit, that fetching a given
**host** previously failed, and neither reads any persisted state to change
*how* a later fetch is performed.

Both have plenty of persistence. None of it is that.

**scrapy** persists the most and records the least about outcomes:

- `requests.seen` — the dupefilter, written from JOBDIR
  (`dupefilters.py:87-94`, `:106-113`). The fingerprint is written **on
  enqueue, before any fetch**, so it is outcome-blind. The effect is worth
  stating precisely because it runs *opposite* to failure memory: a URL that
  was scheduled and then failed is still in `requests.seen`, so on resume it is
  **suppressed rather than retried**. Per-fingerprint, never per-domain.
- `requests.queue` + `active.json` (`core/scheduler.py:480-498`) — pending
  requests and priority-queue state. No outcome data.
- `spider.state` (`extensions/spiderstate.py:37-51`) — a generic user hook,
  initialised to `{}` and never written to by scrapy itself.
- The HTTP cache (`extensions/httpcache.py:251-256`, `:365-375`) stores
  responses per fingerprint, and with `HTTPCACHE_IGNORE_HTTP_CODES = []`
  (`settings/default_settings.py:413`) a 403 block page *is* written to disk —
  but it replays a response, it does not alter fetch behaviour.

Per-domain state exists only in memory: `core/downloader/__init__.py:107`
keys slots by hostname and garbage-collects them mid-run when idle (`:271-273`).

**crawl4ai** persists results, not verdicts:

- `crawl4ai.db` (`async_database.py:21`, schema `:233-247`) is keyed
  `url TEXT PRIMARY KEY` and does carry a `success` column. Failures are
  written (`async_webcrawler.py:670-672` runs on results marked
  `success = False` at `:632`) — but the column is never aggregated to a
  domain and **the read path never inspects it** (`:275-276`, `:323`); it
  replays the cached row. Nothing branches on it.
- `AdaptiveCrawler` state (`adaptive_crawler.py:53-100`) persists crawled URLs
  and term frequencies. No failure field, no domain key, and it feeds
  *which links to follow and when to stop*, not how to fetch.
- `domain_mapper` (`domain_mapper.py:161-162`, `:1091-1130`) and
  `async_url_seeder.py:339-360` are genuinely per-domain and cross-run — and
  they cache **discovered URLs**, i.e. successes.

The only per-domain failure counter is in-memory and dies with the process:
`async_dispatcher.py:40` `self.domains: Dict[str, DomainState]`, incrementing
`fail_count` on 429/503 at `:65-83`.

## No cost model in either

scrapy: `grep -rni "\bcost\b|\bprice\b|budget"` over the package returns
**zero hits**. crawl4ai: the only resource accounting is RAM —
`MemoryAdaptiveDispatcher` (`async_dispatcher.py:148`, `:176-178`) throttles
*concurrency* by memory percentage. That governs parallelism, not method
choice, and carries no notion of price.

## Escalation: scrapy none, crawl4ai one user-supplied hook

**scrapy** picks a download handler by **URL scheme** and nothing else
(`core/downloader/handlers/__init__.py:142-143`, `DOWNLOAD_HANDLERS_BASE` at
`settings/default_settings.py:286-292`; `http` and `https` both map to
`HTTP11DownloadHandler`). `RetryMiddleware` retries the identical request
through the identical handler, adjusting only priority
(`downloadermiddlewares/retry.py:110-115`). No ladder, no promotion.

**crawl4ai** has a retry loop over a proxy list that always calls the one
strategy (`async_webcrawler.py:405-436`, `:459`), plus an escape hatch:

```python
_fallback_fn = getattr(config, "fallback_fetch_function", None)
if _fallback_fn and not _done and not _is_raw_url:
    _needs_fallback = (crawl_result is None
                       or is_blocked(crawl_result.status_code, crawl_result.html or "")[0])
```
(`async_webcrawler.py:553-567`; the field is
`Optional[Callable[[str], Awaitable[str]]]` at `async_configs.py:1705`.)

crawl4ai ships **no implementation** of it — the docstring at
`antibot_detector.py:243` names "Web Unlocker" as the intended user-provided
fallback, which is a comment, not code. So: **do not say crawl4ai has no
fallback.** It has one hook, and you write what goes in it.

What it does not have is method *promotion*. `self.crawler_strategy` is assigned
exactly once (`async_webcrawler.py:150`) and never reassigned anywhere in the
package. `AsyncHTTPCrawlerStrategy` exists (`async_crawler_strategy.py:2466`)
but the user chooses it up front; nothing moves HTTP → browser on a block.
Stealth is the same shape: `PlaywrightAdapter` / `StealthAdapter` /
`UndetectedAdapter` (`browser_adapter.py:58`, `:151`, `:271`) are selected by
constructor argument (`async_crawler_strategy.py:95`) or by the static
`BrowserConfig.enable_stealth` flag (`async_configs.py:826`,
`browser_manager.py:762-765`). No code path flips that flag in response to
anything.

`adaptive_crawler.py` is not about fetch strategy at all — its `strategy`
field is `"statistical" | "embedding" | "llm"` (`:161`), which is
information-foraging: which links to follow, when coverage is enough.

## Failure classification: this is where I was wrong

**scrapy has none.** Grepping the whole package for
`cloudflare|datadome|perimeterx|akamai|incapsula|captcha|challenge|stealth|impersonat|ja3`
returns exactly one hit and it is unrelated (`core/http2/stream.py:328`,
"blocked behind the flow control"). Failure is a status code or an exception
class name. `RETRY_HTTP_CODES` (`default_settings.py:521`) does not include
**403**, so a Cloudflare 403 is not retried by default at all. `AutoThrottle`
keys off latency, not failure class, and explicitly declines to interpret
non-200s (`extensions/throttle.py:126-127`) — and is off by default.

**crawl4ai has a real one, and it is good.** `antibot_detector.py` is a
dedicated three-tier classifier with named vendors: Akamai (`:28`, `:31`),
Cloudflare (`:34`, `:37`, `:40`), PerimeterX/HUMAN (`:43`, `:46`), DataDome
(`:49`), Imperva (`:52`, `:55`), Sucuri (`:58`), Kasada (`:61`), plus
reCAPTCHA/hCaptcha in tier 2 (`:74-96`) and a structural-integrity check for
empty JS renders in tier 3 (`:138-188`). Rate limiting is separated (`:217`),
and near-empty 200s are named (`:271-274`).

That is substantially the same job as ratchet's `classify`, and this repo's
README previously implied nobody did it. That was wrong.

The defensible difference is narrower and worth stating exactly: **crawl4ai
classifies the failure and then discards the classification.** The return type
is `Tuple[bool, str]` (`:191-195`) — a boolean and a human-readable string, not
a typed outcome. Tracing every use of `_block_reason` in `async_webcrawler.py`:
log parameters (`:432`), a stats dict entry (`:519`), and an error message
(`:633`). The one decision point reads only the boolean
(`:557`, `is_blocked(...)[0]`). The *why* reaches the log and stops there.

Ratchet's `classify` returns a typed `Outcome` **and** an `Action`, and the
Action is what the ladder acts on — backoff on a throttle, rotate on a geo
block, escalate on a challenge, abort on a paywall. That is the difference: not
"we classify and they don't", but "the classification changes what happens
next".

## Corrections made to this repo as a result

- README line 71 claimed "no scraper tells you which one you have". **False.**
  crawl4ai does. Corrected to name crawl4ai's detector and state the actual
  difference — that its verdict does not drive a decision.
- The earlier working note that "Crawl4AI v0.8.5 ships 3-tier escalation" was
  wrong twice over: the current version is 0.9.2, and the three tiers in
  `antibot_detector.py` are tiers of *detection*, not of escalation.

## Standing caveats

- Source read, nothing run. A library can behave differently from how it reads.
- Versions pinned above; all of this can go stale in one release, and the
  claims most likely to break are the "not found" ones.
- Firecrawl was not audited — it is a hosted service, not a package that can be
  unpacked and read the same way, so any claim about it here would be a
  different and weaker kind of claim.
