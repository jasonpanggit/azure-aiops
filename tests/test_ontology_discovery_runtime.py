from __future__ import annotations

import asyncio
import inspect
import json
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import FunctionType, SimpleNamespace

import pytest

from onboarding.registry import ConnectionRegistry
from ontology.subscription_connection import (
    CredentialReference,
    SubscriptionConnection,
    SyncState,
)
from ontology_discovery import cli
from ontology_discovery.command_intake import (
    CommandIntakeService,
    CoordinatorCommandConsumer,
    scope_receipt,
)
from ontology_discovery.dispatch_store import PublisherDispatchStore
from ontology_discovery.runtime import (
    CoordinatorIntakeAdapter,
    EligibleConnectionScheduler,
    ProductionConnectionProcessor,
    ProductionRuntimeConfig,
    _processing_failure_diagnostic,
    _source_generation,
    project_application_dependency_evidence,
    validate_capability_roots,
)
from ontology_discovery.store import OntologyRunStore, RunDeadlineExceeded, RunLeaseLost
from storage.onelake_documents import OneLakeDocumentStore
from tests.ontology_inventory_fixtures import (
    empty_inventory_proof,
    typed_inventory_outcomes,
)

NOW = datetime(2026, 9, 7, 6, 30, tzinfo=UTC)


EXPECTED_CAPABILITY_MATRIX = {
    "api": {
        "connection": {"read"},
        "command": {"create", "read", "status"},
        "state": {"read"},
        "dispatch": set(),
        "publication": {"read"},
    },
    "coordinator": {
        "connection": {"read"},
        "command": {"claim_manual", "claim_maintenance", "status"},
        "state": {"read", "write"},
        "dispatch": {"create_publish", "read_publish"},
        "publication": set(),
    },
    "publisher": {
        "connection": {"read"},
        "command": {"claim_rollback", "status"},
        "state": set(),
        "dispatch": {
            "claim_publish",
            "claim_rollback",
            "status",
            "create_rollback",
        },
        "publication": {"read", "write", "stage", "pointer"},
    },
}


def _connection(connection_id: str, *, active: bool = True) -> SubscriptionConnection:
    return SubscriptionConnection(
        connection_id=connection_id,
        name=connection_id,
        tenant_id="tenant-a",
        subscription_id=f"subscription-{connection_id}",
        is_active=active,
        metadata={"environment": "production"},
    )


def _registry(root, *connection_ids: str) -> ConnectionRegistry:
    registry = ConnectionRegistry(str(root))
    for connection_id in connection_ids:
        registry.add(_connection(connection_id))
    return registry


def _fixture_source(tmp_path):
    source_home = str(tmp_path / "source")
    registry = ConnectionRegistry(source_home)
    if not registry.list():
        registry.add(
            SubscriptionConnection(
                connection_id="ontology-fixture-source",
                name="Synthetic fixture source",
                tenant_id="tenant-a",
                subscription_id="subscription-a",
                credential=CredentialReference(
                    credential_id="fixture-source-credential",
                    kind="managed_identity",
                    client_id="fixture-owner",
                    tenant_id="tenant-a",
                ),
                metadata={
                    "business": {"environment": "development"},
                    "ontology_discovery_enabled": True,
                },
            )
        )
    return source_home


def test_source_generation_advances_after_successful_inventory_with_same_query_version():
    connection = replace(
        _connection("connection-a"),
        sync_state=SyncState(
            status="succeeded",
            source_version="1.0.0",
            last_successful_sync_at=NOW.isoformat(),
        ),
    )
    refreshed = replace(
        connection,
        sync_state=replace(
            connection.sync_state,
            last_successful_sync_at=(NOW + timedelta(minutes=1)).isoformat(),
        ),
    )

    assert _source_generation(connection) == _source_generation(connection)
    assert _source_generation(refreshed) != _source_generation(connection)
    assert _source_generation(replace(connection, connection_id="connection-b")) != (
        _source_generation(connection)
    )


@pytest.mark.parametrize("status", ["pending", "running", "failed"])
def test_source_generation_keeps_last_success_during_unsuccessful_refresh(status):
    connection = replace(
        _connection("connection-a"),
        sync_state=SyncState(
            status="succeeded",
            source_version="1.0.0",
            last_successful_sync_at=NOW.isoformat(),
        ),
    )
    refreshing = replace(
        connection,
        sync_state=replace(
            connection.sync_state,
            status=status,
            source_version="2.0.0",
            run_id="new-unsuccessful-inventory-run",
            last_synced_at=(NOW + timedelta(minutes=1)).isoformat(),
            last_failed_at=(NOW + timedelta(minutes=1)).isoformat(),
            attempts=2,
            progress_pct=50,
        ),
    )

    assert _source_generation(refreshing) == _source_generation(connection)


def test_source_generation_ignores_metadata_edits_for_successful_inventory():
    connection = replace(
        _connection("connection-a"),
        sync_state=SyncState(
            status="succeeded",
            source_version="1.0.0",
            last_successful_sync_at=NOW.isoformat(),
        ),
    )
    changed = replace(
        connection, metadata={**connection.metadata, "owner": "new-owner"}
    )

    assert _source_generation(changed) == _source_generation(connection)


def test_source_generation_preserves_legacy_inputs_without_successful_snapshot():
    connection = _connection("connection-a")
    legacy = replace(
        connection, sync_state=SyncState(source_version="legacy-generation")
    )

    assert _source_generation(legacy) == "legacy-generation"
    assert _source_generation(connection).startswith("source-")
    assert _source_generation(connection) == _source_generation(connection)


def test_processing_failure_diagnostic_retains_only_closed_provider_fields():
    failure = RuntimeError("secret token and raw provider body must not be logged")
    failure.status_code = 403
    failure.error = SimpleNamespace(
        code="Forbidden", innererror={"code": "ForbiddenByRbac", "message": "secret"}
    )

    assert _processing_failure_diagnostic(failure) == {
        "stage": "processing",
        "http_status": 403,
        "provider_code": "ForbiddenByRbac",
        "exception_module": "builtins",
        "source_module": "unknown",
    }
    failure.status_code = "secret"
    failure.error = SimpleNamespace(code="secret", innererror=None)
    assert _processing_failure_diagnostic(failure) == {
        "stage": "processing",
        "http_status": None,
        "provider_code": "other",
        "exception_module": "builtins",
        "source_module": "unknown",
    }


@pytest.mark.parametrize(
    ("module", "stage"),
    [
        ("onboarding.credentials", "credential_resolution"),
        ("storage.onelake_documents", "state_storage"),
        ("ontology_discovery.curator", "curation"),
        ("intelligence.inventory.pipeline", "inventory_refresh"),
    ],
)
def test_processing_failure_stage_is_closed_and_traceback_bound(module, stage):
    def raise_failure():
        raise RuntimeError("PRIVATE_PROVIDER_MESSAGE")

    throw = FunctionType(raise_failure.__code__, {"__name__": module})
    try:
        throw()
    except RuntimeError as error:
        diagnostic = _processing_failure_diagnostic(error)
    assert diagnostic["stage"] == stage
    assert diagnostic["source_module"] == module
    assert "PRIVATE_PROVIDER_MESSAGE" not in str(diagnostic)


@pytest.mark.parametrize(
    ("module", "stage"),
    [
        ("ontology_discovery.store", "coordinator_read"),
        ("ontology_discovery.dispatch_store", "dispatch_read"),
        ("intelligence.inventory.pipeline", "inventory_read"),
    ],
)
def test_storage_failure_diagnostic_binds_component_and_operation(module, stage):
    def _read_locked():
        raise RuntimeError("PRIVATE_DOCUMENT_PATH")

    read = FunctionType(
        _read_locked.__code__, {"__name__": "storage.onelake_documents"}
    )

    def outer(read):
        read()

    call = FunctionType(outer.__code__, {"__name__": module})
    try:
        call(read)
    except RuntimeError as error:
        diagnostic = _processing_failure_diagnostic(error)
    assert diagnostic["stage"] == stage
    assert "PRIVATE_DOCUMENT_PATH" not in str(diagnostic)


def test_storage_provider_code_is_allowlisted_without_raw_details():
    error = RuntimeError("PRIVATE_DOCUMENT_PATH")
    error.error_code = "AuthorizationPermissionMismatch"
    assert _processing_failure_diagnostic(error)["provider_code"] == "AuthorizationPermissionMismatch"
    error.error_code = "CapacityNotActive"
    assert _processing_failure_diagnostic(error)["provider_code"] == "CapacityNotActive"
    error.error_code = "PRIVATE_PROVIDER_CODE"
    assert _processing_failure_diagnostic(error)["provider_code"] == "other"


@pytest.mark.parametrize(
    ("valid_identity", "valid_target", "valid_token"),
    [(True, True, True), (False, True, True), (True, False, True), (True, True, False)],
)
def test_storage_authority_diagnostic_exposes_only_comparisons(
    monkeypatch, caplog, valid_identity, valid_target, valid_token
):
    import base64

    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/item/Files/private"
    monkeypatch.setenv("AIOPS_ONTOLOGY_DISPATCH_HOME", root)
    monkeypatch.setenv("AZURE_CLIENT_ID", "expected-client")
    claims = {
        "appid": "expected-client" if valid_identity else "PRIVATE_OTHER_CLIENT",
        "aud": "https://storage.azure.com/",
        "oid": "PRIVATE_OBJECT_ID",
    }
    encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    token = f"PRIVATE_HEADER.{encoded if valid_token else 'not-json'}.PRIVATE_SIGNATURE"
    error = RuntimeError("PRIVATE_ERROR")
    error.response = SimpleNamespace(
        request=SimpleNamespace(
            url=(
                "https://onelake.blob.fabric.microsoft.com/workspace/item/Files/private/ledger.json"
                if valid_target else "https://PRIVATE_HOST/PRIVATE_PATH"
            ),
            headers={"Authorization": f"Bearer {token}"},
        )
    )

    def _read_locked(self, name, error):
        raise error

    read = FunctionType(
        _read_locked.__code__, {"__name__": "storage.onelake_documents"}
    )

    def outer(read, error, root):
        read(SimpleNamespace(root=root), "ledger.json", error)

    call = FunctionType(
        outer.__code__,
        {"__name__": "ontology_discovery.dispatch_store", "SimpleNamespace": SimpleNamespace},
    )
    with pytest.raises(RuntimeError) as raised:
        call(read, error, root)
    diagnostic = _processing_failure_diagnostic(raised.value)
    assert diagnostic["stage"] == "dispatch_read"
    assert f"client_match={valid_identity and valid_token}" in caplog.text
    assert f"root_match=True target_match={valid_target}" in caplog.text
    assert f"storage_audience={valid_token} token_present={valid_token}" in caplog.text
    assert "PRIVATE" not in caplog.text
    assert token not in caplog.text
    assert root not in caplog.text


