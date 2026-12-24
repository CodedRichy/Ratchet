# ratchet

**Your scraper re-fights every lost battle, forever, because it never wrote down that it lost.**

Crawl4AI and Scrapy keep no cross-run memory of a domain that beat them -- read from
their source, [with line numbers](rival-audit.md). Point either at a site that
beats them and they will climb to a browser and lose. Then they do it again on the
next run, and the run after that.

We measured what that costs. It is 80% of the total bill, on pages nobody ever gets.

> **The trade, measured on real product and listing pages of 16 hard commercial
> sites.** Ratchet delivers 25-50% more real pages than a status-code-believing
> script, at 3.6-11x the cost per page. It took zero false accepts against that
> script's 2 per pass. A third of what that script reports as success on hard pages
> is a block page or a soft 404. Whether the trade is worth taking depends on what a
> page is worth to you. [The run](deep-tier-verdict.md).

> **Read this before the numbers below.** 156 of the 160 URLs in this repo's
> benchmark corpus are bare homepages, and hard sites serve their homepage to
> everyone. The bot defence lives on search, listing and product pages. Every
> measurement here therefore describes an easier population than the one anyone
> builds a scraper for. On the hard tier, escalation above rung 1 won zero pages. A
> one-line httpx call delivered the same 7 real pages for 16 units that ratchet
> spent 218 to get. [What that run showed](hard-tier-verdict.md). A deep-URL
> corpus is the next thing to build.

Ratchet is the layer underneath them that remembers the losses.

```python
from ratchet import Ladder

with Ladder() as lad:
    r = lad.fetch("https://example.com")
    print(r.status, r.rung, r.cost_units)   # 200 plain 1.0

    r = lad.fetch("https://protected.example")
    print(r.rung, r.climbed)                # chrome True  -- diagnosed, then climbed

    r = lad.fetch("https://hopeless.example")   # loses the whole ladder, twice
    r = lad.fetch("https://hopeless.example/2")
    print(r.spend_usd)                      # 0.00002 -- capped, no browser bought
```

On a 160-domain benchmark against a stateless control arm, that took cost per page
actually delivered from 12.60 rung units to 3.04. That is 76% cheaper, and the
success rate went up. [Full result and method](failure-memory-verdict.html).

**Ratchet costs more than a naive script until the cap engages.** The headline hides
that. The cap needs two whole-ladder losses, so a corpus crawled once pays full
escalation cost and gets nothing back. In a 24-host head-to-head it ran 3.3× a
one-line httpx call for two passes and only reached parity on the third. Across that
head-to-head it beat its own stateless control by 34%, delivered the same pages, and
rejected two block-pages-served-as-200 that the naive arm counted as wins.
[The run, including what it does not settle](headtohead-verdict.md).

Hand `r.body` to Crawl4AI, Scrapling, selectolax, whatever you already use.
Ratchet's job ends once the bytes are in hand and the lesson is written down.

Not scraper #47. Anything already solved stays a dependency. Ratchet does not
reimplement TLS impersonation, stealth browsers, or markdown extraction.

---

## The three gaps it fills

### 1. Failure memory stops buying attempts that already lost

One SQLite file. Per domain: which rung worked, which rung *lost*, how many wins,
which vendor guards it, what the parser hash is, how each field's fill rate is
trending.

The part that pays for itself is the cap. A domain that loses the entire ladder
twice in a row gets capped at the best rung that ever returned a page, or rung 1 if
none ever did. It still knocks. It stops kicking the door down at 25× for a page
that has never once arrived.

Two guards stop that from quietly costing you pages, and both are load-bearing:

- **Any success anywhere on the domain clears the loss streak.** One unfetchable
  URL must never cap a host whose other pages are fine.
- **Every tenth run under a cap ignores it.** Sites fix their WAFs and come back;
  a cap without a probe is a permanent blacklist you didn't mean to write.

