# Contributing

Bug reports, fixes and new benchmark cases are welcome. Keep pull requests small.

The full guide is [CONTRIBUTING.md](https://github.com/CodedRichy/Ratchet/blob/main/CONTRIBUTING.md) in the repository. It covers setup, code rules, the politeness rules for live runs and how to change a measured number.

## Set up and test

```bash
git clone https://github.com/CodedRichy/Ratchet.git
cd Ratchet
python -m venv .venv
pip install -e ".[dev]"
pytest -q
ruff check .
```

The suite must never touch the network. Every fetcher in it is a fake that returns captured HTML.

## Report a bug

Open an issue with the [bug report template](https://github.com/CodedRichy/Ratchet/issues/new/choose). Include a short script, what you expected and what happened, and the output of:

```bash
python -c "import ratchet; print(ratchet.report())"
```

If the bug is a wrong classification, attach the saved response body and headers with cookies and tokens removed. `classify()` takes plain values, so a saved page can become a test.

## Changing a measured number

Numbers on this site come from recorded runs. Never edit one by hand. If a change moves one, re-run the benchmark that produced it and update the write-up with the new run, its date and its limits.

## Working on this site

The site is built with MkDocs and the Material theme from `mkdocs.yml` and `docs/`.

```bash
python -m venv .venv-docs
pip install -r docs/requirements.txt
mkdocs serve
```
