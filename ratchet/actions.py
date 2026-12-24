"""What to do on a page once a browser rung has loaded it.

Most "empty" pages are not blocked, they are unfinished: the list renders on
scroll, the price after a click, the table once a selector appears. These
steps let a browser rung finish the page before its HTML is read.

A step is a one-key dict so it survives JSON and a CLI flag unchanged:

    {"wait_for": "css selector"}   wait until it is visible
    {"click": "css selector"}      click it
    {"scroll": 3}                  scroll to the bottom that many times
    {"wait": 500}                  pause, in milliseconds

Steps are validated when the fetcher is built, not when the crawl is three
hours in. They are capped, because "scroll forever" is a loop on someone else's
server.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

MAX_SCROLLS = 50
MAX_WAIT_MS = 15_000
SCROLL_PAUSE_MS = 400
STEP_TIMEOUT_MS = 8_000

_KINDS = ("wait_for", "click", "scroll", "wait")

Step = Mapping[str, Any]


def validate(steps: Iterable[Step] | None) -> list[dict[str, Any]]:
    """Return clean copies of `steps`, or raise ValueError naming the bad one."""
    out: list[dict[str, Any]] = []
    for i, step in enumerate(steps or ()):
        if not isinstance(step, Mapping) or len(step) != 1:
            raise ValueError(f"step {i}: expected a one-key dict, got {step!r}")
        (kind, arg), = step.items()
        if kind not in _KINDS:
            raise ValueError(f"step {i}: unknown step {kind!r}; use one of {_KINDS}")
        if kind in ("wait_for", "click"):
            if not isinstance(arg, str) or not arg.strip():
                raise ValueError(f"step {i}: {kind} needs a non-empty selector")
        else:
            if isinstance(arg, bool) or not isinstance(arg, int) or arg < 0:
                raise ValueError(f"step {i}: {kind} needs a non-negative integer")
            cap = MAX_SCROLLS if kind == "scroll" else MAX_WAIT_MS
            if arg > cap:
                raise ValueError(f"step {i}: {kind} {arg} exceeds the cap of {cap}")
        out.append({kind: arg})
    return out


def run(page: Any, steps: Iterable[Step]) -> list[str]:
    """Apply already-validated steps to a Playwright-shaped `page`.

    A step that fails (selector never appears, element detached) does not stop
    the fetch: the page as it stands is still the best evidence there is, and
    the classifier will say what is wrong with it. Failures are returned so a
    caller can log them.
    """
    failed: list[str] = []
    for step in steps:
        (kind, arg), = step.items()
        try:
            if kind == "wait_for":
                page.wait_for_selector(arg, state="visible", timeout=STEP_TIMEOUT_MS)
            elif kind == "click":
                page.click(arg, timeout=STEP_TIMEOUT_MS)
            elif kind == "scroll":
                for _ in range(arg):
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(SCROLL_PAUSE_MS)
            else:
                page.wait_for_timeout(arg)
        except Exception as exc:
            failed.append(f"{kind}={arg!r}: {type(exc).__name__}")
    return failed


__all__ = ["MAX_SCROLLS", "MAX_WAIT_MS", "Step", "run", "validate"]