Here is what doesn't work. Remembering which rung *won*, the obvious version of this
idea, is worth about 1.5%. We killed it with a benchmark before shipping it. Most
domains answer to plain HTTP, so there is nothing to save.
[The dead thesis, written up](validation-verdict.html).

This is the only part that compounds. Back up the database.

### 2. Diagnosis names the failure

Empty because the handshake was refused, empty because a JS challenge was served,
empty because the page rendered fine and your selector moved. Three different
problems, three different fixes.

An earlier version of this README claimed no scraper tells you which one you have.
That was wrong, and crawl4ai is the counter-example. Its `antibot_detector.py` is a
serious three-tier classifier naming Akamai, Cloudflare, PerimeterX, DataDome,
Imperva, Sucuri and Kasada, with a structural check for empty JS renders. Scrapy has
nothing of the kind. One grep across the package finds no vendor at all, and
`RETRY_HTTP_CODES` does not even include 403, so a Cloudflare block goes unretried
by default.

The real difference is narrower and survives checking. Crawl4ai classifies the
failure and then discards the classification. `is_blocked()` returns
`Tuple[bool, str]`, a boolean and a human-readable string. That reason reaches the
log, a stats counter and an error message, while the one decision point in the
crawler reads only the boolean. Ratchet's `classify()` returns a typed `Outcome` and
an `Action`, and the Action is what the ladder obeys. The diagnosis changes what
happens next.

Line numbers and method in [docs/rival-audit.md](rival-audit.md), read from the
source files themselves.

`classify()` is stdlib-only and takes plain values, so you can unit-test it against
saved HTML with no network:

| Outcome | Next action | Because |
|---|---|---|
| `TLS_BLOCKED` | escalate to TLS-impersonating rung | died before HTTP; retrying can't work |
| `CHALLENGE` | escalate to a JS rung | vendor interstitial (Cloudflare, DataDome, PerimeterX, Akamai, Imperva, Kasada, AWS WAF) |
| `CAPTCHA` | rotate identity | earlier defences already flagged you |
| `EMPTY_RENDER` | escalate to a JS rung | app shell, no rendered text |
| `RATE_LIMITED` | back off | climbing burns budget faster and fixes nothing |
| `FORBIDDEN` | rotate identity | 403 with no vendor markers is IP/ASN/geo |
| `SERVER_ERROR` | retry same rung | origin fault, not a block |
| `AUTH_REQUIRED` / `NOT_FOUND` | abort | no rung solves this |
| `PAYMENT_REQUIRED` | abort, report the price | 402 pay-per-crawl; the page is for sale, not defended |
| `INTERSTITIAL` | escalate to a JS rung | consent or age gate standing in front of the page |
| `OK_PARTIAL` | accept, and say so | paywalled: the bytes are real and truncated, and no rung buys a subscription |
| `LOCAL_FAULT` | skip the rung, **record nothing** | our machine broke; the site never heard from us and must not be blamed |

**The dangerous class is the wrong `ACCEPT`.** A failed fetch is loud, costs one
rung and gets retried. A soft 404 served with a 200 is silent. The ladder stops,
memory records a win, the domain is pinned to that rung, and you get a page that
parses fine and contains nothing. Failure memory makes that worse, because the lie
is what gets remembered.

`bench/false_accept.py` is a hand-labelled corpus of exactly these: soft 404,
maintenance notice, geo block, age gate, consent interstitial, throttle-as-200 and
vendor block page. It scored 9 false accepts out of 9 on first run. Each one now
gets the action that matches the failure. Back off on a throttle, rotate on a geo
block, retry on maintenance. Two cases in the corpus stay marked undetectable, so
the limits stay visible: a soft failure with no heading, and a server that redirects
to its homepage and returns genuine content for the wrong URL.

Detail that matters: a `CHALLENGE` at the top rung says *rotate*, not *escalate*.
An `EMPTY_RENDER` on a browser rung says *wait or scroll*, not *bigger browser*.
Vendors serve challenges with HTTP 200 far more often than people expect, so status
alone is never trusted.

### 3. Escalation pays for the tier you actually need

