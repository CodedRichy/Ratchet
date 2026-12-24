"""An RFC 9309 robots.txt matcher, because the standard library is not one.

`urllib.robotparser` does prefix matching and first-match precedence. Modern
robots.txt files use neither. Measured against the stdlib parser:

    Disallow: /*/private/     ->  /foo/private/x   reported ALLOWED
    Disallow: /*.pdf$         ->  /report.pdf      reported ALLOWED
    Disallow: /search
    Allow:    /search/public  ->  /search/public   reported DISALLOWED

The first two are permissive failures: ratchet would have fetched paths the
site disallowed, and nothing would ever have said so. That is the worst bug
this project can have -- every other failure here costs money, and this one
costs somebody else's consent. The third is the opposite error and merely
expensive: a page the site explicitly permitted, refused.

Two rules from RFC 9309 §2.2 are what the stdlib is missing:

  * `*` matches any sequence of characters and `$` anchors the end of the path
  * the **most specific** rule wins, measured by pattern length, and `Allow`
    wins a tie -- not the first rule in the file

Group selection follows §2.2.1: the most specific matching user-agent token,
falling back to `*`, and never mixing rules from two groups.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import urlsplit


@dataclass
class Rule:
    allow: bool
    pattern: str
    regex: re.Pattern[str]

    @property
    def specificity(self) -> int:
        # RFC 9309: "the most specific match ... based on the length of the
        # [path] pattern". The raw pattern length, wildcards included, is what
        # the specification and every major implementation compare.
        return len(self.pattern)


@dataclass
class Group:
    agents: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    crawl_delay: float | None = None


def _compile(pattern: str) -> re.Pattern[str]:
    """Turn a robots path pattern into a regex anchored at the path start."""
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    out = []
    for ch in body:
        if ch == "*":
            out.append(".*")
        else:
            out.append(re.escape(ch))
    return re.compile("^" + "".join(out) + ("$" if anchored else ""))


def _target(url: str) -> str:
    """The path-and-query a rule is matched against."""
    parts = urlsplit(url)
    path = parts.path or "/"
    return f"{path}?{parts.query}" if parts.query else path


def parse(text: str) -> list[Group]:
    """Parse robots.txt into groups. Unknown fields are ignored, not fatal."""
    groups: list[Group] = []
    current: Group | None = None
    # Consecutive User-agent lines share one group; a rule line closes the
    # run, so the next User-agent starts a new group.
    accepting_agents = False

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field_name, _, value = line.partition(":")
        key = field_name.strip().lower()
        value = value.strip()

        if key == "user-agent":
            if current is None or not accepting_agents:
                current = Group()
                groups.append(current)
                accepting_agents = True
            current.agents.append(value.lower())
            continue

        if current is None:
            # A rule before any User-agent line belongs to no group. Ignored
            # rather than guessed at, which is what the RFC requires.
            continue
        accepting_agents = False

        if key in ("allow", "disallow"):
            if key == "disallow" and value == "":
                # An empty Disallow is an explicit "nothing is disallowed".
                # Recording it as a rule matching everything would invert it.
                continue
            if not value.startswith("/"):
                if key == "allow" or value != "":
                    continue      # not a path; nothing sane to match
            current.rules.append(Rule(key == "allow", value, _compile(value)))
        elif key == "crawl-delay":
            try:
                current.crawl_delay = max(0.0, float(value))
            except ValueError:
                pass


    return groups


def sitemaps(text_or_groups) -> list[str]:
    """`Sitemap:` URLs from a robots.txt.

    A non-group field in RFC 9309: it belongs to the file, not to any
    user-agent group, so it is read from the raw text rather than from a
    parsed group. Takes the text; a list of groups returns nothing, because
    the information is genuinely not in there.

    Worth having because a sitemap is a list of URLs *the site published for
    crawlers*. Discovering work that way is the difference between reading
    what was offered and guessing at paths nobody advertised.
    """
    if not isinstance(text_or_groups, str):
        return []
    out: list[str] = []
    for raw_line in text_or_groups.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        key, _, value = line.partition(":")
        if key.strip().lower() == "sitemap" and value.strip():
            url = value.strip()
            if url.lower().startswith(("http://", "https://")) and url not in out:
                out.append(url)
    return out


def select(groups: Iterable[Group], agent: str) -> Group | None:
    """The one group that applies, per RFC 9309 §2.2.1.

    Most specific token wins; `*` is the fallback and never beats a real
    match. Rules from two groups are never merged, which is the mistake that
    makes a crawler look like it is ignoring the file.
    """
    agent_l = (agent or "").lower()
    best: Group | None = None
    best_len = -1
    star: Group | None = None

    for group in groups:
        for token in group.agents:
            if token == "*":
                if star is None:
                    star = group
                continue
            # A product token matches if it appears in our agent string, which
            # is how "ratchet-benchmark" is bound by a group naming "ratchet".
            if token and token in agent_l and len(token) > best_len:
                best, best_len = group, len(token)
    return best or star


def crawl_delay(groups: Iterable[Group], agent: str) -> float | None:
    group = select(groups, agent)
    return group.crawl_delay if group else None


def allowed(groups: Iterable[Group], agent: str, url: str) -> tuple[bool, str]:
    """(allowed, the rule that decided it).

    Returning the deciding rule is not decoration: a receipt that says
    "allowed by robots.txt" proves nothing, and "Allow: /search/public" does.
    """
    group = select(groups, agent)
    if group is None or not group.rules:
        return True, "no matching robots.txt group"

    target = _target(url)
    winner: Rule | None = None
    for rule in group.rules:
        if not rule.regex.match(target):
            continue
        if winner is None:
            winner = rule
        elif rule.specificity > winner.specificity:
            winner = rule
        elif rule.specificity == winner.specificity and rule.allow:
            # A tie goes to Allow, per RFC 9309 §2.2.2.
            winner = rule

    if winner is None:
        return True, "no rule matches"
    verb = "Allow" if winner.allow else "Disallow"
    return winner.allow, f"{verb}: {winner.pattern}"


__all__ = ["Group", "Rule", "allowed", "crawl_delay", "parse", "select"]
