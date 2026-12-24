"""Rung definitions.

A rung is one way of getting bytes out of a URL. They are ordered cheapest
first. Ratchet's whole job is to run the lowest rung that actually works for a
given domain, and to remember which one that was.

Relative cost is expressed as a multiplier against rung 1. These are rough
operational numbers (wall clock + memory + proxy spend), not benchmarks. They
exist so escalation has a gradient to climb, not to be precise.

Every rung also carries a dollar price, because "8.1 rung units" is a number
only this library cares about and "$0.004 per page you actually got" is a
number a finance team cares about. The defaults below are order-of-magnitude
estimates of self-hosted cost; override them with your real numbers via
`set_price()` and every report downstream re-denominates itself.

One asymmetry matters more than the exact figures: a local rung bills you for
its failures -- a browser that launches, loads and loses still burned the
compute -- while a managed unlocker bills per *success* and eats its own
failures. That is `charged_on_failure`, and it is why the paid rung is not
simply "the expensive one at the top".
"""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Rung:
    name: str
    level: int
    cost: float
    executes_js: bool
    impersonates_tls: bool
    requires: tuple[str, ...]
    note: str
    # Dollars per attempt. See module docstring: estimates, meant to be replaced.
    price_usd: float = 0.0
    # Does a failed attempt still cost money? True for anything you host.
    charged_on_failure: bool = True

    def spend(self, *, ok: bool) -> float:
        """What this attempt actually costs in dollars."""
        if not ok and not self.charged_on_failure:
            return 0.0
        return self.price_usd


RUNGS: tuple[Rung, ...] = (
    Rung(
        name="plain",
        level=1,
        cost=1.0,
        executes_js=False,
        impersonates_tls=False,
        requires=("httpx",),
        note="Plain HTTP. Answers for most of the open web and costs nothing.",
        price_usd=0.00002,  # ~$0.02 per 1k: compute and bandwidth, near enough free
    ),
    Rung(
        name="impersonate",
        level=2,
        cost=1.2,
        executes_js=False,
        impersonates_tls=True,
        requires=("curl_cffi",),
        note="curl-impersonate TLS/JA4 shape. Clears handshake-level filtering "
        "without paying for a browser.",
        price_usd=0.000024,
    ),
    Rung(
        name="chrome",
        level=3,
        cost=25.0,
        executes_js=True,
        impersonates_tls=True,
        requires=("patchright",),
        note="Real Chrome via Patchright, CDP leaks patched. First rung that "
        "runs JavaScript.",
        price_usd=0.0005,  # ~4s of browser at hosted browser-hour rates
    ),
    Rung(
        name="stealth",
        level=4,
        cost=60.0,
        executes_js=True,
        impersonates_tls=True,
        requires=("camoufox",),
        note="Camoufox. Fingerprint spoofing below the JS layer. Last resort; "
        "pair with a residential proxy or it buys you little.",
        price_usd=0.0012,  # browser time plus residential bandwidth
    ),
    Rung(
        name="unlocker",
        level=5,
        cost=150.0,
        executes_js=True,
        impersonates_tls=True,
        requires=("RATCHET_UNLOCKER_URL",),
        note="Managed unlocking service (Bright Data Web Unlocker, ScraperAPI, "
        "Zyte and friends). Someone else's 72 million residential IPs and "
        "CAPTCHA pipeline. Off unless you configure it; the point of every "
        "rung below is to not need this one.",
        price_usd=0.003,  # ~$3 per 1k successful pages
        charged_on_failure=False,  # managed unlockers bill on success only
    ),
)

# Rung 0 is not a way of fetching. It is the absence of one: a fresh cache
# entry, or a page obtained from a source the site publishes on purpose (its
# sitemap, its feed, its API). It is deliberately NOT in RUNGS, because the
# ladder climbs through fetchers and there is nothing here to climb from --
# it is checked before the ladder starts. It lives in the lookup tables so
# that cost accounting can price a rung-0 hit at zero without special cases.
FREE = Rung(
    name="free",
    level=0,
    cost=0.0,
    executes_js=False,
    impersonates_tls=False,
    requires=(),
    note="Cache hit, or a source the site publishes deliberately. The cheapest "
    "fetch is the one you do not make, and it is also the one that cannot be "
    "blocked.",
    price_usd=0.0,
)

BY_NAME: dict[str, Rung] = {r.name: r for r in RUNGS}
BY_LEVEL: dict[int, Rung] = {r.level: r for r in RUNGS}
BY_NAME[FREE.name] = FREE
BY_LEVEL[FREE.level] = FREE

# The cheapest rung that actually performs a fetch. Everything that walks the
# ladder must start here, never at FREE.
LOWEST = RUNGS[0]
HIGHEST = RUNGS[-1]


def ordered() -> list[Rung]:
    """Live rungs, cheapest first. Use this rather than RUNGS, which is the
    shipped snapshot and goes stale the moment a price is overridden."""
    return [BY_LEVEL[lvl] for lvl in sorted(BY_LEVEL)]


def get(rung: str | int | Rung) -> Rung:
    """Accept a name, a level, or a Rung and return the Rung."""
    if isinstance(rung, Rung):
        return rung
    if isinstance(rung, int):
        try:
            return BY_LEVEL[rung]
        except KeyError:
            raise ValueError(f"no rung at level {rung}") from None
    try:
        return BY_NAME[rung]
    except KeyError:
        raise ValueError(f"unknown rung {rung!r}; known: {sorted(BY_NAME)}") from None


def set_price(rung: str | int | Rung, price_usd: float,
              *, charged_on_failure: bool | None = None) -> Rung:
    """Replace a rung's dollar price with your real one.

    The shipped prices are estimates, and an estimate in a cost report is worth
    very little. Measure one month of your own bill, divide, and set it here --
    every dollar figure downstream follows.
    """
    if price_usd < 0:
        raise ValueError("price_usd cannot be negative")
    current = get(rung)
    updated = replace(
        current,
        price_usd=price_usd,
        charged_on_failure=(current.charged_on_failure
                            if charged_on_failure is None else charged_on_failure),
    )
    BY_NAME[updated.name] = updated
    BY_LEVEL[updated.level] = updated
    return updated


def next_above(rung: str | int | Rung) -> Rung | None:
    """The next rung up, or None if already at the top."""
    current = get(rung)
    return BY_LEVEL.get(current.level + 1)


def next_below(rung: str | int | Rung) -> Rung | None:
    """The next rung down, or None if already at the bottom."""
    current = get(rung)
    return BY_LEVEL.get(current.level - 1)


def js_floor() -> Rung:
    """Cheapest rung that executes JavaScript.

    Used when a failure says the page needs rendering: jumping straight here
    beats climbing one rung at a time through fetchers that cannot possibly
    succeed.
    """
    for r in ordered():
        if r.executes_js:
            return r
    raise RuntimeError("no JS-capable rung defined")


def tls_floor() -> Rung:
    """Cheapest rung that impersonates a real TLS fingerprint."""
    for r in ordered():
        if r.impersonates_tls:
            return r
    raise RuntimeError("no TLS-impersonating rung defined")
