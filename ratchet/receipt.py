"""An append-only, hash-chained record of what was fetched and why.

Three questions get asked about a crawl after the fact, and a scraper that
cannot answer them is a liability rather than a tool:

  *compliance* -- did you honour robots.txt on this URL, at the time, and which
  rule allowed it? "We generally respect robots" is not an answer; the rule that
  matched, recorded at fetch time, is.

  *provenance* -- is this the page you say it is? A content hash written when
  the bytes arrived makes a downstream dataset checkable against its source
  rather than merely asserted.

  *cost* -- where did the money go? Per-rung attempts, per URL, in units and in
  dollars, so a bill can be attributed instead of estimated.

Each record carries the SHA-256 of the previous one, so the log is a chain.
Deleting a record, reordering two, or editing a field breaks the link at that
point and `verify()` names the index.

**What the chain does and does not prove.** It detects truncation, accidental
edits and partial corruption -- the failure modes that actually happen. It does
*not* stop a determined forger, who can simply recompute every hash from the
edit onwards. Making it tamper-*proof* needs an anchor outside the file: commit
`head()` somewhere append-only, publish it, or sign it. The chain narrows
forgery to "rewrite everything after the edit AND control the anchor" rather
than "change one number", and that is the honest claim.

**Never written:** cookie values, `Authorization` headers, proxy credentials,
or response bodies. A receipt records *that* a clearance jar was used and which
rung earned it, never the jar -- an audit log that leaks session tokens is a
credential dump with good intentions. Bodies are referenced by hash, not
copied, so the log stays small and carries nothing licence-encumbered.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

GENESIS = "0" * 64


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


@dataclass
class AttemptRecord:
    rung: str
    outcome: str
    action: str
    status: int | None = None
    elapsed_ms: int = 0
    identity: str = ""
    vendor: str | None = None
    cost_units: float = 0.0
    spend_usd: float = 0.0
    signals: list[str] = field(default_factory=list)


@dataclass
class Receipt:
    """One fetch, start to finish."""

    url: str
    ok: bool
    ts: float = 0.0
    final_url: str | None = None
    rung: str | None = None
    status: int | None = None
    outcome: str | None = None
    attempts: list[AttemptRecord] = field(default_factory=list)
    cost_units: float = 0.0
    spend_usd: float = 0.0
    bytes: int = 0
    content_sha256: str | None = None
    from_cache: bool = False
    capped: bool = False
    # Compliance, recorded at fetch time rather than reconstructed later.
    robots_allowed: bool | None = None
    robots_rule: str | None = None
    robots_agent: str | None = None
    crawl_delay: float | None = None
    user_agent: str | None = None
    # What the site itself declared about AI use, verbatim, e.g.
    # "ai-train=no, search=yes". Recorded as sent so a later audit sees the
    # signal that was in force at fetch time, not a reading of it.
    content_signal: str | None = None
    # The site answered our Accept header with markdown instead of HTML.
    markdown: bool = False
    # Facts about credentials, never the credentials.
    used_clearance: bool = False
    clearance_rung: str | None = None
    error: str | None = None
    note: str | None = None

    def payload(self) -> dict[str, Any]:
        d = asdict(self)
        d["ts"] = self.ts or time.time()
        return d


def _canonical(obj: dict[str, Any]) -> str:
    """Stable bytes for hashing: sorted keys, no incidental whitespace."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def link_hash(prev: str, body: dict[str, Any]) -> str:
    return sha256_hex(prev + _canonical(body))


class ReceiptLog:
    """Append-only JSONL, one receipt per line, each linked to the last.

    Safe to share between threads. Each line is written with a single `write`
    of one complete record, which is what keeps a crashed process from leaving
    a half-line that breaks the chain for everything after it.
    """

    def __init__(self, path: str | Path, *, fsync: bool = False) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fsync = fsync
        self._lock = threading.Lock()
        self._prev = self._tail_hash()
        self._count = 0

    # -- reading -----------------------------------------------------------

    def _tail_hash(self) -> str:
        """Resume an existing chain rather than starting a second one."""
        last = GENESIS
        if not self.path.exists():
            return last
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    last = json.loads(line)["hash"]
                except (ValueError, KeyError):
                    # A damaged tail line is left alone: appending after it
                    # would bury the damage, and verify() should report it.
                    break
        return last

    def __iter__(self) -> Iterator[dict[str, Any]]:
        if not self.path.exists():
            return iter(())
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    yield json.loads(line)

    def records(self) -> list[dict[str, Any]]:
        return list(self)

    def head(self) -> str:
        """The current chain head -- the value worth anchoring elsewhere."""
        return self._prev

    # -- writing -----------------------------------------------------------

    def append(self, receipt: Receipt) -> str:
        body = receipt.payload()
        with self._lock:
            h = link_hash(self._prev, body)
            line = _canonical({"prev": self._prev, "hash": h, **body})
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                if self.fsync:
                    os.fsync(fh.fileno())
            self._prev = h
            self._count += 1
        return h

    # -- checking ----------------------------------------------------------

    def verify(self) -> tuple[bool, int | None, str]:
        """(intact, first_bad_index, reason).

        Recomputes every link. A break means the file was edited, truncated
        mid-line, or concatenated with another log -- not which of those.
        """
        prev = GENESIS
        i = -1
        for i, rec in enumerate(self):
            if rec.get("prev") != prev:
                return False, i, "record does not follow the one before it"
            body = {k: v for k, v in rec.items() if k not in ("prev", "hash")}
            if link_hash(prev, body) != rec.get("hash"):
                return False, i, "contents do not match the recorded hash"
            prev = rec["hash"]
        return True, None, f"{i + 1} records, chain intact"

    def totals(self) -> dict[str, Any]:
        n = ok = 0
        units = usd = 0.0
        for rec in self:
            n += 1
            ok += 1 if rec.get("ok") else 0
            units += rec.get("cost_units") or 0.0
            usd += rec.get("spend_usd") or 0.0
        return {"receipts": n, "ok": ok, "cost_units": round(units, 3),
                "spend_usd": round(usd, 6),
                "cost_per_page": round(units / ok, 3) if ok else None}


