"""Thread-safe lifecycle management for snapshot-backed API providers."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .failure_log import FAILURES

_LOGGER = logging.getLogger(__name__)

READY = "ready"
STALE = "stale"
PARTIAL = "partial"
DEGRADED = "degraded"
UNAVAILABLE = "unavailable"
DISABLED = "disabled"
LOADING = "loading"
DEFERRED = "deferred"

_CACHE_KEY_UNAVAILABLE = object()


class CacheKeyUnavailableError(RuntimeError):
    """A shared cache key could not be read; the failure was already logged."""


class GenerationKeyCache:
    """Share one expensive generation-key read across a refresh cycle.

    Every keyed provider asks for the same generation key on each refresh. This
    single-flight TTL memo makes that one read per ``ttl_seconds`` instead of
    one per provider. When a read fails, the last good value keeps being served
    for at most ``stale_window_seconds`` after it was read; beyond that the
    failure surfaces so providers fall back to their "key unavailable" path.
    A failed attempt is also memoized for ``ttl_seconds`` so a cycle logs and
    retries the read once, not once per provider.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = 10.0,
        stale_window_seconds: float = 120.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._stale_window = stale_window_seconds
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._owner: object | None = None
        self._good_value: Any = None
        self._good_at: float | None = None
        self._attempted_at: float | None = None
        self._error: Exception | None = None

    def invalidate(self) -> None:
        """Forget the memoized attempt so the next ``get`` reads fresh.

        The last good value is kept for the bounded stale window.
        """
        with self._lock:
            self._attempted_at = None

    def get(self, owner: object, read: Callable[[], Any]) -> Any:
        """Return the generation key for ``owner``, reading at most once per TTL."""
        with self._lock:
            if self._owner is not owner:
                self._owner = owner
                self._good_value = None
                self._good_at = None
                self._attempted_at = None
                self._error = None
            if self._attempted_at is None or (
                self._monotonic() - self._attempted_at >= self._ttl
            ):
                try:
                    value = read()
                except Exception as exc:  # noqa: BLE001 - logged via FAILURES
                    self._error = exc
                    self._attempted_at = self._monotonic()
                    FAILURES.failure(
                        _LOGGER, "generation_key_read_failed", exc, level=logging.WARNING
                    )
                else:
                    FAILURES.recovered(_LOGGER, "generation_key_read_failed")
                    self._error = None
                    self._good_value = value
                    self._good_at = self._monotonic()
                    self._attempted_at = self._good_at
            if self._error is None:
                return self._good_value
            if (
                self._good_at is not None
                and self._monotonic() - self._good_at <= self._stale_window
            ):
                return self._good_value
            raise CacheKeyUnavailableError(
                "generation key unavailable and last good value is outside "
                "the stale window"
            ) from self._error


@dataclass(frozen=True)
class ProviderValue:
    """A loaded provider plus optional lifecycle metadata."""

    instance: Any
    freshness: str = ""
    ontology_version: str = ""
    state: str = READY
    degraded_reason: str = ""


@dataclass(frozen=True)
class ProviderSpec:
    """Factory definition for one runtime capability."""

    loader: Callable[[], Any | ProviderValue]
    configured: bool = True
    required: bool = True
    cache_key: Callable[[], Any] | None = None
    scheduled: bool = True
    # Providers whose loader reads another provider's loaded instance; they are
    # refreshed only after those providers finish in the same cycle.
    depends_on: tuple[str, ...] = ()


@dataclass
class _RefreshAttempt:
    """One provider refresh; flags are only mutated under ``_state_lock``."""

    abandoned: bool = False
    committed: bool = False
    finished: bool = False


