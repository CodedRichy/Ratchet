"""ratchet -- a compounding memory layer for web scraping.

Not scraper #47. Ratchet sits *under* the scrapers you already use and adds the
three things none of them have:

  1. memory      -- what each domain actually needed, remembered across runs
  2. diagnosis   -- named failures instead of an empty result
  3. escalation  -- start at the cheapest rung that has ever worked, climb only
                    when a classified failure says climbing would help

Everything already solved stays a dependency. Ratchet does not reimplement TLS
impersonation, stealth browsers or markdown extraction.
"""

from .classify import Action, Outcome, Verdict, classify, visible_text
from .fetchers import Identity, IdentityPool, RawResponse, installed, report
from .ladder import Attempt, Ladder, LadderError, RobotsDenied, Result
from .purpose import PurposeDenied
from .extract import Page, extract
from .scrape import Scraped, crawl, scrape
from .robots import Policy, RobotsCache
from .memory import DEFAULT_PATH, Memory, Profile, domain_of
from .tiers import RUNGS, Rung, get as get_rung, js_floor, next_above, next_below, tls_floor

__version__ = "0.1.0"

__all__ = [
    "Action",
    "Outcome",
    "Verdict",
    "classify",
    "visible_text",
    "Ladder",
    "Page",
    "PurposeDenied",
    "Scraped",
    "extract",
    "crawl",
    "scrape",
    "LadderError",
    "RobotsDenied",
    "RobotsCache",
    "Policy",
    "Result",
    "Attempt",
    "Identity",
    "IdentityPool",
    "RawResponse",
    "installed",
    "report",
    "Memory",
    "Profile",
    "domain_of",
    "DEFAULT_PATH",
    "RUNGS",
    "Rung",
    "get_rung",
    "js_floor",
    "tls_floor",
    "next_above",
    "next_below",
    "__version__",
]
