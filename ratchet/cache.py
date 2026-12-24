"""Rung 0, part one: the fetch you do not make.

Every scraper on GitHub re-downloads a page it already has. Crawl4AI has a
cache and it is the exception; even there it is a convenience, not part of a
cost model. Here it is the bottom of the ladder, priced at zero, because a
cache hit beats plain HTTP on all three axes at once -- it is cheaper, it is
faster, and it cannot be blocked.

Two levels of saving, and the second matters more than people expect:

  * a *fresh* entry is served with no request at all
  * a *stale* entry still carries an ETag or Last-Modified, so the request
    that revalidates it is a conditional one. A 304 is a few hundred bytes
    and no rendering, against a full page and possibly a browser.

This is an HTTP cache, not a scrape archive. It obeys the response's own
Cache-Control, because ignoring `no-store` on someone else's server is how a
scraper ends up holding data it was told not to keep.
"""

from __future__ import annotations

import email.utils
import hashlib
import sqlite3
import time
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from contextlib import contextmanager

from . import store

DEFAULT_PATH = Path(".ratchet") / "cache.db"

# Ratchet does not invent freshness.
#
# RFC 9111 permits a heuristic lifetime when an origin gives no explicit one,
# and an earlier version of this file did that after a 304 while *not* doing it
# on first store -- so a response with no caching headers was stale on arrival
# and fresh for ten minutes after being revalidated. That asymmetry had no
# defence, and picking the generous side of it would have been the wrong repair.
#
# A guessed lifetime serves stale bytes that look exactly like fresh ones. That
# is the same failure as accepting a soft 404: silently wrong output, which is
# strictly worse than a fetch. So freshness comes only from max-age, s-maxage
# or Expires. Everything else revalidates, and a 304 is a few hundred bytes.
#
# The cost, named: a site that sends no caching headers never produces a free
# rung-0 hit, only cheap conditional requests. That is the price of the bytes
# being trustworthy.
HEURISTIC_TTL = 0.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    key           TEXT PRIMARY KEY,
    url           TEXT NOT NULL,
    status        INTEGER NOT NULL,
    body          TEXT NOT NULL,
    headers       TEXT NOT NULL,
    etag          TEXT,
    last_modified TEXT,
    stored_at     REAL NOT NULL,
    fresh_until   REAL NOT NULL,
    hits          INTEGER NOT NULL DEFAULT 0,
    revalidations INTEGER NOT NULL DEFAULT 0,
    body_bytes    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_entries_stored ON entries(stored_at);