```
0  free         cache hit / 304         0×      $0         no request made
1  plain        httpx                   1×      $0.00002   billed win or lose
2  impersonate  curl_cffi (JA4 shape)   1.2×    $0.000024  billed win or lose
3  chrome       Patchright              25×     $0.0005    billed win or lose
4  stealth      Camoufox + proxy        60×     $0.0012    billed win or lose
5  unlocker     Bright Data / Zyte /…   150×    $0.003     billed on success only
```

Picking `StealthyFetcher` up front means paying browser cost on the ~60% of sites
that would have answered to plain HTTP. Picking fast means silent failure. Ratchet
starts from memory and climbs only when a *classified* failure says climbing helps.
It jumps straight to the relevant floor, one move, no step-by-step walk up.

Rungs are optional installs. Ratchet degrades to the rungs you have, and a missing
dependency does not hard-fail the run.

**Connections are kept alive between fetches**, on both HTTP rungs. That sounds like
a detail. It is worth more than most of the ladder. Rung 1 used to build an
`httpx.Client` per request and tear it down straight after, while sending
`Connection: keep-alive`, so every page paid a fresh TCP *and* TLS handshake. Rung 2
redid its impersonated TLS and HTTP/2 SETTINGS on top of that. Measured through
ratchet's own fetchers (`bench/keepalive.py`, 8–10 sequential fetches per arm, 1s
apart, run twice):

| rung | new connection per page | reused connection | saved |
|---|---|---|---|
| 1 plain (httpx) | 440–864 ms | **47–54 ms** | 386–816 ms (88–95%) |
| 2 impersonate (curl_cffi) | 140–153 ms | **47–52 ms** | 88–106 ms (63–69%) |

Rung 1's cold figure is the noisy one. Take the reused column as the signal, at
~50 ms on both rungs and both runs. This is also the *politer* behaviour. One
connection doing sequential work is what a browser looks like, and a fresh
connection per hit is what an attacker looks like. HTTP/2 is used when `h2` is
installed, which matches the shape a Chrome user-agent claims.

**Ratchet asks for `gzip, deflate, br, zstd`.** It advertises only the encodings
this process can actually decode, which is the part that matters. Advertising
brotli without a brotli decoder gets you a body of compressed bytes. `classify`
reads that as a rendering failure, and the ladder answers by climbing to a browser,
an expensive way to be handed the same undecodable bytes.

**The bandwidth argument did not survive measurement.** `bench/encoding.py` fetched
24 benchmark hosts under both headers. 15 of them do not offer brotli or zstd at
all, and the headline "6.4% fewer bytes" turned out to be two scraping-sandbox sites
(`books.toscrape.com` saved 90%, `quotes.toscrape.com` 82%). Drop those two and the
corpus saves −0.1%. On real hosts that do serve brotli the gain is 1–10% of an
already-gzipped page.

The change is kept for the other reason: a request carrying a Chrome user agent
while asking for `gzip, deflate` has told the server it is not Chrome, for free,
before anything else is inspected.

---

## Rung 0 is the request you don't make

The cheapest fetch is the one that never leaves. Every rung above costs money and
burns reputation with the origin. Rung 0 does neither, and it is the only step on
the ladder that improves cost, latency *and* success rate at once.

```python
lad = Ladder(cache=True)          # HTTP caching, by the response's own rules
lad.fetch(url)                    # r.rung == 'free', r.from_cache is True
```

It obeys what the origin said. `no-store` is never written, `max-age`/`s-maxage`
and `Expires` set freshness, and a stale-but-revalidatable entry becomes a
conditional request. A 304 serves the stored body for the price of a header
exchange.

**Ratchet never invents freshness.** RFC 9111 permits a heuristic lifetime when an
origin gives no explicit one, and ratchet declines to use it. A guessed lifetime
serves stale bytes that look exactly like fresh ones, which is the same failure mode
as accepting a soft 404. Here is the cost. A site that sends no caching headers
never produces a free rung-0 hit, only cheap conditional requests.

