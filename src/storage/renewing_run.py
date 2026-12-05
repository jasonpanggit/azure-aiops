"""Caller-owned lifetime management for finite source-ingestion leases."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Lock, Thread
from time import monotonic

from .locking import LEASE_DURATION_SECONDS, LeaseLostError, RunLock

RENEW_INTERVAL_SECONDS = LEASE_DURATION_SECONDS / 3


class RenewableLeaseGuard:
    """Track conservative validity and renewal failures for a finite lease."""

    def __init__(
        self,
        renew_lease: Callable[[], None],
        acquired_at: float,
        *,
        lease_name: str,
        assert_lease_held: Callable[[], None] | None = None,
    ) -> None:
        self._renew_lease = renew_lease
        self._assert_lease_held = assert_lease_held
        self._lease_name = lease_name
        self._deadline = acquired_at + LEASE_DURATION_SECONDS
        self._mutex = Lock()
        self._lost: LeaseLostError | None = None

    def _assert_valid(self) -> None:
        if self._lost is None and monotonic() >= self._deadline:
            self._lost = LeaseLostError(f"{self._lease_name} validity expired")
        if self._lost is not None:
            # Concurrent publishers must not share mutable exception tracebacks.
            raise LeaseLostError(str(self._lost)) from self._lost.__cause__
        if self._assert_lease_held is not None:
            self._assert_lease_held()

    def assert_held(self) -> None:
        """Reject known loss or expired validity, including an in-flight renewal."""
        with self._mutex:
            self._assert_valid()

    @property
    def lost(self) -> bool:
        """Report known loss or expiry before attempting lease release."""
        try:
            self.assert_held()
        except LeaseLostError:
            return True
        return False

    def renew(self) -> None:
        """Renew without allowing a late response to revive expired validity."""
        self.assert_held()
        started = monotonic()
        try:
            self._renew_lease()
        except Exception as error:
            with self._mutex:
                self._lost = self._lost or (
                    error
                    if isinstance(error, LeaseLostError)
                    else LeaseLostError(f"{self._lease_name} was lost")
                )
                lost = self._lost
            if lost is error:
                raise
            raise lost from error
        with self._mutex:
            # A late success cannot revive a caller that may have lost exclusivity.
            self._assert_valid()
            self._deadline = started + LEASE_DURATION_SECONDS


@contextmanager
def renewing_run_lock(
    lock: RunLock,
    *,
    lease_name: str = "source run lease",
) -> Iterator[RunLock | RenewableLeaseGuard]:
    """Renew a remote run lease until work stops, and propagate loss to its owner.

    Callers must also check ``assert_held`` immediately before consequential
    writes; raising at context exit alone cannot protect publication. Validity
    is measured before each service call, never from its potentially delayed
    response. A blocked renewal cannot leave the publication guard healthy.
    """
    acquired_at = monotonic()
    with lock:
        if not lock.is_remote:
            yield lock
            return
        guard = RenewableLeaseGuard(
            lock.renew,
            acquired_at,
            lease_name=lease_name,
            assert_lease_held=lock.assert_held,
        )
        guard.assert_held()
        stop = Event()

        def renew() -> None:
            while not stop.wait(RENEW_INTERVAL_SECONDS):
                try:
                    guard.renew()
                except LeaseLostError:
                    stop.set()
                    return

        worker = Thread(target=renew, name="source-run-lease-renewal", daemon=True)
        worker.start()
        try:
            yield guard
        finally:
            stop.set()
            worker.join()
        guard.assert_held()