def test_successful_inventory_refresh_does_not_reuse_exhausted_run(tmp_path, caplog):
    registry = ConnectionRegistry(str(tmp_path / "connections"))
    connection = replace(
        _connection("connection-a"),
        sync_state=SyncState(
            status="succeeded",
            source_version="1.0.0",
            last_successful_sync_at=NOW.isoformat(),
        ),
    )
    registry.add(connection)
    store = OntologyRunStore(tmp_path / "state" / "runs.json", max_attempts=1)

    async def fail(_connection, _run):
        failure = RuntimeError("PRIVATE_PROVIDER_MESSAGE")
        failure.status_code = 403
        failure.error = SimpleNamespace(code="Forbidden", innererror=None)
        raise failure

    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=fail,
        source_generation=_source_generation,
        owner="worker-before-repair",
        now=lambda: NOW,
    )
    assert asyncio.run(scheduler.run_once(limit=1))["failed"] == 1
    assert "http_status=403 provider_code=Forbidden" in caplog.text
    assert "PRIVATE_PROVIDER_MESSAGE" not in caplog.text
    exhausted = store.list_runs()[0]
    assert exhausted["status"] == "failed"

    refreshed = replace(
        connection,
        sync_state=replace(
            connection.sync_state,
            last_successful_sync_at=(NOW + timedelta(minutes=1)).isoformat(),
        ),
    )
    _, revision = registry.get_with_revision(connection.connection_id)
    registry.save(refreshed, expected_revision=revision)
    processed = []

    async def process(current, run):
        processed.append((current.connection_id, run["source_generation_id"]))
        return {"status": "succeeded", "dispatch_id": "dispatch-refreshed"}

    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=process,
        source_generation=_source_generation,
        owner="worker-after-repair",
        now=lambda: NOW + timedelta(minutes=2),
    )

    assert asyncio.run(scheduler.run_once(limit=1))["processed"] == 1
    assert processed == [(connection.connection_id, _source_generation(refreshed))]
    assert len(store.list_runs()) == 2
    assert store.get(exhausted["run_id"]) == exhausted


@pytest.mark.parametrize("prior_status", ["queued", "running", "retrying"])
def test_scheduler_expires_overdue_run_without_processing(tmp_path, prior_status):
    registry = _registry(tmp_path / "connections", "connection-a")
    store = OntologyRunStore(tmp_path / "state" / "runs.json")
    run, _ = store.get_or_create_run(
        connection_id="connection-a",
        source_generation_id="source-a",
        trigger="scheduled",
        requested_by="previous-worker",
        now=NOW,
    )
    if prior_status != "queued":
        run = store.claim(
            run["run_id"],
            expected_revision=run["revision"],
            owner="previous-worker",
            lease_seconds=60,
            now=NOW,
        )
    if prior_status == "retrying":
        run = store.fail(
            run["run_id"],
            expected_revision=run["revision"],
            owner="previous-worker",
            fencing_token=run["fencing_token"],
            failure_class="connection_processing_failed",
            message="retryable",
            now=NOW,
        )
    expired_at = datetime.fromisoformat(run["deadline_at"])

    async def process(_connection, _run):
        pytest.fail("Expired runs must not refresh or rebind source evidence")

    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=process,
        source_generation=lambda _connection: "source-a",
        owner="current-worker",
        now=lambda: expired_at,
    )

    result = asyncio.run(scheduler.run_once())

    assert result["failed"] == 1
    assert result["processed"] == 0
    assert result["epoch_drained"] is True
    expired = store.get(run["run_id"])
    assert expired["status"] == "failed"
    assert expired["failure_class"] == "deadline_exceeded"
    assert expired["attempt_count"] == run["attempt_count"]
    assert expired["checkpoint"] == run["checkpoint"]
    member = store.active_or_latest_epoch()["members"]["connection-a"]
    assert member["outcome"] == "exhausted_failure"
    assert member["reason_code"] == "run_deadline_exceeded"


def test_scheduler_backoff_starts_after_failure_and_preserves_attempt_delay(tmp_path):
    clock = [NOW]
    registry = _registry(tmp_path / "connections", "connection-a")
    store = OntologyRunStore(tmp_path / "state" / "runs.json")
    attempts = []

    async def process(_connection, _run):
        attempts.append(clock[0])
        if len(attempts) == 1:
            clock[0] += timedelta(seconds=10)
        raise RuntimeError("offline simulated provider failure")

    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=process,
        source_generation=lambda _connection: "source-a",
        owner="worker",
        now=lambda: clock[0],
    )
    assert asyncio.run(scheduler.run_once())["retrying"] == 1
    run = store.list_runs()[0]
    assert run["next_attempt_at"] == (NOW + timedelta(seconds=15)).isoformat()
    assert store.active_or_latest_epoch()["members"]["connection-a"]["next_attempt_at"] == (
        NOW + timedelta(seconds=15)
    ).isoformat()
    clock[0] = NOW + timedelta(seconds=14)
    assert asyncio.run(scheduler.run_once())["selected"] == 0
    clock[0] = NOW + timedelta(seconds=15)
    assert asyncio.run(scheduler.run_once())["retrying"] == 1
    assert store.list_runs()[0]["next_attempt_at"] == (
        NOW + timedelta(seconds=25)
    ).isoformat()
    assert store.active_or_latest_epoch()["members"]["connection-a"]["next_attempt_at"] == (
        NOW + timedelta(seconds=25)
    ).isoformat()


@pytest.mark.parametrize(
    ("failure_after", "expected_count", "expected_status"),
    [(30, "failed", "failed"), (61, "lease_lost", "running")],
)
def test_scheduler_handles_deadline_or_lease_loss_during_failed_processing(
    tmp_path, failure_after, expected_count, expected_status
):
    clock = [NOW]
    registry = _registry(tmp_path / "connections", "connection-a")
    store = OntologyRunStore(
        tmp_path / "state" / "runs.json", default_deadline_seconds=30
        if failure_after == 30 else 120
    )

    async def process(_connection, _run):
        clock[0] += timedelta(seconds=failure_after)
        raise RuntimeError("offline simulated provider failure")

    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=process,
        source_generation=lambda _connection: "source-a",
        owner="worker",
        now=lambda: clock[0],
    )
    assert asyncio.run(scheduler.run_once())[expected_count] == 1
    run = store.list_runs()[0]
    assert run["status"] == expected_status
    if expected_count == "failed":
        assert run["failure_class"] == "deadline_exceeded"
        assert store.active_or_latest_epoch()["members"]["connection-a"][
            "reason_code"
        ] == "run_deadline_exceeded"


@pytest.mark.parametrize(
    ("elapsed", "deadline", "outcome", "status"),
    [(30, 30, "failed", "failed"), (61, 120, "lease_lost", "running")],
)
def test_scheduler_cannot_complete_after_deadline_or_lease_expiry(
    tmp_path, elapsed, deadline, outcome, status
):
    clock = [NOW]
    registry = _registry(tmp_path / "connections", "connection-a")
    store = OntologyRunStore(
        tmp_path / "state" / "runs.json", default_deadline_seconds=deadline
    )

    async def process(_connection, _run):
        clock[0] += timedelta(seconds=elapsed)
        return {"status": "dispatch_created", "dispatch_id": "dispatch"}

    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=process,
        source_generation=lambda _connection: "source-a",
        owner="worker",
        now=lambda: clock[0],
    )
    counts = asyncio.run(scheduler.run_once())
    assert counts[outcome] == 1
    assert counts["processed"] == 0
    assert store.list_runs()[0]["status"] == status


def test_scheduler_records_actual_completion_time_and_preserves_checkpoint(tmp_path):
    clock = [NOW]
    registry = _registry(tmp_path / "connections", "connection-a")
    store = OntologyRunStore(tmp_path / "state" / "runs.json")

    async def process(_connection, run):
        store.bind_source_snapshot(
            run["run_id"],
            expected_revision=run["revision"],
            owner="worker",
            fencing_token=run["fencing_token"],
            inputs={"generation": "source-snapshot"},
            now=clock[0],
        )
        clock[0] += timedelta(seconds=10)
        return {"status": "dispatch_created", "dispatch_id": "dispatch"}

    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=process,
        source_generation=lambda _connection: "source-a",
        owner="worker",
        now=lambda: clock[0],
    )
    assert asyncio.run(scheduler.run_once())["processed"] == 1
    run = store.list_runs()[0]
    assert run["updated_at"] == clock[0].isoformat()
    assert run["checkpoint"]["payload"]["dispatch_id"] == "dispatch"
    assert store.get_source_snapshot(run["run_id"]) == {"generation": "source-snapshot"}


def test_scheduler_does_not_process_if_claim_lock_wait_exceeds_deadline(
    tmp_path, monkeypatch
):
    clock = [NOW]
    store = OntologyRunStore(
        tmp_path / "state" / "runs.json", default_deadline_seconds=30
    )
    original_claim = store.claim
    original_lock = store._claim_lock
    processed = []

    @contextmanager
    def delayed_lock():
        with original_lock():
            clock[0] = NOW + timedelta(seconds=31)
            yield

    def claim_with_delay(*args, **kwargs):
        with monkeypatch.context() as context:
            context.setattr(store, "_claim_lock", delayed_lock)
            return original_claim(*args, **kwargs)

    async def process(_connection, _run):
        processed.append(True)
        return {"status": "dispatch_created", "dispatch_id": "dispatch"}

    monkeypatch.setattr(store, "claim", claim_with_delay)
    scheduler = EligibleConnectionScheduler(
        registry=_registry(tmp_path / "connections", "connection-a"),
        run_store=store,
        processor=process,
        source_generation=lambda _connection: "source-a",
        owner="worker",
        now=lambda: clock[0],
    )
    counts = asyncio.run(scheduler.run_once())

    assert processed == []
    assert counts["failed"] == 1
    run = store.list_runs()[0]
    assert run["status"] == "failed"
    assert run["failure_class"] == "deadline_exceeded"
    assert run["attempt_count"] == 0


