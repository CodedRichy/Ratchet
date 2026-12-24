"""Concurrency, without giving up anything ratchet guarantees.

The Ladder is sequential on purpose: pacing, robots decisions and memory are
all per-domain, and a naive thread pool over a shared Ladder would race on all
three at once. The usual fixes -- a global lock, or a per-domain lock table --
either destroy the parallelism or add a deadlock surface.

So this does not share a Ladder. It **shards by domain**: every URL for a
given host is handled by exactly one worker, chosen by a stable hash. Inside a
worker everything is sequential again, which means:

  * `min_interval` and `Crawl-delay` hold per domain with no locking, because
    only one thread ever touches a domain
  * robots decisions are made once per origin per worker
  * politeness is preserved -- concurrency here means many domains at once,
    never many requests at one domain at once, which is the distinction
    between a fast crawler and a nuisance

Memory and cache are shared through SQLite in WAL mode, one connection per
worker. WAL allows concurrent readers with a single writer and the connections
carry a 30-second busy timeout, so writers queue rather than fail.

The cost, stated plainly: every worker that reaches a browser rung launches
its own browser. Eight workers can mean eight Chromes. Size the pool against
RAM, not against CPU.
"""

from __future__ import annotations

import hashlib
import queue
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from . import memory as memory_module
from .cache import Cache
from .ladder import Ladder, LadderError, RobotsDenied
from .memory import Memory, domain_of
from .spend import Budget


def memory_default() -> Path:
    return Path(memory_module.DEFAULT_PATH)


