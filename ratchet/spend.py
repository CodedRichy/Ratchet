"""One wallet, however many threads are spending from it.

`Ladder(max_spend_usd=...)` is a hard stop, and the failure it exists to
prevent is a loop quietly spending all night. A pool builds one Ladder per
worker, so each worker was enforcing the cap against its own private counter:
an $5 cap across eight workers permitted $40. Measured before fixing --
a cap of $0.00006 across four workers spent $0.00016, and it would have been
four times the cap with every worker busy.

A cap that scales with your thread count is not a cap. So the counter moves
out of the Ladder into an object the pool can share.

Reserve-then-refund rather than check-then-charge, because check-then-charge is
not atomic: two workers can both read a balance that only affords one attempt
and both proceed. `reserve()` takes the money under a lock before the request
goes out, and `refund()` gives back what was not actually billed -- a managed
unlocker charges on success only, so a failed attempt there costs nothing and
must not stay reserved.
"""

from __future__ import annotations

import threading


class Budget:
    """A shared spend ceiling in dollars. `limit=None` means unlimited."""

    __slots__ = ("limit", "_spent", "_lock")

    def __init__(self, limit: float | None = None) -> None:
        self.limit = limit
        self._spent = 0.0
        self._lock = threading.Lock()

    @property
    def spent(self) -> float:
        with self._lock:
            return self._spent

    @property
    def remaining(self) -> float:
        if self.limit is None:
            return float("inf")
        with self._lock:
            return max(0.0, self.limit - self._spent)

    def affordable(self, amount: float) -> bool:
        """Would this fit? Advisory only -- use reserve() to actually spend."""
        if self.limit is None:
            return True
        with self._lock:
            return self._spent + amount <= self.limit

    def reserve(self, amount: float) -> bool:
        """Atomically take `amount` if it fits. False means do not proceed."""
        if self.limit is None:
            with self._lock:
                self._spent += amount
            return True
        with self._lock:
            if self._spent + amount > self.limit:
                return False
            self._spent += amount
            return True

    def refund(self, amount: float) -> None:
        """Give back money that was reserved but never billed."""
        if amount <= 0:
            return
        with self._lock:
            self._spent = max(0.0, self._spent - amount)

    def __repr__(self) -> str:
        cap = "unlimited" if self.limit is None else f"${self.limit:.4f}"
        return f"<Budget spent=${self.spent:.6f} of {cap}>"


__all__ = ["Budget"]