@pytest.mark.parametrize("processing_fails", [False, True])
@pytest.mark.parametrize(
    ("delay", "deadline", "outcome", "status"),
    [(30, 30, "failed", "failed"), (61, 120, "lease_lost", "running")],
)
def test_scheduler_rechecks_fence_after_store_lock_wait(
    tmp_path, monkeypatch, processing_fails, delay, deadline, outcome, status
):
    clock = [NOW]
    store = OntologyRunStore(
        tmp_path / "state" / "runs.json", default_deadline_seconds=deadline
    )
    original_lock = store._claim_lock

    @contextmanager
    def delayed_lock():
        with original_lock():
            clock[0] = NOW + timedelta(seconds=delay)
            yield

    async def process(_connection, _run):
        monkeypatch.setattr(store, "_claim_lock", delayed_lock)
        if processing_fails:
            raise RuntimeError("offline simulated provider failure")
        return {"status": "dispatch_created", "dispatch_id": "dispatch"}

    scheduler = EligibleConnectionScheduler(
        registry=_registry(tmp_path / "connections", "connection-a"),
        run_store=store,
        processor=process,
        source_generation=lambda _connection: "source-a",
        owner="worker",
        now=lambda: clock[0],
    )
    counts = asyncio.run(scheduler.run_once())
    assert counts[outcome] == 1
    assert counts["processed"] == 0
    assert store.list_runs()[0]["status"] == status


def test_capability_roots_are_explicit_distinct_and_dispatch_only(tmp_path):
    roots = {
        "connection_home": str(tmp_path / "connections"),
        "command_home": str(tmp_path / "commands"),
        "state_home": str(tmp_path / "state"),
        "dispatch_home": str(tmp_path / "dispatch"),
    }

    assert validate_capability_roots(**roots) == roots
    with pytest.raises(ValueError, match="distinct"):
        validate_capability_roots(**{**roots, "dispatch_home": roots["state_home"]})

    signature = inspect.signature(PublisherDispatchStore)
    assert set(signature.parameters) == {"dispatch_root"}
    with pytest.raises(TypeError):
        PublisherDispatchStore(state_root=roots["state_home"])  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "alias", ["dot-segment", "symlink", "onelake-scheme", "percent-encoded"]
)
def test_coordinator_rejects_equivalent_capability_roots(tmp_path, alias):
    state = str(tmp_path / "state")
    if alias == "dot-segment":
        dispatch = state + "/../state"
    elif alias == "symlink":
        (tmp_path / "state").mkdir()
        (tmp_path / "state-link").symlink_to(tmp_path / "state")
        dispatch = str(tmp_path / "state-link")
    else:
        state = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/state"
        dispatch = (
            state.replace("/state", "/st%61te/dispatch")
            if alias == "percent-encoded"
            else state.replace("abfss://", "abfs://", 1)
        )

    with pytest.raises(ValueError, match="pairwise distinct"):
        validate_capability_roots(
            connection_home=str(tmp_path / "connections"),
            command_home=str(tmp_path / "commands"),
            state_home=state,
            dispatch_home=dispatch,
        )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("remote", [False, True])
def test_coordinator_rejects_nested_capability_roots(tmp_path, reverse, remote):
    root = (
        "abfss://workspace@onelake.dfs.fabric.microsoft.com/lake/Files/state"
        if remote
        else str(tmp_path / "state")
    )
    state, dispatch = (root, root + "/dispatch")
    if reverse:
        state, dispatch = dispatch, state
    with pytest.raises(ValueError, match="pairwise distinct"):
        validate_capability_roots(
            connection_home=str(tmp_path / "connections"),
            command_home=str(tmp_path / "commands"),
            state_home=state,
            dispatch_home=dispatch,
        )


def _snapshot_run(tmp_path):
    store = OntologyRunStore(tmp_path / "runs.json")
    queued, _ = store.get_or_create_run(
        connection_id="connection-a", source_generation_id="source-a",
        trigger="scheduled", requested_by="worker", now=NOW,
    )
    run = store.claim(
        queued["run_id"], expected_revision=queued["revision"],
        owner="worker", lease_seconds=600, now=NOW,
    )
    return store, run


@pytest.mark.parametrize("delay_during", ["lock", "snapshot_write"])
@pytest.mark.parametrize(
    ("delay", "deadline", "error"),
    [(30, 30, RunDeadlineExceeded), (61, 120, RunLeaseLost)],
)
def test_source_snapshot_rechecks_fence_after_blocking_operations(
    tmp_path, monkeypatch, delay_during, delay, deadline, error
):
    clock = [NOW]
    store = OntologyRunStore(tmp_path / "runs.json", default_deadline_seconds=deadline)
    queued, _ = store.get_or_create_run(
        connection_id="connection-a", source_generation_id="source-a",
        trigger="scheduled", requested_by="worker", now=NOW,
    )
    run = store.claim(
        queued["run_id"], expected_revision=queued["revision"],
        owner="worker", lease_seconds=60, now=NOW,
    )
    original_lock = store._claim_lock
    original_create = OneLakeDocumentStore.create_only
    original_bind = store.bind_source_snapshot

    @contextmanager
    def delayed_lock():
        with original_lock():
            clock[0] = NOW + timedelta(seconds=delay)
            yield

    def delayed_create(documents, name, payload):
        created = original_create(documents, name, payload)
        if name.startswith("ontology/source-snapshots/"):
            clock[0] = NOW + timedelta(seconds=delay)
        return created

    def bind_with_delay(*args, **kwargs):
        if delay_during == "lock":
            monkeypatch.setattr(store, "_claim_lock", delayed_lock)
        else:
            monkeypatch.setattr(OneLakeDocumentStore, "create_only", delayed_create)
        return original_bind(*args, **kwargs)

    monkeypatch.setattr(store, "bind_source_snapshot", bind_with_delay)
    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion",
        lambda *_args, **_kwargs: SimpleNamespace(run=lambda: {"runId": "inventory-1"}),
    )
    monkeypatch.setattr(
        ProductionConnectionProcessor, "_source_inputs",
        lambda *_args: {"generation": "inventory-1"},
    )
    processor = ProductionConnectionProcessor(
        store=store,
        dispatch=PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator(),
        connector_config=object(), curator=SimpleNamespace(), resolver=object(),
        now=lambda: clock[0],
    )
    with pytest.raises(error):
        asyncio.run(processor._source_snapshot(_connection("connection-a"), run))
    assert store.get_source_snapshot(run["run_id"]) is None


def test_source_snapshot_uses_real_graph_ingestion_not_compatibility_inventory(
    tmp_path, monkeypatch,
):
    from pathlib import Path

    from onboarding.config import ConnectorConfig
    from onboarding.runtime import build_connection_ingestion

    payload = json.loads(
        (Path(__file__).parent / "fixtures/mock_arg_responses.json").read_text()
    )
    calls = []

    class Source:
        def fetch(self, specs, subscription_ids):
            calls.append(tuple(subscription_ids))
            return typed_inventory_outcomes(
                specs, connection_id="connection-a", subscription_id="sub-1",
                now=NOW, rows_by_query=payload,
            )

    monkeypatch.setattr("onboarding.runtime.build_connection_arg_client", lambda *_: object())
    monkeypatch.setattr("onboarding.runtime.build_connection_logs_client", lambda *_: None)
    monkeypatch.setattr("onboarding.runtime.AzureResourceGraphSource", lambda **_: Source())

    def clocked_ingestion(*args, **kwargs):
        assert kwargs["retirement_safe_partitioning"] is True
        pipeline = build_connection_ingestion(*args, **kwargs)
        pipeline.clock = lambda: NOW
        return pipeline

    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion", clocked_ingestion
    )
    config = ConnectorConfig(
        output_dir=tmp_path / "inventory", cost_management_enabled=False,
    )
    connection = replace(
        _connection("connection-a"), tenant_id="tenant-1", subscription_id="sub-1"
    )
    store, run = _snapshot_run(tmp_path)
    processor = ProductionConnectionProcessor(
        store=store,
        dispatch=PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator(),
        connector_config=config, curator=SimpleNamespace(), resolver=object(),
        now=lambda: NOW,
    )
    # Keep both the production factory and mapper real: compatibility inventory
    # has a valid manifest, but none of the graph files required by this reader.
    assert inspect.getmodule(build_connection_ingestion).__name__ == "onboarding.runtime"
    snapshot, _ = asyncio.run(processor._source_snapshot(connection, run))
    assert calls == [("sub-1",)]
    assert all(
        len(snapshot["datasets"][name]) > 0
        for name in ("bronze_resources", "ontology_entities", "ontology_relationships")
    )
    assert set(snapshot["source_datasets"]) == {
        "entities/CostActual",
        "situations/source_status",
        "exposure/source_partition_rows",
    }
    assert "entities/Resource" in snapshot["manifest"]["datasets"]
    assert store.get_source_snapshot(run["run_id"])["datasets"] == snapshot["datasets"]


def test_source_snapshot_restarts_without_refresh_or_mutable_current(tmp_path, monkeypatch):
    store, run = _snapshot_run(tmp_path)
    calls = []

    class Pipeline:
        store = SimpleNamespace(
            is_remote=False,
            generation_path=lambda generation: calls.append(generation) or "immutable-generation",
        )

        def run(self):
            calls.append("refresh")
            return {"runId": "inventory-1"}

    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion",
        lambda *_args, **_kwargs: Pipeline(),
    )
    def inputs(_self, _connection, pipeline, manifest):
        pipeline.store.generation_path(manifest["runId"])
        return {
            "manifest": manifest,
            "datasets": {"ontology_entities": [{"resource_id": "original"}]},
        }

    monkeypatch.setattr(ProductionConnectionProcessor, "_source_inputs", inputs)

    def processor(run_store):
        return ProductionConnectionProcessor(
            store=run_store,
            dispatch=PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator(),
            connector_config=object(), curator=SimpleNamespace(), resolver=object(),
            monitor_dependency_reader=lambda _connection: [{"Id": "original"}],
            now=lambda: NOW,
        )

    snapshot, bound = asyncio.run(processor(store)._source_snapshot(_connection("connection-a"), run))
    snapshot["datasets"]["ontology_entities"][0]["resource_id"] = "mutated"
    restarted = OntologyRunStore(tmp_path / "runs.json")
    durable = restarted.get_source_snapshot(run["run_id"])
    assert durable["datasets"]["ontology_entities"][0]["resource_id"] == "original"
    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion",
        lambda *_args, **_kwargs: pytest.fail("Retry must not refresh source inputs"),
    )
    failed = restarted.fail(
        run["run_id"], expected_revision=bound["revision"],
        owner="worker", fencing_token=bound["fencing_token"],
        failure_class="provider", message="retryable", now=NOW,
    )
    retry = restarted.claim(
        run["run_id"], expected_revision=failed["revision"],
        owner="worker-2", lease_seconds=600, now=NOW + timedelta(seconds=10),
    )
    retained, same_run = asyncio.run(
        processor(restarted)._source_snapshot(_connection("connection-a"), retry)
    )
    assert retained == durable
    assert same_run == retry
    assert calls == ["refresh", "inventory-1"]


