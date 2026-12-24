"""Opening a SQLite file that several workers are opening at the same moment.

`timeout=` installs a busy handler, and that handler covers ordinary reads and
writes -- but not everything. Switching journal mode takes a brief exclusive
lock, and SQLite returns SQLITE_BUSY for it *immediately* rather than waiting
on the busy handler. Schema creation has the same shape: `executescript` opens
a write transaction, so N workers creating the same fresh database race on it.

That is exactly the shape of a pool: eight workers open one memory file within
microseconds of each other, one wins, seven get "database is locked" and the
whole bucket dies before a single fetch happens. The failure only appears on
the first run against a new file, which is the worst kind of bug -- invisible
in every test that reuses a database, fatal on the first real crawl.

So setup retries with a short backoff. Steady-state locking still relies on
the busy handler, which does work; this only covers the opening moments.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Callable

BUSY_TIMEOUT_MS = 30_000
SETUP_ATTEMPTS = 40
SETUP_BACKOFF = 0.025  # 40 * 25ms = one second of contention tolerated


def connect(path: str | Path, *, setup: Callable[[sqlite3.Connection], None]
            ) -> sqlite3.Connection:
    """Open `path`, put it in WAL, and run `setup` (schema, migrations).

    `setup` may be called more than once when workers collide, so it must be
    idempotent -- CREATE TABLE IF NOT EXISTS and guarded ALTERs, which is what
    both schemas already are.
    """
    p = Path(path)
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(p), timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")

    last: sqlite3.OperationalError | None = None
    for attempt in range(SETUP_ATTEMPTS):
        try:
            # Reading the mode first means the common case -- an existing WAL
            # database -- never takes the exclusive lock at all.
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            if str(mode).lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            setup(conn)
            conn.commit()
            return conn
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc).lower():
                conn.close()
                raise
            last = exc
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            # Linear backoff, not exponential: the contention window here is
            # milliseconds long, and backing off exponentially would sleep far
            # past the moment the writer finished.
            time.sleep(SETUP_BACKOFF * (1 + attempt % 4))

    conn.close()
    raise sqlite3.OperationalError(
        f"could not open {p} after {SETUP_ATTEMPTS} attempts: {last}")


__all__ = ["connect", "BUSY_TIMEOUT_MS"]
