# First head-to-head: ratchet wins its own control, ties a one-line script

24 hosts, 3 passes, 3 arms, 1s per domain, robots obeyed by every arm.
Criterion fixed in advance in [what-best-means.md](what-best-means.md).
Harness: `bench/headtohead.py`. Raw rows: `bench/results/headtohead.json`.

## What the run said

| arm | cost/page (passes 2–3) | delivered | false accepts | **real** pages |
|---|---|---|---|---|
| naive (one httpx call) | **1.00** | 23/24 | **2** | 22 |
| ratchet | 2.19 | 22/24 | 0 | 22 |
| stateless control | 3.32 | 22/24 | 0 | 22 |

**ratchet vs its stateless control: 34% cheaper per delivered page, with
delivery identical (+0.0 points).** The criterion required ≥25% cheaper and no
more than 1 point of delivery lost. **It passes.**

That is the mechanism isolated: the two arms are the same code differing in one
variable, so the 34% is failure memory and nothing else.

## Three things in this result are not flattering, and they matter more

**1. Ratchet loses to a one-line httpx script on cost, until it doesn't.**

Per pass, cost per delivered page:

| pass | ratchet | stateless | naive |
|---|---|---|---|
| 1 | 3.32 | 3.32 | 1.00 |
| 2 | 3.32 | 3.32 | 1.00 |
| 3 | **1.05** | 3.32 | 1.00 |

Ratchet is **3.3× more expensive than a naive script for two entire passes**,
and only reaches parity on the third. The cap needs two whole-ladder losses
before it engages, so that is the design working as specified — but it means a
crawl run **once** pays the full escalation cost and gets nothing back for it.
The repo's headline number (76% cheaper) is an average over passes and does not
mention this break-even, which is a real omission.

**2. On this corpus ratchet's ladder bought zero extra pages.**

All three arms delivered the same 22 real pages. Not one page required
escalation above rung 1. Every unit ratchet spent climbing was spent losing.

That is a property of *this subset* — 24 homepages of mostly cooperative hosts —
and not a general result. It is also the honest reading of why ratchet converges
*to* the naive arm rather than beating it: with nothing to win by climbing,
the best achievable outcome is to stop climbing, which is exactly what the cap
does. Ratchet's ceiling on an easy corpus is "as cheap as not trying".

**3. The naive arm's delivery advantage is entirely fake.**

It reported 23/24 against ratchet's 22/24 — and **every** pass, one of those
was a false accept: a page that returned HTTP 200 and was not a page. Subtract
them and all three arms deliver 22. A crawler that believes status codes buys a
delivery rate it has not earned, and it is the silent kind of wrong: no
exception, no empty result, just a row of data that is a block page.

Named bias, because it decides this row: **the false accepts were judged by
ratchet's own classifier** — the same judge ratchet grades itself with. It is
the only labelled judge available here. Treat 2 as a lower bound on the naive
arm's problem, not as a neutral referee's count.

## What this does and does not settle

Settled, on this subset:

- Failure memory pays against an identical stateless arm: **−34%**, no pages lost.
- The mechanism reaches its floor by pass 3 and holds there.
- Believing status codes costs correctness that does not show up as an error.

Not settled, and not claimed:

- **No external arm ran.** Crawl4AI and Scrapy are audited by source in
  [rival-audit.md](rival-audit.md), not measured here. Nothing in this file is
  a claim about them.
- 24 hosts, not 160. The subset was chosen by taking the first host per domain
  from the benchmark urlset, which skews easy and shallow.
- One machine, one IP, one afternoon.
- The corpus contained nothing that needed a browser, so the entire escalation
  ladder above rung 1 is untested by this run — it only had opportunities to
  cost money, never to earn any.

The next thing worth running is not a bigger version of this. It is the same
harness against a corpus that actually contains hard domains, because that is
where the ladder either justifies itself or does not.