def test_source_snapshot_renews_lease_during_ingestion_and_mapping(tmp_path, monkeypatch):
    store = OntologyRunStore(tmp_path / "runs.json")
    queued, _ = store.get_or_create_run(
        connection_id="connection-a", source_generation_id="source-a",
        trigger="scheduled", requested_by="worker", now=NOW,
    )
    run = store.claim(
        queued["run_id"], expected_revision=queued["revision"],
        owner="worker", lease_seconds=60, now=NOW,
    )
    clock = NOW
    mapping_started = threading.Event()
    release_mapping = threading.Event()
    real_sleep = asyncio.sleep

    class Pipeline:
        store = SimpleNamespace(is_remote=False, generation_path=lambda _: "generation")

        def run(self):
            return {"runId": "inventory-1"}

    def inputs(*_args, **_kwargs):
        mapping_started.set()
        assert release_mapping.wait(5)
        return {"ontology_entities": [{"resource_id": "original"}]}

    async def advance_clock(_seconds):
        nonlocal clock
        await real_sleep(0.005)
        if mapping_started.is_set():
            clock = min(clock + timedelta(seconds=20), NOW + timedelta(seconds=80))
            if clock == NOW + timedelta(seconds=80):
                release_mapping.set()

    monkeypatch.setattr("ontology_discovery.runtime.asyncio.sleep", advance_clock)
    monkeypatch.setattr("ontology_discovery.runtime.build_connection_ingestion", lambda *_, **_kwargs: Pipeline())
    monkeypatch.setattr(ProductionConnectionProcessor, "_source_inputs", inputs)
    processor = ProductionConnectionProcessor(
        store=store, dispatch=PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator(),
        connector_config=object(), curator=SimpleNamespace(), resolver=object(),
        now=lambda: clock,
    )
    snapshot, bound = asyncio.run(processor._source_snapshot(_connection("connection-a"), run))
    assert clock > datetime.fromisoformat(run["lease_expires_at"])
    assert bound["fencing_token"] == run["fencing_token"]
    assert bound["attempt_count"] == 1
    assert bound["revision"] > run["revision"] + 1
    assert datetime.fromisoformat(bound["lease_expires_at"]) > clock
    assert store.get_source_snapshot(run["run_id"]) == snapshot


def test_source_snapshot_heartbeat_cannot_revive_expired_lease(tmp_path, monkeypatch):
    from ontology_discovery.store import RunLeaseLost

    store, run = _snapshot_run(tmp_path)
    finished = threading.Event()
    real_sleep = asyncio.sleep

    class Pipeline:
        store = SimpleNamespace(is_remote=False, generation_path=lambda _: "generation")

        def run(self):
            assert finished.wait(5)
            return {"runId": "inventory-1"}

    async def expire_clock(_seconds):
        finished.set()
        await real_sleep(0)

    monkeypatch.setattr("ontology_discovery.runtime.asyncio.sleep", expire_clock)
    monkeypatch.setattr("ontology_discovery.runtime.build_connection_ingestion", lambda *_, **_kwargs: Pipeline())
    monkeypatch.setattr(ProductionConnectionProcessor, "_source_inputs", lambda *_args: {})
    processor = ProductionConnectionProcessor(
        store=store, dispatch=PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator(),
        connector_config=object(), curator=SimpleNamespace(), resolver=object(),
        now=lambda: NOW + timedelta(seconds=601),
    )
    with pytest.raises(RunLeaseLost):
        asyncio.run(processor._source_snapshot(_connection("connection-a"), run))
    assert store.get_source_snapshot(run["run_id"]) is None


@pytest.mark.parametrize("repeat_cancel", [False, True])
def test_source_snapshot_cancellation_drains_ingestion_without_binding(
    tmp_path, monkeypatch, repeat_cancel,
):
    store, run = _snapshot_run(tmp_path)
    started = threading.Event()
    finish = threading.Event()

    class Pipeline:
        store = SimpleNamespace(is_remote=False, generation_path=lambda _: "generation")

        def run(self):
            started.set()
            assert finish.wait(5)
            return {"runId": "inventory-1"}

    monkeypatch.setattr("ontology_discovery.runtime.build_connection_ingestion", lambda *_, **_kwargs: Pipeline())
    monkeypatch.setattr("ontology_discovery.runtime.InventoryDatasetMapper.load", lambda *_args, **_kwargs: {})
    processor = ProductionConnectionProcessor(
        store=store, dispatch=PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator(),
        connector_config=object(), curator=SimpleNamespace(), resolver=object(),
        now=lambda: NOW,
    )

    async def cancel():
        task = asyncio.create_task(processor._source_snapshot(_connection("connection-a"), run))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        if repeat_cancel:
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert store.get_source_snapshot(run["run_id"]) is None


def test_source_snapshot_rejects_rebinding_and_corruption(tmp_path):
    store, run = _snapshot_run(tmp_path)
    bound = store.bind_source_snapshot(
        run["run_id"], expected_revision=run["revision"], owner="worker",
        fencing_token=run["fencing_token"], inputs={"original": True}, now=NOW,
    )
    with pytest.raises(ValueError, match="already_bound"):
        store.bind_source_snapshot(
            run["run_id"], expected_revision=bound["revision"], owner="worker",
            fencing_token=run["fencing_token"], inputs={"original": False}, now=NOW,
        )
    digest = bound["checkpoint"]["payload"]["source_snapshot_digest"]
    path = tmp_path / "ontology/source-snapshots" / f"{digest}.json"
    original = json.loads(path.read_text())
    original["inputs"] = {"original": False}
    path.write_text(json.dumps(original))
    with pytest.raises(ValueError, match="binding_invalid"):
        store.get_source_snapshot(run["run_id"])


def test_source_snapshot_stale_worker_cannot_persist_inputs(tmp_path):
    from ontology_discovery.store import RunLeaseLost

    store, run = _snapshot_run(tmp_path)
    with pytest.raises(RunLeaseLost):
        store.bind_source_snapshot(
            run["run_id"], expected_revision=run["revision"], owner="stale-worker",
            fencing_token=run["fencing_token"], inputs={"original": True}, now=NOW,
        )
    assert not (tmp_path / "ontology/source-snapshots").exists()
    assert store.get_source_snapshot(run["run_id"]) is None


@pytest.mark.parametrize("explicit_documents", [False, True])
def test_source_snapshot_uses_configured_document_root_and_rejects_missing_inputs(
    tmp_path, explicit_documents,
):
    root = tmp_path / "documents" if explicit_documents else tmp_path
    store = OntologyRunStore(
        tmp_path / "runs.json",
        document_store=OneLakeDocumentStore(root) if explicit_documents else None,
    )
    run, _ = store.get_or_create_run(
        connection_id="connection-a", source_generation_id="source-a",
        trigger="scheduled", requested_by="worker", now=NOW,
    )
    run = store.claim(
        run["run_id"], expected_revision=run["revision"],
        owner="worker", lease_seconds=600, now=NOW,
    )
    bound = store.bind_source_snapshot(
        run["run_id"], expected_revision=run["revision"], owner="worker",
        fencing_token=run["fencing_token"], inputs={"original": True}, now=NOW,
    )
    digest = bound["checkpoint"]["payload"]["source_snapshot_digest"]
    path = root / "ontology/source-snapshots" / f"{digest}.json"
    assert path.is_file()
    assert store.get_source_snapshot(run["run_id"]) == {"original": True}
    path.unlink()
    with pytest.raises(ValueError, match="binding_invalid"):
        store.get_source_snapshot(run["run_id"])


def test_source_snapshot_rejects_cross_run_pointer_and_stale_revision(tmp_path):
    from ontology_discovery.store import RunClaimConflict

    store, run = _snapshot_run(tmp_path)
    with pytest.raises(RunClaimConflict, match="revision_conflict"):
        store.bind_source_snapshot(
            run["run_id"], expected_revision=run["revision"] - 1, owner="worker",
            fencing_token=run["fencing_token"], inputs={"original": True}, now=NOW,
        )
    assert not (tmp_path / "ontology/source-snapshots").exists()
    bound = store.bind_source_snapshot(
        run["run_id"], expected_revision=run["revision"], owner="worker",
        fencing_token=run["fencing_token"], inputs={"original": True}, now=NOW,
    )
    other, _ = store.get_or_create_run(
        connection_id="connection-b", source_generation_id="source-b",
        trigger="scheduled", requested_by="worker", now=NOW,
    )
    other = store.claim(
        other["run_id"], expected_revision=other["revision"],
        owner="worker", lease_seconds=600, now=NOW,
    )
    store.checkpoint(
        other["run_id"], expected_revision=other["revision"], owner="worker",
        fencing_token=other["fencing_token"], name="source_snapshot_captured",
        payload=bound["checkpoint"]["payload"], now=NOW,
    )
    with pytest.raises(ValueError, match="binding_invalid"):
        store.get_source_snapshot(other["run_id"])


def test_legacy_bound_run_cannot_refresh_without_retained_snapshot(tmp_path, monkeypatch):
    store, run = _snapshot_run(tmp_path)
    bound = store.checkpoint(
        run["run_id"], expected_revision=run["revision"], owner="worker",
        fencing_token=run["fencing_token"], name="source_snapshot_bound",
        payload={"source_binding": {"inventory_generation_id": "historical"}},
        now=NOW,
    )
    processor = ProductionConnectionProcessor(
        store=store,
        dispatch=PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator(),
        connector_config=object(), curator=SimpleNamespace(), resolver=object(),
        now=lambda: NOW,
    )
    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion",
        lambda *_args, **_kwargs: pytest.fail("Historical bindings must not refresh"),
    )
    with pytest.raises(RuntimeError, match="existing_evidence_run_has_no_source_snapshot"):
        asyncio.run(processor._source_snapshot(_connection("connection-a"), bound))


