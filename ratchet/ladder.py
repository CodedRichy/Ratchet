"""The ladder driver.

Everything else in ratchet is a part. This is the machine: memory picks the
starting rung, the fetcher runs, classify diagnoses the result, and the verdict
decides whether to accept, wait, rotate identity, or climb -- and the outcome is
written back so the next run starts smarter.

The rule that keeps this cheap: never climb without a classified reason. A 429
backs off (climbing under a rate limit burns budget faster and fixes nothing).
A captcha rotates identity (you were already flagged; a bigger browser does not
un-flag you). A 404 aborts. Only a failure that a higher rung could actually
solve causes a climb, and it climbs straight to the relevant floor instead of
one step at a time.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, TYPE_CHECKING

from . import tiers
from .cache import Cache
from . import clearance
from .classify import Action, Outcome, Verdict, classify
from .extract import is_markdown
from .fetchers import Fetcher, Identity, IdentityPool, RawResponse, build_fetchers
from .memory import Memory, domain_of
from .purpose import PurposeDenied, gate_refusal, refusal
from .purpose import check as check_purpose
from .robots import RobotsCache
from .sources import SourceFinder, Sources
from .spend import Budget

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .receipt import ReceiptLog


class RobotsDenied(RuntimeError):
    """The target is disallowed by robots.txt. Not a failure to route around."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"robots.txt disallows {url}: {reason}")


class LadderError(RuntimeError):
    """Raised when no rung could deliver the page."""

    def __init__(
        self, url: str, attempts: list["Attempt"], capped: bool = False
    ) -> None:
        self.url = url
        self.attempts = attempts
        self.capped = capped
        last = attempts[-1].verdict if attempts else None
        detail = f" last verdict: {last}" if last else ""
        super().__init__(f"ratchet exhausted the ladder for {url};{detail}")


@dataclass
class Attempt:
    rung: str
    verdict: Verdict
    status: int | None
    elapsed_ms: int
    identity: str
    # Whether the rung charged for this attempt, when only the rung knows.
    # None means the verdict decides. See Ladder._fetch.
    billable: bool | None = None


@dataclass
class Result:
    """A successful fetch, plus the receipt for how it was obtained."""

    url: str
    status: int | None
    body: str
    headers: dict[str, str]
    rung: str
    verdict: Verdict
    attempts: list[Attempt] = field(default_factory=list)
    final_url: str | None = None
    # True when failure memory held this fetch below the configured ceiling.
    capped: bool = False
    # True when the bytes came from rung 0 -- a fresh entry or a 304.
    from_cache: bool = False

    @property
    def cost_units(self) -> float:
        """What this page actually cost, counting failed climbs."""
        return sum(tiers.get(a.rung).cost for a in self.attempts)

    @property
    def spend_usd(self) -> float:
        """The same receipt in money.

        Rung units are ratchet's internal gradient. This is the number that
        goes in front of somebody who pays the bill, and it is what makes a
        managed unlocker comparable to a self-hosted browser at all.
        """
        return sum(
            tiers.get(a.rung).spend(
                ok=a.verdict.ok if a.billable is None else a.billable)
            for a in self.attempts
        )

    @property
    def climbed(self) -> bool:
        return len({a.rung for a in self.attempts}) > 1

    def __repr__(self) -> str:
        return (
            f"<Result {self.status} {self.url} rung={self.rung} "
            f"attempts={len(self.attempts)} cost={self.cost_units:.1f}x>"
        )