_SHARED: dict[str, "ReceiptLog"] = {}
_SHARED_LOCK = threading.Lock()


def shared_log(path: str | Path, **kwargs: Any) -> ReceiptLog:
    """One ReceiptLog per file, per process.

    A chain has exactly one tail. Two ReceiptLog objects over the same file
    each read that tail when they are built, then both append from it, and the
    chain forks -- silently, because both files are valid JSONL and only
    verify() ever notices.

    That is not hypothetical: FetchPool builds one Ladder per worker, so a pool
    given a receipts path was creating one log per worker. A twenty-URL crawl
    across four workers produced twenty correct-looking records whose chain
    broke at the tenth.

    The limit this does not fix, stated rather than hidden: two *processes*
    writing one file still fork it, because the tail is only consulted at open
    time. Give each process its own file and merge afterwards, or accept that
    verify() will name the fork. Serialising across processes needs a file
    lock, which is a much larger promise than this module makes.
    """
    key = str(Path(path).resolve())
    with _SHARED_LOCK:
        log = _SHARED.get(key)
        if log is None:
            log = ReceiptLog(path, **kwargs)
            _SHARED[key] = log
        return log


def receipt_from_result(result: Any, *, url: str | None = None,
                        **extra: Any) -> Receipt:
    """Build a Receipt from a ladder Result.

    Kept out of Result itself so the ladder does not grow a dependency on the
    logging format, and so a caller with its own record type can ignore this
    module entirely.
    """
    from . import tiers

    attempts = []
    for a in getattr(result, "attempts", []) or []:
        rung = tiers.get(a.rung)
        attempts.append(AttemptRecord(
            rung=a.rung,
            outcome=a.verdict.outcome.value,
            action=a.verdict.action.value,
            status=a.status,
            elapsed_ms=a.elapsed_ms,
            identity=a.identity,
            vendor=a.verdict.vendor,
            cost_units=rung.cost,
            spend_usd=rung.spend(ok=a.verdict.ok),
            signals=list(a.verdict.signals),
        ))

    body = getattr(result, "body", "") or ""
    low = {str(k).lower(): v for k, v in (getattr(result, "headers", None) or {}).items()}
    extra.setdefault("content_signal", low.get("content-signal") or None)
    extra.setdefault("markdown", "text/markdown" in str(low.get("content-type", "")).lower())
    return Receipt(
        url=url or result.url,
        ok=True,
        ts=time.time(),
        final_url=getattr(result, "final_url", None),
        rung=result.rung,
        status=result.status,
        outcome=result.verdict.outcome.value,
        attempts=attempts,
        cost_units=result.cost_units,
        spend_usd=result.spend_usd,
        bytes=len(body.encode("utf-8", "ignore")),
        content_sha256=sha256_hex(body) if body else None,
        from_cache=getattr(result, "from_cache", False),
        capped=getattr(result, "capped", False),
        **extra,
    )


def receipt_from_error(url: str, error: BaseException, *,
                       attempts: Sequence[Any] = (), **extra: Any) -> Receipt:
    """A failure is worth a receipt too -- it is where the money went."""
    from . import tiers

    records = []
    for a in attempts or []:
        rung = tiers.get(a.rung)
        records.append(AttemptRecord(
            rung=a.rung,
            outcome=a.verdict.outcome.value,
            action=a.verdict.action.value,
            status=a.status,
            elapsed_ms=a.elapsed_ms,
            identity=a.identity,
            vendor=a.verdict.vendor,
            cost_units=rung.cost,
            spend_usd=rung.spend(ok=a.verdict.ok),
            signals=list(a.verdict.signals),
        ))
    return Receipt(
        url=url,
        ok=False,
        ts=time.time(),
        attempts=records,
        cost_units=sum(r.cost_units for r in records),
        spend_usd=sum(r.spend_usd for r in records),
        outcome=records[-1].outcome if records else None,
        error=f"{type(error).__name__}: {error}",
        **extra,
    )


__all__ = [
    "AttemptRecord", "GENESIS", "Receipt", "ReceiptLog", "link_hash",
    "receipt_from_error", "receipt_from_result", "sha256_hex",
]