def test_manual_intake_reauthorizes_current_scope_before_creating_run(tmp_path):
    registry = _registry(tmp_path / "connections", "connection-a")
    commands = CommandIntakeService(str(tmp_path / "commands"))
    command = commands.enqueue_manual_run(
        actor_hash="actor-hash",
        connection_id="connection-a",
        action="ontology.discovery.run",
        effective_scope_hash=scope_receipt(
            registry.get("connection-a"), "ontology.discovery.run"
        ),
        issued_at=NOW,
        expires_at=NOW + timedelta(minutes=10),
        idempotency_key="manual-1",
        reason="operator requested refresh",
    )

    run_store = OntologyRunStore(tmp_path / "state" / "runs.json")
    adapter = CoordinatorIntakeAdapter(
        registry=registry,
        commands=CoordinatorCommandConsumer(str(tmp_path / "commands")),
        run_store=run_store,
        source_generation=lambda connection: f"source-{connection.connection_id}",
        now=lambda: NOW,
    )

    result = adapter.process_one()

    assert result == {"accepted": 1, "denied": 0, "contended": 0}
    durable = CommandIntakeService(str(tmp_path / "commands")).get(command["command_id"])
    assert durable["status"] == "completed"
    assert durable["authorization_audit"]["outcome"] == "authorized"
    runs = OntologyRunStore(tmp_path / "state" / "runs.json").list_runs()
    assert len(runs) == 1
    assert runs[0]["connection_id"] == "connection-a"
    assert runs[0]["trigger"] == "manual"


def test_stale_scope_receipt_fails_closed_without_authoritative_state(tmp_path):
    registry = _registry(tmp_path / "connections", "connection-a")
    commands = CommandIntakeService(str(tmp_path / "commands"))
    command = commands.enqueue_manual_run(
        actor_hash="actor-hash",
        connection_id="connection-a",
        action="ontology.discovery.run",
        effective_scope_hash="stale-scope",
        issued_at=NOW,
        expires_at=NOW + timedelta(minutes=10),
        idempotency_key="manual-denied",
        reason="stale request",
    )
    run_store = OntologyRunStore(tmp_path / "state" / "runs.json")
    dispatches = PublisherDispatchStore(str(tmp_path / "dispatch"))
    adapter = CoordinatorIntakeAdapter(
        registry=registry,
        commands=CoordinatorCommandConsumer(str(tmp_path / "commands")),
        run_store=run_store,
        source_generation=lambda connection: f"source-{connection.connection_id}",
        now=lambda: NOW,
    )

    result = adapter.process_one()

    assert result == {"accepted": 0, "denied": 1, "contended": 0}
    durable = commands.get(command["command_id"])
    assert durable["status"] == "denied"
    assert durable["reason_code"] == "scope_receipt_mismatch"
    assert run_store.list_runs() == []
    assert dispatches.coordinator().list_publish() == []


def test_publish_dispatch_is_content_addressed_and_restart_durable(tmp_path):
    dispatch_root = str(tmp_path / "dispatch")
    coordinator = PublisherDispatchStore(dispatch_root).coordinator()
    first, created = coordinator.create_publish(
        run_id="ODR-1",
        connection_id="connection-a",
        source_generation_id="source-a",
        candidate={
            "generation_id": "ontology-a",
            "entities": [],
            "relationships": [],
            "proposal_lineage": [],
            "decision_lineage": [],
            "policy_version": "policy-v1",
            "schema_version": "schema-v1",
        },
        now=NOW,
    )
    duplicate, duplicate_created = PublisherDispatchStore(
        dispatch_root
    ).coordinator().create_publish(
        run_id="ODR-1",
        connection_id="connection-a",
        source_generation_id="source-a",
        candidate=first["candidate"],
        now=NOW,
    )

    assert created is True
    assert duplicate_created is False
    assert duplicate["dispatch_id"] == first["dispatch_id"]
    assert PublisherDispatchStore(dispatch_root).coordinator().list_publish() == [
        first
    ]


def test_eligible_epoch_rotates_retrying_head_and_survives_every_restart(tmp_path, caplog):
    caplog.set_level("INFO", logger="ontology_discovery.runtime")
    _registry(
        tmp_path / "connections",
        "connection-a",
        "connection-b",
        "connection-c",
        "connection-d",
    )
    state_path = tmp_path / "state" / "runs.json"
    attempts: dict[str, int] = {}
    selected: list[str] = []

    async def process(connection, _run):
        selected.append(connection.connection_id)
        attempts[connection.connection_id] = attempts.get(connection.connection_id, 0) + 1
        if connection.connection_id == "connection-a":
            raise RuntimeError("retryable")
        return {"status": "succeeded", "dispatch_id": f"dispatch-{connection.connection_id}"}

    for pass_index in range(8):
        scheduler = EligibleConnectionScheduler(
            registry=ConnectionRegistry(str(tmp_path / "connections")),
            run_store=OntologyRunStore(
                state_path,
                max_attempts=2,
                retry_base_seconds=1,
            ),
            processor=process,
            source_generation=lambda connection: f"source-{connection.connection_id}",
            owner=f"worker-{pass_index}",
            now=lambda index=pass_index: NOW + timedelta(seconds=index * 2),
        )
        result = asyncio.run(scheduler.run_once(limit=1))
        assert result["processed"] <= 1
        if result["epoch_drained"]:
            break

    epoch = OntologyRunStore(state_path).active_or_latest_epoch()
    assert selected[:4] == [
        "connection-a",
        "connection-b",
        "connection-c",
        "connection-d",
    ]
    assert epoch["status"] == "drained"
    assert epoch["members"]["connection-a"]["outcome"] == "exhausted_failure"
    assert {
        epoch["members"][connection_id]["outcome"]
        for connection_id in ("connection-b", "connection-c", "connection-d")
    } == {"succeeded"}
    assert len(epoch["member_order"]) == len(set(epoch["member_order"])) == 4
    history = epoch["selection_history"]
    assert [row["connection_id"] for row in history] == selected
    assert [row["outcome"] for row in history] == [
        "pending", "succeeded", "succeeded", "succeeded", "exhausted_failure",
    ]
    assert [row["cursor_before"] for row in history] == [0, 1, 2, 3, 0]
    assert [row["cursor_after"] for row in history] == [1, 2, 3, 0, 1]
    assert [row["actor"] for row in history] == [
        f"worker-{index}" for index in range(5)
    ]
    assert all(row["authorization_receipt"] for row in history)
    assert [row["attempt"] for row in history] == [1, 1, 1, 1, 2]
    selections = [message for message in caplog.messages if message.startswith("ontology_selection ")]
    assert len(selections) == 5
    assert "cursor_before=0 cursor_after=1 selected_connection_id=connection-a" in selections[0]
    assert "cursor_before=1 cursor_after=2 selected_connection_id=connection-b" in selections[1]
    identities = [
        message for message in caplog.messages
        if message.startswith("ontology_connection_identity ")
    ]
    assert len(identities) == 5
    assert all("client_matches_platform_mi=False" in message for message in identities)


def test_legacy_epoch_loads_without_inventing_selection_history(tmp_path):
    state_path = tmp_path / "runs.json"
    store = OntologyRunStore(state_path)
    store.ensure_eligible_epoch(
        member_ids=["connection-a"], registry_revision=1,
        registry_hash="registry-snapshot", now=NOW,
    )
    document = json.loads(state_path.read_text())
    del document["eligible_epochs"][0]["selection_history"]
    state_path.write_text(json.dumps(document))
    epoch = OntologyRunStore(state_path).active_or_latest_epoch()
    assert epoch["selection_history"] == []
    assert epoch["members"]["connection-a"]["attempt_count"] == 0


def test_unchanged_drained_epoch_is_reused_without_duplicate_records(tmp_path):
    state_path = tmp_path / "runs.json"
    store = OntologyRunStore(state_path)
    original = store.ensure_eligible_epoch(
        member_ids=["connection-a"],
        registry_revision=1,
        registry_hash="registry-snapshot",
        now=NOW,
    )
    store.record_epoch_outcome(
        original["epoch_id"],
        "connection-a",
        outcome="succeeded",
        reason_code="run_succeeded",
        actor="worker",
        authorization_receipt="test",
        now=NOW,
    )

    repeated = store.ensure_eligible_epoch(
        member_ids=["connection-a"],
        registry_revision=1,
        registry_hash="registry-snapshot",
        now=NOW + timedelta(minutes=1),
    )

    assert repeated["epoch_id"] == original["epoch_id"]
    assert repeated["status"] == "drained"
    assert len(json.loads(state_path.read_text())["eligible_epochs"]) == 1


def test_deleted_member_retains_closed_exclusion_receipt(tmp_path):
    registry = _registry(tmp_path / "connections", "connection-a")
    store = OntologyRunStore(tmp_path / "runs.json")
    store.ensure_eligible_epoch(
        member_ids=["connection-a"], registry_revision=registry.revision(),
        registry_hash="registry-snapshot", now=NOW,
    )
    registry.delete("connection-a")

    async def unexpected_process(*_args):
        pytest.fail("excluded connection must not reach the processor")

    scheduler = EligibleConnectionScheduler(
        registry=registry, run_store=store, processor=unexpected_process,
        source_generation=lambda _connection: pytest.fail("excluded source lookup"),
        owner="worker-a", now=lambda: NOW,
    )
    result = asyncio.run(scheduler.run_once(limit=1))
    assert result["excluded"] == 1
    history = store.active_or_latest_epoch()["selection_history"]
    assert len(history) == 1
    assert history[0]["outcome"] == "excluded"
    assert history[0]["actor"] == "worker-a"
    assert history[0]["authorization_receipt"]
    assert history[0]["cursor_before"] == history[0]["cursor_after"] == 0