class Ladder:
    """Fetch a URL for the least money that works.

    ```python
    from ratchet import Ladder

    with Ladder() as lad:
        r = lad.fetch("https://example.com")
        print(r.status, r.rung, r.cost_units)
    ```

    Nothing here replaces your scraper. Hand the body to Crawl4AI, Scrapling,
    selectolax, whatever you already use -- ratchet's job ends once the bytes
    are in hand and the lesson is written down.
    """

    def __init__(
        self,
        memory: Memory | str | None = None,
        *,
        fetchers: Mapping[str, Fetcher] | None = None,
        proxies: Iterable[str] | None = None,
        max_attempts: int = 6,
        max_per_rung: int = 2,
        timeout: float = 30.0,
        min_interval: float = 1.0,
        max_backoff: float = 60.0,
        ceiling: int | None = None,
        max_spend_usd: float | None = None,
        budget: "Budget | None" = None,
        respect_backoff: bool = True,
        obey_robots: bool = True,
        user_agent: str = "ratchet",
        cache: Cache | str | bool = True,
        receipts: "ReceiptLog | str | None" = None,
        use_hints: bool = True,
        markdown: bool = False,
        purpose: str | None = None,
    ) -> None:
        # What the pages are for. With a purpose declared, a site's explicit
        # "no" for it is honoured, and so is a defence that exists to keep AI
        # collection out. See purpose.py for what is and is not refused.
        self.purpose = check_purpose(purpose)
        if isinstance(memory, Memory):
            self.memory = memory
            self._owns_memory = False
        else:
            self.memory = Memory(memory) if memory else Memory()
            self._owns_memory = True

        # Fresh instances, not the module-level singletons. A browser fetcher
        # holds a live Playwright, and Playwright's sync API cannot be used
        # from a thread other than the one that started it -- so a shared
        # instance meant that under FetchPool exactly one worker could reach a
        # browser rung and the rest died on a greenlet error. Sharing also made
        # one Ladder's close() tear down the browser every other Ladder was
        # using. Per-Ladder is what the README already promised.
        self.fetchers = dict(fetchers) if fetchers else build_fetchers()
        # Ask for `text/markdown` on the plain rung only. On the 160-domain
        # corpus 3.4% of sites answered with it and delivery did not move, so
        # it is a cheap bonus on large pages, not a default. A browser rung
        # must never send it: the header would apply to the navigation itself.
        plain = self.fetchers.get(tiers.LOWEST.name)
        if markdown and plain is not None and hasattr(plain, "markdown"):
            plain.markdown = True
        # Rungs this machine cannot actually run, learned the hard way rather
        # than from available(). Per-Ladder because it is a fact about this
        # process's thread, not about the installation.
        self._broken_rungs: set[str] = set()
        self.identities = IdentityPool(proxies)
        self.max_attempts = max_attempts
        # Repeating an identical request rarely changes the answer, and at 25x
        # for a browser it is the most expensive way to learn nothing. Once a
        # rung has had its chances, climb or stop.
        self.max_per_rung = max(1, max_per_rung)
        self.timeout = timeout
        self.min_interval = min_interval
        self.max_backoff = max_backoff
        self.respect_backoff = respect_backoff
        # Refuse to climb past this rung. Useful when you would rather fail than
        # spend 60x on a page that is not worth it.
        self.ceiling = ceiling or max(tiers.BY_LEVEL)
        # A paid rung turns "one more attempt" into an invoice line. This is a
        # hard stop for the lifetime of the Ladder, not a per-URL budget: the
        # failure mode worth preventing is a loop quietly spending all night.
        #
        # The counter lives in a Budget rather than on the Ladder so a pool can
        # hand the same one to every worker. It used to be a plain float here,
        # which meant an $N cap across W workers permitted $N*W -- measured at
        # 2.7x with four workers, and a cap that scales with your thread count
        # is not a cap.
        if budget is not None and max_spend_usd is not None:
            raise ValueError("pass max_spend_usd or budget, not both")
        self.budget = budget if budget is not None else Budget(max_spend_usd)
        self._last_hit: dict[str, float] = {}
        self._crawl_delay: dict[str, float] = {}

        # Rung 0. A fresh entry is served without a request at all; a stale one
        # still turns the next fetch into a conditional request, which is a few
        # hundred bytes instead of a page.
        self.cache: Cache | None
        self._owns_cache = False
        if isinstance(cache, Cache):
            self.cache = cache
        elif cache is False:
            self.cache = None
        else:
            self.cache = Cache(cache) if isinstance(cache, str) else Cache()
            self._owns_cache = True

        self._finder: SourceFinder | None = None

        self.user_agent = user_agent
        # Consult an imported domain map where you have no evidence of your
        # own. Safe by construction -- a hint can only hold the ladder down --
        # but switchable off for anyone who would rather trust nothing.
        self.use_hints = use_hints
        self.robots: RobotsCache | None = None
        if obey_robots:
            self.robots = RobotsCache(
                self.fetchers.get(tiers.LOWEST.name), agent=user_agent
            )

        # Append-only, hash-chained record of every fetch. Off unless asked
        # for: writing an audit log nobody requested is a surprise, and a
        # surprise file of URLs is the wrong kind of surprise.
        self.receipts: "ReceiptLog | None"
        if receipts is None or receipts is False:
            self.receipts = None
        elif isinstance(receipts, (str, Path)):
            # shared_log, not ReceiptLog: a pool builds one Ladder per worker,
            # and one chain per worker over one file forks it silently.
            from .receipt import shared_log
            self.receipts = shared_log(receipts)
        else:
            self.receipts = receipts

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        # Browser rungs hold a live process; leaking one per Ladder would be
        # worse than the cold-start it was avoiding.
        for f in self.fetchers.values():
            closer = getattr(f, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        if self._owns_memory:
            self.memory.close()
        if self._owns_cache and self.cache is not None:
            self.cache.close()

    def __enter__(self) -> "Ladder":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- rung selection ----------------------------------------------------

    def _usable(self, rung: tiers.Rung) -> bool:
        if rung.name in self._broken_rungs:
            return False
        f = self.fetchers.get(rung.name)
        return bool(f and f.available()) and self._affordable(rung)

    @property
    def max_spend_usd(self) -> float | None:
        return self.budget.limit

    @property
    def spent_usd(self) -> float:
        return self.budget.spent

    def _affordable(self, rung: tiers.Rung) -> bool:
        """Would running this rung take us past the spend cap?

        Advisory, and used to pick a rung. The money is actually taken by
        `budget.reserve()` immediately before the request goes out, because
        checking here and charging later is a gap two threads can both walk
        through.
        """
        return self.budget.affordable(rung.price_usd)

    def _resolve(
        self, rung: tiers.Rung, ceiling: int | None = None
    ) -> tiers.Rung | None:
        """Nearest installed rung at or above `rung`, honouring the ceiling.

        A rung whose dependency is not installed is skipped rather than fatal.
        Ratchet degrades to what the machine has.
        """
        top = self.ceiling if ceiling is None else min(self.ceiling, ceiling)
        current: tiers.Rung | None = rung
        while current is not None and current.level <= top:
            if self._usable(current):
                return current
            current = tiers.next_above(current)
        return None

    # -- politeness --------------------------------------------------------

    def _pace(self, domain: str) -> None:
        """Keep at least `min_interval` between hits on one domain.

        Being boring is the cheapest evasion there is, and it is also the
        difference between a scraper and a nuisance.
        """
        # A site that publishes Crawl-delay has stated its own floor. Take the
        # larger of that and ours; never the smaller.
        interval = max(self.min_interval, self._crawl_delay.get(domain, 0.0))
        if interval <= 0:
            return
        last = self._last_hit.get(domain)
        now = time.monotonic()
        if last is not None:
            wait = interval - (now - last)
            if wait > 0:
                time.sleep(wait)
        self._last_hit[domain] = time.monotonic()

    def _backoff(self, attempt: int) -> None:
        if not self.respect_backoff:
            return
        delay = min(self.max_backoff, (2**attempt) + random.uniform(0, 1.0))
        time.sleep(delay)

    # -- the loop ----------------------------------------------------------

    def fetch(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        floor: int | None = None,
        raise_on_failure: bool = True,
    ) -> Result | None:
        """Fetch a URL for the least money that works.

        A thin wrapper so that every success is receipted in one place. The
        three paths that can return a Result -- cache hit, 304, live fetch --
        would otherwise each need their own logging call, and the one that got
        forgotten would be a silent hole in an audit log.
        """
        result = self._fetch(url, headers=headers, floor=floor,
                             raise_on_failure=raise_on_failure)
        if result is not None and self.receipts is not None:
            self._write_receipt(url, result=result,
                                **getattr(result, "_robots", {}))
        return result

    def _fetch(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        floor: int | None = None,
        raise_on_failure: bool = True,
    ) -> Result | None:
        from .memory import domain_of  # local import keeps the module graph flat

        domain = domain_of(url)

        robots_fields: dict[str, Any] = {}
        if self.robots is not None:
            policy = self.robots.check(url)
            if policy.crawl_delay:
                self._crawl_delay[domain] = policy.crawl_delay
            robots_fields = {
                "robots_allowed": policy.allowed,
                "robots_rule": policy.reason or None,
                "robots_agent": self.user_agent,
                "crawl_delay": policy.crawl_delay,
                "user_agent": self.user_agent,
            }
            if not policy.allowed:
                # Deliberately not a LadderError: no rung is allowed to "fix"
                # this, and it must never look like a fetch failure to retry.
                denied = RobotsDenied(url, policy.reason)
                # A refusal is the single most useful line in a compliance
                # log, so it is recorded before it is raised.
                self._write_receipt(url, error=denied, **robots_fields)
                raise denied

        # A domain that has already lost the whole ladder twice gets pinned to
        # the best rung that ever returned a page. This is where the 25x browser
        # climbs that were never going to work stop being paid for.
        cap = self.memory.ceiling_for(url)
        if cap is None and self.use_hints:
            # A shared map can save the first expensive climb on a domain you
            # have never touched -- but only downwards. advisory_ceiling
            # refuses any hint that would not restrict the ladder, so an
            # imported map cannot route you toward a paid rung.
            from .domainmap import advisory_ceiling
            cap = advisory_ceiling(self.memory, url)
        top = self.ceiling if cap is None else min(self.ceiling, cap)

        start = self.memory.start_rung(url, floor=floor)
        if start.level > top:
            start = tiers.get(top)
        rung = self._resolve(start, cap)
        if rung is None:
            # No usable rung on this machine -- nothing was installed, or every
            # candidate is broken here, or the ceiling excludes them all. The
            # site was never contacted, so it must not be charged with a loss.
            # Recording one here also closed a loop that only ever tightened:
            # a capped domain whose surviving rung is not installed would take
            # a fresh loss on every attempt and cap itself further.
            empty = LadderError(url, [])
            self._write_receipt(url, error=empty, capped=cap is not None,
                                **robots_fields)
            raise empty

        # ---- rung 0 ------------------------------------------------------
        # Before any of the machinery below, the cheapest possible answer:
        # one we already have. This costs nothing, cannot be blocked, and is
        # the only "escalation" that improves cost, speed and success rate at
        # the same time.
        cached = self.cache.get(url) if self.cache else None
        if cached is not None and cached.fresh:
            self.cache.hit(url)
            self.memory.note_ladder(url, ok=True, capped=cap is not None)
            verdict = Verdict(
                outcome=Outcome.OK,
                action=Action.ACCEPT,
                reason="served from cache; no request made",
                confidence=1.0,
                signals=["cache=fresh"],
            )
            return self._tag(Result(
                url=url,
                status=cached.status,
                body=cached.body,
                headers=cached.headers,
                rung=tiers.FREE.name,
                verdict=verdict,
                attempts=[Attempt(rung=tiers.FREE.name, verdict=verdict,
                                  status=cached.status, elapsed_ms=0,
                                  identity="cache")],
                from_cache=True,
                capped=cap is not None,
            ), robots_fields)

        # Stale but revalidatable: the fetch still happens, but as a
        # conditional request that a well-behaved origin answers with 304.
        conditional = dict(headers or {})
        if cached is not None and cached.revalidatable:
            conditional.update(cached.validators)
            headers = conditional

        identity = self.identities.next()

        # Replay the clearance this domain already cost us a browser to earn.
        # The jar and its user-agent travel together: a clearance cookie is
        # bound to the fingerprint that won it, so sending it under a fresh
        # random UA reads as a stolen session and fails worse than sending
        # nothing at all.
        jar, jar_ua = self.memory.cookies(url)
        replaying = bool(jar)
        probing_cheap = False
        if replaying:
            # The remembered rung was learned *without* this cookie, so it is
            # stale evidence. Holding clearance, the cheap rung deserves one
            # more try -- that is the whole return on having paid for a
            # browser. Once per jar, so a domain where clearance is not the
            # missing piece does not re-probe on every page.
            if rung.level > tiers.LOWEST.level and self.memory.clearance_probe_due(url):
                cheaper = self._resolve(tiers.LOWEST, cap)
                if cheaper is not None and cheaper.level < rung.level:
                    rung = cheaper
                    probing_cheap = True
            if jar_ua:
                identity = replace(identity, user_agent=jar_ua)
            headers = dict(headers or {})
            headers["Cookie"] = clearance.cookie_header(jar)

        attempts: list[Attempt] = []
        rotations = 0
        # Did this domain ever actually answer? A ladder lost entirely to local
        # faults must not be counted against it.
        taught = False

        for n in range(self.max_attempts):
            # Take the money before the request, not after it. Reserving the
            # full price up front means a concurrent worker cannot spend the
            # same dollar; what the rung does not actually bill is refunded
            # below once the verdict is in.
            if not self.budget.reserve(rung.price_usd):
                break
            reserved = rung.price_usd
            self._pace(domain)
            fetcher = self.fetchers[rung.name]
            raw: RawResponse = fetcher.fetch(
                url, identity=identity, timeout=self.timeout, headers=headers
            )
            # A 304 is the cheap half of caching: the origin confirmed our copy
            # without sending it. Answer from the stored body and stop.
            if raw.status == 304 and cached is not None and self.cache is not None:
                self.cache.revalidated(url, raw.headers)
                self.memory.note_ladder(url, ok=True, capped=cap is not None)
                verdict = Verdict(
                    outcome=Outcome.OK,
                    action=Action.ACCEPT,
                    reason="origin confirmed the cached copy (304)",
                    confidence=1.0,
                    signals=["cache=revalidated"],
                )
                self.memory.record(url, rung, verdict, status=304,
                                   elapsed_ms=raw.elapsed_ms, body_bytes=0)
                attempts.append(Attempt(rung=rung.name, verdict=verdict, status=304,
                                        elapsed_ms=raw.elapsed_ms,
                                        identity=identity.label))
                return self._tag(Result(
                    url=url,
                    status=cached.status,
                    body=cached.body,
                    headers=cached.headers,
                    rung=rung.name,
                    verdict=verdict,
                    attempts=attempts,
                    from_cache=True,
                    capped=cap is not None,
                ), robots_fields)

            verdict = classify(
                status=raw.status,
                body=raw.body,
                headers=raw.headers,
                error=raw.error,
                rung=rung.name,
                url=url,
            )

            if verdict.action is Action.SKIP_RUNG:
                # Our machine broke, so the site never heard from us and has
                # taught us nothing. Writing this to memory would step the
                # domain towards a cap that is persistent, and exportable in a
                # shared map -- our defect, recorded in their file, then handed
                # to strangers. Refund, disable the rung for this Ladder, climb.
                self.budget.refund(reserved)
                self._broken_rungs.add(rung.name)
                attempts.append(Attempt(
                    rung=rung.name, verdict=verdict, status=raw.status,
                    elapsed_ms=raw.elapsed_ms, identity=identity.label))
                nxt = self._resolve(tiers.next_above(rung) or rung, cap)
                if nxt is None or nxt.level <= rung.level:
                    break
                rung = nxt
                continue

            # Past this point the site actually answered, so what follows is
            # allowed to teach memory something about it.
            taught = True

            # A challenge cookie is only worth keeping if the page it came
            # with was real. Storing one harvested from the interstitial
            # itself would pin us to a jar that has never worked.
            won = clearance.parse_set_cookie(raw.headers)
            if not won and raw.cookies:
                won = clearance.from_browser_cookies(raw.cookies)
            if probing_cheap:
                self.memory.note_clearance_probe(url, worked=verdict.ok)
                probing_cheap = False

            if won and verdict.ok:
                self.memory.save_cookies(
                    url, clearance.merge(jar, won),
                    user_agent=identity.user_agent, rung=rung)
            elif replaying and not verdict.ok:
                # Stale clearance fails silently -- you get the challenge back,
                # not an error. Drop it now or we re-send a dead cookie forever.
                self.memory.drop_cookies(url)
                jar, replaying = {}, False
                if headers:
                    headers = {k: v for k, v in headers.items() if k != "Cookie"}
            self.memory.record(
                url,
                rung,
                verdict,
                status=raw.status,
                elapsed_ms=raw.elapsed_ms,
                body_bytes=raw.body_bytes,
            )
            # A managed unlocker bills on success only, so a failed attempt
            # there owes nothing and the reservation goes back. "Success" is
            # the *vendor's*, not ours: a service that delivered HTML will
            # invoice for it whether or not ratchet then judges the page a soft
            # 404, and keying the charge off our own verdict understated every
            # bill of exactly that shape.
            billed = rung.spend(
                ok=verdict.ok if raw.billable is None else raw.billable)
            self.budget.refund(reserved - billed)
            attempts.append(
                Attempt(
                    rung=rung.name,
                    verdict=verdict,
                    status=raw.status,
                    elapsed_ms=raw.elapsed_ms,
                    identity=identity.label,
                    billable=raw.billable,
                )
            )

            action = verdict.action

            # Checked before anything is cached or returned: a page the site
            # has said may not be used for this purpose must not be kept for
            # the next caller either. The refusal is receipted first.
            why = (refusal(self.purpose, raw.headers) if action is Action.ACCEPT
                   else gate_refusal(self.purpose, verdict.vendor))
            if why:
                denied = PurposeDenied(url, why)
                self._write_receipt(url, error=denied, attempts=attempts,
                                    capped=cap is not None,
                                    note=f"purpose={self.purpose}: {why}",
                                    **robots_fields)
                raise denied

            if action is Action.ACCEPT:
                self.memory.note_ladder(url, ok=True, capped=cap is not None)
                # A markdown answer is the same URL in a different shape, chosen
                # by our Accept header. The cache keys on URL alone and does not
                # read Vary, so storing it would hand markdown to the next
                # caller who asked for HTML.
                ctype = next((v for k, v in raw.headers.items()
                              if k.lower() == "content-type"), None)
                if self.cache is not None and not is_markdown(ctype):
                    # Only real pages. Storing a challenge interstitial would
                    # serve the block back to us for free, forever.
                    self.cache.store(url, raw.status, raw.body, raw.headers)
                return self._tag(Result(
                    url=url,
                    status=raw.status,
                    body=raw.body or "",
                    headers=raw.headers,
                    rung=rung.name,
                    verdict=verdict,
                    attempts=attempts,
                    final_url=raw.final_url,
                    capped=cap is not None,
                ), robots_fields, used_clearance=replaying,
                    clearance_rung=rung.name if replaying else None)

            if action is Action.ABORT:
                break

            # Once this rung has had max_per_rung goes, stop repeating it.
            # Anything that wanted to stay here becomes a climb instead.
            spent_here = sum(1 for a in attempts if a.rung == rung.name)
            exhausted_here = spent_here >= self.max_per_rung

            if action is Action.BACKOFF:
                if exhausted_here:
                    break  # throttled and out of goes; escalating is not the fix
                self._backoff(n + 2)  # start well above the retry curve
                continue

            if action is Action.RETRY_SAME:
                if exhausted_here:
                    action = Action.ESCALATE
                else:
                    self._backoff(n)
                    continue

            if action is Action.ROTATE:
                # Rotating needs somewhere to rotate to. With no proxy pool the
                # only thing that changes is the user agent, which is not a new
                # identity behind the same IP -- so allow one swap and then
                # climb instead of spending every attempt on a hopeless rung.
                if exhausted_here and not self.identities.rotatable:
                    action = Action.ESCALATE
                elif self.identities.rotatable or rotations == 0:
                    rotations += 1
                    identity = self.identities.next()
                    self._backoff(n)
                    continue
                action = Action.ESCALATE

            if action is Action.ESCALATE:
                target = tiers.get(verdict.min_rung) if verdict.min_rung else None
                if target is None or target.level <= rung.level:
                    target = tiers.next_above(rung)
                if target is None:
                    break  # already at the top
                nxt = self._resolve(target, cap)
                if nxt is None or nxt.level <= rung.level:
                    break  # nothing installed above, or ceiling reached
                rung = nxt
                continue

        if taught:
            self.memory.note_ladder(url, ok=False, capped=cap is not None)
        failure = LadderError(url, attempts, capped=cap is not None)
        # A lost ladder is where the money went, so it gets a receipt too --
        # a cost log that only records successes understates every bill.
        self._write_receipt(url, error=failure, attempts=attempts,
                            capped=cap is not None, **robots_fields)
        if raise_on_failure:
            raise failure
        return None

    # -- receipts ----------------------------------------------------------

    @staticmethod
    def _tag(result: "Result", robots: dict, **extra: Any) -> "Result":
        """Carry the robots decision out with the Result.

        Stashed on the object rather than held on `self` because a Ladder can
        be driven from more than one place, and per-instance state would
        attribute one URL's robots decision to another URL's receipt.
        """
        result._robots = {**robots, **extra}   # type: ignore[attr-defined]
        return result

    def _write_receipt(self, url: str, *, result: "Result | None" = None,
                       error: BaseException | None = None,
                       attempts: "list[Attempt] | None" = None,
                       **fields: Any) -> None:
        """Record one fetch. Never allowed to break the fetch it describes.

        A logging failure that turns a successful crawl into an exception
        would be a worse bug than the missing line, so this swallows. The
        chain makes the gap visible on the next verify(), which is the right
        place for it to surface.
        """
        if self.receipts is None:
            return
        try:
            from .receipt import receipt_from_error, receipt_from_result

            if result is not None:
                rec = receipt_from_result(result, **fields)
            else:
                rec = receipt_from_error(url, error or RuntimeError("unknown"),
                                         attempts=attempts or [], **fields)
            self.receipts.append(rec)
        except Exception:
            pass

    # -- rung 0: published sources ----------------------------------------

    def sources(self, url: str, *, html: str | None = None) -> Sources:
        """What this site publishes deliberately: API, feeds, sitemaps.

        Checked once per domain and remembered, negative answers included. A
        published channel beats every rung on every axis at once -- it is free,
        it is structured, it does not break when the DOM is restyled, and it
        cannot be blocked by a bot-management vendor, because it exists to be
        read. The one thing worth doing before writing a selector.
        """
        remembered = self.memory.sources(url)
        if remembered is not None:
            return Sources(
                domain=remembered["domain"],
                sitemaps=remembered["sitemaps"],
                feeds=remembered["feeds"],
                apis=remembered["apis"],
                structured=[{}] if remembered["has_jsonld"] else [],
                checked=True,
            )

        if self._finder is None:
            fetcher = self.fetchers.get(tiers.LOWEST.name)

            def _get(u: str, timeout: float = 10.0) -> RawResponse:
                # Discovery probes are still requests. robots.txt itself is
                # always fetchable, but /sitemap.xml and /openapi.json are
                # ordinary paths a site may disallow, and probing them anyway
                # would make ratchet exactly the thing it refuses to be.
                if self.robots is not None and not u.endswith("/robots.txt"):
                    policy = self.robots.check(u)
                    if not policy.allowed:
                        return RawResponse(url=u, status=None,
                                           error="robots.txt disallows this probe")
                self._pace(domain_of(u))
                return fetcher.fetch(u, identity=self.identities.next(),
                                     timeout=timeout)

            self._finder = SourceFinder(_get, timeout=self.timeout)

        # robots.txt is fetched by the finder rather than borrowed from the
        # RobotsCache: that cache stores parsed decisions, not the source text,
        # and inventing an accessor for one caller is worse than one request
        # that happens once per domain and is then remembered forever.
        found = self._finder.find(url, html=html)
        self.memory.save_sources(url, found)
        return found

    # -- convenience -------------------------------------------------------

    def fetch_all(
        self, urls: Iterable[str], **kwargs: Any
    ) -> list[Result | None]:
        """Sequential on purpose.

        Concurrency belongs to the scraper above ratchet, which knows the job
        shape. Pacing and memory here are per-domain and would need locking to
        be shared across threads.
        """
        kwargs.setdefault("raise_on_failure", False)
        return [self.fetch(u, **kwargs) for u in urls]

    def stats(self, url_or_domain: str | None = None) -> dict[str, Any]:
        return self.memory.stats(url_or_domain)