def shard_of(url: str, workers: int) -> int:
    """Stable worker index for a URL's domain.

    Hashed rather than round-robin so the same host always lands on the same
    worker across runs, which is what keeps pacing correct.
    """
    digest = hashlib.sha256(domain_of(url).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % max(1, workers)


def shard(urls: Iterable[str], workers: int) -> list[list[str]]:
    """Partition URLs so every domain belongs to exactly one worker."""
    buckets: list[list[str]] = [[] for _ in range(max(1, workers))]
    for url in urls:
        buckets[shard_of(url, workers)].append(url)
    return buckets


@dataclass
class Outcome:
    """One URL's result. Never raises -- a pool that dies on one bad URL is
    useless for the job sizes that justify a pool."""

    url: str
    result: Any | None = None
    error: BaseException | None = None
    denied: bool = False

    @property
    def ok(self) -> bool:
        return self.result is not None

    @property
    def cost_units(self) -> float:
        return self.result.cost_units if self.result is not None else 0.0

    @property
    def spend_usd(self) -> float:
        return self.result.spend_usd if self.result is not None else 0.0


@dataclass
class PoolStats:
    urls: int = 0
    ok: int = 0
    failed: int = 0
    denied: int = 0
    cost_units: float = 0.0
    spend_usd: float = 0.0
    from_cache: int = 0

    def add(self, outcome: Outcome) -> None:
        self.urls += 1
        if outcome.denied:
            self.denied += 1
        elif outcome.ok:
            self.ok += 1
            if getattr(outcome.result, "from_cache", False):
                self.from_cache += 1
        else:
            self.failed += 1
        self.cost_units += outcome.cost_units
        self.spend_usd += outcome.spend_usd


class FetchPool:
    """Fetch many URLs concurrently, one worker per domain shard.

    ```python
    with FetchPool(workers=6, memory="crawl.db") as pool:
        for outcome in pool.run(urls):
            if outcome.ok:
                handle(outcome.result.body)
    ```

    Results arrive as they finish, not in input order. Pass `ordered=True` to
    get them back in the order given, at the cost of buffering.
    """

    def __init__(
        self,
        *,
        workers: int = 4,
        memory: str | Path | None = None,
        cache: str | Path | bool = True,
        ladder_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self.workers = max(1, workers)
        # Resolved at call time so the default follows Memory's, and so tests
        # can redirect it.
        self.memory_path = Path(memory) if memory is not None else memory_default()
        self.cache_path = cache
        self.ladder_kwargs = dict(ladder_kwargs or {})
        # One wallet for the whole pool. Left per-Ladder, a max_spend_usd of $N
        # silently became $N per worker -- the cap is a hard stop against a
        # crawl spending all night, and multiplying it by the thread count
        # defeats the only thing it is for.
        # A caller who passes their own Budget gets it used as-is, which is how
        # two pools share one ceiling.
        given = self.ladder_kwargs.pop("budget", None)
        cap = self.ladder_kwargs.pop("max_spend_usd", None)
        if given is not None and cap is not None:
            raise ValueError("pass max_spend_usd or budget, not both")
        self.budget = given if given is not None else Budget(cap)
        self.stats = PoolStats()
        self._ladders: list[Ladder] = []
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        """Release anything a worker did not.

        Normally empty: each worker closes its own Ladder in the thread that
        built it, which is the only thread sqlite3 will accept a close from.
        This remains as a backstop for a worker killed before its finally ran,
        and it is the reason the failure is only ever a leak and never a crash.
        """
        with self._lock:
            leftovers, self._ladders = list(self._ladders), []
        for lad in leftovers:
            self._release(lad)

    def __enter__(self) -> "FetchPool":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- the work ----------------------------------------------------------

    def _build(self) -> Ladder:
        """One Ladder per worker, sharing the databases but not the objects.

        Separate connections rather than a shared one: sqlite3 objects are not
        safe to hand between threads, and WAL makes separate connections to
        the same file the supported way to do this.
        """
        cache: Cache | bool
        if self.cache_path is False:
            cache = False
        elif self.cache_path is True:
            cache = Cache()
        else:
            cache = Cache(self.cache_path)  # type: ignore[arg-type]
        memory = Memory(self.memory_path)
        lad = Ladder(memory=memory, cache=cache, budget=self.budget,
                     **self.ladder_kwargs)
        # A Ladder only closes what it opened, and it did not open these -- so
        # closing the Ladder alone leaves one Memory and one Cache connection
        # per worker open forever. The pool built them, so the pool closes
        # them, in the thread that built them.
        lad._pool_owned = [memory] + ([cache] if isinstance(cache, Cache) else [])
        with self._lock:
            self._ladders.append(lad)
        return lad

    @staticmethod
    def _release(lad: Ladder) -> None:
        for closer in [lad] + list(getattr(lad, "_pool_owned", [])):
            try:
                closer.close()
            except Exception:
                pass

    def run(
        self,
        urls: Sequence[str],
        *,
        ordered: bool = False,
        on_result: Callable[[Outcome], None] | None = None,
    ) -> Iterator[Outcome]:
        """Fetch every URL. Yields outcomes as they complete."""
        buckets = shard(urls, self.workers)
        done: "queue.Queue[Outcome | None]" = queue.Queue()
        live = sum(1 for b in buckets if b)
        if not live:
            return iter(())

        def work(bucket: list[str]) -> None:
            # Everything, including building the Ladder, sits inside the try.
            # A worker that dies before its sentinel is posted leaves the
            # collector blocked on an empty queue forever, and a hang is a far
            # worse failure than a reported error.
            lad = None
            try:
                lad = self._build()
                for url in bucket:
                    try:
                        result = lad.fetch(url)
                        outcome = Outcome(url=url, result=result)
                    except RobotsDenied as exc:
                        outcome = Outcome(url=url, error=exc, denied=True)
                    except LadderError as exc:
                        outcome = Outcome(url=url, error=exc)
                    except Exception as exc:  # one bad URL must not kill a run
                        outcome = Outcome(url=url, error=exc)
                    done.put(outcome)
            except Exception as exc:
                # The worker itself failed to start. Report every URL it owned
                # rather than losing them silently.
                for url in bucket:
                    done.put(Outcome(url=url, error=exc))
            finally:
                # Closed here, in the thread that opened it. sqlite3 refuses to
                # let one thread close another's connection, and FetchPool.close
                # ran in the main thread inside a bare except -- so every
                # worker's Memory and Cache connection leaked silently, holding
                # a file handle that on Windows also blocks deleting the file.
                if lad is not None:
                    self._release(lad)
                    with self._lock:
                        if lad in self._ladders:
                            self._ladders.remove(lad)
                done.put(None)  # this worker is finished, however it ended

        threads = [threading.Thread(target=work, args=(b,), daemon=True)
                   for b in buckets if b]
        for t in threads:
            t.start()

        collected: list[Outcome] = []
        finished = 0
        while finished < live:
            item = done.get()
            if item is None:
                finished += 1
                continue
            with self._lock:
                self.stats.add(item)
            if on_result is not None:
                on_result(item)
            if ordered:
                collected.append(item)
            else:
                yield item

        for t in threads:
            t.join(timeout=5.0)

        if ordered:
            position = {url: i for i, url in enumerate(urls)}
            collected.sort(key=lambda o: position.get(o.url, 0))
            yield from collected

    def fetch_all(self, urls: Sequence[str]) -> list[Outcome]:
        """Everything, in input order. Convenience over `run`."""
        return list(self.run(urls, ordered=True))


__all__ = ["FetchPool", "Outcome", "PoolStats", "shard", "shard_of"]
