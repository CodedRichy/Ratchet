"""Vendor block pages served as 200, and the same markers inside a real page.

The two halves pull against each other. A block page announced with a 200 is a
false accept: the ladder stops, memory records a win, the caller gets a
challenge. A real article that merely *loads* a vendor's script is a false
reject: ratchet climbs to a browser for a page it already had. Both are pinned
here, against saved-shape HTML, with no network.
"""

from pathlib import Path

import pytest

from ratchet import Outcome, classify
from ratchet import vendor_patterns

ROOT = Path(__file__).resolve().parent.parent

PROSE = "<p>" + ("A genuine paragraph about something worth reading. " * 12) + "</p>\n"


def big_article(extra_head: str = "", extra_body: str = "") -> str:
    """A real-looking article comfortably past the large-page threshold."""
    body = PROSE * 60
    assert len(body) > vendor_patterns.LARGE_PAGE
    return (f"<!DOCTYPE html><html><head><title>A real article</title>{extra_head}"
            f"</head><body><article><h1>A real article</h1>{body}{extra_body}"
            f"</article></body></html>")


# -- block pages served as 200 ---------------------------------------------

PX_BLOCK = """<!DOCTYPE html><html><head><title>Please verify</title>
<script>window._pxAppId = 'PXu6b0qd2S';</script></head>
<body><div id="px-captcha-wrapper"></div></body></html>"""

AKAMAI_DENY = """<html><head><title>Access Denied</title></head><body>
<h1>Access Denied</h1>You don't have permission to access this server.<p>
Reference #18.2d351ab8.1557333295.a4e16ab</body></html>"""

SUCURI = """<html><head><title>Sucuri WebSite Firewall - Access Denied</title></head>
<body><h2>Access Denied - Sucuri Website Firewall</h2></body></html>"""

KASADA = """<html><head><script>KPSDK.scriptStart = KPSDK.now();</script></head>
<body></body></html>"""

IMPERVA_SHORT = """<html><head><title>Request unsuccessful</title></head>
<body>Request unsuccessful.</body></html>"""


@pytest.mark.parametrize("body,vendor", [
    (PX_BLOCK, "perimeterx"),
    (AKAMAI_DENY, "akamai"),
    (SUCURI, "sucuri"),
    (KASADA, "kasada"),
    (IMPERVA_SHORT, "imperva"),
])
def test_vendor_block_page_served_as_200_is_not_accepted(body, vendor):
    v = classify(status=200, body=body, rung="plain")
    assert not v.ok, v
    assert v.vendor == vendor
    assert v.outcome in (Outcome.CHALLENGE, Outcome.CAPTCHA, Outcome.FORBIDDEN)


def test_block_text_buried_under_a_large_shell_is_found():
    """Reddit-shaped: 100 KB of inline CSS, then one sentence saying no."""
    css = "<style>" + (".x{color:red;margin:0 auto;padding:1px}\n" * 3000) + "</style>"
    body = (f"<html><head>{css}</head><body><div>You've been blocked by "
            f"network security.</div></body></html>")
    assert len(body) > 100_000
    v = classify(status=200, body=body, rung="plain")
    assert not v.ok, v
    assert v.outcome is Outcome.FORBIDDEN


def test_cloudflare_firewall_code_is_identity_not_capability():
    body = ('<html><head><title>Access denied | site.example used Cloudflare to '
            'restrict access</title></head><body><span class="cf-error-code">1020'
            '</span></body></html>')
    v = classify(status=200, body=body, rung="plain")
    assert v.outcome is Outcome.FORBIDDEN
    assert v.vendor == "cloudflare"


# -- the same markers inside a real page -----------------------------------

@pytest.mark.parametrize("script", [
    "<script>window._pxAppId = 'PXu6b0qd2S';</script>",
    '<script src="https://js.datadome.co/tags.js"></script>',
    "<script>/* Just a moment */ var grecaptcha = window.grecaptcha;</script>",
    "<script>KPSDK.scriptStart = KPSDK.now();</script>",
])
def test_vendor_marker_in_a_script_on_a_large_article_is_accepted(script):
    """Protected sites load the vendor's script on every real page too."""
    v = classify(status=200, body=big_article(extra_head=script), rung="plain")
    assert v.ok, v
    assert v.outcome is Outcome.OK


def test_vendor_marker_in_a_style_on_a_large_article_is_accepted():
    style = "<style>/* Incapsula incident ID */ .g-recaptcha{display:none}</style>"
    v = classify(status=200, body=big_article(extra_head=style), rung="plain")
    assert v.ok, v


def test_generic_phrase_in_prose_of_a_large_article_is_accepted():
    """Tier-2 phrases are words people write; only a short page is judged on them."""
    prose = "<p>Our API returns Request unsuccessful when the token expires.</p>"
    v = classify(status=200, body=big_article(extra_body=prose), rung="plain")
    assert v.ok, v


def test_small_challenge_still_caught_with_marker_only_in_a_script():
    """A real interstitial is small; its markers may live only in script."""
    body = ("<html><head><title>One moment</title></head><body>"
            "<script>window._cf_chl_opt={cvId:'3'};</script></body></html>")
    v = classify(status=200, body=body, rung="plain")
    assert v.outcome is Outcome.CHALLENGE
    assert v.vendor == "cloudflare"


# -- attribution -----------------------------------------------------------

def test_ported_patterns_credit_crawl4ai():
    src = (ROOT / "ratchet" / "vendor_patterns.py").read_text(encoding="utf-8")
    assert "Crawl4AI" in src and "Apache" in src and "antibot_detector.py" in src
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "Crawl4AI" in notice and "antibot_detector.py" in notice