"""


def _key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _parse_cache_control(value: str) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for part in value.split(","):
        part = part.strip().lower()
        if not part:
            continue
        if "=" in part:
            k, _, v = part.partition("=")
            out[k.strip()] = v.strip().strip('"')
        else:
            out[part] = None
    return out


def _http_date(value: str) -> float | None:
    """Seconds since the epoch, reading an HTTP date as the UTC it always is.

    `parsedate_to_datetime` returns a *naive* datetime for `-0000` and for a
    missing zone, and `.timestamp()` then reads a naive datetime as **local
    time**. `-0000` is legal and means exactly "UTC, local zone unknown", so
    this is not a malformed-input path -- real servers send it.

    The error is the machine's offset from UTC, silently: 5.5 hours in IST,
    and in the other direction west of UTC, where it makes an `Expires` look
    *later* than the origin meant and serves stale bytes as fresh. That is the
    same failure this module refuses to commit when it declines RFC 9111's
    heuristic freshness, so committing it by accident here would be worse.
    """
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


@dataclass
class Cached:
    """A stored response, and whether it can be used without asking."""

    url: str
    status: int
    body: str
    headers: dict[str, str]
    etag: str | None
    last_modified: str | None
    fresh: bool

    @property
    def validators(self) -> dict[str, str]:
        """Conditional-request headers. Empty when the server gave us none."""
        h = {}
        if self.etag:
            h["If-None-Match"] = self.etag
        if self.last_modified:
            h["If-Modified-Since"] = self.last_modified
        return h

    @property
    def revalidatable(self) -> bool:
        return bool(self.etag or self.last_modified)


class Cache:
    """SQLite-backed HTTP cache. One file, deletable without consequence.

    Kept separate from the memory database on purpose: memory is the asset you
    back up, this is bulk you can throw away and re-earn.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_age: float | None = None,
        respect_no_store: bool = True,
    ) -> None:
        # Resolved at call time rather than bound at import time, so the
        # default can be redirected -- which is how the test suite guarantees
        # it never writes a cache into your working tree.
        self.path = Path(path if path is not None else DEFAULT_PATH)
        # An override for people who know their corpus better than the origin
        # does. None means "believe the response".
        self.max_age = max_age
        self.respect_no_store = respect_no_store
        self._conn = store.connect(
            self.path, setup=lambda conn: conn.executescript(SCHEMA))

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Cache":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    # -- reading -----------------------------------------------------------

    def get(self, url: str) -> Cached | None:
        row = self._conn.execute(
            "SELECT * FROM entries WHERE key = ?", (_key(url),)
        ).fetchone()
        if row is None:
            return None
        fresh = row["fresh_until"] > time.time()
        if not fresh and not (row["etag"] or row["last_modified"]):
            # Stale and unrevalidatable is just cost. Drop it rather than
            # carry a row that can never save anything.
            self.forget(url)
            return None
        import json  # local: keeps import cost off the hot path for misses

        return Cached(
            url=row["url"],
            status=row["status"],
            body=row["body"],
            headers=json.loads(row["headers"]),
            etag=row["etag"],
            last_modified=row["last_modified"],
            fresh=fresh,
        )

    def hit(self, url: str) -> None:
        """Record that a stored body was served without a request."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE entries SET hits = hits + 1 WHERE key = ?", (_key(url),)
            )

    def revalidated(self, url: str, headers: Mapping[str, str] | None = None) -> None:
        """A 304 came back: the stored body is good, extend its freshness."""
        # No heuristic extension: a 304 confirms the bytes are unchanged *now*,
        # not that they will stay unchanged for the next ten minutes.
        fresh_until = self._freshness(headers or {}, default=HEURISTIC_TTL)
        with self._tx() as conn:
            conn.execute(
                """UPDATE entries SET revalidations = revalidations + 1,
                   fresh_until = ? WHERE key = ?""",
                (fresh_until, _key(url)),
            )

    # -- writing -----------------------------------------------------------

    def storable(self, status: int | None, headers: Mapping[str, str]) -> bool:
        """Is this response one we are allowed, and able, to keep?"""
        if status is None or status != 200:
            return False
        cc = _parse_cache_control(
            self._header(headers, "cache-control") or ""
        )
        if self.respect_no_store and ("no-store" in cc or "private" in cc):
            return False
        return True

    def store(
        self,
        url: str,
        status: int | None,
        body: str | None,
        headers: Mapping[str, str],
    ) -> bool:
        """Keep a response. Returns whether it was actually stored."""
        if body is None or not self.storable(status, headers):
            return False
        import json

        fresh_until = self._freshness(headers)
        etag = self._header(headers, "etag")
        last_mod = self._header(headers, "last-modified")
        # No freshness and no validators means every future look-up is a full
        # fetch anyway. Storing it would only cost disk.
        if fresh_until <= time.time() and not (etag or last_mod):
            return False
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO entries
                     (key, url, status, body, headers, etag, last_modified,
                      stored_at, fresh_until, body_bytes)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET
                     status = excluded.status, body = excluded.body,
                     headers = excluded.headers, etag = excluded.etag,
                     last_modified = excluded.last_modified,
                     stored_at = excluded.stored_at,
                     fresh_until = excluded.fresh_until,
                     body_bytes = excluded.body_bytes""",
                (
                    _key(url), url, status, body,
                    json.dumps({k.lower(): v for k, v in headers.items()}),
                    etag, last_mod, time.time(), fresh_until,
                    len(body.encode("utf-8", errors="ignore")),
                ),
            )
        return True

    def forget(self, url: str) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM entries WHERE key = ?", (_key(url),))

    def purge(self, older_than: float = 0.0) -> int:
        """Drop entries stored more than `older_than` seconds ago.

        The boundary is inclusive, so `purge()` with no argument clears
        everything. On a coarse clock an entry written in the same tick as the
        purge compares equal rather than less-than, and an exclusive test
        would leave it behind -- which reads as "purge silently did nothing".
        """
        cutoff = time.time() - older_than
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM entries WHERE stored_at <= ?", (cutoff,))
        return cur.rowcount

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _header(headers: Mapping[str, str], name: str) -> str | None:
        for k, v in headers.items():
            if k.lower() == name:
                return v
        return None

    def _freshness(self, headers: Mapping[str, str], default: float = 0.0) -> float:
        """When does this response stop being usable without asking?"""
        now = time.time()
        if self.max_age is not None:
            return now + self.max_age

        cc = _parse_cache_control(self._header(headers, "cache-control") or "")
        if "no-cache" in cc:
            return now  # storable, but must revalidate every time
        for key in ("s-maxage", "max-age"):
            if cc.get(key):
                try:
                    return now + max(0.0, float(cc[key]))  # type: ignore[arg-type]
                except ValueError:
                    pass

        expires = self._header(headers, "expires")
        if expires:
            ts = _http_date(expires)
            if ts is not None:
                return ts

        if default:
            return now + default
        return now

    # -- reporting ---------------------------------------------------------

    def stats(self) -> dict[str, Any]:
        row = self._conn.execute(
            """SELECT COUNT(*) n, COALESCE(SUM(hits),0) hits,
                      COALESCE(SUM(revalidations),0) revals,
                      COALESCE(SUM(body_bytes),0) bytes,
                      COALESCE(SUM(CASE WHEN fresh_until > ? THEN 1 ELSE 0 END),0) fresh
               FROM entries""",
            (time.time(),),
        ).fetchone()
        return {
            "entries": row["n"],
            "fresh": row["fresh"],
            "hits": row["hits"],
            "revalidations": row["revals"],
            "bytes": row["bytes"],
            # Every one of these was a fetch that did not happen, or happened
            # as a 304 instead of a page.
            "fetches_avoided": row["hits"] + row["revals"],
        }


__all__ = ["Cache", "Cached", "DEFAULT_PATH"]
