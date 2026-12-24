"""Keeping the cookie the browser paid for.

A challenge is expensive exactly once. Cloudflare's `cf_clearance`,
DataDome's `datadome`, Incapsula's `incap_ses` -- all of them are the site
saying "this visitor has been checked". Every scraper on GitHub discards them
with the browser context and pays the challenge again on the next page.

Two facts shape this module:

  * The cookie is bound to the fingerprint that earned it. Replaying
    `cf_clearance` under a different user-agent looks like a stolen session
    and is worse than sending nothing. So a jar is only ever replayed
    together with the user-agent it was won under.
  * A stale clearance cookie fails *silently* -- you get the challenge back,
    not an error. So the ladder must drop the jar the moment a replay stops
    working, or it will keep re-sending a dead cookie forever.
"""

from __future__ import annotations

import re
from typing import Iterable, Mapping

# Names worth keeping. A general cookie jar would hoard analytics identifiers,
# which is both useless and a privacy problem we have no reason to create.
CLEARANCE_NAMES = (
    "cf_clearance",      # Cloudflare, after a JS challenge or Turnstile
    "__cf_bm",           # Cloudflare bot management
    "datadome",          # DataDome
    "incap_ses",         # Imperva/Incapsula session
    "visid_incap",       # Imperva/Incapsula visitor
    "_abck",             # Akamai Bot Manager
    "bm_sz",             # Akamai
    "ak_bmsc",           # Akamai
    "reese84",           # Kasada / Incapsula advanced
    "px-cookie",         # PerimeterX
    "_px3",              # PerimeterX
    "awswaf-session",    # AWS WAF
    "aws-waf-token",     # AWS WAF
)

_SET_COOKIE_SPLIT = re.compile(r",(?=[^;,]+=)")


def is_clearance(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.startswith(known) for known in CLEARANCE_NAMES)


def parse_set_cookie(headers: Mapping[str, str]) -> dict[str, str]:
    """Pull clearance cookies out of response headers.

    Header maps flatten repeated Set-Cookie into one comma-joined string,
    which is ambiguous because Expires dates contain commas too. Splitting
    only where a comma is followed by `name=` avoids shredding those.
    """
    raw = None
    for key, value in headers.items():
        if key.lower() == "set-cookie":
            raw = value
            break
    if not raw:
        return {}

    jar: dict[str, str] = {}
    for chunk in _SET_COOKIE_SPLIT.split(raw):
        pair = chunk.split(";", 1)[0].strip()
        if "=" not in pair:
            continue
        name, _, value = pair.partition("=")
        name, value = name.strip(), value.strip()
        if name and value and is_clearance(name):
            jar[name] = value
    return jar


def from_browser_cookies(cookies: Iterable[Mapping[str, object]]) -> dict[str, str]:
    """Clearance cookies out of a Playwright-style `context.cookies()` list.

    The valuable ones are usually set by the challenge script rather than by
    a header, so this is the path that actually captures `cf_clearance`.
    """
    jar: dict[str, str] = {}
    for cookie in cookies or ():
        name = str(cookie.get("name", ""))
        value = cookie.get("value")
        if name and value is not None and is_clearance(name):
            jar[name] = str(value)
    return jar


def cookie_header(jar: Mapping[str, str]) -> str:
    return "; ".join(f"{name}={value}" for name, value in jar.items())


def merge(existing: Mapping[str, str], incoming: Mapping[str, str]) -> dict[str, str]:
    """Later values win, but a rotation must never blank an existing cookie."""
    merged = dict(existing)
    for name, value in incoming.items():
        if value:
            merged[name] = value
    return merged


__all__ = [
    "CLEARANCE_NAMES", "is_clearance", "parse_set_cookie", "from_browser_cookies",
    "cookie_header", "merge",
]
