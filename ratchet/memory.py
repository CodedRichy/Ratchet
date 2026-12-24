"""Per-domain memory.

The gap under every scraper on GitHub: they are stateless per run. Crawl4AI
re-discovers a domain's defences on run 400 exactly the way it did on run 1.
Nothing you learn on site 12 makes site 13 cheaper.

This is the file that fixes that. One SQLite database, four tables, no server.
Every fetch writes; every fetch reads. Cost per domain bends downward instead
of staying flat -- which is the only property here that compounds.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping
from urllib.parse import urlsplit

from . import store, tiers
from .classify import Outcome, Verdict

DEFAULT_PATH = Path(".ratchet") / "memory.db"

# A remembered rung is a hypothesis, not a fact. After this many consecutive
# failures at the remembered rung, stop trusting it and let the ladder re-probe.
DEMOTE_AFTER_FAILURES = 3

# Once a domain has this many wins at a rung, try the rung below occasionally to
# check whether the site relaxed. Defences come down as well as up, and a scraper
# that never re-probes keeps paying yesterday's price forever.
PROBE_DOWN_AFTER_WINS = 25

# --- failure memory ----------------------------------------------------------
# The validation run on 2026-08-14 found that 80% of all cost is spent on URLs
# that fail: a domain that loses the whole ladder still gets climbed to a 25x
# browser on every subsequent pass, because record() only ever wrote a rung on
# success. These three constants are the fix.
#
# A "ladder loss" is one fetch() that ended with no acceptable page after
# exhausting every rung it was allowed to try. Two of those in a row, with no
# intervening success anywhere on the domain, and the domain gets capped.
CAP_AFTER_LOSSES = 2

# A cap is a hypothesis too. Every Nth run under a cap, ignore it and let the
# ladder climb properly -- otherwise a site that fixes its WAF stays blacklisted
# forever. Deterministic rather than random so a benchmark stays reproducible.
PROBE_CAP_EVERY = 10

SCHEMA = """
CREATE TABLE IF NOT EXISTS domains (
    domain              TEXT PRIMARY KEY,
    rung                INTEGER,
    rung_confirmed_at   REAL,
    wins_at_rung        INTEGER NOT NULL DEFAULT 0,
    consecutive_fails   INTEGER NOT NULL DEFAULT 0,
    last_success_at     REAL,
    last_failure_at     REAL,
    last_outcome        TEXT,
    vendor              TEXT,
    total_fetches       INTEGER NOT NULL DEFAULT 0,
    total_cost          REAL NOT NULL DEFAULT 0.0,
    notes               TEXT,
    max_ok_rung         INTEGER,
    last_fail_rung      INTEGER,
    ladder_losses       INTEGER NOT NULL DEFAULT 0,
    ceiling             INTEGER,
    capped_at           REAL,
    capped_runs         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS fetches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    domain        TEXT NOT NULL,
    url           TEXT NOT NULL,
    rung          INTEGER NOT NULL,
    ok            INTEGER NOT NULL,
    outcome       TEXT NOT NULL,
    action        TEXT,
    vendor        TEXT,
    status        INTEGER,
    elapsed_ms    INTEGER,
    body_bytes    INTEGER,
    ts            REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fetches_domain_ts ON fetches(domain, ts DESC);

CREATE TABLE IF NOT EXISTS cookies (
    domain      TEXT PRIMARY KEY,
    jar         TEXT NOT NULL,
    user_agent  TEXT,
    won_at_rung INTEGER,
    updated_at  REAL NOT NULL,
    expires_at  REAL,
    -- Did the cheap rung actually work while holding this jar?
    -- NULL = never tried, 1 = yes, 0 = no. Without this the ladder re-probes
    -- rung 1 on every page of a domain where clearance alone is not enough.
    cheap_ok    INTEGER
);

CREATE TABLE IF NOT EXISTS sources (
    domain      TEXT PRIMARY KEY,
    sitemaps    TEXT NOT NULL DEFAULT '[]',
    feeds       TEXT NOT NULL DEFAULT '[]',
    apis        TEXT NOT NULL DEFAULT '[]',
    has_jsonld  INTEGER NOT NULL DEFAULT 0,
    checked_at  REAL NOT NULL
);

-- Imported domain maps. Deliberately separate from `domains`: local evidence
-- is the asset and is never overwritten by somebody else's file, and dropping
-- every hint is one DELETE. Created here rather than on first import so that
-- concurrent workers cannot race to CREATE it inside a write transaction --
-- the same cold-start failure ratchet/store.py exists to prevent.
CREATE TABLE IF NOT EXISTS hints (
    domain     TEXT NOT NULL,
    source     TEXT NOT NULL,
    payload    TEXT NOT NULL,
    trust      REAL NOT NULL DEFAULT 1.0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (domain, source)
);

CREATE TABLE IF NOT EXISTS parsers (
    domain      TEXT NOT NULL,
    schema_name TEXT NOT NULL,
    parser_hash TEXT NOT NULL,
    code_path   TEXT,
    created_at  REAL NOT NULL,
    retired_at  REAL,
    PRIMARY KEY (domain, schema_name)
);

CREATE TABLE IF NOT EXISTS field_yields (
    domain      TEXT NOT NULL,
    schema_name TEXT NOT NULL,
    field       TEXT NOT NULL,
    samples     INTEGER NOT NULL DEFAULT 0,
    nonnull     INTEGER NOT NULL DEFAULT 0,
    baseline    REAL,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (domain, schema_name, field)
);
"""


def domain_of(url: str) -> str:
    """Registrable-ish host key. Keeps the port, drops credentials and www."""
    host = urlsplit(url if "://" in url else f"//{url}").netloc.lower()
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    if host.startswith("www."):
        host = host[4:]
    return host


@dataclass
class Profile:
    """What memory knows about one domain."""

    domain: str
    rung: int | None = None
    wins_at_rung: int = 0
    consecutive_fails: int = 0
    last_success_at: float | None = None
    last_failure_at: float | None = None
    last_outcome: str | None = None
    vendor: str | None = None
    total_fetches: int = 0
    total_cost: float = 0.0
    max_ok_rung: int | None = None
    last_fail_rung: int | None = None
    ladder_losses: int = 0
    ceiling: int | None = None
    capped_runs: int = 0

    @property
    def capped(self) -> bool:
        """Has this domain lost the ladder often enough to stop climbing?"""
        return self.ceiling is not None

    @property
    def probing_cap(self) -> bool:
        """Is this the run where the cap gets ignored to see if the site fixed itself?"""
        # capped_runs is reset to 0 when the cap is set, so the check has to
        # exclude zero -- otherwise the very first run under a cap probes and
        # the cap never saves anything.
        return (
            self.capped
            and self.capped_runs > 0
            and self.capped_runs % PROBE_CAP_EVERY == 0
        )

    @property
    def trusted(self) -> bool:
        """Is the remembered rung still worth believing?"""
        return self.rung is not None and self.consecutive_fails < DEMOTE_AFTER_FAILURES

    @property
    def due_for_probe(self) -> bool:
        """Should we try one rung cheaper to see if the site relaxed?"""
        return (
            self.rung is not None
            and self.rung > tiers.LOWEST.level
            and self.wins_at_rung >= PROBE_DOWN_AFTER_WINS
        )


class Memory:
    """SQLite-backed domain profile store.

    Safe for concurrent readers and a modest number of writers via WAL. Not a
    distributed store, deliberately -- a single file you can copy, diff and
    delete is worth more here than a service.
    """

    def __init__(self, path: str | Path = DEFAULT_PATH) -> None:
        self.path = Path(path)

        def setup(conn: sqlite3.Connection) -> None:
            conn.executescript(SCHEMA)
            self._conn = conn      # _migrate reads through the attribute
            self._migrate()

        self._conn = store.connect(self.path, setup=setup)
        # url -> True once any failed attempt on it was evidence of refusal,
        # False while every failure so far was inconclusive. Read and cleared
        # by note_ladder(). Per instance on purpose: one fetch() runs on one
        # Ladder, which owns one Memory, and FetchPool gives each worker its own.
        self._run_evidence: dict[str, bool] = {}

    def _migrate(self) -> None:
        """Add columns a database made by an older ratchet is missing.

        The memory file is the asset -- it must survive an upgrade, not be
        deleted and re-learned.
        """
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(domains)")}
        additions = {
            "max_ok_rung": "INTEGER",
            "last_fail_rung": "INTEGER",
            "ladder_losses": "INTEGER NOT NULL DEFAULT 0",
            "ceiling": "INTEGER",
            "capped_at": "REAL",
            "capped_runs": "INTEGER NOT NULL DEFAULT 0",
        }
        for col, decl in additions.items():
            if col not in have:
                self._conn.execute(f"ALTER TABLE domains ADD COLUMN {col} {decl}")

        # The cookies table shipped one commit before cheap_ok did, so a
        # database created in between exists in the wild (mine).
        cookie_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(cookies)")}
        if cookie_cols and "cheap_ok" not in cookie_cols:
            self._conn.execute("ALTER TABLE cookies ADD COLUMN cheap_ok INTEGER")

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Memory":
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

    # -- profiles ----------------------------------------------------------

    def profile(self, url_or_domain: str) -> Profile:
        domain = domain_of(url_or_domain)
        row = self._conn.execute(
            "SELECT * FROM domains WHERE domain = ?", (domain,)
        ).fetchone()
        if row is None:
            return Profile(domain=domain)
        return Profile(
            domain=row["domain"],
            rung=row["rung"],
            wins_at_rung=row["wins_at_rung"],
            consecutive_fails=row["consecutive_fails"],
            last_success_at=row["last_success_at"],
            last_failure_at=row["last_failure_at"],
            last_outcome=row["last_outcome"],
            vendor=row["vendor"],
            total_fetches=row["total_fetches"],
            total_cost=row["total_cost"],
            max_ok_rung=row["max_ok_rung"],
            last_fail_rung=row["last_fail_rung"],
            ladder_losses=row["ladder_losses"],
            ceiling=row["ceiling"],
            capped_runs=row["capped_runs"],
        )

    def ceiling_for(self, url_or_domain: str) -> int | None:
        """Highest rung this domain is still allowed to climb to, or None.

        This is the failure half of memory. A domain that lost the entire
        ladder twice running gets pinned to the best rung that ever actually
        returned a page -- rung 1 if none ever did. Climbing to a browser that
        already lost twice is the single most expensive thing ratchet can do.
        """
        p = self.profile(url_or_domain)
        if not p.capped or p.probing_cap:
            return None
        return p.ceiling

    def note_ladder(self, url: str, *, ok: bool, capped: bool = False) -> None:
        """Record the outcome of a whole fetch(), not one attempt.

        Called once per fetch() by the Ladder. `capped` says a cap was in force
        for that run, which is what drives the periodic probe.
        """
        domain = domain_of(url)
        now = time.time()
        # A run whose every recorded failure was a timeout, a DNS miss, a reset
        # or a proxy fault never heard the site refuse anything, so it is not a
        # loss. A run with nothing recorded (a caller using note_ladder alone)
        # keeps the old meaning and counts.
        inconclusive_run = self._run_evidence.pop(url, None) is False
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO domains (domain) VALUES (?)
                   ON CONFLICT(domain) DO NOTHING""",
                (domain,),
            )
            if capped:
                conn.execute(
                    "UPDATE domains SET capped_runs = capped_runs + 1 WHERE domain = ?",
                    (domain,),
                )
            if ok:
                # A win anywhere on the domain clears the loss streak. Two URLs
                # on one host where only one is fetchable must not cap the host.
                conn.execute(
                    "UPDATE domains SET ladder_losses = 0 WHERE domain = ?", (domain,)
                )
                return
            if inconclusive_run:
                return

            conn.execute(
                "UPDATE domains SET ladder_losses = ladder_losses + 1 WHERE domain = ?",
                (domain,),
            )
            row = conn.execute(
                "SELECT ladder_losses, max_ok_rung, ceiling FROM domains WHERE domain = ?",
                (domain,),
            ).fetchone()
            if row["ladder_losses"] < CAP_AFTER_LOSSES or row["ceiling"] is not None:
                return
            conn.execute(
                """UPDATE domains SET ceiling = ?, capped_at = ?, capped_runs = 0
                   WHERE domain = ?""",
                (row["max_ok_rung"] or tiers.LOWEST.level, now, domain),
            )

    def uncap(self, url_or_domain: str) -> None:
        """Lift a cap by hand and let the domain climb again."""
        domain = domain_of(url_or_domain)
        with self._tx() as conn:
            conn.execute(
                """UPDATE domains SET ceiling = NULL, capped_at = NULL,
                   capped_runs = 0, ladder_losses = 0 WHERE domain = ?""",
                (domain,),
            )

    def capped_domains(self) -> list[tuple[str, int]]:
        """(domain, ceiling) for every capped domain. The savings ledger."""
        return [
            (r["domain"], r["ceiling"])
            for r in self._conn.execute(
                "SELECT domain, ceiling FROM domains WHERE ceiling IS NOT NULL"
                " ORDER BY domain"
            )
        ]

    def start_rung(self, url_or_domain: str, *, floor: int | None = None) -> tiers.Rung:
        """The rung to begin at. This is the whole point of the library.

        Unknown domain -> cheapest rung. Known domain -> whatever worked last
        time, occasionally probing one cheaper. Distrusted domain -> back to the
        bottom so the ladder can re-derive the answer.
        """
        p = self.profile(url_or_domain)
        if not p.trusted:
            chosen = tiers.LOWEST
        elif p.due_for_probe:
            chosen = tiers.next_below(p.rung) or tiers.LOWEST  # type: ignore[arg-type]
        else:
            chosen = tiers.get(p.rung)  # type: ignore[arg-type]

        if floor is not None and chosen.level < floor:
            chosen = tiers.get(floor)
        return chosen

    # -- recording ---------------------------------------------------------

    def record(
        self,
        url: str,
        rung: str | int | tiers.Rung,
        verdict: Verdict,
        *,
        status: int | None = None,
        elapsed_ms: int | None = None,
        body_bytes: int | None = None,
    ) -> None:
        """Write one attempt and fold it into the domain profile."""
        domain = domain_of(url)
        r = tiers.get(rung)
        now = time.time()
        ok = verdict.ok

        with self._tx() as conn:
            conn.execute(
                """INSERT INTO fetches
                   (domain, url, rung, ok, outcome, action, vendor, status,
                    elapsed_ms, body_bytes, ts)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    domain,
                    url,
                    r.level,
                    int(ok),
                    verdict.outcome.value,
                    verdict.action.value,
                    verdict.vendor,
                    status,
                    elapsed_ms,
                    body_bytes,
                    now,
                ),
            )
            conn.execute(
                """INSERT INTO domains (domain, total_fetches, total_cost)
                   VALUES (?, 0, 0.0)
                   ON CONFLICT(domain) DO NOTHING""",
                (domain,),
            )

            if ok:
                prev = conn.execute(
                    "SELECT rung, wins_at_rung FROM domains WHERE domain = ?", (domain,)
                ).fetchone()
                same_rung = prev is not None and prev["rung"] == r.level
                wins = (prev["wins_at_rung"] + 1) if same_rung else 1
                # A win above the cap means the cap was wrong -- that is what
                # the periodic probe exists to discover, so honour it.
                conn.execute(
                    """UPDATE domains SET
                         rung = ?, rung_confirmed_at = ?, wins_at_rung = ?,
                         consecutive_fails = 0, last_success_at = ?,
                         last_outcome = ?, vendor = COALESCE(?, vendor),
                         total_fetches = total_fetches + 1,
                         total_cost = total_cost + ?,
                         max_ok_rung = MAX(COALESCE(max_ok_rung, ?), ?),
                         ceiling = CASE WHEN ceiling IS NOT NULL AND ? > ceiling
                             THEN NULL ELSE ceiling END,
                         capped_at = CASE WHEN ceiling IS NOT NULL AND ? > ceiling
                             THEN NULL ELSE capped_at END
                       WHERE domain = ?""",
                    (
                        r.level,
                        now,
                        wins,
                        now,
                        verdict.outcome.value,
                        verdict.vendor,
                        r.cost,
                        r.level,
                        r.level,
                        r.level,
                        r.level,
                        domain,
                    ),
                )
            elif verdict.inconclusive:
                # Nothing was refused: a timeout, a DNS miss, a reset, a proxy
                # fault. Kept as history and as cost, which were both real, but
                # not as a step towards distrust -- one bad network evening
                # must not demote a rung or, through note_ladder, cap a domain
                # in a file that gets exported and shared.
                self._run_evidence.setdefault(url, False)
                conn.execute(
                    """UPDATE domains SET
                         last_failure_at = ?, last_outcome = ?,
                         total_fetches = total_fetches + 1,
                         total_cost = total_cost + ?
                       WHERE domain = ?""",
                    (now, verdict.outcome.value, r.cost, domain),
                )
            else:
                self._run_evidence[url] = True
                # Only count a failure against the remembered rung. A failure at
                # some other rung during escalation says nothing about it.
                # The rung is written down either way now: which rung lost is
                # the expensive fact, and it used to be thrown away.
                conn.execute(
                    """UPDATE domains SET
                         consecutive_fails = CASE WHEN rung = ?
                             THEN consecutive_fails + 1 ELSE consecutive_fails END,
                         last_failure_at = ?, last_outcome = ?,
                         last_fail_rung = ?,
                         vendor = COALESCE(?, vendor),
                         total_fetches = total_fetches + 1,
                         total_cost = total_cost + ?
                       WHERE domain = ?""",
                    (
                        r.level,
                        now,
                        verdict.outcome.value,
                        r.level,
                        verdict.vendor,
                        r.cost,
                        domain,
                    ),
                )

    def forget(self, url_or_domain: str) -> None:
        """Drop a domain's remembered rung. Keeps history."""
        domain = domain_of(url_or_domain)
        with self._tx() as conn:
            conn.execute(
                """UPDATE domains SET rung = NULL, wins_at_rung = 0,
                   consecutive_fails = 0 WHERE domain = ?""",
                (domain,),
            )

    # -- clearance -----------------------------------------------------------
    # When a browser finally clears a challenge, the site hands back a cookie
    # that says "this visitor is fine". Every scraper then throws it away with
    # the browser context. Kept and replayed, it turns the *next* page on that
    # domain from a 25x browser fetch into a 1x plain one -- and, unlike every
    # other optimisation here, it also raises the success rate, because plain
    # HTTP now gets through a door it could not open by itself.
    #
    # The catch that makes naive versions fail: a clearance cookie is bound to
    # the fingerprint that earned it. Replaying it under a different
    # user-agent is worse than not replaying it at all, because it looks like
    # a stolen session. So the user-agent is stored with the jar and they are
    # only ever replayed together.

    def save_cookies(
        self,
        url_or_domain: str,
        jar: Mapping[str, str],
        *,
        user_agent: str | None = None,
        rung: str | int | tiers.Rung | None = None,
        ttl: float | None = None,
    ) -> None:
        if not jar:
            return
        domain = domain_of(url_or_domain)
        now = time.time()
        level = tiers.get(rung).level if rung is not None else None
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO cookies
                     (domain, jar, user_agent, won_at_rung, updated_at, expires_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(domain) DO UPDATE SET
                     jar = excluded.jar, user_agent = excluded.user_agent,
                     won_at_rung = COALESCE(excluded.won_at_rung, cookies.won_at_rung),
                     updated_at = excluded.updated_at,
                     expires_at = excluded.expires_at""",
                (domain, json.dumps(dict(jar)), user_agent, level, now,
                 now + ttl if ttl else None),
            )
            # A new jar is a new hypothesis: whatever we learned about the
            # cheap rung under the previous one no longer applies.
            conn.execute(
                "UPDATE cookies SET cheap_ok = NULL WHERE domain = ? AND jar != ?",
                (domain, json.dumps(dict(jar))),
            )

    def cookies(self, url_or_domain: str) -> tuple[dict[str, str], str | None]:
        """(jar, user_agent) for a domain. Empty when there is nothing usable."""
        row = self._conn.execute(
            "SELECT * FROM cookies WHERE domain = ?", (domain_of(url_or_domain),)
        ).fetchone()
        if row is None:
            return {}, None
        if row["expires_at"] is not None and row["expires_at"] < time.time():
            return {}, None
        try:
            return json.loads(row["jar"]), row["user_agent"]
        except (ValueError, TypeError):
            return {}, None

    def clearance_probe_due(self, url_or_domain: str) -> bool:
        """Should we retry a cheaper rung because we now hold clearance?

        Exactly once per jar. The remembered rung was learned *without* the
        cookie, so it is stale evidence -- but if the cheap rung fails while
        holding the jar, clearance was not the missing piece and re-probing
        every page would just be a slower way to reach the same browser.
        """
        row = self._conn.execute(
            "SELECT cheap_ok FROM cookies WHERE domain = ?",
            (domain_of(url_or_domain),),
        ).fetchone()
        return row is not None and row["cheap_ok"] is None

    def note_clearance_probe(self, url_or_domain: str, *, worked: bool) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE cookies SET cheap_ok = ? WHERE domain = ?",
                (1 if worked else 0, domain_of(url_or_domain)),
            )

    def drop_cookies(self, url_or_domain: str) -> None:
        """Forget a jar. Call this the moment replaying it stops working."""
        with self._tx() as conn:
            conn.execute("DELETE FROM cookies WHERE domain = ?",
                         (domain_of(url_or_domain),))

    # -- published sources -------------------------------------------------
    # Discovery is per domain and rarely changes. Remembering the answer --
    # including a negative one -- means a corpus is probed once, ever, rather
    # than once per run.

    def save_sources(self, url_or_domain: str, found: Any) -> None:
        """Persist what a domain publishes deliberately.

        Takes a `sources.Sources` but is typed loosely so memory stays free of
        an import it does not otherwise need.
        """
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO sources
                     (domain, sitemaps, feeds, apis, has_jsonld, checked_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(domain) DO UPDATE SET
                     sitemaps = excluded.sitemaps, feeds = excluded.feeds,
                     apis = excluded.apis, has_jsonld = excluded.has_jsonld,
                     checked_at = excluded.checked_at""",
                (
                    domain_of(url_or_domain),
                    json.dumps(list(found.sitemaps)),
                    json.dumps(list(found.feeds)),
                    json.dumps(list(found.apis)),
                    int(bool(found.structured)),
                    time.time(),
                ),
            )

    def sources(self, url_or_domain: str) -> dict[str, Any] | None:
        """What we already learned this domain publishes, or None if unchecked."""
        row = self._conn.execute(
            "SELECT * FROM sources WHERE domain = ?", (domain_of(url_or_domain),)
        ).fetchone()
        if row is None:
            return None
        return {
            "domain": row["domain"],
            "sitemaps": json.loads(row["sitemaps"]),
            "feeds": json.loads(row["feeds"]),
            "apis": json.loads(row["apis"]),
            "has_jsonld": bool(row["has_jsonld"]),
            "checked_at": row["checked_at"],
        }

    def unreachable_with_alternatives(self) -> list[dict[str, Any]]:
        """Capped domains that publish a channel we could be using instead.

        This is the join that makes both halves of rung 0 worth more than
        either alone: failure memory knows which domains beat the ladder, and
        source discovery knows which of those were never worth scraping in the
        first place. Nothing else reports this because nothing else records
        either side.
        """
        rows = self._conn.execute(
            """SELECT d.domain, s.sitemaps, s.feeds, s.apis
               FROM domains d JOIN sources s ON s.domain = d.domain
               WHERE d.ceiling IS NOT NULL
                 AND (s.feeds != '[]' OR s.apis != '[]' OR s.sitemaps != '[]')
               ORDER BY d.domain"""
        ).fetchall()
        out = []
        for row in rows:
            apis, feeds = json.loads(row["apis"]), json.loads(row["feeds"])
            sitemaps = json.loads(row["sitemaps"])
            out.append({
                "domain": row["domain"],
                "use_instead": (apis or feeds or sitemaps)[0],
                "apis": apis, "feeds": feeds, "sitemaps": sitemaps,
            })
        return out

    # -- parsers -----------------------------------------------------------

    def parser(self, url_or_domain: str, schema_name: str) -> sqlite3.Row | None:
        return self._conn.execute(
            """SELECT * FROM parsers
               WHERE domain = ? AND schema_name = ? AND retired_at IS NULL""",
            (domain_of(url_or_domain), schema_name),
        ).fetchone()

    def save_parser(
        self,
        url_or_domain: str,
        schema_name: str,
        parser_hash: str,
        code_path: str | None = None,
    ) -> None:
        """Record the compiled parser for a site.

        The LLM writes a parser once per site, not once per page. This row is
        what stops it being called again.
        """
        with self._tx() as conn:
            conn.execute(
                """INSERT INTO parsers
                     (domain, schema_name, parser_hash, code_path, created_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(domain, schema_name) DO UPDATE SET
                     parser_hash = excluded.parser_hash,
                     code_path   = excluded.code_path,
                     created_at  = excluded.created_at,
                     retired_at  = NULL""",
                (
                    domain_of(url_or_domain),
                    schema_name,
                    parser_hash,
                    code_path,
                    time.time(),
                ),
            )

    def retire_parser(self, url_or_domain: str, schema_name: str) -> None:
        with self._tx() as conn:
            conn.execute(
                """UPDATE parsers SET retired_at = ?
                   WHERE domain = ? AND schema_name = ? AND retired_at IS NULL""",
                (time.time(), domain_of(url_or_domain), schema_name),
            )

    # -- drift -------------------------------------------------------------

    def observe(
        self, url_or_domain: str, schema_name: str, record: Mapping[str, Any]
    ) -> None:
        """Fold one extracted record into per-field yield stats.

        Scrapling relocates a moved element, which is good, and tells you
        nothing about whether the data got worse, which is the part that
        actually costs you. This is the missing signal.
        """
        domain = domain_of(url_or_domain)
        now = time.time()
        with self._tx() as conn:
            for field, value in record.items():
                filled = int(value is not None and value != "" and value != [])
                conn.execute(
                    """INSERT INTO field_yields
                         (domain, schema_name, field, samples, nonnull, updated_at)
                       VALUES (?,?,?,1,?,?)
                       ON CONFLICT(domain, schema_name, field) DO UPDATE SET
                         samples    = samples + 1,
                         nonnull    = nonnull + ?,
                         updated_at = ?""",
                    (domain, schema_name, field, filled, now, filled, now),
                )

    def freeze_baseline(self, url_or_domain: str, schema_name: str) -> None:
        """Snapshot current yields as the healthy baseline to compare against."""
        with self._tx() as conn:
            conn.execute(
                """UPDATE field_yields
                   SET baseline = CAST(nonnull AS REAL) / MAX(samples, 1)
                   WHERE domain = ? AND schema_name = ?""",
                (domain_of(url_or_domain), schema_name),
            )

    def drifted(
        self,
        url_or_domain: str,
        schema_name: str,
        *,
        drop: float = 0.3,
        min_samples: int = 20,
    ) -> list[tuple[str, float, float]]:
        """Fields whose fill rate fell more than `drop` below baseline.

        Returns (field, baseline, current). Feed these to the recompiler --
        one field at a time, not the whole parser.
        """
        rows = self._conn.execute(
            """SELECT field, samples, nonnull, baseline FROM field_yields
               WHERE domain = ? AND schema_name = ? AND baseline IS NOT NULL
                 AND samples >= ?""",
            (domain_of(url_or_domain), schema_name, min_samples),
        ).fetchall()
        out = []
        for row in rows:
            current = row["nonnull"] / max(row["samples"], 1)
            if row["baseline"] - current >= drop:
                out.append((row["field"], row["baseline"], current))
        return out

    # -- reporting ---------------------------------------------------------

    def stats(self, url_or_domain: str | None = None) -> dict[str, Any]:
        """Cost accounting. Nobody else reports which rung you actually paid for."""
        if url_or_domain:
            where, params = "WHERE domain = ?", (domain_of(url_or_domain),)
        else:
            where, params = "", ()

        by_rung = self._conn.execute(
            f"""SELECT rung, COUNT(*) n, SUM(ok) wins,
                       AVG(elapsed_ms) avg_ms
                FROM fetches {where} GROUP BY rung ORDER BY rung""",
            params,
        ).fetchall()
        by_outcome = self._conn.execute(
            f"""SELECT outcome, COUNT(*) n FROM fetches {where}
                GROUP BY outcome ORDER BY n DESC""",
            params,
        ).fetchall()

        total_cost = 0.0
        total_n = 0
        rungs = []
        for row in by_rung:
            r = tiers.BY_LEVEL.get(row["rung"])
            cost = (r.cost if r else 1.0) * row["n"]
            total_cost += cost
            total_n += row["n"]
            rungs.append(
                {
                    "rung": r.name if r else str(row["rung"]),
                    "fetches": row["n"],
                    "wins": row["wins"] or 0,
                    "avg_ms": round(row["avg_ms"] or 0),
                    "cost_units": round(cost, 1),
                }
            )
        return {
            "domain": domain_of(url_or_domain) if url_or_domain else "*",
            "fetches": total_n,
            "cost_units": round(total_cost, 1),
            "cost_per_fetch": round(total_cost / total_n, 2) if total_n else 0.0,
            "by_rung": rungs,
            "by_outcome": {row["outcome"]: row["n"] for row in by_outcome},
        }

    def export(self, path: str | Path) -> None:
        """Dump domain profiles as JSON. This file is the compounding asset --
        it is what makes run 400 cheaper than run 1, so back it up."""
        rows = self._conn.execute("SELECT * FROM domains ORDER BY domain").fetchall()
        payload = [dict(r) for r in rows]
        Path(path).write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )


__all__ = ["Memory", "Profile", "domain_of", "Outcome", "DEFAULT_PATH"]