def test_restarted_scheduler_history_reaches_sanitized_drain_validator(tmp_path):
    from ontology_discovery.runtime import ValidationFixtureLifecycle
    from scripts.collect_ontology_evidence import (
        sanitize_closed_record,
        summarize_lifecycle_documents,
    )
    from scripts.validate_ontology_discovery_live import (
        derive_coordinator_selection_receipt,
        derive_drain_evidence,
    )

    state_root = str(tmp_path / "state")
    lifecycle = ValidationFixtureLifecycle(
        connection_home=str(tmp_path / "connections"),
        source_connection_home=_fixture_source(tmp_path),
        fixture_home=str(tmp_path / "fixture"),
        state_home=state_root,
        environment="validation",
        owner_id="fixture-owner",
        tenant_id="tenant-a",
        subscription_id="subscription-a",
        now=lambda: NOW,
    )
    lifecycle.prepare()
    ids = lifecycle.state.active_or_latest_epoch()["member_order"]

    def store():
        return OntologyRunStore(
            state_root,
            document_store=OneLakeDocumentStore(state_root),
            max_attempts=2,
            retry_base_seconds=1,
        )

    def snapshot():
        return {"facts": summarize_lifecycle_documents(
            fixture=lifecycle._read_control(),
            registry=ConnectionRegistry(str(tmp_path / "connections"))._read(),
            state=store()._read_state(),
        )}

    prepared = snapshot()
    before = prepared
    receipts = []
    resumed_snapshots = []

    async def process(connection, _run):
        if connection.connection_id == ids[1]:
            raise RuntimeError("retryable")
        return {"status": "succeeded"}

    for index in range(4):
        scheduler = EligibleConnectionScheduler(
            registry=ConnectionRegistry(str(tmp_path / "connections")),
            run_store=store(),
            processor=process,
            source_generation=lambda connection: f"source-{connection.connection_id}",
            owner=f"worker-{index}",
            environment="validation",
            now=lambda index=index: NOW + timedelta(seconds=index * 2),
        )
        asyncio.run(scheduler.run_once(limit=1))
        after = snapshot()
        receipts.append(
            derive_coordinator_selection_receipt(
                before, after, {"execution_hash": f"sha256:{index + 1:064x}"}
            )
        )
        before = after
        if index < 3:
            resumed_snapshots.append(after)

    final_snapshot = before
    assert sanitize_closed_record(final_snapshot) == final_snapshot
    result = derive_drain_evidence(
        preflight={"contract": {"validation_connection_root_hash": "sha256:" + "a" * 64}},
        prepared=prepared, receipts=receipts, final_snapshot=final_snapshot,
        now=NOW + timedelta(seconds=8),
    )
    assert result["retry_rotated"] is True
    assert result["durable_rotation_proof"] is True
    assert result["later_member_progress"] is True
    assert len(result["selection_receipts"]) == 4
    assert len(result["process_hashes"]) == 4
    assert all(connection_id not in json.dumps(result) for connection_id in ids)
    for index, resumed in enumerate(resumed_snapshots):
        resumed_result = derive_drain_evidence(
            preflight={
                "contract": {
                    "validation_connection_root_hash": "sha256:" + "a" * 64,
                },
            },
            prepared=prepared, resume_snapshot=resumed,
            receipts=receipts[index + 1:], final_snapshot=final_snapshot,
            now=NOW + timedelta(seconds=8),
        )
        assert resumed_result == result


def test_production_config_requires_all_roots_and_agent_version(monkeypatch):
    environment = {
        "AIOPS_RUNTIME_MODE": "production",
        "AIOPS_CONNECTION_HOME": "abfss://state@onelake.dfs.fabric.microsoft.com/lh/Files/connections",
        "AIOPS_ONTOLOGY_COMMAND_HOME": "abfss://state@onelake.dfs.fabric.microsoft.com/lh/Files/commands",
        "AIOPS_ONTOLOGY_STATE_HOME": "abfss://state@onelake.dfs.fabric.microsoft.com/lh/Files/state",
        "AIOPS_ONTOLOGY_DISPATCH_HOME": "abfss://state@onelake.dfs.fabric.microsoft.com/lh/Files/dispatch",
        "AIOPS_CONNECTOR_OUTPUT_DIR": "abfss://state@onelake.dfs.fabric.microsoft.com/lh/Files/ingestion",
        "FOUNDRY_PROJECT_ENDPOINT": "https://example.services.ai.azure.com/api/projects/p",
        "FOUNDRY_ONTOLOGY_AGENT_NAME": "ontology-curator",
        "FOUNDRY_ONTOLOGY_AGENT_VERSION": "7",
        "AIOPS_CONFIG_PATH": "config.yaml",
    }
    config = ProductionRuntimeConfig.from_environ(environment)
    assert config.agent_version == "7"
    assert isinstance(config.connection_home, str)

    for required in (
        "AIOPS_CONNECTION_HOME",
        "AIOPS_ONTOLOGY_COMMAND_HOME",
        "AIOPS_ONTOLOGY_STATE_HOME",
        "AIOPS_ONTOLOGY_DISPATCH_HOME",
        "AIOPS_CONNECTOR_OUTPUT_DIR",
        "FOUNDRY_ONTOLOGY_AGENT_VERSION",
    ):
        invalid = dict(environment)
        invalid[required] = ""
        with pytest.raises(ValueError, match=required):
            ProductionRuntimeConfig.from_environ(invalid)

    invalid = dict(environment)
    invalid["AIOPS_ONTOLOGY_PUBLICATION_HOME"] = "abfss://forbidden"
    with pytest.raises(ValueError, match="publication"):
        ProductionRuntimeConfig.from_environ(invalid)

    invalid = dict(environment)
    invalid["FOUNDRY_PROJECT_ENDPOINT"] = "http://insecure.example.test/project"
    with pytest.raises(ValueError, match="FOUNDRY_PROJECT_ENDPOINT"):
        ProductionRuntimeConfig.from_environ(invalid)


def test_cli_main_uses_production_runtime_and_closes_it(monkeypatch, capsys):
    events: list[str] = []

    class Runtime:
        async def run_once(self, *, limit):
            events.append(f"run:{limit}")
            return {"selected": 1, "processed": 1}

        async def aclose(self):
            events.append("closed")

    monkeypatch.setattr(
        cli,
        "build_production_runtime",
        lambda *, owner: Runtime(),
    )

    assert cli.main(["run-once", "--limit", "1", "--owner", "test-worker"]) == 0
    assert events == ["run:1", "closed"]
    assert capsys.readouterr().out == '{"processed": 1, "selected": 1}\n'


def test_cli_default_owner_is_unique_per_process_invocation(monkeypatch, capsys):
    owners: list[str] = []

    class Runtime:
        async def run_once(self, *, limit):
            assert limit == 1
            return {"selected": 0}

        async def aclose(self):
            return None

    monkeypatch.setattr(cli.socket, "gethostname", lambda: "coordinator-host")
    monkeypatch.setattr(
        cli,
        "build_production_runtime",
        lambda *, owner: owners.append(owner) or Runtime(),
    )

    assert cli.main(["run-once"]) == 0
    assert cli.main(["run-once"]) == 0
    assert len(owners) == 2
    assert all(owner.startswith("coordinator-host:") for owner in owners)
    assert owners[0] != owners[1]
    assert capsys.readouterr().out == '{"selected": 0}\n{"selected": 0}\n'


