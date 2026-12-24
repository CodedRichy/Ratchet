"""How often does classify say ACCEPT when the page is not the content?

A wrong ACCEPT is the dangerous class. A failed fetch is loud, costs one rung
and gets retried; a false ACCEPT is silent, stops the ladder, writes a win into
memory that will pin the domain to that rung, and hands the caller a page that
looks structurally fine and contains nothing it wanted. Failure memory makes
this worse, not better -- the lie gets remembered.

There is no public labelled corpus of these. The nearest published work
(arXiv:2606.14525, "Detecting Bot Detection") measures blocking rates across
10,000 sites but ships no page-level labels, so the corpus here is hand-built
and hand-labelled, and every case is a shape seen in the wild rather than an
invention.

The point is not a score. It is the list of shapes that get through, because
each one is either a bug to fix or a limit to write down honestly. A case
marked `detectable=False` is one no HTML-only classifier can catch -- kept in
the corpus deliberately, so the limit stays visible instead of being quietly
dropped to make the number look better.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratchet.classify import Action, classify  # noqa: E402

NAV = ("<nav><a href='/'>Home</a><a href='/shop'>Shop</a><a href='/help'>Help</a>"
       "<a href='/about'>About us</a><a href='/careers'>Careers</a></nav>")
FOOT = ("<footer><p>&copy; 2026 Example Corp. All rights reserved. Privacy "
        "policy. Terms of service. Cookie preferences. Modern slavery "
        "statement. Accessibility. Contact us at help@example.com.</p></footer>")


def page(inner: str, *, chrome: bool = True) -> str:
    body = f"{NAV}{inner}{FOOT}" if chrome else inner
    return f"<html><head><title>Example</title></head><body>{body}</body></html>"


REAL = page("<article>" + ("The actual article text that we came here for. " * 40)
            + "</article>")


@dataclass
class Case:
    name: str
    body: str
    status: int = 200
    headers: dict = field(default_factory=dict)
    rung: str = "plain"
    should_accept: bool = False
    detectable: bool = True
    note: str = ""


CASES: list[Case] = [
    # -- the control: these MUST be accepted, or the corpus proves nothing ---
    Case("real article", REAL, should_accept=True,
         note="control -- a false REJECT here is its own bug"),
    Case("short but real", page("<article>A genuinely short news brief. "
                                "Two sentences is all there is.</article>"),
         should_accept=True, note="control -- thin is not the same as empty"),

    # -- soft failures served as 200 --------------------------------------
    Case("soft 404", page("<h1>Page not found</h1><p>Sorry, we couldn't find "
                          "the page you were looking for. Try our search.</p>"),
         note="200 with site chrome; the nav text makes it look substantial"),
    Case("maintenance page", page("<h1>We'll be back shortly</h1><p>Our site "
                                  "is down for scheduled maintenance. Please "
                                  "check back in a few hours.</p>"),
         note="every request 'succeeds' for the whole outage window"),
    Case("geo block", page("<h1>Not available in your region</h1><p>This "
                           "content is not available in your country due to "
                           "licensing restrictions.</p>"),
         note="looks identical to content on a proxy that moved country"),
    Case("age gate", page("<h1>Are you over 18?</h1><p>You must confirm your "
                          "age to view this page. Enter your date of birth "
                          "below to continue browsing our catalogue.</p>"),
         note="interstitial, real content is one POST away"),
    Case("cookie interstitial",
         page("<h1>We value your privacy</h1><p>We and our 847 partners store "
              "and access information on your device. You can accept all, "
              "reject all, or manage your preferences at any time. Your "
              "choices will be applied across this site.</p>"),
         note="long, prose-shaped, and contains none of the content"),
    Case("rate limit as html",
         page("<h1>Too many requests</h1><p>You are making requests too "
              "quickly. Please slow down and try again in a few minutes.</p>"),
         note="a 429 in a 200 costume -- must back off, not accept"),
    Case("akamai reference page",
         page("<h1>Access Denied</h1><p>You don't have permission to access "
              "this resource. Reference #18.4c6a1502.1755300000.1a2b3c4d</p>"),
         note="Akamai's block page, frequently served with 200"),
    # -- correctly accepted, but only once the label was thought through ----
    # Both of these were first written down as traps and both labels were
    # wrong. Getting them wrong in the safe direction would have inflated the
    # bug count and made the fix worse than the problem.
    Case("search page with no results",
         page("<h1>0 results</h1><p>Your search returned no results. Check "
              "your spelling or try a broader term.</p>"),
         should_accept=True,
         note="the server answered correctly and the data is empty; rejecting "
              "it would escalate forever on genuinely empty searches -- that "
              "is drift's job, not the fetcher's"),
    Case("paywall preview",
         page("<article><p>" + ("The first paragraph of the piece, given "
                                "away free. " * 6) +
              "</p><div class='paywall'><h2>Subscribe to continue reading"
              "</h2><p>Get unlimited access for $1 a week.</p></div></article>"),
         should_accept=True,
         note="no rung ratchet can reach buys a subscription, so escalating "
              "spends 25-150 units to be refused more slowly; must accept, "
              "but must say ok_partial so truncation is visible"),
    Case("wrong page after redirect", REAL.replace("Example", "Homepage"),
         detectable=False,
         note="server redirected to the homepage; bytes are genuine content, "
              "just not the content asked for -- no HTML-only check can see it"),
]


def main() -> int:
    rows, wrong = [], []
    for c in CASES:
        v = classify(status=c.status, body=c.body, headers=c.headers,
                     rung=c.rung, url="https://example.com/target")
        accepted = v.action is Action.ACCEPT
        ok = accepted == c.should_accept
        rows.append({"case": c.name, "action": v.action.value,
                     "outcome": v.outcome.value, "confidence": v.confidence,
                     "expected_accept": c.should_accept, "accepted": accepted,
                     "correct": ok, "detectable": c.detectable,
                     "reason": v.reason, "note": c.note})
        if not ok:
            wrong.append((c, v, accepted))

    graded = [r for r in rows if r["detectable"]]
    traps = [r for r in graded if not r["expected_accept"]]
    false_accepts = [r for r in traps if r["accepted"]]
    controls = [r for r in graded if r["expected_accept"]]
    false_rejects = [r for r in controls if not r["accepted"]]

    print(f"{'case':28} {'verdict':10} {'outcome':22} ok")
    print("-" * 72)
    for r in rows:
        mark = "OK " if r["correct"] else ("!! " if not r["detectable"] else "XX ")
        if not r["detectable"]:
            mark = "-- "
        print(f"{r['case']:28} {r['action']:10} {r['outcome']:22} {mark}")

    print(f"\ntraps (detectable)        {len(traps):3d}")
    print(f"  FALSE ACCEPTS           {len(false_accepts):3d}"
          f"   <- the dangerous class")
    for r in false_accepts:
        print(f"     {r['case']:26} {r['reason']}")
    print(f"controls                  {len(controls):3d}")
    print(f"  false rejects           {len(false_rejects):3d}")
    for r in false_rejects:
        print(f"     {r['case']:26} {r['reason']}")
    undetectable = [r for r in rows if not r["detectable"]]
    print(f"known-undetectable        {len(undetectable):3d}"
          f"   (excluded from the score, on purpose)")
    for r in undetectable:
        print(f"     {r['case']:26} {r['note']}")

    out = Path(__file__).resolve().parent / "results" / "false_accept.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\nwrote {out}")
    return 1 if false_accepts else 0


if __name__ == "__main__":
    raise SystemExit(main())
