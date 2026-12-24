import pytest

from ratchet import Action, Outcome, classify, tiers

CF_CHALLENGE = """<!DOCTYPE html><html><head><title>Just a moment...</title></head>
<body><div id="cf-wrapper"><p>Enable JavaScript and cookies to continue</p>
<script>window._cf_chl_opt={cvId:'3'};</script></div></body></html>"""

REACT_SHELL = """<!DOCTYPE html><html><head><title>Shop</title></head>
<body><div id="root"></div>
<noscript>You need to enable JavaScript to run this app.</noscript>
<script src="/static/js/main.9f3.js"></script></body></html>"""

REAL_PAGE = "<html><body><article>" + ("Real prose about a real thing. " * 40) + "</article></body></html>"

LOGIN_WALL = """<html><body><h1>Please sign in</h1>
<form action="/login"><input name="email"></form></body></html>"""


def test_ok_page_accepted():
    v = classify(status=200, body=REAL_PAGE)
    assert v.outcome is Outcome.OK
    assert v.action is Action.ACCEPT
    assert v.ok


def test_cloudflare_challenge_escalates_to_js_rung():
    v = classify(status=403, body=CF_CHALLENGE, rung="plain")
    assert v.outcome is Outcome.CHALLENGE
    assert v.action is Action.ESCALATE
    assert v.vendor == "cloudflare"
    assert v.min_rung == tiers.js_floor().level


def test_challenge_served_with_200_still_caught():
    """Vendors return 200 with an interstitial far more often than people expect."""
    v = classify(status=200, body=CF_CHALLENGE, rung="impersonate")
    assert v.outcome is Outcome.CHALLENGE
    assert not v.ok


def test_challenge_at_top_rung_rotates_instead_of_escalating():
    v = classify(status=403, body=CF_CHALLENGE, rung=tiers.HIGHEST.level)
    assert v.action is Action.ROTATE


def test_vendor_header_detected_without_body_markers():
    v = classify(status=403, body="<html><body>blocked</body></html>",
                 headers={"X-DataDome": "protected"}, rung="plain")
    assert v.vendor == "datadome"
    assert v.outcome is Outcome.CHALLENGE


def test_app_shell_escalates_to_browser():
    v = classify(status=200, body=REACT_SHELL, rung="plain")
    assert v.outcome is Outcome.EMPTY_RENDER
    assert v.action is Action.ESCALATE
    assert v.min_rung == tiers.js_floor().level


def test_app_shell_on_browser_rung_does_not_escalate_again():
    """JS already ran. A bigger browser will not conjure content -- it needs a wait."""
    v = classify(status=200, body=REACT_SHELL, rung="chrome")
    assert v.outcome is Outcome.EMPTY_RENDER
    assert v.action is Action.RETRY_SAME


def test_tls_reset_escalates_to_impersonation():
    v = classify(error=ConnectionResetError("Connection reset by peer"), rung="plain")
    assert v.outcome is Outcome.TLS_BLOCKED
    assert v.action is Action.ESCALATE
    assert v.min_rung == tiers.tls_floor().level


def test_tls_reset_while_already_impersonating_rotates():
    v = classify(error="SSLError: handshake failure", rung="stealth")
    assert v.outcome is Outcome.TLS_BLOCKED
    assert v.action is Action.ROTATE


def test_timeout_is_transient_not_a_block():
    v = classify(error=TimeoutError("Read timed out"), rung="plain")
    assert v.outcome is Outcome.NETWORK
    assert v.action is Action.RETRY_SAME


def test_rate_limit_backs_off_rather_than_escalating():
    """Climbing a rung under a 429 burns budget faster and fixes nothing."""
    v = classify(status=429, body="slow down", rung="plain")
    assert v.outcome is Outcome.RATE_LIMITED
    assert v.action is Action.BACKOFF


def test_bare_403_is_identity_not_capability():
    v = classify(status=403, body="<html><body>Forbidden</body></html>", rung="plain")
    assert v.outcome is Outcome.FORBIDDEN
    assert v.action is Action.ROTATE


def test_404_aborts():
    v = classify(status=404, body="not found")
    assert v.action is Action.ABORT


def test_5xx_retries_same_rung():
    v = classify(status=502, body="bad gateway")
    assert v.outcome is Outcome.SERVER_ERROR
    assert v.action is Action.RETRY_SAME


def test_login_wall_served_as_200_aborts():
    v = classify(status=200, body=LOGIN_WALL)
    assert v.outcome is Outcome.AUTH_REQUIRED
    assert v.action is Action.ABORT


def test_captcha_widget_detected():
    body = '<html><body><div class="g-recaptcha"></div></body></html>'
    v = classify(status=200, body=body, rung="chrome")
    assert v.outcome is Outcome.CAPTCHA
    assert v.action is Action.ROTATE