@pytest.mark.parametrize("retry_after_processing_error", [False, True])
@pytest.mark.parametrize("lease_near_expiry", [False, True])
def test_cli_main_real_composition_persists_evidence_proposal_and_dispatch(
    tmp_path, monkeypatch, capsys, retry_after_processing_error, lease_near_expiry,
):
    connection_home = tmp_path / "connections"
    command_home = tmp_path / "commands"
    state_home = tmp_path / "state"
    dispatch_home = tmp_path / "dispatch"
    source_home = tmp_path / "source"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {source_home}\nazure:\n  subscriptions: []\n"
    )
    registry = ConnectionRegistry(str(connection_home))
    registry.add(
        SubscriptionConnection(
            connection_id="connection-a",
            name="connection-a",
            tenant_id="tenant-a",
            subscription_id="subscription-connection-a",
            metadata={"environment": "validation"},
        )
    )
    monkeypatch.setenv("AIOPS_RUNTIME_MODE", "validation")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", str(connection_home))
    monkeypatch.setenv("AIOPS_ONTOLOGY_COMMAND_HOME", str(command_home))
    monkeypatch.setenv("AIOPS_ONTOLOGY_STATE_HOME", str(state_home))
    monkeypatch.setenv("AIOPS_ONTOLOGY_DISPATCH_HOME", str(dispatch_home))
    monkeypatch.setenv(
        "FOUNDRY_PROJECT_ENDPOINT",
        "https://example.services.ai.azure.com/api/projects/p",
    )
    monkeypatch.setenv("FOUNDRY_ONTOLOGY_AGENT_NAME", "ontology-curator")
    monkeypatch.setenv("FOUNDRY_ONTOLOGY_AGENT_VERSION", "7")
    monkeypatch.setenv("AIOPS_CONFIG_PATH", str(config_path))

    vm_a_id = (
        "/subscriptions/subscription-connection-a/resourceGroups/apps/providers/"
        "Microsoft.Compute/virtualMachines/vm-a"
    )
    vm_b_id = (
        "/subscriptions/subscription-connection-a/resourceGroups/apps/providers/"
        "Microsoft.Compute/virtualMachines/vm-b"
    )
    app_insights_id = (
        "/subscriptions/subscription-connection-a/resourceGroups/apps/providers/"
        "Microsoft.Insights/components/app-insights-a"
    )
    entities = [
        _valid_ontology_entity(vm_a_id, "VirtualMachine"),
        _valid_ontology_entity("app-a", "Application"),
        _valid_ontology_entity(vm_b_id, "VirtualMachine"),
        _valid_ontology_entity("app-b", "Application"),
        _valid_ontology_entity(app_insights_id, "Resource"),
    ]
    relationship = {
        **_valid_ontology_entity("relationship-a", "Application"),
        "subject_id": "app-a",
        "subject_type": "Application",
        "predicate": "hosted_on",
        "object_id": vm_a_id,
        "object_type": "VirtualMachine",
        "source": "resource_tag",
        "confidence": 1.0,
    }
    memberships = [
        {
            **_valid_ontology_entity("membership-a", "Application"),
            "subject_id": vm_a_id,
            "subject_type": "VirtualMachine",
            "predicate": "member_of",
            "object_id": "app-a",
            "object_type": "Application",
            "source": "application_tag",
            "confidence": 1.0,
        },
        {
            **_valid_ontology_entity("membership-b", "Application"),
            "subject_id": vm_b_id,
            "subject_type": "VirtualMachine",
            "predicate": "member_of",
            "object_id": "app-b",
            "object_type": "Application",
            "source": "application_tag",
            "confidence": 1.0,
        },
        {
            **_valid_ontology_entity("membership-insights", "Resource"),
            "subject_id": app_insights_id,
            "subject_type": "Resource",
            "predicate": "member_of",
            "object_id": "app-a",
            "object_type": "Application",
            "source": "application_tag",
            "confidence": 1.0,
        },
    ]
    deterministic = [relationship, *memberships]
    observed_at = datetime.now(UTC)
    bronze_resources = [
        {
            "resource_id": vm_a_id,
            "subscription_id": "subscription-connection-a",
            "source_generation_id": "inventory-1",
            "observed_at": observed_at.isoformat(),
            "payload_json": json.dumps(
                {
                    "id": vm_a_id,
                    "tags": {
                        "AppName": "app-a",
                        "aiops.dependencyResourceIds": json.dumps([vm_b_id])
                    },
                }
            ),
        },
        {
            "resource_id": vm_b_id,
            "subscription_id": "subscription-connection-a",
            "source_generation_id": "inventory-1",
            "observed_at": observed_at.isoformat(),
            "payload_json": json.dumps({"id": vm_b_id, "tags": {"AppName": "app-b"}}),
        },
    ]
    bronze_resources[1]["payload_json"] = json.dumps(
        {
            "id": vm_b_id,
            "tags": {"AppName": "app-b"},
            "properties": {"defaultHostName": "backend"},
        }
    )
    monitor_workspace_resource_id = (
        "/subscriptions/subscription-connection-a/resourceGroups/monitor/providers/"
        "Microsoft.OperationalInsights/workspaces/law-a"
    )
    bronze_resources.extend(
        [
            {
                "resource_id": monitor_workspace_resource_id,
                "subscription_id": "subscription-connection-a",
                "source_generation_id": "inventory-1",
                "observed_at": observed_at.isoformat(),
                "payload_json": json.dumps(
                    {
                        "id": monitor_workspace_resource_id,
                        "type": "Microsoft.OperationalInsights/workspaces",
                        "properties": {"customerId": "workspace-a"},
                    }
                ),
            },
            {
                "resource_id": app_insights_id,
                "subscription_id": "subscription-connection-a",
                "source_generation_id": "inventory-1",
                "observed_at": observed_at.isoformat(),
                "payload_json": json.dumps(
                    {
                        "id": app_insights_id,
                        "type": "Microsoft.Insights/components",
                        "properties": {
                            "WorkspaceResourceId": monitor_workspace_resource_id,
                        },
                        "tags": {
                            "AppName": "app-a",
                            "aiops.monitorAppRoleNames": '["frontend"]',
                        },
                    }
                ),
            },
        ]
    )
    monitor_row = {
        "TimeGenerated": observed_at.isoformat(),
        "Id": "dependency-1",
        "OperationId": "operation-1",
        "_ResourceId": app_insights_id,
        "_SubscriptionId": "subscription-connection-a",
        "AppRoleName": "frontend",
        "Target": "backend",
        "DependencyType": "HTTP",
        "Success": True,
        "SyntheticSource": "",
    }
    refreshes = []
    failed_downstream = []
    clock = [observed_at]
    manifest, proof_datasets = empty_inventory_proof(
        connection_id="connection-a", tenant_id="tenant-a",
        subscription_id="subscription-connection-a", generation_id="inventory-1",
        now=observed_at,
    )

    class FakeStore:
        is_remote = False
        document_root = source_home

        def generation_path(self, generation_id):
            assert generation_id == "inventory-1"
            return str(source_home / "generation-1")

        def read_verified_generation(self, generation_id, *, required_datasets):
            assert generation_id == "inventory-1"
            assert not {
                "exposure/workload_observations",
                "exposure/workload_deployments",
                "exposure/workload_source_checkpoints",
            } & required_datasets
            return manifest, proof_datasets

    class FakeLogsClient:
        def query_application_dependencies(self, workspace_id):
            assert workspace_id == "workspace-a"
            return [monitor_row]

    class FakePipeline:
        store = FakeStore()
        logs_client = FakeLogsClient()

        def run(self):
            refreshes.append("inventory-1")
            if lease_near_expiry:
                clock[0] = observed_at + timedelta(seconds=50)
            return manifest

    class FakeMapper:
        def load(self, *_args, **_kwargs):
            return {
                "ontology_entities": entities,
                "ontology_relationships": deterministic,
                "bronze_resources": bronze_resources,
            }

    class FakeCurator:
        def __init__(self, **_kwargs):
            pass

        async def propose(self, _run, _batch):
            pair = next(
                (
                    value
                    for value in _batch["candidate_pairs"]
                    if value.get("predicate") == "depends_on"
                ),
                None,
            )
            if pair is None:
                return {
                    "batch_id": _batch["batch_id"],
                    "status": "insufficient_evidence",
                    "proposals": [],
                    "missing_evidence": ["No corroborated dependency pair in this batch"],
                }
            return {
                "batch_id": _batch["batch_id"],
                "status": "proposals",
                "proposals": [
                    {
                        "subject_id": pair["subject_id"],
                        "subject_type": pair["subject_type"],
                        "predicate": pair["predicate"],
                        "object_id": pair["object_id"],
                        "object_type": pair["object_type"],
                        "evidence_refs": list(pair["evidence_ids"]),
                        "observed_at": observed_at.isoformat(),
                        "rationale": "Two independently sourced observations corroborate this pair.",
                        "confidence": 0.99,
                        "uncertainty": [],
                        "disposition": "propose",
                    }
                ],
                "missing_evidence": [],
            }

        async def aclose(self):
            return None

    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion",
        lambda *_args, **_kwargs: FakePipeline(),
    )
    def advance_projection_clock(*args, **kwargs):
        if lease_near_expiry:
            clock[0] += timedelta(seconds=15)
        return project_application_dependency_evidence(*args, **kwargs)

    monkeypatch.setattr(
        "ontology_discovery.runtime.project_application_dependency_evidence",
        advance_projection_clock,
    )
    real_build_runtime = cli.build_production_runtime

    def offline_runtime(*, owner):
        runtime = real_build_runtime(owner=owner)
        runtime.scheduler.now = lambda: clock[0]
        runtime.processor.now = lambda: clock[0]
        if retry_after_processing_error:
            build_candidate = runtime.processor.policy_coordinator.build_candidate

            def transient_build_candidate(*args, **kwargs):
                if not failed_downstream:
                    failed_downstream.append(True)
                    raise RuntimeError("downstream processing unavailable")
                return build_candidate(*args, **kwargs)

            runtime.processor.policy_coordinator.build_candidate = transient_build_candidate
        return runtime

    monkeypatch.setattr(cli, "build_production_runtime", offline_runtime)
    monkeypatch.setattr("ontology_discovery.runtime.InventoryDatasetMapper", FakeMapper)
    monkeypatch.setattr("ontology_discovery.runtime.OntologyCurator", FakeCurator)

    assert cli.main(["run-once", "--limit", "1", "--owner", "worker-a"]) == 0

    run_store = OntologyRunStore(
        state_home,
        document_store=OneLakeDocumentStore(state_home),
    )
    if retry_after_processing_error:
        failed = run_store.list_runs()[0]
        assert failed["status"] == "retrying"
        assert failed["checkpoint"]["payload"]["source_binding"]
        assert run_store.list_evidence_batches(run_id=failed["run_id"])
        clock[0] = datetime.fromisoformat(failed["next_attempt_at"]) + timedelta(seconds=1)
        assert cli.main(["run-once", "--limit", "1", "--owner", "worker-b"]) == 0
    runs = run_store.list_runs()
    dispatches = PublisherDispatchStore(str(dispatch_home)).coordinator().list_publish()
    assert len(runs) == len(dispatches) == 1, runs
    assert refreshes == ["inventory-1"]
    assert runs[0]["status"] == "succeeded"
    assert runs[0]["checkpoint"]["name"] == "publisher_dispatch_created"
    assert run_store.list_evidence_batches(run_id=runs[0]["run_id"])
    snapshot = run_store.get_source_snapshot(runs[0]["run_id"])
    assert snapshot["manifest"]["runId"] == "inventory-1"
    registry_scope = "tenant-a:subscription-connection-a:connection-a"
    assert run_store.list_proposals(scope=registry_scope)
    assert {
        row["resource_id"] for row in dispatches[0]["candidate"]["relationships"]
    } == {row["resource_id"] for row in deterministic}
    assert dispatches[0]["candidate"]["decision_lineage"][0].endswith(
        ":shadow-excluded"
    )
    dispatched_evidence = [
        record
        for batch in run_store.list_evidence_batches(run_id=runs[0]["run_id"])
        for record in batch["batch"]["evidence_records"]
    ]
    assert {row["source"] for row in dispatched_evidence} == {
        "azure-resource-graph:dependency-tag",
        "azure-monitor:AppDependencies",
    }
    output = capsys.readouterr().out
    assert "connection-a" not in output
    assert "tenant-a" not in output
    assert registry_scope not in output


def _valid_ontology_entity(resource_id: str, entity_type: str) -> dict[str, object]:
    return {
        "tenant_id": "tenant-a",
        "subscription_id": "subscription-connection-a",
        "resource_id": resource_id,
        "timestamp": NOW.isoformat(),
        "change_version": "v1",
        "ingestion_run_id": "inventory-1",
        "entity_type": entity_type,
        "name": resource_id,
        "resource_type": "test/resource",
        "location": "eastus",
        "payload_json": "{}",
        "lineage_json": "{}",
        "semantic_metadata_json": "{}",
        "lifecycle_status": "active",
        "valid_from": NOW.isoformat(),
        "retired_at": "",
        "ontology_version": "v1",
        "scope": "tenant-a:subscription-connection-a:connection-a",
    }


def test_reconciliation_cadence_watermark_and_drift_survive_restart(tmp_path):
    state_path = tmp_path / "state" / "runs.json"
    store = OntologyRunStore(state_path)

    mode = store.select_reconciliation_mode(
        connection_id="connection-a",
        now=NOW,
        cadence_seconds=3600,
    )
    assert mode["selected_mode"] == "full"
    assert mode["selection_reason"] == "first_run"

    committed = store.commit_reconciliation(
        connection_id="connection-a",
        predecessor_watermark="",
        committed_watermark="watermark-1",
        full_graph={"entities": [{"resource_id": "a"}], "relationships": [], "pending": []},
        incremental_graph={"entities": [{"resource_id": "a"}], "relationships": [], "pending": []},
        dispatch_id="ODP-1",
        now=NOW,
    )
    assert committed["result"]["drift_status"] == "in_sync"
    assert committed["control"]["committed_watermark"] == "watermark-1"

    reconstructed = OntologyRunStore(state_path)
    mode = reconstructed.select_reconciliation_mode(
        connection_id="connection-a",
        now=NOW + timedelta(minutes=1),
        cadence_seconds=3600,
    )
    assert mode["selected_mode"] == "incremental"

    marked = reconstructed.mark_full_reconciliation_due(
        connection_id="connection-a",
        command_id="ODC-maintenance",
        actor_hash="actor-hash",
        reason="recover drift",
        cadence_seconds=7200,
        now=NOW + timedelta(minutes=2),
    )
    assert marked["force_full"] is True
    due = OntologyRunStore(state_path).select_reconciliation_mode(
        connection_id="connection-a",
        now=NOW + timedelta(minutes=3),
        cadence_seconds=3600,
    )
    assert due["selected_mode"] == "full"
    assert due["selection_reason"] == "maintenance_requested"

    repaired = OntologyRunStore(state_path).commit_reconciliation(
        connection_id="connection-a",
        predecessor_watermark="watermark-1",
        committed_watermark="watermark-2",
        full_graph={"entities": [{"resource_id": "authoritative"}], "relationships": [], "pending": []},
        incremental_graph={"entities": [{"resource_id": "drift"}], "relationships": [], "pending": []},
        dispatch_id="ODP-2",
        now=NOW + timedelta(minutes=4),
    )
    assert repaired["result"]["drift_status"] == "drift_detected"
    assert repaired["result"]["repair_authority"] == "full"
    assert repaired["control"]["force_full"] is True
    assert repaired["control"]["force_full_reason"] == "drift_detected"

    following = OntologyRunStore(state_path).select_reconciliation_mode(
        connection_id="connection-a",
        now=NOW + timedelta(minutes=5),
        cadence_seconds=3600,
    )
    assert following["selected_mode"] == "full"
    assert following["selection_reason"] == "drift_detected"