Separately, `lad.sources(url)` asks whether the site already publishes what you were
about to take: sitemaps from `robots.txt`, feed and API `<link rel=alternate>`
autodiscovery, JSON-LD, and a robots-checked probe of well-known paths.

**Read the caveat before you count on it.** A `Sitemap:` line is a claim that a
document exists. A sitemap lists *URLs*, and you still have to fetch the pages. On
the 43 benchmark domains that beat the entire ladder, 26 advertised a channel. A
sitemap only helps if the pages it lists will actually serve, and mostly they are
the same pages that just lost. Treat sitemaps as discovery, feeds and APIs as
content, and never report the two as one number.

We measured it. Of the 43 domains that beat the whole ladder, 26 advertised a
channel, 12 actually served the document, and 2 delivered content. Published
sources do not rescue a blocked domain. They save discovery.
[The funnel, and why the first number was wrong](published-sources-verdict.html).

## The shared map compounds memory between operators

Failure memory compounds within one operator. Pass two is cheaper because pass one
wrote down what lost. But *"this domain is fronted by DataDome and answers to
nothing below a browser"* is a fact about the web, and every operator currently pays
to rediscover it alone.

```python
from ratchet.domainmap import export_map, import_map, write_map

write_map(export_map(memory, source="me"), "web-map.json")   # publish
import_map(memory, "web-map.json", source="someone-else")     # consume
```

Replay it against the benchmark, with a cold operator importing one map and crawling
for the first time. 1335 rung units become 354. That is a 73.5% saving, with zero
pages lost. Donor and baseline cover the same 160 domains, so that is the
*complete-overlap* case and an upper bound. A map is worth the intersection of the
two crawls and nothing outside it.

Two properties make this safe, and both are enforced in code with adversarial tests.

**It cannot describe your crawl.** Entries are keyed by domain and built from a
fixed allow-list: no URLs, paths, query strings or bodies. Fetch counts are bucketed
and success rates rounded, because an exact count fingerprints a target list. A
column added to the schema later cannot silently start exporting itself.

**It cannot spend your money.** An imported map is untrusted input. The dangerous
lie isn't *"this domain is easy"*. That one fails a cheap fetch and self-corrects.
The dangerous lie is *"this domain needs the 150-unit unlocker"*, which bills you on
a stranger's say-so and looks like a normal expensive crawl. So hints are asymmetric
by construction. A hint may only hold the ladder down, never push it up. A ceiling
that would not actually restrict you is refused outright. Hints live in their own
table, are consulted only where you have no evidence of your own, and never touch
the `domains` table that holds what you measured.

## Receipts prove what you fetched, and how

```python
with Ladder(receipts="run.jsonl") as lad:
    lad.fetch(url)

log = ReceiptLog("run.jsonl")
log.verify()     # (True, None, '1284 records, chain intact')
log.totals()     # {'receipts': 1284, 'ok': 831, 'cost_units': 2519.4, ...}
```

One append-only JSONL line per fetch, each carrying the SHA-256 of the previous one.
Successes, lost ladders, and robots refusals all get a line. A cost log that records
only successes understates every bill.

Each record answers the three questions asked after a crawl. Which robots rule
allowed this URL, recorded at fetch time. The SHA-256 of the body, so a downstream
dataset is checkable against its source. The per-rung cost in units and dollars, so
a bill can be attributed.

**Never recorded:** cookie values, `Authorization` headers, proxy credentials, or
bodies. A receipt says *that* a clearance jar was used and which rung earned it,
never the jar. An audit log that leaks session tokens is a credential dump with good
intentions. There is no field for them to go in, and a test asserts it.

**What the chain proves, precisely.** It detects edits, deletions and reordering,
and names the index. It does *not* stop a forger, who can recompute every hash after
an edit. A truncated prefix is still a valid chain. Publishing `log.head()`
somewhere append-only is what closes that gap. The chain narrows forgery from
"change one number" to "rewrite the tail *and* control the anchor".

