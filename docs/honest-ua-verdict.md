# Telling the truth at rung 1 costs 8.5 points of delivery

I proposed making rung 1 identify honestly as `ratchet` instead of sending a
Chrome 139 User-Agent it cannot back up, on the argument that **a coherent bot
beats a broken browser**. I said the harness would turn that from an opinion
into a number.

It did. The number says I was wrong.

199 deep URLs, one rung-1 GET under each identity, arms alternated per URL,
robots checked separately for each identity, results classified by ratchet's own
`classify` so a challenge served as HTTP 200 is not counted as a delivery.
Raw: `bench/results/honest_ua.json`.

```
chrome-ua   delivered 158/199   (79.4%)
honest-ua   delivered 141/199   (70.9%)

chrome only   18    <- what the lie buys
honest only    1    <- what the lie costs
```

By tier:

| tier | chrome | honest | delta |
|---|---|---|---|
| easy | 48/51 | 48/51 | 0 |
| medium | 63/73 | 56/73 | −7 |
| gov | 38/39 | 30/39 | **−8** |
| hard | 9/36 | 7/36 | −2 |

Sixteen of the eighteen losses are `403 Forbidden`, two are bot challenges. Only
one URL preferred the honest client (`anandtech.com`, where the Chrome UA got an
empty render).

## The theory was wrong, not just the outcome

The argument was that an incoherent fingerprint is *more* detectable than an
honest one — Chrome UA over httpx, contradicted by TLS shape, h2 SETTINGS and
header order. That is still true as a description of the fingerprint.

It just does not predict who gets served. **A broken browser beats an honest bot
on these sites**, by 18 URLs to 1. Whatever these WAFs are keying on at rung 1,
it is not the coherence of the fingerprint — it is much more likely a plain
user-agent substring rule that never looks any deeper.

So the reasoning I gave, and the agreement it attracted, were both unsupported.
Worth recording as a method note: an argument that *sounds* like it describes
detection is not a claim about behaviour until something measures behaviour.

## The uncomfortable finding

**Four of the eight sites that block the honest client are governments** —
`india.gov.in`, `mca.gov.in`, `noaa.gov`, `bls.gov` — plus three news sites and
one retailer. Public-sector sites publishing public information serve a fake
Chrome and refuse a crawler that says what it is and how to contact its
operator.

That is a bad incentive gradient and it is not ratchet's to fix. It is worth
stating plainly, because "just identify yourself honestly" is standard advice
that these measurements do not support.

## Decision

**Rung 1 keeps the browser User-Agent.** The experiment was designed to settle
this and it settled it against my proposal; moving the goalposts afterwards is
exactly what the criterion discipline in this repo exists to prevent.

Three things that follow, and the second is the real one:

1. The **HTTP/2 concern stands and is unresolved by this run.** This measured
   user-agent strings, not h2 SETTINGS fingerprints. Enabling `http2=True` on
   rung 1 may still have made the mismatch more specific. That needs its own
   measurement against a fingerprinting endpoint, not an inference.
2. **The ladder may absorb the cost anyway.** A 403 at rung 1 escalates, and
   rung 2 impersonates properly with curl_cffi. So the honest identity's real
   cost end-to-end is probably not 8.5 points of delivery but some number of
   extra rung-2 climbs. That is a different experiment and the one worth running
   before treating this as final.
3. An `honest_identity=True` option is the right shape for anyone who would
   rather pay 8.5 points than send a UA string that is not true — but it should
   ship with this number attached, not as an unpriced virtue.

## Limits

- One machine, one IP, one afternoon. IP reputation is uncontrolled and could
  account for some of the 403s.
- Rung 1 only. Says nothing about what the browser rungs do.
- `classify` is the judge, and it is ratchet's own.
- n=199 URLs but only 102 hosts, and the per-tier splits are small enough that
  a single host contributes several URLs.
