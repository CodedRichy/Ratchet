"""Anti-bot vendor block-page patterns.

Adapted from Crawl4AI 0.9.6, crawl4ai/antibot_detector.py (the _TIER1_PATTERNS
and _TIER2_PATTERNS lists), licensed under the Apache License, Version 2.0.
This product includes software developed by UncleCode (https://x.com/unclecode)
as part of the Crawl4AI project (https://github.com/unclecode/crawl4ai). See
NOTICE at the repository root.

Changes from the original, all deliberate:

* Each pattern carries a vendor name and the value of one of ratchet's
  existing classify.Outcome members instead of a free-text reason, so a match
  lands on the same typed verdict and next action as every other
  classification. Values rather than members keep this module free of imports,
  so classify can import it without a cycle.
* Crawl4AI runs its tier-2 phrases only when the status is 400 or above.
  Vendors serve interstitials with a 200 often enough that ratchet runs them on
  success responses too -- but only on a page that is both short and nearly
  empty of visible text, because these are words people also write.
* On a large page, <script> and <style> are removed before any scan. A site
  behind a bot manager loads the vendor's script on every real page it serves,
  so a marker inside script on a long article is evidence of the vendor, not of
  a block. Block text a vendor hides under 100 KB of inline CSS survives the
  strip, because it is visible text.
"""

from __future__ import annotations

import re


# Above this many characters a page is scanned with script and style removed.
# Taken from Crawl4AI's raw-snippet window: a real interstitial fits in it.
LARGE_PAGE = 15_000

# Tier-2 phrases are only trusted on a page smaller than this...
SHORT_PAGE = 10_000

_SCRIPT_BLOCK_RE = re.compile(r"<script\b[\s\S]*?</script>", re.I)
_STYLE_BLOCK_RE = re.compile(r"<style\b[\s\S]*?</style>", re.I)

# (vendor, outcome, pattern). High confidence: structural markers that are
# unique to block pages, trusted on a page of any size.
TIER1: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    # Akamai's deny page: "Reference #18.2d351ab8.1557333295.a4e16ab"
    ("akamai", "challenge",
     re.compile(r"Reference\s*#\s*[\d]+\.[0-9a-f]+\.\d+\.[0-9a-f]+", re.I)),
    # Vendor as Crawl4AI attributes it.
    ("akamai", "challenge",
     re.compile(r"Pardon\s+Our\s+Interruption", re.I)),
    ("cloudflare", "challenge",
     re.compile(r"challenge-form.*?__cf_chl_f_tk=", re.I | re.S)),
    # 1020/1010/1012/1015: a firewall rule matched the client. A bigger
    # browser is the same client; a new identity is not.
    ("cloudflare", "forbidden",
     re.compile(r'<span\s+class="cf-error-code">\d{4}</span>', re.I)),
    ("cloudflare", "challenge",
     re.compile(r"/cdn-cgi/challenge-platform/\S+orchestrate", re.I)),
    ("perimeterx", "challenge",
     re.compile(r"window\._pxAppId\s*=", re.I)),
    ("perimeterx", "captcha",
     re.compile(r"captcha\.px-cdn\.net", re.I)),
    ("datadome", "challenge",
     re.compile(r"captcha-delivery\.com", re.I)),
    ("imperva", "challenge",
     re.compile(r"_Incapsula_Resource", re.I)),
    ("imperva", "challenge",
     re.compile(r"Incapsula\s+incident\s+ID", re.I)),
    ("sucuri", "forbidden",
     re.compile(r"Sucuri\s+WebSite\s+Firewall", re.I)),
    ("kasada", "challenge",
     re.compile(r"KPSDK\.scriptStart\s*=\s*KPSDK\.now\(\)", re.I)),
    # Reddit and others serve a full SPA shell with this sentence buried in it.
    ("network-security", "forbidden",
     re.compile(r"blocked\s+by\s+network\s+security", re.I)),
)

# Medium confidence: phrases that also appear in articles, login forms and
# security blogs. vendor None means the phrase names no one in particular.
TIER2: tuple[tuple[str | None, str, re.Pattern[str]], ...] = (
    (None, "challenge", re.compile(r"Access\s+Denied", re.I)),
    ("cloudflare", "challenge", re.compile(r"Checking\s+your\s+browser", re.I)),
    ("cloudflare", "challenge", re.compile(r"<title>\s*Just\s+a\s+moment", re.I)),
    ("recaptcha", "captcha", re.compile(r'class=["\']g-recaptcha["\']', re.I)),
    ("hcaptcha", "captcha", re.compile(r'class=["\']h-captcha["\']', re.I)),
    ("perimeterx", "challenge",
     re.compile(r"Access\s+to\s+This\s+Page\s+Has\s+Been\s+Blocked", re.I)),
    (None, "forbidden", re.compile(r"blocked\s+by\s+security", re.I)),
    ("imperva", "challenge", re.compile(r"Request\s+unsuccessful", re.I)),
)


def scan_text(html: str) -> str:
    """The part of the page a vendor marker is allowed to be found in."""
    if len(html) <= LARGE_PAGE:
        return html
    return _STYLE_BLOCK_RE.sub(" ", _SCRIPT_BLOCK_RE.sub(" ", html))


def match(html: str, *, short_and_thin: bool) -> tuple[str | None, str] | None:
    """(vendor, outcome) for the first pattern that fits, or None.

    `html` should already be what scan_text() returns. `short_and_thin` gates
    the tier-2 phrases: the caller knows the status and the visible text.
    """
    for vendor, outcome, pattern in TIER1:
        if pattern.search(html):
            return vendor, outcome
    if short_and_thin:
        for vendor2, outcome, pattern in TIER2:
            if pattern.search(html):
                return vendor2, outcome
    return None
