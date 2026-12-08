"""Provider lifecycle, safe refresh, and health contract tests."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.app import (
    _REMEDIATION_PLANNER_REFRESH_INTERVAL_SECONDS,
    _refresh_remediation_planner,
    _start_background_refresh,
    _start_remediation_planner_refresh,
)
from api.providers import (
    DEFERRED,
    DEGRADED,
    READY,
    STALE,
    UNAVAILABLE,
    CacheKeyUnavailableError,
    GenerationKeyCache,
    ProviderRuntime,
    ProviderSpec,
    ProviderUnavailableError,
)


class SnapshotProvider:
    def __init__(self, *, version: str, freshness: str) -> None:
        self.knowledge_version = version
        self.freshness = freshness


def test_refresh_loads_provider_and_reports_version():
    runtime = ProviderRuntime(
        {
            "semantic": ProviderSpec(
                lambda: SnapshotProvider(
                    version="ontology-v2", freshness="2026-08-22T00:00:00Z"
                )
            )
        },
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
    )

    health = runtime.refresh(force=True)

    assert runtime.get("semantic").knowledge_version == "ontology-v2"
    assert health["readiness"] == READY
    assert health["ontology_version"] == "ontology-v2"
    assert health["providers"]["semantic"]["loaded"] is True


def test_forced_refresh_skips_deferred_provider_io() -> None:
    calls: list[str] = []

    def load_exposure() -> SnapshotProvider:
        calls.append("exposure-loader")
        return SnapshotProvider(
            version="exposure-v1",
            freshness="2026-09-10T00:00:00Z",
        )

    def semantic_cache_key() -> tuple[str, int]:
        calls.append("semantic-cache-key")
        return ("semantic-generation", 7)

    def load_semantic() -> SnapshotProvider:
        calls.append("semantic-loader")
        return SnapshotProvider(
            version="ontology-v7",
            freshness="2026-09-10T00:00:00Z",
        )

    runtime = ProviderRuntime(
        {
            "exposure_query": ProviderSpec(load_exposure),
            "semantic": ProviderSpec(
                load_semantic,
                required=False,
                cache_key=semantic_cache_key,
                scheduled=False,
            ),
        },
        clock=lambda: datetime(2026, 9, 10, 0, 30, tzinfo=UTC),
    )

    health = runtime.refresh(force=True)

    assert calls == ["exposure-loader"]
    assert health["readiness"] == READY
    assert health["providers"]["exposure_query"]["loaded"] is True
    assert health["providers"]["semantic"]["loaded"] is False
    assert health["providers"]["semantic"]["state"] == DEFERRED
    assert health["providers"]["semantic"]["last_attempt_at"] == ""
    assert health["providers"]["semantic"]["retry"]["attempts"] == 0


def test_scheduled_required_providers_publish_before_optional_blocker() -> None:
    calls: list[str] = []
    optional_started = Event()
    release_optional = Event()

    def load(name: str) -> SnapshotProvider:
        calls.append(name)
        return SnapshotProvider(
            version=f"{name}-v1",
            freshness="2026-09-20T00:00:00Z",
        )

    def load_optional_blocker() -> SnapshotProvider:
        calls.append("optional_blocker")
        optional_started.set()
        assert release_optional.wait(timeout=2)
        return SnapshotProvider(
            version="optional-blocker-v1",
            freshness="2026-09-20T00:00:00Z",
        )

    runtime = ProviderRuntime(
        {
            "optional_blocker": ProviderSpec(
                load_optional_blocker,
                required=False,
            ),
            "exposure_query": ProviderSpec(lambda: load("exposure_query")),
            "optional_follower": ProviderSpec(
                lambda: load("optional_follower"),
                required=False,
            ),
            "copilot": ProviderSpec(lambda: load("copilot")),
            "deferred": ProviderSpec(
                lambda: load("deferred"),
                required=False,
                scheduled=False,
            ),
        },
        clock=lambda: datetime(2026, 9, 20, 0, 30, tzinfo=UTC),
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        refresh = pool.submit(runtime.refresh, force=True)
        assert optional_started.wait(timeout=1)
        try:
            assert calls == ["exposure_query", "copilot", "optional_blocker"]
            assert runtime.get("exposure_query").knowledge_version == "exposure_query-v1"
            assert runtime.get("copilot").knowledge_version == "copilot-v1"
            assert runtime.health(refresh=False)["readiness"] == READY
        finally:
            release_optional.set()
        health = refresh.result(timeout=1)

    assert calls == [
        "exposure_query",
        "copilot",
        "optional_blocker",
        "optional_follower",
    ]
    assert health["providers"]["deferred"]["state"] == DEFERRED
    assert health["providers"]["deferred"]["last_attempt_at"] == ""


def test_required_provider_failure_remains_fail_closed_after_priority() -> None:
    calls: list[str] = []

    def fail_required() -> SnapshotProvider:
        calls.append("required_failure")
        raise ConnectionError("required provider unavailable")

    runtime = ProviderRuntime(
        {
            "optional": ProviderSpec(
                lambda: calls.append("optional") or object(),
                required=False,
            ),
            "required_failure": ProviderSpec(fail_required),
            "required_success": ProviderSpec(
                lambda: calls.append("required_success") or object()
            ),
        },
        clock=lambda: datetime(2026, 9, 20, 0, 30, tzinfo=UTC),
    )

    health = runtime.refresh(force=True)

    assert calls == ["required_failure", "required_success", "optional"]
    assert health["readiness"] == DEGRADED
    failed = health["providers"]["required_failure"]
    assert failed["state"] == UNAVAILABLE
    assert failed["loaded"] is False
    assert failed["retry"]["attempts"] == 1
    assert failed["retry"]["next_retry_at"]
    with pytest.raises(ProviderUnavailableError):
        runtime.get("required_failure")


def test_failed_refresh_retains_last_good_provider():
    attempts = 0
    first = SnapshotProvider(
        version="ontology-v1", freshness="2026-08-22T00:00:00Z"
    )

    def load():
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            raise ConnectionError("OneLake unavailable")
        return first

    runtime = ProviderRuntime(
        {"semantic": ProviderSpec(load)},
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
    )
    runtime.refresh(force=True)

    health = runtime.refresh(force=True)

    assert runtime.get("semantic") is first
    assert health["readiness"] == DEGRADED
    assert health["providers"]["semantic"]["loaded"] is True
    assert health["providers"]["semantic"]["retry"]["attempts"] == 1
    assert "ConnectionError" in health["providers"]["semantic"]["degraded_reason"]


def test_cache_key_read_failure_retains_last_good_provider():
    attempts = 0
    revision_read_fails = False
    first = SnapshotProvider(
        version="ontology-v1", freshness="2026-08-22T00:00:00Z"
    )

    def load():
        nonlocal attempts
        attempts += 1
        return first

    def cache_key():
        if revision_read_fails:
            raise OSError("revision store unavailable")
        return ("policy", 7)

    runtime = ProviderRuntime(
        {"network": ProviderSpec(load, cache_key=cache_key)},
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
    )
    runtime.refresh(force=True)
    revision_read_fails = True

    assert runtime.get("network") is first
    assert attempts == 1


def test_get_is_a_strict_last_known_good_read_without_refresh_io() -> None:
    revision = 7
    io_calls: list[str] = []
    first = SnapshotProvider(
        version="policy-v7",
        freshness="2026-08-22T00:00:00Z",
    )

    def cache_key() -> tuple[str, int]:
        io_calls.append("cache-key")
        return ("network-policy", revision)

    def load() -> SnapshotProvider:
        io_calls.append("loader")
        return first

    runtime = ProviderRuntime(
        {"network": ProviderSpec(load, cache_key=cache_key)},
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
        monotonic=lambda: 0.0,
    )
    runtime.refresh(force=True)
    io_calls.clear()
    revision = 8

    assert runtime.get("network") is first
    assert io_calls == []


def test_concurrent_gets_do_no_io_during_background_refresh() -> None:
    revision = 7
    io_calls: list[str] = []
    refresh_started = Event()
    release_refresh = Event()
    first = SnapshotProvider(
        version="policy-v7",
        freshness="2026-08-22T00:00:00Z",
    )
    replacement = SnapshotProvider(
        version="policy-v8",
        freshness="2026-08-22T00:01:00Z",
    )

    def cache_key() -> tuple[str, int]:
        io_calls.append("cache-key")
        return ("network-policy", revision)

    def load() -> SnapshotProvider:
        io_calls.append("loader")
        if revision == 8:
            refresh_started.set()
            assert release_refresh.wait(timeout=2)
            return replacement
        return first

    runtime = ProviderRuntime(
        {"network": ProviderSpec(load, cache_key=cache_key)},
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
        monotonic=lambda: 0.0,
    )
    runtime.refresh(force=True)
    revision = 8

    with ThreadPoolExecutor(max_workers=5) as pool:
        refresh = pool.submit(runtime.refresh, force=True)
        assert refresh_started.wait(timeout=1)
        calls_before_reads = len(io_calls)
        try:
            readers = [pool.submit(runtime.get, "network") for _ in range(4)]
            assert [reader.result(timeout=0.5) for reader in readers] == [
                first,
                first,
                first,
                first,
            ]
            assert len(io_calls) == calls_before_reads
        finally:
            release_refresh.set()
        refresh.result(timeout=1)

    assert runtime.get("network") is replacement


def test_initial_get_during_background_startup_does_not_duplicate_io() -> None:
    io_calls: list[str] = []
    startup_refresh_started = Event()
    release_startup_refresh = Event()
    provider = SnapshotProvider(
        version="ontology-v1",
        freshness="2026-08-22T00:00:00Z",
    )

    def cache_key() -> tuple[str, int]:
        io_calls.append("cache-key")
        return ("fabric-generation", 1)

    def load() -> SnapshotProvider:
        io_calls.append("loader")
        startup_refresh_started.set()
        assert release_startup_refresh.wait(timeout=2)
        return provider

    runtime = ProviderRuntime(
        {"network": ProviderSpec(load, cache_key=cache_key)},
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
        monotonic=lambda: 0.0,
    )

    app = FastAPI()
    _start_background_refresh(
        app,
        SimpleNamespace(provider_runtime=runtime),
    )
    assert startup_refresh_started.wait(timeout=1)
    calls_before_get = len(io_calls)
    try:
        assert runtime.get("network", optional=True) is None
        assert len(io_calls) == calls_before_get
    finally:
        app.state.provider_refresh_stop.set()
        release_startup_refresh.set()
        app.state.provider_refresh_thread.join(timeout=1)

    assert not app.state.provider_refresh_thread.is_alive()
    assert runtime.get("network") is provider


def test_remediation_planner_is_warmed_before_requests() -> None:
    calls: list[list[str]] = []
    app = FastAPI()
    context = SimpleNamespace(
        onboarding=SimpleNamespace(
            registry=SimpleNamespace(
                list=lambda *, include_disabled: [
                    SimpleNamespace(subscription_id="sub-b"),
                    SimpleNamespace(subscription_id="sub-a"),
                    SimpleNamespace(subscription_id="sub-a"),
                ]
            )
        ),
        hybrid_remediation_provider=lambda subscriptions: calls.append(subscriptions),
    )

    _start_remediation_planner_refresh(app, context)

    with TestClient(app):
        assert calls == [["sub-a", "sub-b"]]
        assert _REMEDIATION_PLANNER_REFRESH_INTERVAL_SECONDS == 30
        assert app.state.remediation_planner_refresh_thread.is_alive()

    assert not app.state.remediation_planner_refresh_thread.is_alive()


def test_remediation_planner_refresh_reuses_the_warmed_subscription_scope() -> None:
    calls: list[list[str]] = []
    context = SimpleNamespace(
        onboarding=SimpleNamespace(
            registry=SimpleNamespace(
                list=lambda *, include_disabled: [
                    SimpleNamespace(subscription_id="sub-b"),
                    SimpleNamespace(subscription_id="sub-a"),
                    SimpleNamespace(subscription_id="sub-a"),
                ]
            )
        ),
        hybrid_remediation_provider=lambda subscriptions: calls.append(subscriptions),
    )

    _refresh_remediation_planner(context)
    _refresh_remediation_planner(context)

    assert calls == [["sub-a", "sub-b"], ["sub-a", "sub-b"]]


def test_unchanged_cache_key_skips_periodic_provider_rebuild() -> None:
    attempts = 0
    revision = 7
    elapsed = [0.0]

    def load() -> SnapshotProvider:
        nonlocal attempts
        attempts += 1
        return SnapshotProvider(
            version=f"policy-v{revision}",
            freshness="2026-08-22T00:00:00Z",
        )

    runtime = ProviderRuntime(
        {
            "network": ProviderSpec(
                load,
                cache_key=lambda: ("network-policy", revision),
            )
        },
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
        monotonic=lambda: elapsed[0],
    )

    runtime.refresh(force=True)
    elapsed[0] = 31.0
    runtime.refresh()

    assert attempts == 1
    assert runtime.get("network").knowledge_version == "policy-v7"


def test_changed_cache_key_rebuilds_once_and_force_overrides_key() -> None:
    attempts = 0
    revision = 7
    elapsed = [0.0]

    def load() -> SnapshotProvider:
        nonlocal attempts
        attempts += 1
        return SnapshotProvider(
            version=f"policy-v{revision}",
            freshness="2026-08-22T00:00:00Z",
        )

    runtime = ProviderRuntime(
        {
            "network": ProviderSpec(
                load,
                cache_key=lambda: ("network-policy", revision),
            )
        },
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
        monotonic=lambda: elapsed[0],
    )
    runtime.refresh(force=True)

    revision = 8
    elapsed[0] = 31.0
    runtime.refresh()
    elapsed[0] = 62.0
    runtime.refresh()
    runtime.refresh(force=True)

    assert attempts == 3
    assert runtime.get("network").knowledge_version == "policy-v8"


def test_known_newer_key_with_failed_body_serves_last_good_once():
    attempts = 0
    revision = 7
    body_available = True
    first = SnapshotProvider(
        version="policy-v7",
        freshness="2026-08-22T00:00:00Z",
    )

    def load():
        nonlocal attempts
        attempts += 1
        if not body_available:
            raise OSError("policy body unavailable")
        return first

    runtime = ProviderRuntime(
        {
            "network": ProviderSpec(
                load,
                cache_key=lambda: ("network-policy", revision),
            )
        },
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
        monotonic=lambda: 0.0,
    )
    runtime.refresh(force=True)
    revision = 8
    body_available = False

    runtime.refresh(force=True)
    assert runtime.get("network") is first

    health = runtime.health(refresh=False)["providers"]["network"]
    assert attempts == 2
    assert health["state"] == DEGRADED
    assert health["loaded"] is True
    assert health["cache_key_stale"] is True
    assert health["retry"]["attempts"] == 1


def test_concurrent_changed_key_failure_has_one_background_refresh_owner():
    attempts = 0
    revision = 7
    body_available = True
    failed_load_started = Event()
    release_failed_load = Event()
    first = SnapshotProvider(
        version="policy-v7",
        freshness="2026-08-22T00:00:00Z",
    )

    def load():
        nonlocal attempts
        attempts += 1
        if body_available:
            return first
        failed_load_started.set()
        assert release_failed_load.wait(timeout=2)
        raise OSError("policy body unavailable")

    runtime = ProviderRuntime(
        {
            "network": ProviderSpec(
                load,
                cache_key=lambda: ("network-policy", revision),
            )
        },
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
        monotonic=lambda: 0.0,
    )
    runtime.refresh(force=True)
    revision = 8
    body_available = False

    with ThreadPoolExecutor(max_workers=2) as pool:
        refresh_owner = pool.submit(runtime.refresh, force=True)
        assert failed_load_started.wait(timeout=1)
        concurrent_reader = pool.submit(runtime.get, "network")
        try:
            retained = concurrent_reader.result(timeout=0.5)
        finally:
            release_failed_load.set()
        refresh_owner.result(timeout=1)

    health = runtime.health(refresh=False)["providers"]["network"]
    assert retained is first
    assert runtime.get("network") is first
    assert attempts == 2
    assert health["cache_key_stale"] is True
    assert health["retry"]["attempts"] == 1


def test_cache_key_is_never_resolved_while_state_lock_is_held():
    lock_observations: list[bool] = []
    runtime_holder: dict[str, ProviderRuntime] = {}

    def cache_key():
        runtime = runtime_holder["runtime"]
        lock_observations.append(runtime._state_lock._is_owned())
        return ("policy", 1)

    runtime = ProviderRuntime(
        {
            "network": ProviderSpec(
                lambda: SnapshotProvider(
                    version="ontology-v1",
                    freshness="2026-08-22T00:00:00Z",
                ),
                cache_key=cache_key,
            )
        },
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
    )
    runtime_holder["runtime"] = runtime

    runtime.refresh(force=True)
    runtime.get("network")

    assert lock_observations
    assert not any(lock_observations)


def test_optional_provider_failure_does_not_block_readiness():
    runtime = ProviderRuntime(
        {
            "semantic": ProviderSpec(
                lambda: SnapshotProvider(
                    version="ontology-v1",
                    freshness="2026-08-22T00:00:00Z",
                )
            ),
            "inventory": ProviderSpec(
                lambda: (_ for _ in ()).throw(ConnectionError("OneLake busy")),
                required=False,
            ),
        },
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
    )

    health = runtime.refresh(force=True)

    assert health["readiness"] == READY
    assert health["providers"]["inventory"]["state"] == "unavailable"
    assert "ConnectionError" in health["providers"]["inventory"]["degraded_reason"]


def test_stale_snapshot_is_explicit():
    runtime = ProviderRuntime(
        {
            "semantic": ProviderSpec(
                lambda: SnapshotProvider(
                    version="ontology-v1", freshness="2026-08-20T00:00:00Z"
                )
            )
        },
        stale_after_hours=24,
        clock=lambda: datetime(2026, 8, 22, 0, 0, tzinfo=UTC),
    )

    health = runtime.refresh(force=True)

    assert health["readiness"] == STALE
    assert health["providers"]["semantic"]["state"] == STALE


def test_invalid_provider_timing_is_rejected():
    with pytest.raises(ValueError, match="refresh interval"):
        ProviderRuntime({}, refresh_interval_seconds=0)


def test_health_and_ready_initiate_no_loader_or_metadata_io(tmp_path, monkeypatch):
    import api.app as app_module
    from api.auth import Principal, StaticTokenAuthenticator
    from api.dependencies import ApiContext
    from api.rbac import Authorizer, Grant
    from api.telemetry import ApiTelemetry
    from onboarding.service import SubscriptionOnboardingService

    for starter in (
        "_start_background_refresh",
        "_start_remediation_planner_refresh",
        "_start_verification_coordinator",
    ):
        monkeypatch.setattr(app_module, starter, lambda *_args, **_kwargs: None)
    calls: list[str] = []

    def forbidden_loader() -> object:
        calls.append("loader")
        raise AssertionError("a probe initiated a provider loader")

    def forbidden_metadata() -> dict[str, str]:
        calls.append("metadata")
        raise AssertionError("a probe initiated a metadata read")

    runtime = ProviderRuntime(
        {"semantic": ProviderSpec(forbidden_loader, required=True)},
        metadata_loader=forbidden_metadata,
        clock=lambda: datetime(2026, 8, 22, 0, 30, tzinfo=UTC),
    )
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=StaticTokenAuthenticator(
            {
                "probe-token-0123456789": Principal(
                    subject="probe", grants=(Grant("reader"),)
                )
            }
        ),
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
        provider_runtime=runtime,
    )

    with TestClient(app_module.create_app(context)) as client:
        for _ in range(2):
            assert client.get("/health").status_code == 200
            ready = client.get("/ready")
            assert ready.status_code == 503
            assert ready.json()["readiness"] == "degraded"

    assert calls == []


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _keyed_runtime(count: int, cache: GenerationKeyCache, read, **kwargs):
    owner = object()
    return ProviderRuntime(
        {
            f"p{index}": ProviderSpec(
                lambda: SnapshotProvider(version="v", freshness=""),
                required=False,
                cache_key=lambda: ("generation", cache.get(owner, read)),
            )
            for index in range(count)
        },
        generation_keys=cache,
        **kwargs,
    )


def test_generation_key_is_read_once_per_cycle_for_all_providers() -> None:
    reads: list[int] = []

    def read() -> str:
        reads.append(1)
        return "g-1"

    runtime = _keyed_runtime(14, GenerationKeyCache(), read)

    runtime.refresh(force=True)

    assert len(reads) == 1
    assert runtime.health(refresh=False)["providers"]["p13"]["loaded"] is True


def test_forced_refresh_reads_a_fresh_generation_key() -> None:
    generation = {"value": "g-1"}
    cache = GenerationKeyCache()
    runtime = _keyed_runtime(2, cache, lambda: generation["value"])
    runtime.refresh(force=True)
    generation["value"] = "g-2"

    runtime.refresh(force=True)

    assert runtime._cache_keys["p0"] == ("generation", "g-2")


def test_generation_key_serves_last_good_value_only_within_stale_window(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = _Clock()
    cache = GenerationKeyCache(
        ttl_seconds=10, stale_window_seconds=120, monotonic=clock
    )
    owner = object()
    outcome: dict[str, object] = {"value": "g-1"}
    reads: list[int] = []

    def read() -> str:
        reads.append(1)
        if isinstance(outcome["value"], Exception):
            raise outcome["value"]
        return str(outcome["value"])

    assert cache.get(owner, read) == "g-1"
    outcome["value"] = RuntimeError("File not found _delta_log")

    with caplog.at_level(logging.WARNING, logger="api.providers"):
        clock.now = 30
        for _ in range(14):
            assert cache.get(owner, read) == "g-1"
        assert len(reads) == 2
        assert caplog.text.count("generation_key_read_failed") == 1

        clock.now = 119
        assert cache.get(owner, read) == "g-1"
        clock.now = 131
        with pytest.raises(CacheKeyUnavailableError):
            cache.get(owner, read)

    outcome["value"] = "g-2"
    clock.now = 145
    assert cache.get(owner, read) == "g-2"


def test_generation_key_failure_without_prior_value_surfaces_once_per_cycle(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reads: list[int] = []

    def read() -> str:
        reads.append(1)
        raise TimeoutError("retry_timeout")

    runtime = _keyed_runtime(5, GenerationKeyCache(), read)

    with caplog.at_level(logging.WARNING, logger="api.providers"):
        runtime.refresh(force=True)

    assert len(reads) == 1
    assert caplog.text.count("generation_key_read_failed") == 1
    assert caplog.text.count("provider_cache_key_unavailable") == 0


def test_loader_budget_skips_slow_loader_and_next_providers_refresh() -> None:
    release = threading.Event()
    started = threading.Event()

    def slow() -> SnapshotProvider:
        started.set()
        release.wait(10)
        return SnapshotProvider(version="slow", freshness="")

    runtime = ProviderRuntime(
        {
            "slow": ProviderSpec(slow, required=False),
            "fast": ProviderSpec(
                lambda: SnapshotProvider(version="fast", freshness=""),
                required=False,
            ),
        },
        loader_budget_seconds=0.2,
    )

    try:
        health = runtime.refresh(force=True)

        assert started.is_set()
        assert health["providers"]["fast"]["state"] == READY
        slow_state = health["providers"]["slow"]
        assert slow_state["state"] == UNAVAILABLE
        assert "loader budget" in slow_state["degraded_reason"]
        assert slow_state["retry"]["attempts"] == 1
        # No second loader for the same provider while one is still running.
        runtime.refresh(force=True)
        assert runtime.health(refresh=False)["providers"]["slow"]["retry"][
            "attempts"
        ] == 1
    finally:
        release.set()


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met")


def test_late_loader_result_is_published_when_still_valid() -> None:
    release = threading.Event()

    def slow() -> SnapshotProvider:
        release.wait(10)
        return SnapshotProvider(version="late", freshness="")

    runtime = ProviderRuntime(
        {"slow": ProviderSpec(slow, required=False, cache_key=lambda: "g-1")},
        loader_budget_seconds=0.1,
    )
    runtime.refresh(force=True)
    assert runtime.health(refresh=False)["providers"]["slow"]["state"] == UNAVAILABLE

    release.set()
    _wait_until(lambda: runtime.health(refresh=False)["providers"]["slow"]["loaded"])

    assert runtime.get("slow").knowledge_version == "late"
    assert runtime.health(refresh=False)["providers"]["slow"]["state"] == READY


def test_late_loader_result_is_discarded_when_generation_changed() -> None:
    release = threading.Event()
    generation = {"value": "g-1"}

    def slow() -> SnapshotProvider:
        release.wait(10)
        return SnapshotProvider(version="late", freshness="")

    runtime = ProviderRuntime(
        {
            "slow": ProviderSpec(
                slow, required=False, cache_key=lambda: generation["value"]
            )
        },
        loader_budget_seconds=0.1,
    )
    runtime.refresh(force=True)
    generation["value"] = "g-2"
    release.set()
    _wait_until(lambda: not runtime._in_flight)

    assert runtime.get("slow", optional=True) is None
    assert runtime.health(refresh=False)["providers"]["slow"]["state"] == UNAVAILABLE


def test_late_loader_failure_does_not_touch_state() -> None:
    release = threading.Event()

    def slow() -> SnapshotProvider:
        release.wait(10)
        raise RuntimeError("late boom")

    runtime = ProviderRuntime(
        {"slow": ProviderSpec(slow, required=False)}, loader_budget_seconds=0.1
    )
    runtime.refresh(force=True)
    release.set()
    _wait_until(lambda: not runtime._in_flight)

    state = runtime.health(refresh=False)["providers"]["slow"]
    assert state["retry"]["attempts"] == 1
    assert "loader budget" in state["degraded_reason"]


def test_fast_loaders_are_unaffected_by_budget_and_disabled_budget_runs_inline() -> None:
    for budget in (0.0, 5.0):
        runtime = ProviderRuntime(
            {"fast": ProviderSpec(lambda: SnapshotProvider(version="v", freshness=""))},
            loader_budget_seconds=budget,
        )
        runtime.refresh(force=True)
        assert runtime.get("fast").knowledge_version == "v"
        assert not runtime._in_flight


def test_health_responds_while_refresh_is_blocked_on_a_slow_loader(
    tmp_path, monkeypatch
) -> None:
    import api.app as app_module
    from api.auth import Principal, StaticTokenAuthenticator
    from api.dependencies import ApiContext
    from api.rbac import Authorizer, Grant
    from api.telemetry import ApiTelemetry
    from onboarding.service import SubscriptionOnboardingService

    for starter in (
        "_start_background_refresh",
        "_start_remediation_planner_refresh",
        "_start_verification_coordinator",
    ):
        monkeypatch.setattr(app_module, starter, lambda *_args, **_kwargs: None)
    release = threading.Event()
    started = threading.Event()

    def slow() -> SnapshotProvider:
        started.set()
        release.wait(10)
        return SnapshotProvider(version="v", freshness="")

    runtime = ProviderRuntime({"slow": ProviderSpec(slow, required=False)})
    worker = threading.Thread(target=lambda: runtime.refresh(force=True), daemon=True)
    worker.start()
    assert started.wait(5)
    try:
        assert runtime._refresh_lock.locked()
        context = ApiContext(
            onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
            authenticator=StaticTokenAuthenticator(
                {
                    "probe-token-0123456789": Principal(
                        subject="probe", grants=(Grant("reader"),)
                    )
                }
            ),
            authorizer=Authorizer(),
            telemetry=ApiTelemetry(),
            provider_runtime=runtime,
        )
        with TestClient(app_module.create_app(context)) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/ready").status_code in {200, 503}
    finally:
        release.set()
        worker.join(5)


def _timed_runtime(concurrency: int, order: list[str], hold: float = 0.0):
    def make(name: str):
        def load():
            order.append(f"start:{name}")
            time.sleep(hold)
            order.append(f"end:{name}")
            return object()

        return load

    specs = {
        "a": ProviderSpec(loader=make("a"), configured=True, required=False),
        "b": ProviderSpec(loader=make("b"), configured=True, required=False),
        "c": ProviderSpec(loader=make("c"), configured=True, required=False),
        "dep": ProviderSpec(
            loader=make("dep"), configured=True, required=False, depends_on=("a",)
        ),
    }
    return ProviderRuntime(specs=specs, refresh_concurrency=concurrency)


def test_refresh_is_serial_by_default() -> None:
    order: list[str] = []
    runtime = _timed_runtime(1, order, hold=0.01)
    runtime.refresh(force=True)
    starts = [i for i, item in enumerate(order) if item.startswith("start:")]
    ends = [i for i, item in enumerate(order) if item.startswith("end:")]
    # Serial: every provider ends before the next one starts.
    assert all(end < start for end, start in zip(ends, starts[1:], strict=False))


def test_concurrent_refresh_overlaps_slow_loaders_but_runs_dependents_last() -> None:
    order: list[str] = []
    runtime = _timed_runtime(4, order, hold=0.2)
    started = time.monotonic()
    runtime.refresh(force=True)
    elapsed = time.monotonic() - started

    # a, b and c overlap (~0.2 s), then dep runs after them (~0.2 s); a serial
    # refresh would take ~0.8 s.
    assert elapsed < 0.7
    first_wave = {"start:a", "start:b", "start:c"}
    assert first_wave <= set(order[:3]) or first_wave <= set(order[:6])
    assert order.index("start:dep") > order.index("end:a")


def test_one_failing_provider_does_not_stop_concurrent_siblings() -> None:
    def boom():
        raise OSError("onelake down")

    runtime = ProviderRuntime(
        specs={
            "bad": ProviderSpec(loader=boom, configured=True, required=False),
            "good": ProviderSpec(loader=lambda: object(), configured=True, required=False),
        },
        refresh_concurrency=2,
    )
    runtime.refresh(force=True)
    health = runtime.health(refresh=False)["providers"]
    assert health["good"]["state"] == "ready"
    assert health["bad"]["state"] != "ready"


def test_refresh_concurrency_must_be_positive() -> None:
    with pytest.raises(ValueError):
        ProviderRuntime(specs={}, refresh_concurrency=0)