def test_empty_body_on_200_escalates():
    v = classify(status=200, body="", rung="plain")
    assert v.outcome is Outcome.EMPTY_RENDER


def test_thin_but_real_page_is_accepted_with_low_confidence():
    v = classify(status=200, body="<html><body><p>Short but real.</p></body></html>")
    assert v.outcome is Outcome.OK_THIN
    assert v.action is Action.ACCEPT
    assert v.confidence < 0.6


def test_bytes_body_handled():
    v = classify(status=200, body=REAL_PAGE.encode("utf-8"))
    assert v.outcome is Outcome.OK


@pytest.mark.parametrize("rung", [r.name for r in tiers.RUNGS])
def test_every_rung_name_resolves(rung):
    assert tiers.get(rung).name == rung


# -- regressions from a live run, 2026-08-13 -------------------------------
#
# Both of these were accepted as OK_THIN by the first version of the
# classifier, which is exactly the false accept this project exists to stop.
# Neither page carries a framework marker: reddit.com uses web components and
# quotes.toscrape.com/js builds its DOM from inline script. The text ratio is
# what generalises.

REDDIT_SHAPE = (
    "<html><head><title>Reddit</title>"
    + "<script>" + ("var x=1;" * 900) + "</script></head>"
    + "<body><shreddit-app>" + ('<div class="pane"></div>' * 60) + "</shreddit-app></body></html>"
)

TOSCRAPE_JS_SHAPE = (
    "<html><head><title>Quotes to Scrape</title></head><body>"
    "<div class='container'><div class='row header-box'>"
    "<a href='/'>Quotes to Scrape</a><a href='/login'>Login</a></div>"
    "<script>" + ("var data=[{a:1},{b:2}];" * 200) + "</script>"
    "<script>for(var i=0;i<data.length;i++){document.write(data[i]);}</script>"
    "</div></body></html>"
)


def test_reddit_shell_is_not_accepted_as_content():
    """8.4 KB carrying six characters of text is not a successful fetch."""
    v = classify(status=200, body=REDDIT_SHAPE, rung="plain")
    assert v.outcome is Outcome.EMPTY_RENDER
    assert v.action is Action.ESCALATE
    assert not v.ok


def test_inline_script_page_without_framework_markers_is_caught():
    v = classify(status=200, body=TOSCRAPE_JS_SHAPE, rung="plain")
    assert v.outcome is Outcome.EMPTY_RENDER
    assert v.action is Action.ESCALATE


def test_small_static_page_with_no_scripts_still_accepted():
    """example.com must not be dragged into EMPTY_RENDER by the ratio rule."""
    v = classify(status=200, body="<html><body><h1>Example Domain</h1>"
                                  "<p>This domain is for use in examples.</p></body></html>")
    assert v.outcome is Outcome.OK_THIN
    assert v.action is Action.ACCEPT


# -- soft failures: 200 responses that are not the content -----------------
#
# The dangerous class. A 403 is loud and gets retried; a soft 404 is silent,
# stops the ladder, and writes a win into memory that pins the domain to this
# rung forever. bench/false_accept.py measures the whole corpus; these pin the
# behaviour that corpus proved.

CHROME = ("<nav><a href='/'>Home</a><a href='/shop'>Shop</a>"
          "<a href='/help'>Help</a><a href='/about'>About us</a></nav>"
          "<footer>&copy; 2026 Example Corp. Privacy policy. Terms of "
          "service. Cookie preferences. Accessibility. Contact us.</footer>")


def soft(inner: str) -> str:
    return f"<html><head><title>Example</title></head><body>{CHROME}{inner}</body></html>"


@pytest.mark.parametrize("inner,outcome,action", [
    ("<h1>Page not found</h1><p>Sorry, we couldn't find the page you were "
     "looking for.</p>", Outcome.NOT_FOUND, Action.ABORT),
    ("<h1>We'll be back shortly</h1><p>Our site is down for scheduled "
     "maintenance.</p>", Outcome.SERVER_ERROR, Action.RETRY_SAME),
    ("<h1>Too many requests</h1><p>You are making requests too quickly.</p>",
     Outcome.RATE_LIMITED, Action.BACKOFF),
    ("<h1>Not available in your region</h1><p>Licensing restrictions "
     "apply.</p>", Outcome.FORBIDDEN, Action.ROTATE),
    ("<h1>Access Denied</h1><p>You don't have permission to access this "
     "resource. Reference #18.4c6a1502</p>", Outcome.CHALLENGE, Action.ESCALATE),
    ("<h1>Are you over 18?</h1><p>Enter your date of birth to continue.</p>",
     Outcome.AUTH_REQUIRED, Action.ABORT),
    ("<h1>We value your privacy</h1><p>We and our partners store and access "
     "information on your device. Manage your preferences.</p>",
     Outcome.INTERSTITIAL, Action.ESCALATE),
])
def test_a_200_that_is_not_the_content_is_never_accepted(inner, outcome, action):
    v = classify(status=200, body=soft(inner), rung="plain")
    assert v.outcome is outcome
    assert v.action is action
    assert not v.ok, "accepting this writes a win for a page nobody wanted"


