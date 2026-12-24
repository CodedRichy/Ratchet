# Deep URLs: the first run where the ladder earns its keep

Same 16 hard-tier hosts as [hard-tier-verdict.md](hard-tier-verdict.md), but
against **real pages instead of homepages** — product, listing and article URLs
built by `bench/deep_corpus.py` from what each site published in its own
sitemaps and homepage links, robots-checked and dropped where disallowed.

3 passes, 3 arms, 1s per domain, robots obeyed by every arm.
Raw: `bench/results/headtohead-deep.json`.

## The corpus change alone moved the numbers

Same hosts, homepages vs deep URLs, pages delivered out of 16:

| | homepages | deep URLs |
|---|---|---|
| ratchet | 7 | 5–6 |
| naive, **real** pages | 7 | **4** |
| ratchet cost, pass 1 | 218 units | **349.8 units** |

Asking for the pages people actually want made the same sixteen sites
substantially harder. That is the entire justification for rebuilding the
corpus, and it is why every earlier number in this repo has to be read as
describing an easier population.

## Verdict: ratchet passes, for the first time on hard sites

```
ratchet vs stateless: 57.0% cheaper per delivered page, +3.2 points of delivery
criterion: wins at >=25% cheaper AND <=1 point of delivery lost   ->  WINS
```

It got cheaper *and* delivered slightly more. Cost per delivered page across
passes: **349.8 → 274.6 → 72.2 units**, and it had not plateaued by pass 3, so
the floor is probably lower still.

Same caveat as before, and it cuts both ways now: at n=16 one URL is 6.25
points, so the +3.2 is half a page and is not evidence of a delivery
*advantage*. What it does establish is that the cap did not cost pages here —
which is the thing the guard exists to catch.

## Against a one-line script, the trade is finally a real one

Counting **real** pages — delivered minus false accepts:

| arm | real pages | cost/page | false accepts |
|---|---|---|---|
| naive | **4**/16 | 4.00 | **2 per pass** |
| ratchet (pass 3) | **5**/16 | 14.44 | 0 |
| ratchet (pass 2) | **6**/16 | 45.77 | 0 |
| stateless | 5/16 | 69.96 | 0 |

On homepages every arm delivered the same 7 real pages and escalation won
nothing. **Here escalation wins 1–2 pages the naive arm cannot get at all**, and
it costs 3.6–11× per page to get them.

That is the first honest statement of ratchet's trade that this repo has:

> On hard pages, ratchet delivers **25–50% more real pages** than a
> status-code-believing script, at **3.6–11× the cost per page**, with **zero**
> false accepts against the naive arm's 2 per pass.

Whether that trade is worth taking depends entirely on what a page is worth to
you, and this repo should stop implying the answer is always yes.

## The false-accept gap widens with difficulty, and this is the clearest axis

| corpus | naive reported | actually pages | fake |
|---|---|---|---|
| easy homepages | 23/24 | 22 | 4% |
| hard homepages | 10/16 | 7 | 30% |
| **hard deep URLs** | **6/16** | **4** | **33%** |

A third of what a status-code-believing crawler calls success on hard pages is
a block page, a soft 404 or an interstitial. This is the one axis where the
difference is unambiguous, grows with difficulty, and is invisible without a
classifier — no exception is raised and no result is empty.

Bias named, because it decides this table: false accepts were judged by
ratchet's own `classify`. Read these as lower bounds, not a referee's count.

## Standing limits

- **n=16.** The delivery guard cannot be resolved finer than 6.25 points.
- **No external arm.** Crawl4AI and Scrapy are audited by source in
  [rival-audit.md](rival-audit.md), never executed.
- **One machine, one IP.** IP reputation is uncontrolled and could account for
  a large part of the delivery figures on commercial sites.
- **The corpus was built by a tool that was, until after this run, more
  permissive about robots.txt than the library** — it treated an unreachable
  robots.txt as an absent one. `bench/verify_corpus.py` re-checks a corpus
  against the library's posture; it has not yet been run against this one, so
  a small number of these URLs may not survive it.
- Cost had not plateaued by pass 3.
