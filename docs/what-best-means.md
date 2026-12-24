# What "best" would have to mean

"Make it the best scraper available" is not a target you can hit, because it
names no metric, no comparison set and no threshold. This file fixes that, so
the claim can be **lost** rather than merely asserted. Everything here is
written before the comparison is run, which is the only order in which a
success criterion means anything.

## The claim being tested

> Over repeated crawls of the same corpus, ratchet delivers pages at a lower
> cost per delivered page than a stateless crawler, **without** delivering
> fewer pages, and **without** fetching anything it was not permitted to.

Three clauses, and all three have to hold. A cheaper crawler that delivers less
is not better, it is just smaller; a cheaper crawler that ignores robots.txt is
not better either, it is cheating at a game nobody agreed to play.

## Metrics

Ordered by how much they decide the answer.

| # | Metric | Definition | Why it is here |
|---|---|---|---|
| 1 | **Cost per delivered page** | total rung units ÷ pages actually delivered, and the same in USD | The thesis. Failure costs are included, which is the whole point — cost per *attempt* flatters everyone equally |
| 2 | **Delivery rate** | pages delivered ÷ URLs attempted | Guards metric 1. Refusing to try is infinitely cheap |
| 3 | **False accept rate** | delivered pages that are actually a block, soft 404, or interstitial | A wrong ACCEPT is the dangerous class: silent, remembered, and it poisons metric 2 in your favour |
| 4 | **Requests per delivered page** | HTTP requests issued ÷ pages delivered | Footprint on somebody else's server. The politeness axis, and it is not optional |
| 5 | **Consent correctness** | robots decisions matching RFC 9309 on the corpus | Binary. Any fetch of a disallowed path fails the whole comparison |
| 6 | **Bill accuracy** | reported spend vs the spend that actually occurred | A cost model you cannot trust makes metrics 1 and 3 unreadable |
| 7 | **Wall clock per delivered page** | seconds ÷ pages delivered | Real but subordinate: a crawler that is fast because it is impolite has not won |

Metrics 3, 5 and 6 are ones no competitor currently reports. That is not a
result in ratchet's favour — an unmeasured axis is unmeasured for everyone, and
ratchet's own numbers on them are self-graded until somebody else checks.

## Protocol

- **Corpus**: the 160-domain benchmark set, unchanged, seeded from public pages.
- **Passes**: three. Pass 1 is where a stateless crawler looks fine; the claim
  is about passes 2 and 3, so a single-pass comparison cannot settle it.
- **Cold start**: every arm begins with no state. Ratchet's advantage must be
  *earned* inside the run, not carried in from a previous one.
- **Arm order alternated** between passes, so drift in network conditions or in
  the sites themselves hits both arms.
- **Equal politeness**: same minimum interval per domain, same concurrency,
  same user agent policy, robots.txt obeyed by every arm. An arm that is
  faster because it is ruder is disqualified, not ranked.
- **One machine, one IP, one time window.** Comparing across IPs compares IP
  reputation, not crawlers.
- **Failures counted, not dropped.** A URL that no arm delivers stays in the
  denominator for all of them.

## Thresholds — what would make the claim true, and what would kill it

**Ratchet wins** if, on passes 2–3:

- cost per delivered page is **≥25% lower** than the stateless arm, *and*
- delivery rate is **no more than 1 percentage point lower**, *and*
- consent correctness is **exact** (zero disallowed fetches), *and*
- false accept rate is **not higher**.

**Ratchet loses** if any of:

- cost per delivered page is within 10% of the stateless arm — the memory is
  not paying for its complexity
- delivery rate is more than 1 point lower — the cap is costing real pages
- a single disallowed fetch occurs
- false accepts are higher than the stateless arm — memory is remembering lies

The 25% figure is not arbitrary: the internal three-pass experiment measured
76% (12.60 → 3.04 rung units per delivered page) against a stateless control.
If an external comparison cannot reproduce at least a third of that, the
internal number was measuring the control arm's construction rather than the
mechanism.

## The comparison set

| Arm | What it represents |
|---|---|
| **ratchet** | this library, full ladder |
| **stateless control** | ratchet with memory disabled — isolates the mechanism from the implementation |
| **Crawl4AI** | the closest live competitor; ships an escalation story |
| **Scrapy + plain HTTP** | the floor, and still the most-deployed crawler in the world |
| **requests/httpx, one line** | what most people actually write |

The stateless control matters most and is the cheapest to run: it differs from
ratchet in exactly one variable. The external arms test a different question —
whether the mechanism survives contact with someone else's engineering.

## Where ratchet is currently expected to lose

Stated in advance, because a comparison whose losses are discovered afterwards
tends to acquire explanations.

- **Extraction.** Crawl4AI ships markdown generation, LLM extraction strategies
  and chunking. Ratchet ships none of it and does not intend to — it hands you
  bytes. On any metric that scores "usable structured output", ratchet scores
  zero by design.
- **Scale-out.** Scrapy has distributed deployment, a scheduler, middleware and
  a decade of operational tooling. Ratchet has a thread pool.
- **Async.** No async API. For a large IO-bound crawl that is a real ceiling.
- **Maturity.** One author, one corpus, one IP, one operating system as the
  primary test surface. Every number in this repo was produced by the person
  who wrote the code being measured.
- **Browser rungs at scale.** One browser per worker means memory, not CPU, is
  the binding constraint, and nothing here manages a browser pool.

## What is not yet measured

Being explicit so the gap is not mistaken for a result:

- No external arm has been run at all. Every comparison so far is ratchet
  against a control arm built from ratchet.
- The domain-map transfer result is the complete-overlap case and an upper
  bound, not a field measurement.
- The corpus is seeded with homepages and shallow paths, which is the shape
  most favourable to a robots matcher and least favourable to nothing in
  particular — it simply is not representative of deep crawls.
- Nobody outside this repo has run any of it.

Until the external arms run, the honest form of the claim is the narrow one:
**against a stateless arm on this corpus, failure memory cut cost per delivered
page by 76% with the success rate going up.** "Best available" is not yet a
claim this repo has earned, and this file exists so that it is obvious when it
has.
