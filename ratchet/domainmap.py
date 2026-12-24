"""A shareable map of what the web does, without sharing what you crawled.

Failure memory compounds within one operator: the second pass is cheaper than
the first because the first wrote down what lost. The obvious next step is that
it should compound *between* operators — the fact that a domain is fronted by
DataDome and answers to nothing below a browser is a property of the web, not
of anyone's crawl, and every operator currently pays to rediscover it alone.

Two things have to be true or this is a bad idea rather than a moat, and both
are enforced here rather than promised in a README.

**1. A map must not describe your crawl.**

Exported entries are keyed by *domain* and carry only facts about the domain:
which rung works, which vendor guards it, whether it lost the whole ladder,
what Crawl-delay it asks for, what kinds of channel it publishes. No URLs, no
paths, no query strings, no bodies, no counts that could fingerprint a target
list. `export_map` builds each entry field by field from a fixed allow-list, so
adding a leaky column to `domains` later cannot silently start exporting it,
and a test asserts no path-like value survives.

**2. An imported map must not be able to cost you money.**

A shared map is an untrusted input. The dangerous lie is not "this domain is
easy" — that fails one cheap fetch and self-corrects. It is "this domain needs
the 150-unit unlocker", which spends your budget on someone else's say-so and
looks like a normal expensive crawl.

So imported knowledge is asymmetric by construction: **a hint may lower what
you spend and may never raise it.** A hint can pin a domain to a cheaper
ceiling, mark it capped, or tell you it publishes a feed. A hint claiming a
domain needs an expensive rung is recorded and ignored for routing — you will
climb there yourself if your own fetches say so, at which point it is your
evidence, not theirs.

Hints also live in their own table. Local evidence is the asset; it is never
overwritten by an import, and dropping every hint is one DELETE.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import tiers
from .memory import Memory, domain_of

SCHEMA_VERSION = 1

# The only fields that ever leave a memory file. Anything not named here is not
# exported, including anything added to the schema later.
EXPORTED_FIELDS = (
    "rung",          # cheapest rung observed to work
    "vendor",        # which bot-management vendor fronts it
    "capped",        # did it lose the whole ladder
    "ceiling",       # and if so, what is the best rung ever seen
    "crawl_delay",   # what the site asks for, so importers are polite first try
    "publishes",     # kinds of channel only: ["sitemap", "feed", "api"]
    "observations",  # evidence weight, coarsened
    "success_rate",  # rounded, so it cannot fingerprint a URL list
)


@dataclass
class MapEntry:
    domain: str
    rung: int | None = None
    vendor: str | None = None
    capped: bool = False
    ceiling: int | None = None
    crawl_delay: float | None = None
    publishes: list[str] = field(default_factory=list)
    observations: int = 0
    success_rate: float | None = None
    source: str | None = None

    def to_json(self) -> dict[str, Any]:
        d = {k: getattr(self, k) for k in EXPORTED_FIELDS}
        return {k: v for k, v in d.items() if v not in (None, [], False)}


def _coarsen(n: int) -> int:
    """Round evidence counts into buckets.

    An exact fetch count is a surprisingly good fingerprint of a target list.
    The merge only needs relative weight, and a bucket gives that.
    """
    for bucket in (1, 3, 10, 30, 100, 300, 1000):
        if n <= bucket:
            return bucket
    return 3000


def _looks_like_a_path(value: Any) -> bool:
    """Would this value leak something about what was crawled?"""
    if not isinstance(value, str):
        return False
    return ("/" in value or "?" in value or "#" in value
            or value.startswith("http"))


def export_map(
    memory: Memory,
    *,
    min_observations: int = 2,
    include_uncapped: bool = True,
    source: str | None = None,
) -> dict[str, Any]:
    """Build a shareable map from a memory file.

    `min_observations` exists so a single fetch does not become a published
    claim about a domain. Two is a low bar deliberately: the point is to drop
    accidents, not to demand certainty.
    """
    entries: dict[str, dict[str, Any]] = {}
    rows = memory._conn.execute(
        """SELECT domain, rung, vendor, ceiling, total_fetches
           FROM domains""").fetchall()

    for row in rows:
        domain = row["domain"]
        if _looks_like_a_path(domain):
            # A domain column should never contain a path. If it does, the
            # bug is upstream and this is not the place to publish it.
            continue

        stat = memory._conn.execute(
            "SELECT COUNT(*) n, SUM(ok) wins FROM fetches WHERE domain = ?",
            (domain,)).fetchone()
        n = stat["n"] or 0
        if n < min_observations:
            continue
        capped = row["ceiling"] is not None
        if not capped and not include_uncapped:
            continue

        published = memory.sources(domain) or {}
        kinds = [k for k in ("sitemap", "feed", "api")
                 if published.get(k + "s") or published.get(k)]

        entry = MapEntry(
            domain=domain,
            rung=row["rung"],
            vendor=row["vendor"],
            capped=capped,
            ceiling=row["ceiling"],
            crawl_delay=None,
            publishes=kinds,
            observations=_coarsen(n),
            # Rounded to one decimal: enough to rank, not enough to identify.
            success_rate=round((stat["wins"] or 0) / n, 1),
            source=source,
        )
        entries[domain] = entry.to_json()

    return {
        "schema": SCHEMA_VERSION,
        "generated_at": round(time.time()),
        "source": source,
        "domains": entries,
    }


def _validate(data: Mapping[str, Any]) -> dict[str, Any]:
    """Reject a map that is malformed or that carries anything path-shaped."""
    if not isinstance(data, Mapping):
        raise ValueError("a domain map must be an object")
    if data.get("schema") != SCHEMA_VERSION:
        raise ValueError(f"unsupported map schema: {data.get('schema')!r}")
    domains = data.get("domains")
    if not isinstance(domains, Mapping):
        raise ValueError("map has no domains object")

    clean: dict[str, Any] = {}
    for domain, entry in domains.items():
        if not isinstance(domain, str) or _looks_like_a_path(domain):
            continue
        if not isinstance(entry, Mapping):
            continue
        kept = {k: v for k, v in entry.items()
                if k in EXPORTED_FIELDS and not _looks_like_a_path(v)}
        clean[domain.lower()] = kept
    return clean


def import_map(
    memory: Memory,
    data: Mapping[str, Any] | str | Path,
    *,
    source: str = "imported",
    trust: float = 1.0,
) -> int:
    """Load a map as *hints*. Returns how many domains were stored.

    Nothing here touches the `domains` table. Hints are advisory and are only
    consulted where local evidence is absent, so an import can never overwrite
    something you measured yourself.
    """
    if isinstance(data, (str, Path)) and not isinstance(data, Mapping):
        data = json.loads(Path(data).read_text(encoding="utf-8"))
    clean = _validate(data)  # type: ignore[arg-type]

    now = time.time()
    n = 0
    with memory._tx() as conn:
        # The table lives in Memory's SCHEMA, so it already exists and no
        # worker has to CREATE it inside a write transaction.
        for domain, entry in clean.items():
            conn.execute(
                """INSERT INTO hints (domain, source, payload, trust, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(domain, source) DO UPDATE SET
                     payload = excluded.payload,
                     trust = excluded.trust,
                     updated_at = excluded.updated_at""",
                (domain, source, json.dumps(entry, sort_keys=True),
                 max(0.0, min(1.0, trust)), now))
            n += 1
    return n


def hint_for(memory: Memory, url_or_domain: str) -> dict[str, Any] | None:
    """The best hint for a domain, or None. Highest trust wins, then newest."""
    domain = domain_of(url_or_domain)
    try:
        row = memory._conn.execute(
            """SELECT payload, source, trust FROM hints WHERE domain = ?
               ORDER BY trust DESC, updated_at DESC LIMIT 1""",
            (domain,)).fetchone()
    except Exception:
        return None            # no hints table: nothing was ever imported
    if row is None:
        return None
    out = json.loads(row["payload"])
    out["_source"] = row["source"]
    out["_trust"] = row["trust"]
    return out


def advisory_ceiling(memory: Memory, url_or_domain: str) -> int | None:
    """A ceiling suggested by a hint, but only ever a cheaper one.

    This is the asymmetry that makes importing a stranger's map safe. A hint
    that says "this domain is hopeless above rung 1" can save you a browser. A
    hint that says "this domain needs the unlocker" is ignored here, because
    acting on it would let a stranger spend your money; if that is true, your
    own ladder will find out and then it is your evidence.
    """
    hint = hint_for(memory, url_or_domain)
    if not hint:
        return None
    local = memory.profile(url_or_domain)
    if local.total_fetches:
        return None            # your own evidence always wins
    ceiling = hint.get("ceiling") if hint.get("capped") else None
    if ceiling is None:
        return None
    try:
        level = int(ceiling)
    except (TypeError, ValueError):
        return None
    if level not in tiers.BY_LEVEL:
        return None
    # A "ceiling" at or above the top rung restricts nothing -- it is a
    # stranger's instruction dressed as a saving. Only a ceiling that actually
    # holds the ladder *down* is accepted, which is what makes the asymmetry
    # exact rather than merely intended.
    if level >= max(tiers.BY_LEVEL):
        return None
    return level


def merge_maps(maps: Iterable[Mapping[str, Any]], *,
               source: str = "merged") -> dict[str, Any]:
    """Combine maps, weighting by evidence and preferring the cheaper claim.

    Where two maps disagree about how hard a domain is, the cheaper claim wins
    unless the expensive one carries more evidence. Ties go to cheaper for the
    same reason imports are asymmetric: being wrong cheaply costs one failed
    fetch, being wrong expensively costs a browser.
    """
    out: dict[str, dict[str, Any]] = {}
    for m in maps:
        for domain, entry in _validate(m).items():
            cur = out.get(domain)
            if cur is None:
                out[domain] = dict(entry)
                continue
            new_rung = entry.get("rung")
            cur_rung = cur.get("rung")
            new_obs = entry.get("observations") or 0
            cur_obs = cur.get("observations") or 0
            cheaper = (new_rung is not None and
                       (cur_rung is None or new_rung < cur_rung))
            if cheaper or new_obs > cur_obs * 3:
                merged = dict(cur)
                merged.update(entry)
                merged["observations"] = max(new_obs, cur_obs)
                out[domain] = merged
    return {"schema": SCHEMA_VERSION, "generated_at": round(time.time()),
            "source": source, "domains": out}


def write_map(data: Mapping[str, Any], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    return p


__all__ = [
    "EXPORTED_FIELDS", "MapEntry", "SCHEMA_VERSION", "advisory_ceiling",
    "export_map", "hint_for", "import_map", "merge_maps", "write_map",
]
