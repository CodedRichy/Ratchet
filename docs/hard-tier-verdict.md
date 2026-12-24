# Hard tier: the ladder won nothing, and the corpus is why

16 hard-tier hosts (Amazon, Walmart, Target, Best Buy, Home Depot, Lowes,
Costco, eBay, Etsy, Wayfair, Zillow, Redfin, Realtor, Booking, Expedia,
Tripadvisor), 3 passes, 3 arms, 1s per domain, robots obeyed by all.
Criterion: [what-best-means.md](what-best-means.md). Raw:
`bench/results/headtohead-hard.json`.

## Verdict: ratchet does not win

```
ratchet vs stateless: 54.0% cheaper per delivered page, 3.1 points of delivery lost
criterion: wins at >=25% cheaper AND <=1 point lost   ->  DOES NOT WIN
```

It cleared the cost bar by a wide margin and failed the delivery guard. That
guard exists precisely so a cheaper-but-smaller crawler cannot be called better,
and it did its job.

## What actually happened, per pass

Counting **real** pages — delivered minus false accepts:

| pass | arm | real pages | cost (units) | real cost/page |
|---|---|---|---|---|
| 1 | ratchet | 7/16 | 218 | 31.14 |
| 2 | ratchet | 7/16 | 169 | 24.14 |
| 3 | ratchet | 7/16 | **19** | **2.71** |
| 1–3 | stateless | 7–8/16 | 218 every pass | 27–31 |
| 1–3 | naive | 7/16 | 16 every pass | **2.29** |

## The finding that matters: escalation bought zero pages

**Every arm delivered the same 7 real pages.** Ratchet spent 218 units to get
them on pass 1. A one-line httpx call got the same 7 for 16 units, every time.
That is a **13.6× premium for nothing**, on sixteen sites specifically chosen as
the hard tier.

Not one page was won by climbing to a browser. Every climb above rung 1 lost.

So ratchet's entire measured value here is **learning to stop climbing**: 218 →
169 → 19 units, converging to within 18% of the naive arm by pass 3. It never
beats the naive arm. It stops losing to it.

That is the same shape as the earlier finding that remembering which rung *won*
was worth 1.5% and got killed. Taken together: **the ladder is not the asset.
The cap is.** Rungs 3–5 have now been given two opportunities to justify
themselves on this corpus and have earned nothing either time.

## Why — and this invalidates more than this run

**156 of the 160 URLs in the benchmark corpus are bare homepages.**

```
total 160   with a path beyond "/": 4
```

Hard sites serve their homepage to everyone. They want to be indexed; the
homepage is the SEO front door. The bot defence lives on search results,
product pages, listings and APIs — the pages with the data worth taking.

So the "hard tier" is not hard. It is sixteen easy pages hosted by hard sites,
and the run above measures the cost of escalating against sites that were never
refusing us in the first place. That explains the whole result: nothing needed a
browser, so nothing was won by launching one.

**This applies to every measurement in this repo**, including the flagship
number. The 76% figure, the map-transfer result, the false-accept corpus survey,
the robots re-check — all of them ran against a corpus of homepages. They are
not wrong, but they measure a population that is much easier than the one anyone
builds a scraper for. That limitation now belongs in front of those numbers
rather than behind them.

## Second finding: believing status codes is expensive on hard sites

The naive arm reported 10/16 delivered. **Three of those, every single pass,
were false accepts** — HTTP 200 responses that were not pages. Its real figure
is 7, the same as everyone else's.

On the easy tier this cost it 1 page per pass. Here it is 3 of 10, so **30% of
what a status-code-believing crawler reports as success on hard sites is not a
page.** That is the class ratchet exists to catch, and it is the one axis where
the difference is unambiguous and grows with difficulty.

Bias named, because it decides the row: the false accepts were judged by
ratchet's own classifier. Read 3 as a lower bound, not a referee's count.

## Third finding: the criterion's delivery threshold cannot be measured at n=16

The criterion allows ratchet to lose at most **1 percentage point** of delivery.
With 16 URLs, one URL is **6.25 points**. The threshold is finer than the
instrument.

The 3.1-point gap here is half a page — the stateless arm got 8 on passes 1 and
3 and 7 on pass 2, so it is one flaky host, not a systematic difference. The
verdict "does not win" is therefore correct *as scored* and not meaningful *as
evidence*. Testing a 1-point threshold honestly needs n ≥ 100.

Recorded rather than quietly rescored, because moving a threshold after seeing
the result is how criteria stop meaning anything.

## What to do next

1. **Build a corpus of deep URLs** — search results, listings, product and
   article pages, robots-permitted — and re-run everything against it. Until
   that exists, no number in this repo describes the case ratchet was built for.
2. Re-run this comparison at n ≥ 100 so the delivery guard is measurable.
3. Only then is it worth asking whether rungs 3–5 pay for themselves at all. On
   present evidence they have not, twice.
