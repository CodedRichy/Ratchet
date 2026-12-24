"""Failure taxonomy.

Every scraper on GitHub hands you an empty result and lets you guess why. Empty
because the handshake was refused, empty because a JS challenge was served,
empty because the page rendered fine and your selector moved -- three different
problems with three different fixes, and you cannot tell them apart from the
output.

This module turns "it broke" into a named outcome and a next action. It is
stdlib-only and takes plain values rather than any particular client's response
object, so it can be unit-tested against saved HTML with no network.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from . import tiers, vendor_patterns


class Outcome(str, Enum):
    """What actually happened."""

    OK = "ok"
    NETWORK = "network"              # DNS, timeout, refused, reset mid-body
    TLS_BLOCKED = "tls_blocked"      # rejected at handshake, before any HTTP
    CHALLENGE = "challenge"          # interstitial from a bot-management vendor
    CAPTCHA = "captcha"              # human-solve widget on the page
    RATE_LIMITED = "rate_limited"    # 429, or vendor-specific throttle
    FORBIDDEN = "forbidden"          # 403 with no challenge markers: IP, geo, ASN
    AUTH_REQUIRED = "auth_required"  # 401, or a login wall served as 200
    PAYMENT_REQUIRED = "payment_required"  # 402 pay-per-crawl; the page has a price
    NOT_FOUND = "not_found"          # 404/410
    SERVER_ERROR = "server_error"    # 5xx
    EMPTY_RENDER = "empty_render"    # 200 with a JS app shell and no content
    INTERSTITIAL = "interstitial"    # consent/age gate standing in front of it
    OK_THIN = "ok_thin"              # 200, real content, suspiciously little
    OK_PARTIAL = "ok_partial"        # real content, deliberately truncated (paywall)
    ROBOTS_DENIED = "robots_denied"  # we chose not to fetch it
    LOCAL_FAULT = "local_fault"      # our machine broke, the site never heard from us
    UNKNOWN = "unknown"


class Action(str, Enum):
    """What ratchet should do next."""

    ACCEPT = "accept"            # take the bytes
    RETRY_SAME = "retry_same"    # transient; same rung, with backoff
    BACKOFF = "backoff"          # slow down; escalating would make it worse
    ESCALATE = "escalate"        # this rung cannot win; climb
    ROTATE = "rotate"            # change identity (proxy/session), keep the rung
    ABORT = "abort"              # terminal; no rung fixes this
    SKIP_RUNG = "skip_rung"      # our fault, not theirs; drop this rung, learn nothing


@dataclass
class Verdict:
    outcome: Outcome
    action: Action
    reason: str
    confidence: float = 0.5
    vendor: str | None = None
    # Cheapest rung that could plausibly succeed. None means "one step up".
    min_rung: int | None = None
    signals: list[str] = field(default_factory=list)
    # True when the attempt failed without the site saying anything: a
    # timeout, a DNS miss, a dropped connection, a proxy that would not
    # connect. Memory keeps it as history and cost but never as evidence
    # against the host -- the same split Crawlee draws between an
    # inconclusive static run and one that proves the page needs a browser.
    inconclusive: bool = False

    @property
    def ok(self) -> bool:
        return self.outcome in (Outcome.OK, Outcome.OK_THIN, Outcome.OK_PARTIAL)

    def __str__(self) -> str:
        v = f" [{self.vendor}]" if self.vendor else ""
        return f"{self.outcome.value}{v} -> {self.action.value}: {self.reason}"


# --------------------------------------------------------------------------
# Vendor fingerprints
#
# Ordered most-specific first. Each entry: (vendor, action-class, patterns).
# Patterns are matched case-insensitively against the first slice of the body.
# --------------------------------------------------------------------------

_VENDOR_BODY: tuple[tuple[str, Outcome, tuple[str, ...]], ...] = (
    (
        "cloudflare",
        Outcome.CHALLENGE,
        (
            "just a moment",
            "__cf_chl",
            "cf_chl_opt",
            "cf-browser-verification",
            "enable javascript and cookies to continue",
            "attention required! | cloudflare",
            "checking your browser before accessing",
        ),
    ),
    (
        "cloudflare-turnstile",
        Outcome.CAPTCHA,
        ("challenges.cloudflare.com/turnstile", "cf-turnstile"),
    ),
    (
        "datadome",
        Outcome.CHALLENGE,
        ("geo.captcha-delivery.com", "datadome", "dd_cookie_test"),
    ),
    (
        "perimeterx",
        Outcome.CHALLENGE,
        (
            "px-captcha",
            "_pxhd",
            "perimeterx",
            "access to this page has been denied",
            "px-cli",
        ),
    ),
    (
        "imperva",
        Outcome.CHALLENGE,
        (
            "_incapsula_resource",
            "incapsula incident id",
            "request unsuccessful. incapsula",
        ),
    ),
    (
        "akamai",
        Outcome.CHALLENGE,
        ("_abck", "ak_bmsc", "akamai.bot-manager", "errors.edgesuite.net"),
    ),
    (
        "kasada",
        Outcome.CHALLENGE,
        ("kpsdk", "kasada"),
    ),
    (
        # Anubis (TecharoHQ, MIT) is self-hosted by site operators to keep AI
        # scrapers out, so it is the vendor whose challenge is most plainly a
        # statement of intent. Matched on the ids and asset path it always
        # serves, taken from a live v1.28.2 challenge. The bare word "anubis"
        # is deliberately not a marker: sites link to it in ordinary prose.
        "anubis",
        Outcome.CHALLENGE,
        (
            'id="anubis_challenge"',
            'id="anubis_version"',
            "/.within.website/x/cmd/anubis/",
        ),
    ),
    (
        "awswaf",
        Outcome.CHALLENGE,
        ("awswaf", "aws-waf-token", "request blocked</title>"),
    ),
    (
        "recaptcha",
        Outcome.CAPTCHA,
        ("g-recaptcha", "recaptcha/api.js", "grecaptcha"),
    ),
    (
        "hcaptcha",
        Outcome.CAPTCHA,
        ("h-captcha", "hcaptcha.com/1/api.js"),
    ),
)

_VENDOR_HEADER: tuple[tuple[str, str], ...] = (
    ("cf-mitigated", "cloudflare"),
    ("x-datadome", "datadome"),
    ("x-datadome-cid", "datadome"),
    ("x-kpsdk-ct", "kasada"),
    ("x-iinfo", "imperva"),
    ("x-amzn-waf-action", "awswaf"),
    ("x-px-block", "perimeterx"),
)

# Exception text that means the connection died at or before the handshake.
_TLS_ERROR_MARKERS = (
    "sslerror",
    "ssl:",
    "tlsv1",
    "handshake",
    "wrong_version_number",
    "unexpected_eof",
    "connection reset by peer",
    "econnreset",
    "curl: (35",
    "curl: (56",
    "error:0a000",  # OpenSSL alert family
)

# A connection dropped with nothing else said. Still escalated as a TLS block,
# because a fingerprint rejection often looks exactly like this -- but it is
# also what a flaky route, a restarting origin or a dying proxy looks like, so
# on its own it is not evidence against the host.
_RESET_MARKERS = ("connection reset", "econnreset", "curl: (56")

_NETWORK_ERROR_MARKERS = (
    "timeout",
    "timed out",
    "name or service not known",
    "nodename nor servname",
    "getaddrinfo",
    "temporary failure in name resolution",
    "connection refused",
    "econnrefused",
    "network is unreachable",
    "too many redirects",
    "proxyerror",
)

# Faults on this machine. The request never left, so the site did nothing and
# there is nothing to learn about it -- yet the ladder would record a loss, the
# domain would take a step towards being capped, and the cap is *persistent* and
# *exportable*. That is the worst shape a bug can have here: our defect, written
# into their file, then shared. Measured for real -- a browser rung shared
# across FetchPool workers raised `greenlet.error: cannot switch to a different
# thread` on every worker but one.
#
# Kept deliberately narrow. Mistaking a real block for a local fault is the
# opposite failure: ratchet would never learn the domain is hard, and would pay
# the whole ladder for it forever. Each marker here names a specific broken
# thing on this machine, never a symptom a hostile server could produce.
_LOCAL_FAULT_MARKERS = (
    # The paid rung's own failures: a rejected key, an exhausted balance, an
    # account rate limit, or a misnamed response field. Reading any of those as
    # the *site* refusing us means running out of credit mid-crawl would mark
    # every remaining hard domain forbidden and cap it.
    "unlocker service fault:",
    "unlocker rung is not configured",
    "cannot switch to a different thread",
    "greenlet.error",
    "different thread",
    "executable doesn't exist",
    "please run the following command to download new browsers",
    "browsertype.launch",
    "no module named",
    "playwright was just installed",
    "event loop is closed",
    "cannot schedule new futures after shutdown",
    "target page, context or browser has been closed",
)

_LOGIN_WALL_MARKERS = (
    "please sign in",
    "please log in",
    "you must be logged in",
    "sign in to continue",
    "login required",
    "create an account to continue",
)

_APP_SHELL_MARKERS = (
    'id="root"',
    'id="app"',
    'id="__next"',
    "ng-app",
    "data-reactroot",
    "<app-root",
)

_NOSCRIPT_NAG = re.compile(
    r"<noscript[^>]*>.{0,400}?(enable|turn on|requires?)\s+javascript",
    re.I | re.S,
)

_SCRIPT_TAG_RE = re.compile(r"<script[\s>]", re.I)

# -- pages that succeeded at HTTP and failed at everything else -------------
#
# A 200 carrying a soft 404, a maintenance notice, a geo block or a consent
# interstitial is the dangerous class. It is not loud like a 403: the ladder
# stops, memory records a win, the domain gets pinned to this rung, and the
# caller receives something that parses fine and contains nothing it wanted.
#
# The whole risk of detecting these is the opposite error -- rejecting a real
# article that happens to *mention* a blocked region or a maintenance window.
# Two things keep that from happening. This runs only on pages already judged
# thin, so a full page of prose is never even examined; and the phrase must
# appear in a heading, because a soft failure announces itself in the heading
# while an article buries the words mid-sentence.
#
# An earlier version also matched the first 300 characters of visible text.
# That was wrong and a test caught it: a short shop page reading "Staff will
# confirm your age only for restricted products" was aborted as an age gate,
# because nav chrome is short enough to leave any sentence inside the window.
# The lead rule is gone rather than tuned -- a threshold that has to be right
# is a threshold that will be wrong on someone's site.
#
# The limit this leaves, stated rather than hidden: a soft failure with no
# heading is not caught, and is accepted as OK_THIN.
_HEADING_RE = re.compile(r"<(?:title|h1|h2)[^>]*>(.{0,300}?)</(?:title|h1|h2)>",
                         re.I | re.S)

_SOFT_FAILURES: tuple[tuple[tuple[str, ...], str, str, str], ...] = (
    (("page not found", "page can't be found", "page cannot be found",
      "couldn't find the page", "could not find the page", "404 not found"),
     "not_found", "abort",
     "a 404 served with a 200 status; no rung returns a page that is gone"),
    (("down for maintenance", "scheduled maintenance", "we'll be back",
      "we will be back", "temporarily unavailable"),
     "server_error", "retry_same",
     "maintenance notice served as 200; transient, so wait rather than climb"),
    (("too many requests", "rate limit", "slow down and try again",
      "you are making requests too quickly"),
     "rate_limited", "backoff",
     "throttle served as 200; climbing a rung would make this worse"),
    (("not available in your region", "not available in your country",
      "unavailable in your location", "content is not available in your"),
     "forbidden", "rotate",
     "geo block; the rung is fine, the exit country is not"),
    (("access denied", "you don't have permission to access",
      "you do not have permission to access"),
     "challenge", "escalate",
     "vendor block page served as 200"),
    (("confirm your age", "are you over 18", "are you over 21",
      "enter your date of birth", "you must be of legal drinking age"),
     "auth_required", "abort",
     "age gate; passing it means asserting something on the user's behalf"),
    (("we value your privacy", "store and access information on your device",
      "manage your preferences", "accept all cookies"),
     "interstitial", "escalate",
     "consent interstitial is the whole page; a browser accepts and continues"),
)


def _soft_failure(text: str) -> tuple[str, str, str] | None:
    """(outcome, action, reason) when a thin page is a dressed-up failure."""
    headings = " ".join(_HEADING_RE.findall(text))
    headings = _WS_RE.sub(" ", _ANY_TAG_RE.sub(" ", headings)).lower()
    for phrases, outcome, action, reason in _SOFT_FAILURES:
        for p in phrases:
            if p in headings:
                return outcome, action, reason
    return None


# A paywall is not a block worth climbing for: a browser rung cannot buy a
# subscription, so escalating spends 25-150 units to be refused more slowly.
# The bytes are real and partial, so this is an ACCEPT that says so.
_PAYWALL_MARKERS = (
    "subscribe to continue", "subscribe to read", "to continue reading",
    "this article is for subscribers", "already a subscriber",
    "unlock this article", "create a free account to keep reading",
)

# A page that is mostly markup and script with almost no prose did not render.
# Measured against live targets: reddit.com/r/python served 8.4 KB containing
# six characters of text (ratio 0.001), and quotes.toscrape.com/js served 5.8 KB
# containing 96 (ratio 0.017). Framework markers miss both -- Reddit uses web
# components, toscrape builds the DOM from inline script -- so the ratio is the
# signal that actually generalises.
_UNRENDERED_RATIO = 0.05

_TAG_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.I | re.S)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# Bodies above this are never "empty render" no matter how tag-heavy.
_BIG_BODY = 400_000


def visible_text(html: str) -> str:
    """Rough visible-text extraction. Good enough to measure, not to parse."""
    stripped = _TAG_RE.sub(" ", html)
    stripped = _ANY_TAG_RE.sub(" ", stripped)
    return _WS_RE.sub(" ", stripped).strip()


def _as_text(body: str | bytes | None, limit: int = 200_000) -> str:
    if body is None:
        return ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    return body[:limit]


def _lower_headers(headers: Mapping[str, Any] | None) -> dict[str, str]:
    if not headers:
        return {}
    return {str(k).lower(): str(v) for k, v in headers.items()}


def _detect_vendor(
    text: str,
    headers: dict[str, str],
    *,
    status: int | None,
    expect_text_chars: int,
) -> tuple[str | None, Outcome | None]:
    for header, vendor in _VENDOR_HEADER:
        if header in headers:
            return vendor, Outcome.CHALLENGE
    # On a large page only markup outside <script>/<style> is evidence: a site
    # behind a bot manager loads the vendor's script on every real page too.
    scan = vendor_patterns.scan_text(text)
    scan_lower = scan.lower()
    for vendor, outcome, patterns in _VENDOR_BODY:
        for pattern in patterns:
            if pattern in scan_lower:
                return vendor, outcome
    short_and_thin = len(text) < vendor_patterns.SHORT_PAGE and (
        (status is not None and status >= 400)
        or len(visible_text(text)) < expect_text_chars
    )
    hit = vendor_patterns.match(scan, short_and_thin=short_and_thin)
    if hit is not None:
        return hit[0], Outcome(hit[1])
    return None, None


def classify(
    *,
    status: int | None = None,
    body: str | bytes | None = None,
    headers: Mapping[str, Any] | None = None,
    error: BaseException | str | None = None,
    rung: str | int | None = None,
    url: str | None = None,
    expect_text_chars: int = 500,
) -> Verdict:
    """Diagnose one fetch attempt.

    Pass whatever you have. `error` wins over `status`, `status` wins over
    body heuristics. `rung` lets the verdict recommend a floor to jump to
    rather than a blind single step.
    """
    signals: list[str] = []
    current = tiers.get(rung) if rung is not None else None

    # ---- transport-level failures ----------------------------------------
    if error is not None:
        etext = (str(error) or type(error).__name__).lower()
        signals.append(f"error={etext[:120]}")

        if any(m in etext for m in _LOCAL_FAULT_MARKERS):
            # Checked first, and before TLS: several of these mention sockets
            # and would otherwise be read as the site refusing us.
            return Verdict(
                outcome=Outcome.LOCAL_FAULT,
                action=Action.SKIP_RUNG,
                reason=f"this rung is broken on this machine: {etext[:80]}",
                confidence=0.9,
                signals=signals,
            )

        if any(m in etext for m in _TLS_ERROR_MARKERS):
            # Killed at the handshake. No amount of retrying this rung helps;
            # you need a different TLS shape.
            floor = tiers.tls_floor()
            escalating = current is None or current.level < floor.level
            handshake = any(m in etext for m in _TLS_ERROR_MARKERS
                            if not any(r in m for r in _RESET_MARKERS))
            return Verdict(
                outcome=Outcome.TLS_BLOCKED,
                action=Action.ESCALATE if escalating else Action.ROTATE,
                reason="connection died at TLS handshake"
                + ("; already impersonating, rotate identity" if not escalating else ""),
                confidence=0.8,
                min_rung=floor.level,
                signals=signals,
                inconclusive=not handshake,
            )

        if any(m in etext for m in _NETWORK_ERROR_MARKERS):
            return Verdict(
                outcome=Outcome.NETWORK,
                action=Action.RETRY_SAME,
                reason="transport error, no HTTP response",
                confidence=0.7,
                signals=signals,
                inconclusive=True,
            )

        return Verdict(
            outcome=Outcome.NETWORK,
            action=Action.RETRY_SAME,
            reason=f"unrecognised transport error: {type(error).__name__}",
            confidence=0.3,
            signals=signals,
            inconclusive=True,
        )

    hdrs = _lower_headers(headers)
    text = _as_text(body)
    lower = text.lower()
    vendor, vendor_outcome = _detect_vendor(
        text, hdrs, status=status, expect_text_chars=expect_text_chars)
    if vendor:
        signals.append(f"vendor={vendor}")

    # ---- status-led verdicts ---------------------------------------------
    if status is not None:
        signals.append(f"status={status}")

        if status == 429 or (status == 503 and "retry-after" in hdrs):
            return Verdict(
                outcome=Outcome.RATE_LIMITED,
                action=Action.BACKOFF,
                reason="throttled; escalating a rung would only burn budget faster",
                confidence=0.9,
                vendor=vendor,
                signals=signals,
            )

        # Cloudflare's pay-per-crawl answers 402 with a crawler-price header;
        # paying is a decision with a bill attached, so ratchet surfaces the
        # price and stops. Climbing would be worse than useless -- the page is
        # not defended, it is for sale, and a browser costs more than the page.
        if status == 402:
            price = (hdrs.get("crawler-price")
                     or hdrs.get("x-crawler-price") or "").strip()
            if price:
                signals.append(f"crawler-price={price}")
            return Verdict(
                outcome=Outcome.PAYMENT_REQUIRED,
                action=Action.ABORT,
                reason=(f"page is priced at {price} per crawl; ratchet never "
                        f"agrees to a charge on your behalf"
                        if price else
                        "payment required; ratchet never agrees to a charge "
                        "on your behalf"),
                confidence=0.95,
                vendor=vendor,
                signals=signals,
            )

        if status in (401, 407):
            return Verdict(
                outcome=Outcome.AUTH_REQUIRED,
                action=Action.ABORT,
                reason="credentials required; no rung solves this",
                confidence=0.9,
                signals=signals,
            )

        if status in (404, 410):
            return Verdict(
                outcome=Outcome.NOT_FOUND,
                action=Action.ABORT,
                reason="resource gone; retrying is waste",
                confidence=0.95,
                signals=signals,
            )

        if status in (403, 406, 409) or (status == 503 and vendor):
            if vendor_outcome in (Outcome.CHALLENGE, Outcome.CAPTCHA):
                return _challenge_verdict(vendor, vendor_outcome, current, signals, status)
            # 403 with no vendor markers is usually identity, not capability.
            return Verdict(
                outcome=Outcome.FORBIDDEN,
                action=Action.ROTATE,
                reason="blocked with no challenge markers; likely IP, ASN or geo",
                confidence=0.55,
                vendor=vendor,
                signals=signals,
            )

        if 500 <= status < 600:
            return Verdict(
                outcome=Outcome.SERVER_ERROR,
                action=Action.RETRY_SAME,
                reason="origin fault, not a block",
                confidence=0.8,
                signals=signals,
            )

        if status >= 400:
            return Verdict(
                outcome=Outcome.UNKNOWN,
                action=Action.ABORT,
                reason=f"unhandled client error {status}",
                confidence=0.3,
                signals=signals,
            )

    # ---- 2xx, but not necessarily a win ----------------------------------
    # Vendors serve challenges with a 200 far more often than people expect.
    if vendor_outcome in (Outcome.CHALLENGE, Outcome.CAPTCHA):
        return _challenge_verdict(vendor, vendor_outcome, current, signals, status)

    if vendor_outcome is Outcome.FORBIDDEN:
        # A firewall rule matched this client and said so with a 200. Same
        # meaning as a bare 403: the rung is fine, the identity is not.
        return Verdict(
            outcome=Outcome.FORBIDDEN,
            action=Action.ROTATE,
            reason=f"block page{' from ' + vendor if vendor else ''} served as "
            f"{status if status is not None else 'success'}",
            confidence=0.75,
            vendor=vendor,
            signals=signals,
        )

    if not text.strip():
        return Verdict(
            outcome=Outcome.EMPTY_RENDER,
            action=Action.ESCALATE,
            reason="empty body on a success status",
            confidence=0.6,
            min_rung=tiers.js_floor().level,
            signals=signals,
        )

    content = visible_text(text)
    ratio = len(content) / max(len(text), 1)
    signals.append(f"text_chars={len(content)}")
    signals.append(f"text_ratio={ratio:.3f}")

    if any(m in lower for m in _LOGIN_WALL_MARKERS) and len(content) < expect_text_chars * 4:
        return Verdict(
            outcome=Outcome.AUTH_REQUIRED,
            action=Action.ABORT,
            reason="login wall served as a success response",
            confidence=0.6,
            signals=signals,
        )

    if len(content) < expect_text_chars and len(text) < _BIG_BODY:
        shell = any(m in lower for m in _APP_SHELL_MARKERS)
        nag = bool(_NOSCRIPT_NAG.search(text))
        scripts = len(_SCRIPT_TAG_RE.findall(text))
        # Framework-agnostic: scripts present, and the body is nearly all markup.
        unrendered = scripts > 0 and ratio < _UNRENDERED_RATIO
        if shell:
            signals.append("app_shell")
        if nag:
            signals.append("noscript_nag")
        if unrendered:
            signals.append(f"unrendered(scripts={scripts})")

        if shell or nag or unrendered:
            floor = tiers.js_floor()
            if current is not None and current.executes_js:
                # Already rendering and still nothing: the page needs an
                # interaction (scroll, click, wait), not a bigger browser.
                return Verdict(
                    outcome=Outcome.EMPTY_RENDER,
                    action=Action.RETRY_SAME,
                    reason="JS ran and content is still absent; needs a wait or "
                    "scroll strategy, not a higher rung",
                    confidence=0.6,
                    signals=signals,
                )
            return Verdict(
                outcome=Outcome.EMPTY_RENDER,
                action=Action.ESCALATE,
                reason="JS app shell with no rendered text",
                confidence=0.85,
                min_rung=floor.level,
                signals=signals,
            )

        # A thin page is where soft failures hide, so this is the one place
        # worth paying for the check. Runs last: a genuine app shell is still
        # an app shell even if it says "access denied" somewhere.
        soft = _soft_failure(text)
        if soft is not None:
            outcome, action, reason = soft
            signals.append(f"soft_failure({outcome})")
            floor = tiers.js_floor()
            return Verdict(
                outcome=Outcome(outcome),
                action=Action(action),
                reason=reason,
                confidence=0.75,
                min_rung=floor.level if action == "escalate" else None,
                signals=signals,
            )

        return Verdict(
            outcome=Outcome.OK_THIN,
            action=Action.ACCEPT,
            reason="served real markup but very little text; verify before trusting",
            confidence=0.4,
            signals=signals,
        )

    if any(m in lower for m in _PAYWALL_MARKERS):
        # Accepted deliberately: the bytes are genuine, and no rung ratchet can
        # reach will buy a subscription. Naming it is the useful part -- the
        # caller can tell truncated content from complete content.
        signals.append("paywall")
        return Verdict(
            outcome=Outcome.OK_PARTIAL,
            action=Action.ACCEPT,
            reason="content present but truncated by a paywall; climbing cannot fix this",
            confidence=0.7,
            signals=signals,
        )

    return Verdict(
        outcome=Outcome.OK,
        action=Action.ACCEPT,
        reason="content present",
        confidence=0.9,
        signals=signals,
    )


def _challenge_verdict(
    vendor: str | None,
    outcome: Outcome | None,
    current: tiers.Rung | None,
    signals: list[str],
    status: int | None,
) -> Verdict:
    if outcome is Outcome.CAPTCHA:
        # A human-solve widget means the earlier defences already decided you
        # are a bot. Climbing rarely helps; a new identity sometimes does.
        return Verdict(
            outcome=Outcome.CAPTCHA,
            action=Action.ROTATE if current and current.executes_js else Action.ESCALATE,
            reason="captcha widget served; identity is already burned",
            confidence=0.75,
            vendor=vendor,
            min_rung=tiers.js_floor().level,
            signals=signals,
        )

    floor = tiers.js_floor()
    if current is not None and current.level >= tiers.HIGHEST.level:
        return Verdict(
            outcome=Outcome.CHALLENGE,
            action=Action.ROTATE,
            reason="challenge at the top rung; only a new identity is left",
            confidence=0.7,
            vendor=vendor,
            signals=signals,
        )
    return Verdict(
        outcome=Outcome.CHALLENGE,
        action=Action.ESCALATE,
        reason=f"bot-management interstitial{' from ' + vendor if vendor else ''}"
        + (f" (status {status})" if status else ""),
        confidence=0.85,
        vendor=vendor,
        min_rung=floor.level,
        signals=signals,
    )
