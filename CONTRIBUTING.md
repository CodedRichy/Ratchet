# Contributing to ratchet

Bug reports, fixes and new benchmark cases are welcome. Small pull requests are easier to review than large ones.

## Set up

Python 3.10 or newer.

```bash
git clone https://github.com/CodedRichy/Ratchet.git
cd Ratchet
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

The fetch rungs are optional. Add `[rung2]` for curl_cffi, or `[all]` for the browser rungs (patchright, camoufox). You do not need any of them to run the tests.

## Run the tests

```bash
pytest -q
```

The suite must never touch the network. Every fetcher in it is a fake that returns captured HTML, and `tests/conftest.py` points the cache at a temporary directory for each test. A new test should follow the same pattern: save the body once and replay it.

Lint with:

```bash
ruff check .
```

## Rules for code

These come from the design rules in [docs/README-details.md](docs/README-details.md):

- Anything already solved becomes a dependency, never a rewrite.
- Every module must be testable with no network.
- A missing rung dependency degrades to the next rung. It must not crash the run.
- A fault on our own machine (`LOCAL_FAULT`) must never be written into memory as the site's fault.
- Receipts must never record cookie values, `Authorization` headers, proxy credentials or page bodies.

## Politeness rules for benchmarks and live runs

The scripts in `bench/` make real requests to real sites. They enforce these rules, and any new script must too:

- Obey robots.txt for every arm, including the naive comparison arm. An arm that is faster because it is ruder is disqualified.
- Treat an unreachable or 5xx robots.txt as a full disallow, as `ratchet/robots.py` does. Only an absent one (a 4xx) grants permission. `bench/verify_corpus.py` re-checks a corpus against this rule.
- Wait at least `--interval` seconds between requests to the same host. The default is 1.0 in `bench/headtohead.py` and 1.5 in `bench/validate.py` and `bench/deep_corpus.py`.
- Check robots.txt as the agent `ratchet-benchmark`, which is what the existing scripts do. `bench/honest_ua.py` is the one script that varies the User-Agent header, because that is what it measures.
- Only fetch URLs a site published, from its sitemaps or its own links. Do not guess paths.
- Do not commit scraped page bodies. Commit rows, counts and reports. `bench/results/` is gitignored.

If you run ratchet against a site, scope it to what you are allowed to fetch. Ratchet escalates past bot defences when a classified failure says it would help. It will not override robots.txt, a 402 price, or a site's explicit "no" for a declared `purpose`.

## Report a bug

Open an issue with the bug report template. The most useful report includes:

- what you ran, as a short script
- what you expected and what happened, with the full traceback if there was one
- the output of `python -c "import ratchet; print(ratchet.report())"`
- your Python version and OS

If the bug is a wrong classification, save the response body and headers and attach them, or paste the smallest part that reproduces it. `classify()` takes plain values, so a saved page can become a test with no network. Remove cookies, tokens and anything personal from what you attach.

## Changing a measured number

Numbers in the README and `docs/` come from recorded runs. If your change moves one, re-run the benchmark that produced it and update the write-up with the new run, its date and its limits. Do not edit a figure by hand.
