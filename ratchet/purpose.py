"""What the fetched page is for, and what the site said about that.

A site can say, in a machine-readable way, what its content may be used for:
Cloudflare's Content Signals (`content-signal: ai-train=no, search=yes`), and
defences such as Anubis whose whole job is to keep AI collectors out. Ratchet
cannot judge what a signal is worth in law. It can refuse to override one, and
write down that it refused.

`purpose` is the caller's declaration of intent:

    None      no declared purpose; nothing here applies (the default)
    "search"  indexing or retrieval for search
    "input"   fed to a model as context at answer time
    "train"   collected to train a model

Only an explicit `=no` is a refusal. A signal that is absent or unset records
no preference, and reading one into it would be inventing a rule.
"""

from __future__ import annotations

from collections.abc import Mapping

PURPOSES = (None, "search", "input", "train")
# The Content Signals key that governs each purpose.
_KEY = {"search": "search", "input": "ai-input", "train": "ai-train"}
# Defences operated to keep AI collection out. Getting past one is a decision
# about the site operator's stated wishes, so it is not made automatically.
AI_GATES = frozenset({"anubis"})
AI_PURPOSES = frozenset({"input", "train"})


class PurposeDenied(RuntimeError):
    """The site has said no to this purpose. Not a failure to route around."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"purpose refused for {url}: {reason}")


def check(purpose: str | None) -> str | None:
    if purpose not in PURPOSES:
        raise ValueError(f"purpose must be one of {PURPOSES[1:]} or None, got {purpose!r}")
    return purpose


def parse_signal(header: str | None) -> dict[str, bool]:
    """`"ai-train=no, search=yes"` -> {"ai-train": False, "search": True}.

    Anything that is not a plain yes or no is dropped, not guessed at.
    """
    out: dict[str, bool] = {}
    for part in (header or "").split(","):
        key, sep, val = part.partition("=")
        val = val.strip().lower()
        if sep and key.strip() and val in ("yes", "no"):
            out[key.strip().lower()] = val == "yes"
    return out


def header_of(headers: Mapping[str, str] | None, name: str) -> str | None:
    return next((v for k, v in (headers or {}).items() if str(k).lower() == name), None)


def refusal(purpose: str | None, headers: Mapping[str, str] | None) -> str | None:
    """Why this response may not be used for `purpose`, or None if it may."""
    if purpose is None:
        return None
    key = _KEY[purpose]
    signal = header_of(headers, "content-signal")
    if parse_signal(signal).get(key) is False:
        return f"site signals {key}=no (content-signal: {signal})"
    return None


def gate_refusal(purpose: str | None, vendor: str | None) -> str | None:
    """Why the ladder may not climb past a defence, or None if it may."""
    if purpose in AI_PURPOSES and vendor in AI_GATES:
        return (f"{vendor} challenge stands between us and the page, and it exists "
                f"to keep AI collection out; purpose={purpose}")
    return None


__all__ = ["AI_GATES", "AI_PURPOSES", "PURPOSES", "PurposeDenied", "check",
           "gate_refusal", "header_of", "parse_signal", "refusal"]
