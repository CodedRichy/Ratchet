# Getting started

Ratchet is not on PyPI yet. Install it from a clone.

## Install

Python 3.10 or newer. The library has no required dependencies. Each fetch rung is an optional extra:

| Extra | Installs | Rung |
|---|---|---|
| `rung1` | httpx | 1, plain HTTP |
| `rung2` | curl_cffi | 2, TLS impersonation |
| `rung3` | patchright | 3, real Chrome |
| `rung4` | camoufox | 4, stealth browser |
| `all` | all four | 1 to 4 |
| `dev` | pytest, ruff | none, for working on ratchet |

```bash
git clone https://github.com/CodedRichy/Ratchet.git
cd Ratchet
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[rung1,rung2]"
```

With no extras at all, rung 1 falls back to the standard library's `urllib`. Rung 5, the paid unlocker, is configured with the `RATCHET_UNLOCKER_URL` environment variable and is off unless you set it.

Check which rungs this machine can run:

```bash
python -c "import ratchet; print(ratchet.report())"
```

A missing rung shows as `MISSING`. Ratchet degrades to the rungs you have, and a missing dependency does not crash the run.

## First fetch

```python
from ratchet import Ladder

with Ladder() as lad:
    r = lad.fetch("https://example.com")
    print(r.status, r.rung, r.cost_units)
```

`fetch` returns a `Result`. The fields you will use:

- `r.body`: the page as text
- `r.final_url`: the URL after redirects, or `None`
- `r.status`, `r.headers`
- `r.rung`: the rung that delivered, such as `plain` or `chrome`
- `r.cost_units`, `r.spend_usd`: what the page cost, counting failed climbs
- `r.climbed`: `True` when more than one rung was tried
- `r.capped`: `True` when failure memory held the fetch below the ceiling
- `r.from_cache`: `True` when the bytes came from rung 0

By default a `Ladder` obeys robots.txt and waits 1 second between requests to the same domain. It keeps its memory in `.ratchet/memory.db` and its HTTP cache in `.ratchet/cache.db` under the current directory. Back up the memory file. It is the part that compounds.

## When it cannot get a page

```python
from ratchet import Ladder, LadderError, RobotsDenied, PurposeDenied

with Ladder(memory="crawl.ratchet.db") as lad:
    try:
        r = lad.fetch("https://example.com/a")
    except RobotsDenied:
        r = None        # robots.txt said no
    except PurposeDenied:
        r = None        # the site refused your purpose=
    except LadderError as exc:
        r = None        # every rung lost
        print(exc)
```

Pass `raise_on_failure=False` to get `None` instead of a `LadderError`. `RobotsDenied` is still raised.

## Look at what memory learned

```python
from ratchet import Ladder

with Ladder(memory="crawl.ratchet.db") as lad:
    p = lad.memory.profile("example.com")
    print(p.rung, p.ladder_losses, p.capped, p.ceiling)
    print(lad.memory.capped_domains())
```

`profile()` takes a URL or a domain. `capped_domains()` lists every domain currently held under a cap.

## No parser yet

Ratchet has a small standard-library reader and a breadth-first crawler.

```python
import ratchet

s = ratchet.scrape("https://example.com")
if s is not None:
    print(s.page.title, len(s.page.links), s.result.rung)

for s in ratchet.crawl("https://example.com", max_pages=20, max_depth=1):
    print(s.depth, s.page.url, s.page.title)
```

`Scraped.page` has `title`, `text`, `links`, `canonical`, `meta` and `json_ld`.

## Many domains at once

`Ladder` is synchronous and should not be shared across threads, because pacing and memory are per domain. `FetchPool` gives each domain to exactly one worker.

```python
from ratchet.pool import FetchPool

urls = ["https://example.com/a", "https://example.org/b"]

with FetchPool(workers=4, memory="crawl.ratchet.db") as pool:
    for outcome in pool.run(urls):
        if outcome.ok:
            print(outcome.url, len(outcome.result.body))
    print(pool.stats.ok, pool.stats.spend_usd)
```

A worker that reaches a browser rung launches its own browser. Size the pool against RAM.

## Next

- [Concepts](concepts.md): the ladder, the cap and the probe
- [Benchmarks](benchmarks.md): every run, including the one that failed
- [Design notes](README-details.md): receipts, budgets, shared domain maps and the full outcome table