## Budgets decide what not to fetch

Under a fixed budget the question before *how do I get this page?* is *which of
these should I buy at all?* Memory already holds both numbers per domain, so:

```python
from ratchet.budget import plan_fetches

plan = plan_fetches(urls, memory, budget_units=500)
for url in plan.selected:      # best value first
    ...
print(plan.summary())          # 128/400 URLs selected under 500 units
```

Ordering matters even with no budget set. A timeout, a quota or a kill signal stops
the run having already taken the pages worth having.

**What the measurement actually showed.** Replayed against the recorded 160-domain
run, with estimates fitted on passes 1–2 and scored on pass 3:

| budget (units) | input order | cheapest first | budget-first | oracle |
|---:|---:|---:|---:|---:|
| 79 | 48 | 78 | 79 | 79 |
| 158 | 74 | 99 | 99 | 99 |
| 237 | 79 | 102 | 102 | 102 |

Cost-aware ordering is worth +29% to +63% more pages at the same budget (+88% on the
stateless control arm). Ordering by expected *yield* adds 0–5% on top and never
beats cheapest-first by more than a single page. The two orders do not coincide
either. They differ at 126 of 160 positions.

The reason is structural: failure memory already flattened the cost distribution,
because a capped domain now fails at 1 unit instead of 86. It subsumes most of what
a planner would have bought. `cheapest_first()` is exported next to `plan_fetches()`
for exactly that reason.

## Concurrency without becoming a nuisance

Pacing, robots decisions and memory are all per-domain, so a thread pool over a
shared Ladder races on all three. Ratchet shards instead: a stable hash of the
domain assigns every host to exactly one worker.

```python
from ratchet.pool import FetchPool

with FetchPool(workers=8, memory="crawl.db") as pool:
    for outcome in pool.run(urls):        # arrive as they finish
        if outcome.ok:
            handle(outcome.result.body)
    print(pool.stats.ok, pool.stats.spend_usd)
```

Inside a worker everything is sequential again, so `min_interval` and `Crawl-delay`
hold with no locking at all. Concurrency here means many domains at once, never many
requests at one domain at once. That is the whole difference between a fast crawler
and one that gets banned. Workers share the memory and cache files through SQLite in
WAL mode, one connection each.

The cost, stated plainly: a worker that reaches a browser rung launches its own
browser. Eight workers can mean eight Chromes. Size the pool against RAM.

---

## Drift is a data problem, not a DOM problem

Scrapling relocates a moved element. Good. It tells you nothing about whether the
*data* got worse, which is the part that costs you.

```python
mem.observe(url, "product", record)      # fold each extraction into field stats
mem.freeze_baseline(url, "product")      # snapshot a healthy run
mem.drifted(url, "product")              # [("price", 0.98, 0.11)]
```

Recompile the field, not the parser.

## Cost accounting, in actual money

```python
mem.stats("shop.example")
# {'fetches': 812, 'cost_units': 1043.4, 'cost_per_fetch': 1.28,
#  'by_rung': [{'rung': 'plain', 'fetches': 700, 'wins': 690, 'avg_ms': 180, ...}], ...}

r.spend_usd            # what this page cost, counting the failed climbs
lad.spent_usd          # running total for this Ladder

tiers.set_price("chrome", 0.002)          # your browser bill, not our guess
Ladder(max_spend_usd=5.00)                # hard stop, checked *before* each attempt
```

Nobody else tells you which rung you paid for. You find out on the bill.

**Buy or build, priced.** The paid rung means the two are finally comparable. On the
benchmark corpus, buying every page from a managed unlocker costs $3.00 per 1,000
pages. Running ratchet first and buying only the 43 domains that beat every
self-hosted rung costs $0.83 per 1,000. Same pages, 72% less. That gap *widens* if
the unlocker is pricier or worse than assumed. Re-run it against your own prices,
offline, from a finished benchmark:

```bash
python bench/money.py --chrome-price 0.002 --unlocker-price 0.005 --hit-rate 0.5
```

