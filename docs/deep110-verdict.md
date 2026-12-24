# Ratchet does not win on 110 real pages

Run on 24 December 2026. 110 product, listing and article URLs on 14 hard hosts, 3 passes, 3 arms, 1s per domain, robots.txt obeyed by every arm. Corpus built by `bench/deep_corpus.py` from each site's own sitemap and homepage links. Command:

```
python bench/headtohead.py --urlset bench/results/urlset-deep100.json --tier hard --hosts 1000 --per-host 8 --passes 3
```

This is the run the [deep-tier verdict](deep-tier-verdict.md) asked for. That run had 16 URLs, one per host, and ratchet passed. This one has 110, and it does not.

## Verdict

```
passes 2+ (the claim is about repeat crawls)
  naive         1.38 units/page   delivery  72.2%   false accepts  31
  ratchet      60.18 units/page   delivery  60.9%   false accepts   0
  stateless    75.56 units/page   delivery  63.2%   false accepts   0

ratchet vs stateless: 20.4% cheaper per delivered page, 2.3 points less delivery
criterion (what-best-means.md): wins at >=25% cheaper and <=1 point of delivery lost
-> DOES NOT WIN
```

It fails both halves of the criterion. It is not cheap enough, and it delivered fewer pages than the stateless arm.

## Per pass

| pass | arm | delivered | cost (units) | per page | false accepts |
|---|---|---|---|---|---|
| 1 | ratchet | 67/110 | 2003.2 | 29.90 | 0 |
| 1 | stateless | 70/110 | 5179.4 | 73.99 | 0 |
| 1 | naive | 79/110 | 110.0 | 1.39 | 15 |
| 2 | ratchet | 68/110 | 2198.0 | 32.32 | 0 |
| 2 | stateless | 70/110 | 5177.2 | 73.96 | 0 |
| 2 | naive | 79/110 | 110.0 | 1.39 | 15 |
| 3 | ratchet | 66/110 | 5810.4 | 88.04 | 0 |
| 3 | stateless | 69/110 | 5324.4 | 77.17 | 0 |
| 3 | naive | 80/110 | 110.0 | 1.38 | 16 |

## What the numbers say

**Ratchet's cost went up on pass 3, past the arm with no memory at all.** Passes 1 and 2 cost about 2,000 units. Pass 3 cost 5,810, more than stateless. This file holds totals per pass only, so the cause is not measured. The leading suspect: the probe counter in `ratchet/memory.py` (`PROBE_CAP_EVERY = 10`) counts capped fetches per host, and this corpus has up to 8 URLs per host. "Every tenth run" becomes roughly every second pass, and a probe climbs the whole ladder. Every earlier benchmark had one URL per host, where the two are the same thing. Confirming it needs per-URL logging.

**Memory paid off inside a single crawl.** On pass 1, with empty memory, ratchet already cost 61% less than stateless (2003.2 vs 5179.4). With 8 URLs on a host, two losses cap the host and the remaining URLs skip the climb. That effect could not show up with one URL per host. It also cost 3 pages (67 vs 70).

**Against a one-line request, the trade is pages for money.** Counting real pages (delivered minus false accepts), the naive arm got 64 on each of passes 1 and 2 and 64 on pass 3. Ratchet got 66 to 68, at about 17 to 51 times the cost per real page.

**False accepts are lower than the 16-URL run suggested.** The naive arm reported 79 or 80 successes per pass, and 15 or 16 of them were block pages or soft 404s: about 1 in 5. The 16-URL run showed 1 in 3. Ratchet's own classifier judged them, so treat the count as a lower bound.

## Limits

- 14 hosts. Pages on one host share its defences, so this is 14 independent sites, not 110.
- 36 of the 50 hard hosts produced no URLs: their robots.txt disallows the deep pages.
- Many URLs are category, landing, store-locator or account pages (for example eBay preferences and Kayak's feedback form). Few are product listings. The sitemaps offered them; the corpus builder did not filter them out.
- The corpus file is not published. It holds Medium reading-list URLs under private users' handles.
- One machine, one IP. No paid unlocker. No Crawl4AI or Scrapy arm ran.
- Per-pass totals only. Per-URL rows are needed to explain pass 3.

## What changes

The claim "on hard pages ratchet is cheaper with no pages lost" no longer stands as a general statement. It held on 16 URLs with one per host. On 110 URLs with up to 8 per host, the probe behaviour appears to undo the saving by pass 3, and delivery fell below the stateless arm.

Next: log per-URL outcomes, then test a probe that counts runs per host instead of fetches.