@dataclass
class ProviderState:
    """Mutable internal state serialized by :class:`ProviderRuntime`."""

    name: str
    configured: bool
    required: bool
    state: str = LOADING
    loaded: bool = False
    freshness: str = ""
    ontology_version: str = ""
    loaded_at: str = ""
    last_attempt_at: str = ""
    last_success_at: str = ""
    degraded_reason: str = ""
    cache_key_stale: bool = False
    retry_attempts: int = 0
    next_retry_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return the public, secret-free provider health contract."""
        return {
            "name": self.name,
            "configured": self.configured,
            "required": self.required,
            "state": self.state,
            "loaded": self.loaded,
            "freshness": self.freshness,
            "ontology_version": self.ontology_version,
            "loaded_at": self.loaded_at,
            "last_attempt_at": self.last_attempt_at,
            "last_success_at": self.last_success_at,
            "degraded_reason": self.degraded_reason,
            "cache_key_stale": self.cache_key_stale,
            "retry": {
                "attempts": self.retry_attempts,
                "next_retry_at": self.next_retry_at,
            },
        }


class ProviderUnavailableError(RuntimeError):
    """Raised when a configured capability has no safe provider to serve."""

    def __init__(self, name: str, state: ProviderState) -> None:
        self.name = name
        self.provider_state = state
        super().__init__(f"The {name} provider is {state.state}")


@dataclass
class ProviderRuntime:
    """Atomically refresh and serve the latest good provider set.

    Failed refreshes never replace a working provider. They mark it degraded and
    schedule a bounded retry, allowing requests to continue against the last
    published ontology snapshot while health accurately reports the failure.
    """

    specs: Mapping[str, ProviderSpec]
    metadata_loader: Callable[[], Mapping[str, Any]] | None = None
    refresh_interval_seconds: int = 30
    stale_after_hours: int = 24
    # Per-provider wall-clock budget for one refresh attempt. 0 disables it and
    # runs every refresh inline on the calling thread.
    loader_budget_seconds: float = 0.0
    # Providers refreshed at the same time within one cycle. 1 keeps the serial
    # behaviour; a larger value stops one slow loader delaying all the others.
    refresh_concurrency: int = 1
    # Shared generation-key memo used by this runtime's cache keys; a forced
    # refresh invalidates it so operator-initiated refreshes read fresh state.
    generation_keys: GenerationKeyCache | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    monotonic: Callable[[], float] = time.monotonic
    _instances: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _states: dict[str, ProviderState] = field(default_factory=dict, init=False, repr=False)
    _cache_keys: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _metadata: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _last_refresh: float = field(default=float("-inf"), init=False, repr=False)
    _skipped_this_cycle: list[str] = field(default_factory=list, init=False, repr=False)
    _in_flight: dict[str, _RefreshAttempt] = field(default_factory=dict, init=False, repr=False)
    # `_state_lock` only ever guards in-memory dict/attribute mutation, never
    # loader I/O, so `health()`/`get()` reads can never block behind a slow
    # (or NVD-rate-limited) provider loader. `_refresh_lock` is a separate,
    # non-reentrant lock that serializes actual refresh *execution* so two
    # concurrent callers (e.g. a probe and the background timer) don't run
    # loaders twice at once; it is acquired without blocking readers.
    _state_lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    _refresh_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.refresh_interval_seconds < 1:
            raise ValueError("Provider refresh interval must be positive")
        if self.stale_after_hours < 1:
            raise ValueError("Provider stale threshold must be positive")
        if self.loader_budget_seconds < 0:
            raise ValueError("Provider loader budget must not be negative")
        if self.refresh_concurrency < 1:
            raise ValueError("Provider refresh concurrency must be at least 1")
        self._states = {
            name: ProviderState(
                name=name,
                configured=spec.configured,
                required=spec.required,
                state=(
                    LOADING
                    if spec.configured and spec.scheduled
                    else DEFERRED
                    if spec.configured
                    else DISABLED
                ),
            )
            for name, spec in self.specs.items()
        }

    def refresh(self, *, force: bool = False, blocking: bool = True) -> dict[str, Any]:
        """Refresh due providers and atomically retain every successful result.

        Provider loaders may perform slow, rate-limited network I/O (e.g. NVD
        CVE enrichment). Refreshes must never run on a request-serving thread
        that a Container Apps liveness/readiness probe is also waiting on, or
        a single slow/throttled loader can starve the probe past its timeout
        and get the whole container killed. `blocking=False` (used by
        `/health` and `/ready`) skips the refresh entirely when another
        refresh is already in flight, so probes always return immediately
        against the last known state instead of queueing behind it.
        """
        if not force and self.monotonic() - self._last_refresh < self.refresh_interval_seconds:
            return self.health(refresh=False)
        acquired = self._refresh_lock.acquire(blocking=blocking)
        if not acquired:
            return self.health(refresh=False)
        try:
            return self._refresh_locked(force=force)
        finally:
            self._refresh_lock.release()

    def _refresh_locked(self, *, force: bool) -> dict[str, Any]:
        # `_refresh_lock` (held by the caller) already prevents two refreshes
        # from running concurrently, so `_last_refresh`/looping here is safe
        # without `_state_lock`; that lock is only taken around the small
        # state-dict mutations below, never around `spec.loader()` I/O.
        now_mono = self.monotonic()
        if not force and now_mono - self._last_refresh < self.refresh_interval_seconds:
            return self.health(refresh=False)
        self._last_refresh = now_mono
        now = self.clock().astimezone(UTC)
        now_iso = _iso(now)
        self._skipped_this_cycle = []
        if force and self.generation_keys is not None:
            self.generation_keys.invalidate()

        for required in (True, False):
            batch = [
                (name, spec)
                for name, spec in self.specs.items()
                if spec.scheduled and spec.required is required
            ]
            for wave in self._waves(batch):
                self._refresh_wave(wave, now=now, now_iso=now_iso, force=force)
        if self._skipped_this_cycle:
            _LOGGER.warning(
                "provider_refresh_skipped_cache_key_unavailable providers=%s",
                ",".join(self._skipped_this_cycle),
            )

        if self.metadata_loader is not None:
            try:
                metadata = dict(self.metadata_loader())
            except Exception as exc:  # noqa: BLE001 - logged via FAILURES
                FAILURES.failure(_LOGGER, "provider_metadata_refresh_failed", exc)
                with self._state_lock:
                    self._metadata = {
                        **self._metadata,
                        "degraded_reason": "runtime metadata refresh failed",
                    }
            else:
                FAILURES.recovered(_LOGGER, "provider_metadata_refresh_failed")
                with self._state_lock:
                    self._metadata = metadata
        return self.health(refresh=False)

    @staticmethod
    def _waves(
        batch: list[tuple[str, ProviderSpec]],
    ) -> list[list[tuple[str, ProviderSpec]]]:
        """Order ``batch`` so every provider follows the ones it depends on."""
        names = {name for name, _ in batch}
        first = [(n, s) for n, s in batch if not names.intersection(s.depends_on)]
        rest = [(n, s) for n, s in batch if names.intersection(s.depends_on)]
        return [wave for wave in (first, rest) if wave]

    def _refresh_wave(
        self,
        wave: list[tuple[str, ProviderSpec]],
        *,
        now: datetime,
        now_iso: str,
        force: bool,
    ) -> None:
        workers = min(self.refresh_concurrency, len(wave))
        if workers <= 1:
            for name, spec in wave:
                self._refresh_provider(name, spec, now=now, now_iso=now_iso, force=force)
            return
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="provider-refresh-wave"
        ) as pool:
            futures = [
                pool.submit(
                    self._refresh_provider, name, spec,
                    now=now, now_iso=now_iso, force=force,
                )
                for name, spec in wave
            ]
            for future in futures:
                # _refresh_provider records its own failures; this only keeps
                # an unexpected error from being lost in a worker thread.
                future.result()

    def _refresh_provider(
        self,
        name: str,
        spec: ProviderSpec,
        *,
        now: datetime,
        now_iso: str,
        force: bool,
    ) -> None:
        """Refresh one provider, bounding how long it can hold up the cycle.

        With a loader budget the refresh runs in a daemon worker. If it exceeds
        the budget the provider is marked failed with backoff and the cycle moves
        on; the worker is never killed. Its late result is published only when it
        is still valid (see :meth:`_refresh_provider_attempt`), and no second
        attempt for the same provider starts while one is still running.
        """
        budget = self.loader_budget_seconds
        if budget <= 0:
            self._refresh_provider_attempt(
                name, spec, _RefreshAttempt(), now=now, now_iso=now_iso, force=force
            )
            return
        attempt = _RefreshAttempt()
        with self._state_lock:
            if name in self._in_flight:
                _LOGGER.warning(
                    "provider_refresh_skipped_loader_in_flight provider=%s", name
                )
                return
            self._in_flight[name] = attempt
        done = threading.Event()

        def run() -> None:
            try:
                self._refresh_provider_attempt(
                    name, spec, attempt, now=now, now_iso=now_iso, force=force
                )
            except BaseException:
                _LOGGER.exception("provider_refresh_worker_failed provider=%s", name)
            finally:
                with self._state_lock:
                    attempt.finished = True
                    if self._in_flight.get(name) is attempt:
                        del self._in_flight[name]
                done.set()

        threading.Thread(
            target=run, name=f"provider-refresh-{name}", daemon=True
        ).start()
        if done.wait(budget):
            return
        with self._state_lock:
            if attempt.finished or attempt.committed:
                return
            attempt.abandoned = True
            state = self._states[name]
            state.retry_attempts += 1
            delay = min(2 ** min(state.retry_attempts, 8), 300)
            state.next_retry_at = _iso(now + timedelta(seconds=delay))
            state.loaded = name in self._instances
            state.state = DEGRADED if state.loaded else UNAVAILABLE
            state.degraded_reason = (
                f"{name} refresh exceeded the {budget:g}s loader budget"
            )
        _LOGGER.warning(
            "provider_loader_budget_exceeded provider=%s budget_seconds=%g",
            name,
            budget,
        )

    def _refresh_provider_attempt(
        self,
        name: str,
        spec: ProviderSpec,
        attempt: _RefreshAttempt,
        *,
        now: datetime,
        now_iso: str,
        force: bool,
    ) -> None:
        state = self._states[name]
        if not spec.configured:
            with self._state_lock:
                state.state = DISABLED
            return
        if not force and state.next_retry_at:
            retry_at = _parse(state.next_retry_at)
            if retry_at is not None and now < retry_at:
                return

        cache_key_before = self._read_cache_key(name, spec)
        if cache_key_before is _CACHE_KEY_UNAVAILABLE:
            with self._state_lock:
                loaded = name in self._instances
            if loaded:
                self._skipped_this_cycle.append(name)
                return
        if not force and spec.cache_key is not None:
            with self._state_lock:
                unchanged = (
                    name in self._instances
                    and self._cache_keys.get(name) == cache_key_before
                )
                if unchanged:
                    state.cache_key_stale = False
            if unchanged:
                return
        with self._state_lock:
            state.last_attempt_at = now_iso
        try:
            raw = spec.loader()
            value = raw if isinstance(raw, ProviderValue) else ProviderValue(raw)
            if value.instance is None:
                with self._state_lock:
                    if attempt.abandoned:
                        _LOGGER.warning(
                            "provider_late_result_discarded provider=%s reason=empty",
                            name,
                        )
                        return
                    attempt.committed = True
                    state.retry_attempts += 1
                    delay = min(2 ** min(state.retry_attempts, 8), 300)
                    state.next_retry_at = _iso(now + timedelta(seconds=delay))
                    state.loaded = name in self._instances
                    state.state = DEGRADED if state.loaded else UNAVAILABLE
                    state.degraded_reason = f"{name} has no published provider data"
                _LOGGER.warning(
                    "provider_loader_returned_empty provider=%s "
                    "(loader completed without raising but produced no instance; "
                    "check upstream fabric()/with_fabric() short-circuit conditions)",
                    name,
                )
                return
            freshness = value.freshness or _provider_freshness(value.instance)
            lifecycle = value.state if value.state in {READY, PARTIAL, STALE} else READY
            if lifecycle == READY and _is_stale(
                freshness, now=now, stale_after_hours=self.stale_after_hours
            ):
                lifecycle = STALE
            cache_key_after = self._read_cache_key(name, spec)
            if cache_key_after is _CACHE_KEY_UNAVAILABLE:
                with self._state_lock:
                    loaded = name in self._instances
                if loaded:
                    _LOGGER.warning(
                        "provider_publish_skipped_cache_key_unavailable provider=%s",
                        name,
                    )
                    return
            with self._state_lock:
                if attempt.abandoned and (
                    cache_key_after is _CACHE_KEY_UNAVAILABLE
                    or cache_key_before is _CACHE_KEY_UNAVAILABLE
                    or cache_key_before != cache_key_after
                ):
                    # The caller already gave up on this attempt, so it may only
                    # publish when the data it loaded is provably still current.
                    _LOGGER.warning(
                        "provider_late_result_discarded provider=%s "
                        "reason=generation_changed",
                        name,
                    )
                    return
                if attempt.abandoned:
                    _LOGGER.info("provider_late_result_published provider=%s", name)
                attempt.committed = True
                self._instances[name] = value.instance
                if spec.cache_key is not None:
                    if cache_key_before == cache_key_after:
                        self._cache_keys[name] = cache_key_after
                    else:
                        self._cache_keys.pop(name, None)
                state.state = lifecycle
                state.loaded = True
                state.freshness = freshness
                state.ontology_version = (
                    value.ontology_version or _provider_version(value.instance)
                )
                state.loaded_at = now_iso
                state.last_success_at = now_iso
                state.degraded_reason = value.degraded_reason
                state.cache_key_stale = False
                state.retry_attempts = 0
                state.next_retry_at = ""
            FAILURES.recovered(_LOGGER, "provider_refresh_failed", provider=name)
        except Exception as exc:
            with self._state_lock:
                if attempt.abandoned:
                    _LOGGER.warning(
                        "provider_late_result_discarded provider=%s reason=failed",
                        name,
                        exc_info=True,
                    )
                    return
                attempt.committed = True
                state.retry_attempts += 1
                delay = min(2 ** min(state.retry_attempts, 8), 300)
                state.next_retry_at = _iso(now + timedelta(seconds=delay))
                state.loaded = name in self._instances
                state.state = DEGRADED if state.loaded else UNAVAILABLE
                state.degraded_reason = (
                    f"{name} refresh failed ({exc.__class__.__name__})"
                )
                state.cache_key_stale = bool(
                    state.loaded
                    and spec.cache_key is not None
                    and cache_key_before is not _CACHE_KEY_UNAVAILABLE
                    and self._cache_keys.get(name) != cache_key_before
                )
            FAILURES.failure(_LOGGER, "provider_refresh_failed", exc, provider=name)

    @staticmethod
    def _read_cache_key(name: str, spec: ProviderSpec | None) -> Any:
        """Resolve a cache key without turning freshness I/O into an outage."""
        if spec is None or spec.cache_key is None:
            return None
        try:
            return spec.cache_key()
        except CacheKeyUnavailableError:
            # Shared key failures are logged once per read by the cache itself.
            _LOGGER.debug("provider_cache_key_unavailable provider=%s", name)
            return _CACHE_KEY_UNAVAILABLE
        except Exception:
            _LOGGER.warning(
                "provider_cache_key_unavailable provider=%s",
                name,
                exc_info=True,
            )
            return _CACHE_KEY_UNAVAILABLE

    def get(self, name: str, *, optional: bool = False) -> Any:
        """Resolve the current provider instance from the last completed refresh.

        This is a strict last-known-good read. It performs no cache-key,
        freshness, metadata, or loader I/O on the calling thread. The
        dedicated startup/background timer in :mod:`api.app` exclusively owns
        refresh work and atomically publishes completed provider instances.
        """
        with self._state_lock:
            instance = self._instances.get(name)
            state = self._states.get(name)
            if instance is not None:
                return instance
            if optional or state is None or not state.configured:
                return None
            raise ProviderUnavailableError(name, state)

    def health(self, *, refresh: bool = True, blocking: bool = True) -> dict[str, Any]:
        """Return aggregate readiness, ontology, freshness, and retry state."""
        if refresh:
            self.refresh(blocking=blocking)
        with self._state_lock:
            providers = {
                name: state.to_dict() for name, state in sorted(self._states.items())
            }
            required = [
                state
                for state in self._states.values()
                if state.required and state.configured
            ]
            unavailable = [
                state.name
                for state in required
                if state.state in {UNAVAILABLE, DEGRADED, LOADING, DEFERRED}
            ]
            stale = [state.name for state in required if state.state == STALE]
            partial = [state.name for state in required if state.state == PARTIAL]
            readiness = (
                DEGRADED
                if unavailable
                else STALE
                if stale
                else PARTIAL
                if partial
                else READY
            )
            ontology_version = str(
                self._metadata.get("ontology_version")
                or next(
                    (
                        state.ontology_version
                        for state in self._states.values()
                        if state.ontology_version
                    ),
                    "",
                )
            )
            freshness = str(
                self._metadata.get("freshness")
                or next(
                    (
                        state.freshness
                        for state in self._states.values()
                        if state.freshness
                    ),
                    "",
                )
            )
            return {
                "readiness": readiness,
                "ontology_version": ontology_version,
                "freshness": freshness,
                "last_discovery_run": str(
                    self._metadata.get("last_discovery_run") or ""
                ),
                "last_ontology_publication": str(
                    self._metadata.get("last_ontology_publication") or ""
                ),
                "degraded_reason": str(
                    self._metadata.get("degraded_reason")
                    or (
                        "Unavailable providers: " + ", ".join(unavailable)
                        if unavailable
                        else ""
                    )
                ),
                "providers": providers,
            }

    def record_failure(self, name: str, error: Exception) -> None:
        """Mark a runtime call degraded without discarding its loaded provider."""
        with self._state_lock:
            state = self._states.get(name)
            if state is None:
                return
            now = self.clock().astimezone(UTC)
            state.retry_attempts += 1
            state.state = DEGRADED if state.loaded else UNAVAILABLE
            state.degraded_reason = (
                f"{name} runtime call failed ({error.__class__.__name__})"
            )
            state.next_retry_at = _iso(
                now + timedelta(seconds=min(2 ** min(state.retry_attempts, 8), 300))
            )


def _provider_freshness(instance: Any) -> str:
    return str(
        getattr(instance, "freshness", "")
        or getattr(getattr(instance, "snapshot", None), "observed_at", "")
        or ""
    )


def _provider_version(instance: Any) -> str:
    return str(getattr(instance, "knowledge_version", "") or "")


def _is_stale(value: str, *, now: datetime, stale_after_hours: int) -> bool:
    parsed = _parse(value)
    return parsed is not None and now - parsed > timedelta(hours=stale_after_hours)


def _parse(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


__all__ = [
    "DEFERRED",
    "DEGRADED",
    "DISABLED",
    "LOADING",
    "PARTIAL",
    "READY",
    "STALE",
    "UNAVAILABLE",
    "CacheKeyUnavailableError",
    "GenerationKeyCache",
    "ProviderRuntime",
    "ProviderSpec",
    "ProviderState",
    "ProviderUnavailableError",
    "ProviderValue",
]