def test_maintenance_runs_full_then_incremental_for_unchanged_source(tmp_path):
    from ontology_discovery.incremental import graph_row_hashes

    registry = _registry(tmp_path / "connections", "connection-a")
    connection = registry.get("connection-a")
    store = OntologyRunStore(tmp_path / "state" / "runs.json")
    lineage_key = "inventory+appdependencies:v1"
    graph = {"entities": [], "relationships": [], "pending": []}
    baseline = {
        "scope": connection.scope_key.casefold(),
        "lineage_key": lineage_key,
        "schema_version": "ontology-graph-v1",
        "coverage": "complete",
        "row_hashes": graph_row_hashes(graph),
        "graph": graph,
        "source_fingerprint": "sha256:" + "a" * 64,
    }

    initial = store.select_reconciliation_mode(
        connection_id=connection.connection_id,
        now=NOW,
        baseline_scope=baseline["scope"],
        baseline_lineage_key=lineage_key,
    )
    store.commit_reconciliation(
        connection_id=connection.connection_id,
        predecessor_watermark=initial["committed_watermark"],
        committed_watermark="watermark-1",
        full_graph=graph,
        incremental_graph=graph,
        dispatch_id="dispatch-initial",
        baseline=baseline,
        baseline_expected_revision=None,
        now=NOW,
    )
    existing, created = store.get_or_create_run(
        connection_id=connection.connection_id,
        source_generation_id="source-unchanged",
        trigger="scheduled",
        requested_by="initial-worker",
        now=NOW,
    )
    assert created is True
    claimed = store.claim(
        existing["run_id"],
        expected_revision=existing["revision"],
        owner="initial-worker",
        lease_seconds=60,
        now=NOW,
    )
    store.succeed(
        existing["run_id"],
        expected_revision=claimed["revision"],
        owner="initial-worker",
        fencing_token=claimed["fencing_token"],
        checkpoint="publisher_dispatch_created",
        payload={"dispatch_id": "dispatch-initial"},
        now=NOW,
    )
    store.mark_full_reconciliation_due(
        connection_id=connection.connection_id,
        command_id="maintenance-command",
        actor_hash="actor-hash",
        reason="validation",
        cadence_seconds=3600,
        now=NOW + timedelta(minutes=1),
    )

    selected_modes = []

    async def process(current, run):
        assert run["source_generation_id"] == "source-unchanged"
        baseline_row = store.get_committed_baseline(
            connection_id=current.connection_id,
            scope=current.scope_key,
            lineage_key=lineage_key,
        )
        control = store.select_reconciliation_mode(
            connection_id=current.connection_id,
            now=NOW + timedelta(minutes=2 + len(selected_modes)),
            baseline_scope=current.scope_key,
            baseline_lineage_key=lineage_key,
        )
        selected_modes.append(control["selected_mode"])
        store.commit_reconciliation(
            connection_id=current.connection_id,
            predecessor_watermark=control["committed_watermark"],
            committed_watermark=f"watermark-{len(selected_modes) + 1}",
            full_graph=graph,
            incremental_graph=graph,
            dispatch_id=f"dispatch-maintenance-{len(selected_modes)}",
            baseline={
                **baseline,
                "row_hashes": graph_row_hashes(graph),
            },
            baseline_expected_revision=baseline_row["revision"],
            now=NOW + timedelta(minutes=2 + len(selected_modes)),
        )
        return {
            "status": "succeeded",
            "dispatch_id": f"dispatch-maintenance-{len(selected_modes)}",
        }

    for pass_index in range(2):
        scheduler = EligibleConnectionScheduler(
            registry=ConnectionRegistry(str(tmp_path / "connections")),
            run_store=OntologyRunStore(tmp_path / "state" / "runs.json"),
            processor=process,
            source_generation=lambda _connection: "source-unchanged",
            owner=f"maintenance-worker-{pass_index}",
            now=lambda index=pass_index: NOW + timedelta(minutes=2 + index),
        )
        result = asyncio.run(scheduler.run_once(limit=1))
        assert result["processed"] == 1

    assert selected_modes == ["full", "incremental"]
    assert store.maintenance_run_discriminator(connection.connection_id) is None


def test_fixture_prepare_cleanup_and_sweep_are_bounded_and_fenced(tmp_path):
    from ontology_discovery.runtime import ValidationFixtureLifecycle

    connection_home = str(tmp_path / "connections")
    fixture_home = str(tmp_path / "fixture")
    state_home = str(tmp_path / "state")
    lifecycle = ValidationFixtureLifecycle(
        connection_home=connection_home,
        source_connection_home=_fixture_source(tmp_path),
        fixture_home=fixture_home,
        state_home=state_home,
        environment="validation",
        owner_id="coordinator-uai",
        tenant_id="tenant-a",
        subscription_id="subscription-a",
        now=lambda: NOW,
    )

    prepared = lifecycle.prepare()
    assert prepared["status"] == "prepared"
    assert len(prepared["connection_ids"]) == 3
    assert len(ConnectionRegistry(connection_home).list()) == 3
    subscription_ids = {
        row.subscription_id
        for row in ConnectionRegistry(connection_home).list()
    }
    assert "subscription-a" in subscription_ids
    assert len(subscription_ids) == 3
    assert {
        row.credential.kind
        for row in ConnectionRegistry(connection_home).list()
    } == {"managed_identity"}
    assert OntologyRunStore(
        state_home,
        document_store=OneLakeDocumentStore(state_home),
    ).active_or_latest_epoch()["epoch_id"] == prepared["epoch_id"]

    with pytest.raises(RuntimeError, match="active fixture drill"):
        lifecycle.prepare()
    cleaned = ValidationFixtureLifecycle(
        connection_home=connection_home,
        source_connection_home=_fixture_source(tmp_path),
        fixture_home=fixture_home,
        state_home=state_home,
        environment="validation",
        owner_id="coordinator-uai",
        tenant_id="tenant-a",
        subscription_id="subscription-a",
        now=lambda: NOW,
    ).cleanup()
    assert cleaned["status"] == "cleaned"
    assert ConnectionRegistry(connection_home).list() == []
    assert OntologyRunStore(
        state_home,
        document_store=OneLakeDocumentStore(state_home),
    ).active_or_latest_epoch() is None
    assert lifecycle.sweep_expired()["swept"] == 0


def test_expired_fixture_prepare_renews_without_changing_connections_or_epoch(tmp_path):
    from ontology_discovery.runtime import ValidationFixtureLifecycle

    current = [NOW]
    connection_home = str(tmp_path / "connections")
    fixture_home = str(tmp_path / "fixture")
    state_home = str(tmp_path / "state")
    lifecycle = ValidationFixtureLifecycle(
        connection_home=connection_home,
        source_connection_home=_fixture_source(tmp_path),
        fixture_home=fixture_home,
        state_home=state_home,
        environment="validation",
        owner_id="coordinator-uai",
        tenant_id="tenant-a",
        subscription_id="subscription-a",
        now=lambda: current[0],
    )
    prepared = lifecycle.prepare()
    registry = ConnectionRegistry(connection_home)
    original_rows = [row.to_dict() for row in registry.list()]
    store = OntologyRunStore(
        state_home,
        document_store=OneLakeDocumentStore(state_home),
    )
    original_epoch = store.active_or_latest_epoch()

    current[0] = datetime.fromisoformat(prepared["expires_at"]) + timedelta(seconds=1)
    renewed = lifecycle.prepare()

    assert renewed["status"] == "prepared"
    assert renewed["drill_id"] == prepared["drill_id"]
    assert renewed["connection_ids"] == prepared["connection_ids"]
    assert renewed["epoch_id"] == prepared["epoch_id"]
    assert datetime.fromisoformat(renewed["expires_at"]) == current[0] + timedelta(hours=2)
    assert renewed["receipts"][-1]["event"] == "renewed"
    assert [row.to_dict() for row in registry.list()] == original_rows
    assert store.active_or_latest_epoch() == original_epoch


def test_fixture_cleanup_refuses_to_delete_non_fixture_connection(tmp_path):
    from hashlib import sha256

    from ontology_discovery.runtime import ValidationFixtureLifecycle, _hash_json

    connection_home = str(tmp_path / "connections")
    fixture_home = str(tmp_path / "fixture")
    state_home = str(tmp_path / "state")
    lifecycle = ValidationFixtureLifecycle(
        connection_home=connection_home,
        source_connection_home=_fixture_source(tmp_path),
        fixture_home=fixture_home,
        state_home=state_home,
        environment="validation",
        owner_id="coordinator-uai",
        tenant_id="tenant-a",
        subscription_id="subscription-a",
        now=lambda: NOW,
    )
    prepared = lifecycle.prepare()
    registry = ConnectionRegistry(connection_home)
    original = registry.get(prepared["connection_ids"][0])
    demo = replace(original, connection_id="demo", subscription_id="subscription-demo")
    registry.add(demo)

    control = lifecycle._read_control()
    record = next(row for row in control["drills"] if row["status"] == "prepared")
    record["connection_ids"][0] = "demo"
    record["connection_set_hash"] = _hash_json(record["connection_ids"])
    record["drill_hash"] = sha256(record["drill_id"].encode()).hexdigest()
    lifecycle._write_control(control)

    with pytest.raises(PermissionError, match="non-fixture connections"):
        lifecycle.cleanup()

    assert registry.get("demo") == demo
    assert len(registry.list()) == 4


def test_watermark_cannot_advance_before_durable_dispatch(tmp_path):
    store = OntologyRunStore(tmp_path / "state.json")
    store.select_reconciliation_mode(
        connection_id="connection-a",
        now=NOW,
        cadence_seconds=3600,
    )

    with pytest.raises(ValueError, match="dispatch"):
        store.commit_reconciliation(
            connection_id="connection-a",
            predecessor_watermark="",
            committed_watermark="watermark-1",
            full_graph={"entities": [], "relationships": [], "pending": []},
            incremental_graph={"entities": [], "relationships": [], "pending": []},
            dispatch_id="",
            now=NOW,
        )

    assert store.get_reconciliation_control("connection-a")[
        "committed_watermark"
    ] == ""