### The web is about to price fetches explicitly

Cloudflare's pay-per-crawl answers HTTP 402 with a `crawler-price` header, and Web
Bot Auth (RFC 9421) puts a signed identity on the request. "Blocked or not" is
becoming "costs this much." Ratchet classifies 402 as `PAYMENT_REQUIRED`, surfaces
the price, and aborts. It will never agree to a charge on your behalf, and climbing
at a paywall only buys a more expensive way to be told the price.

---

## What a Cloudflare block actually is

It is a stack. You fail a specific layer, and each layer has a different answer.
Ratchet's job is knowing which one you hit.

| Layer | Checked | Answered by |
|---|---|---|
| 1. TLS | JA3/JA4 handshake shape, before any HTTP | `curl_cffi` (rung 2) |
| 2. HTTP/2 | SETTINGS frame order, header order and casing | `curl_cffi` (rung 2) |
| 3. JS challenge | `cf_chl` interstitial, must execute | Patchright (rung 3) |
| 4. Fingerprint | `navigator.webdriver`, canvas, WebGL, CDP leaks | Camoufox (rung 4) |
| 5. IP reputation | ASN, datacentre ranges, history | residential proxy |
| 6. Behaviour | request cadence and timing | `min_interval`, backoff |
| 7. Turnstile | interactive widget | nothing — rotate or stop |

Most protected sites are layers 1–2 only, which is why rung 2 earns its keep: 1.2×
the cost of plain HTTP and it never renders a page. Layers 4 and 5 are
multiplicative. Camoufox from a flagged datacentre range routinely loses to plain
`curl_cffi` from a clean residential one, so a browser without a good IP is mostly
wasted money.

And before any of this: check for an API, sitemap, RSS or bulk dump. A large share
of "Cloudflare problems" evaporate there. Reddit, for one, will hand you the data
over OAuth for free.

## Status

Alpha, and honest about it.

Built and tested: `tiers`, `classify`, `memory`, `fetchers`, `ladder`, `robots`,
`cache`, `sources`, `clearance`, `pool`, `budget`, `receipt`, `domainmap`.
342 tests, none of which touch the network. Every fetcher in the suite is a fake
returning captured HTML. That is also how you should debug a real site. Save the
body once, replay it through `classify` forever.

**Fixed, and worth knowing if you ran an earlier version.** `robots` used
`urllib.robotparser` until recently. The stdlib does prefix matching and
first-match precedence; RFC 9309 requires wildcards and longest-match. It was
reporting `Disallow: /*/private/` and `Disallow: /*.pdf$` as *allowed*. That is a
permissive failure, so ratchet would fetch a disallowed path, succeed, and record
"allowed by robots.txt" in the receipt. `ratchet/robotsrules.py` replaces it, and
`Policy.reason` now carries the deciding rule instead of a verdict word.
`bench/robots_recheck.py` re-judges the benchmark corpus under both matchers, so the
blast radius is measured. The result is zero. Of the 134 corpus seeds sitting behind
a real robots.txt, the two matchers disagree on one, and it is a false *refusal*:
quora.com's `Allow: /$`, which the stdlib read as a literal path. No benchmark in
this repo fetched a page robots.txt disallowed. The corpus is seeded with homepages
and shallow paths, which is the shape the wildcard bug is least likely to hit. That
clears the runs that were made. It says nothing about the parser.

**Also fixed, and the worst of the three.** `DEFAULT_FETCHERS` held one fetcher
instance per rung, shared by every `Ladder`. Playwright's sync API refuses to be
driven from a thread other than the one that started it, so under `FetchPool`
exactly one worker could reach a browser rung. Every other worker got
`greenlet.error: cannot switch to a different thread`, which `classify` read as a
transport failure and failure memory wrote down as the domain losing. Two of those
cap the domain, the cap is persistent, and it is exportable in a shared map. Our
defect, written into somebody else's file, then handed to strangers. Fetchers are
now built per `Ladder` (`build_fetchers()`), which is what this README already
claimed.

