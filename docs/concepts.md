# Concepts

Five ideas carry the whole library. Each one links to the run that tested it.

## The ladder

A fetch starts at the cheapest rung memory says has worked and climbs only when a classified failure says climbing would help. Costs are in rung units, ratchet's internal price for each fetch method. The dollar column is a default estimate you can override with `tiers.set_price()`.

| Rung | Name | Fetcher | Units | Default USD | Billed |
|---|---|---|---|---|---|
| 0 | free | cache hit or 304 | 0 | $0 | no request made |
| 1 | plain | httpx, or urllib | 1.0 | $0.00002 | win or lose |
| 2 | impersonate | curl_cffi | 1.2 | $0.000024 | win or lose |
| 3 | chrome | Patchright | 25.0 | $0.0005 | win or lose |
| 4 | stealth | Camoufox | 60.0 | $0.0012 | win or lose |
| 5 | unlocker | managed service | 150.0 | $0.003 | on success only |

The ladder jumps to the floor a failure calls for. A JS challenge on rung 1 goes straight to the first rung that runs JavaScript, without stopping at rung 2. `Ladder(ceiling=2)` refuses to climb past rung 2 at all, for pages not worth a browser.

## Failure memory and the cap

The library began as memory of which rung won on each domain. That thesis died. On the 160-domain corpus the ceiling on any saving was 1.5%, because most domains answer to plain HTTP and there is nothing to save. The same run found that 80.1% of the cost went to URLs that never returned a page. [The dead thesis](validation-verdict.html).

So memory now records losses too.

- A **ladder loss** is one `fetch()` that tried every rung it was allowed and got no acceptable page.
- After **two ladder losses in a row** on a domain (`CAP_AFTER_LOSSES = 2`), the domain is capped at the best rung that ever returned a page, or rung 1 if none ever did.
- **Any success anywhere on the domain clears the streak.** One unfetchable URL must never cap a host whose other pages are fine.

A capped domain still gets a request. It stops getting a 25-unit browser for a page that has never arrived. On the homepage corpus this took cost per URL from 8.03 rung units to 1.98, and 98.7% of the saving traced to the 43 capped domains. [The run](failure-memory-verdict.html).

`memory.uncap(domain)` lifts a cap by hand. `memory.capped_domains()` lists them.

## The every-10th probe

A cap is a hypothesis. Sites fix their defences and come back, and a cap with no re-test is a permanent blacklist nobody meant to write.

Every tenth run under a cap ignores it and lets the ladder climb properly (`PROBE_CAP_EVERY = 10`). The count is deterministic so benchmarks stay reproducible. It starts after the cap is set, so the first capped run still saves.

This is why the headline is 68% and not 75.4%. In the three-pass benchmark the probe never fired. Amortising its cost over ten runs puts steady state at 2.57 units per URL, a 68.0% drop.

One risk is open. A site that is merely down for two passes gets capped for up to ten runs. The probe cadence has not been tuned against a corpus with intermittent outages.

## False accepts

A failed fetch is loud. It costs one rung and gets retried. A block page served with HTTP 200 is silent. The ladder stops, memory records a win, and you get a page that parses fine and contains nothing. Failure memory makes this worse, because the lie is what gets remembered.

Ratchet never trusts a status code alone. `classify()` reads the body and headers for vendor challenges, captchas, empty JS renders, consent and age gates, and soft 404s.

On the 16 hard sites with real pages, a third of what a status-code-believing script reported as success was a block page, a soft 404 or an interstitial. Those counts were judged by ratchet's own `classify`, so read them as lower bounds. [The run](deep-tier-verdict.md).

## Typed outcomes

`classify()` is standard-library only and takes plain values, so a saved page becomes a test with no network:

```python
from ratchet import classify

v = classify(status=200, body=saved_html, headers=saved_headers)
print(v.outcome, v.action, v.reason)
print(v.ok, v.vendor)
```

It returns a `Verdict` with an `Outcome` (what happened) and an `Action` (what the ladder does next). The ladder obeys the action. That is the difference from a classifier that logs a reason and then branches on a boolean.

**Outcomes:** `OK`, `OK_THIN`, `OK_PARTIAL`, `NETWORK`, `TLS_BLOCKED`, `CHALLENGE`, `CAPTCHA`, `RATE_LIMITED`, `FORBIDDEN`, `AUTH_REQUIRED`, `PAYMENT_REQUIRED`, `NOT_FOUND`, `SERVER_ERROR`, `EMPTY_RENDER`, `INTERSTITIAL`, `ROBOTS_DENIED`, `LOCAL_FAULT`, `UNKNOWN`.

**Actions:** `ACCEPT`, `RETRY_SAME`, `BACKOFF`, `ESCALATE`, `ROTATE`, `ABORT`, `SKIP_RUNG`.

Two rules matter most:

- `LOCAL_FAULT` means our own machine broke and the site never heard from us. The action is `SKIP_RUNG`, and memory is not written. A ladder lost entirely to local faults is not a domain loss.
- `PAYMENT_REQUIRED` is an HTTP 402 with a price. Ratchet reports the price and aborts. It will never agree to a charge on your behalf.

The full outcome-to-action table, with the reason for each row, is in the [design notes](README-details.md#2-diagnosis-names-the-failure).