def test_the_action_matches_the_failure_rather_than_just_climbing():
    """Climbing a rung on a throttle makes it worse, not better."""
    v = classify(status=200, body=soft("<h1>Too many requests</h1><p>Slow "
                                       "down and try again.</p>"), rung="plain")
    assert v.action is Action.BACKOFF


# -- and the error the fix could have introduced ---------------------------

REAL_ARTICLE_BODY = (
    "The company said the outage began at 04:00 UTC. " * 30)


@pytest.mark.parametrize("phrase", [
    "The service was down for maintenance for six hours, according to the filing.",
    "Readers in Germany saw a notice saying the video was not available in your region.",
    "The site returned Access Denied to every request from the newsroom.",
    "Regulators asked whether the age gate, which asks users to confirm your age, works.",
])
def test_an_article_that_merely_mentions_a_failure_is_still_accepted(phrase):
    """The whole risk of the soft-failure rule is rejecting real reporting.

    Two things stop it: the check runs only on pages already judged thin, and
    the phrase has to lead the text or sit in a heading. An article buries it.
    """
    body = (f"<html><head><title>Outage report</title></head><body>{CHROME}"
            f"<article><p>{REAL_ARTICLE_BODY}</p><p>{phrase}</p>"
            f"<p>{REAL_ARTICLE_BODY}</p></article></body></html>")
    v = classify(status=200, body=body, rung="plain")
    assert v.action is Action.ACCEPT
    assert v.ok


def test_a_short_real_page_is_not_dragged_in_by_a_stray_phrase():
    """Thin *and* containing the words, but not announcing them."""
    body = soft("<article><p>Our returns desk is open until 6pm. Items bought "
                "online can be brought to any store. Staff will confirm your "
                "age only for restricted products.</p></article>")
    v = classify(status=200, body=body, rung="plain")
    assert v.action is Action.ACCEPT, "the phrase is mid-sentence, not a gate"


def test_a_paywall_is_accepted_but_named():
    """A browser rung cannot buy a subscription, so escalating is pure waste."""
    body = ("<html><body><article><p>" + ("The free opening paragraph. " * 20)
            + "</p><h2>Subscribe to continue reading</h2></article></body></html>")
    v = classify(status=200, body=body, rung="plain")
    assert v.action is Action.ACCEPT
    assert v.outcome is Outcome.OK_PARTIAL
    assert v.ok, "the bytes are real; truncation is a data fact, not a fetch failure"


def test_an_empty_search_result_is_a_successful_fetch():
    """Rejecting this escalates forever on searches that genuinely match nothing."""
    v = classify(status=200, body=soft("<h1>0 results</h1><p>Your search "
                                       "returned no results.</p>"), rung="plain")
    assert v.action is Action.ACCEPT


# Trimmed from a live Anubis v1.28.2 challenge, served with HTTP 200.
ANUBIS_CHALLENGE = """<!doctype html><html lang="en"><head>
<title>Making sure you&#39;re not a bot!</title><meta name="robots" content="noindex,nofollow">
<script id="anubis_version" type="application/json">"v1.28.2"</script>
<script id="anubis_challenge" type="application/json">{"rules":{"algorithm":"metarefresh","difficulty":1}}</script>
</head><body id="top"><main><h1 id="title">Making sure you&#39;re not a bot!</h1>
<p id="status">Loading...</p><p>Please wait a moment while we ensure the security of your connection.</p>
<p>Protected by <a href="https://github.com/TecharoHQ/anubis">Anubis</a> From Techaro.</p>
<img src="/.within.website/x/cmd/anubis/static/img/pensive.webp"></main></body></html>"""


def test_anubis_challenge_served_as_200_is_named_and_escalated():
    v = classify(status=200, body=ANUBIS_CHALLENGE, rung="plain")
    assert v.outcome is Outcome.CHALLENGE
    assert v.vendor == "anubis"
    assert v.action is Action.ESCALATE


def test_a_page_that_merely_links_to_anubis_is_not_a_challenge():
    page = ("<html><body><article>" + ("A post about scraping defences. " * 40)
            + '<a href="https://anubis.techaro.lol">Anubis</a> is a bot filter.'
            + "</article></body></html>")
    v = classify(status=200, body=page, rung="plain")
    assert v.outcome is Outcome.OK and v.vendor is None