The class is guarded as well as the instance. A fault that never reached the network
is `LOCAL_FAULT` → `SKIP_RUNG`. The rung is dropped for that Ladder, the spend is
refunded, and memory is not written at all. A ladder lost entirely to local faults
is not a domain loss. The same rule fixed a loop that could only tighten: a capped
domain whose surviving rung was not installed used to take a fresh loss on every
attempt and cap itself further. The marker list is kept deliberately narrow, because
the opposite error costs more. Mistaking a real block for a local fault means never
learning a domain is hard.

**Also fixed.** `max_spend_usd` was enforced against a per-Ladder counter, and
`FetchPool` builds one Ladder per worker, so an $N cap permitted $N *per worker*.
Measured at exactly 4× with four workers: 12 pages fetched where 3 were affordable.
`ratchet/spend.py` holds one `Budget` for the pool. Money is reserved under a lock
before the request, because check-then-charge is a gap two threads can both walk
through.

**Two more from a coverage-guided sweep of the paths tests never reach.** A
transient robots.txt failure was cached for the full hour, so one timeout cost the
whole origin for an hour of the crawl, and the crawl never learned the site had come
back. The deny-on-failure posture is right. Remembering it that long was wrong. It
now retries after a minute and doubles per consecutive failure, so a blip heals and
a sustained 5xx is not hammered. And `_http_date` read a zoneless or `-0000` date as
*local time*. `-0000` is legal and means UTC, so a real server's `Expires` was wrong
by the machine's offset. That is 5.5 hours here, and west of UTC in the direction
that serves stale bytes as fresh, which is exactly what declining heuristic
freshness exists to prevent.

Validated: two three-pass experiments over 160 public domains against a stateless
control arm, alternating arm order, with a placebo cohort. One thesis died, one
survived. Both write-ups are in `docs/`, including the dead one.

**The paid rung was the one path never exercised, and it held three defects.** All
of them were the expensive kind. A rejected key, an exhausted balance or an account
rate limit arrives as a 401/402/403/429 *from the service*. Taking that at face
value reported it as the target refusing us, so running out of credit mid-crawl
would have marked every remaining hard domain forbidden and capped it, persistently
and exportably. A misnamed body field (`body` vs `browserHtml` vs
`httpResponseBody`, every vendor differs) did the same thing, so one typo in an env
var could cap a hundred hosts. Both are now vendor faults, which teach memory
nothing. Third, the charge was keyed off *ratchet's* verdict, so a page the service
delivered, billed for, and ratchet then judged a soft 404 was recorded as free. That
understates the one number that goes in front of whoever pays. Delivery is the
vendor's call now, not ours.

Not built yet: the DOM skeletoniser, the extract compiler, and embedding-based drift
repair. Never called a paid unlocker in anger. The rung 5 adapter is written and
tested, and the buy-vs-build numbers above are a projection.

Known risk we haven't closed: a site that is merely *down* for two passes gets
capped for up to ten runs. The probe cadence has never been tuned against a corpus
with intermittent outages.

```bash
pip install -e ".[dev]"      # add [rung2] for curl_cffi, [all] for browsers
pytest -q
python -c "import ratchet; print(ratchet.report())"
```

Rungs are optional installs. Ratchet degrades to the ones you have and reports what
is missing:

```
  OK      1. plain          1.0x  (httpx)
  OK      2. impersonate    1.2x  (curl_cffi)
  OK      3. chrome        25.0x  (patchright)
  MISSING 4. stealth       60.0x  (camoufox)
  MISSING 5. unlocker     150.0x  (RATCHET_UNLOCKER_URL)
```

## Design rules

- Anything already solved becomes a dependency, never a rewrite.
- Every module must be testable with no network.
- Pin rung dependencies hard; a dead rung degrades to the next one instead of crashing.
- Be a good citizen: honour rate limits, back off before escalating, and scope
  targets to what you're permitted to fetch.

MIT.
