from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from onboarding.paths import connection_dataset_root
from onboarding.registry import (
    ConnectionRegistry,
    DuplicateConnectionError,
    RegistryConflictError,
)
from onboarding.store import (
    FileRegistryStore,
    OneLakeRegistryStore,
    RegistryStoreConflictError,
)
from ontology.subscription_connection import CredentialReference, SubscriptionConnection
from ontology_discovery.command_intake import (
    CommandIntakeService,
    CoordinatorCommandConsumer,
    scope_receipt,
)
from ontology_discovery.contracts import FIXTURE_SOURCE_MIRROR_MODE, EvidenceBatch
from ontology_discovery.runtime import (
    CoordinatorIntakeAdapter,
    EligibleConnectionScheduler,
    ValidationFixtureLifecycle,
    _fixture_lifecycle_from_env,
    _hash_json,
    main,
)
from ontology_discovery.store import RunClaimConflict
from scripts.collect_ontology_evidence import summarize_lifecycle_documents
from scripts.validate_ontology_discovery_live import (
    EvidenceError,
    derive_cleanup_evidence,
    derive_coordinator_selection_receipt,
    derive_prepare_evidence,
)

NOW = datetime(2026, 9, 7, tzinfo=UTC)
LEGACY_ROLES = ("head-change", "retry-rotation", "later-restart")


def _source(
    root: Path,
    *,
    connection_id: str = "demo",
    subscription_id: str = "source-subscription",
    environment: str = "development",
    enabled: bool = True,
    active: bool = True,
    credential_active: bool = True,
    with_credential: bool = True,
) -> SubscriptionConnection:
    connection = SubscriptionConnection(
        connection_id=connection_id,
        name="Synthetic source",
        tenant_id="source-tenant",
        subscription_id=subscription_id,
        is_active=active,
        credential=(
            CredentialReference(
                credential_id=f"{connection_id}-credential",
                kind="service_principal",
                client_id="synthetic-client",
                tenant_id="source-tenant",
                secret_ref="keyvault://synthetic-vault/secrets/example",
                active=credential_active,
            )
            if with_credential
            else None
        ),
        metadata={
            "business": {"environment": environment},
            "ontology_discovery_enabled": enabled,
            "retained_source_tag": "synthetic",
        },
    )
    ConnectionRegistry(str(root / "source")).add(connection)
    return connection


def _lifecycle(root: Path, clock: list[datetime]) -> ValidationFixtureLifecycle:
    return ValidationFixtureLifecycle(
        connection_home=str(root / "validation"),
        source_connection_home=str(root / "source"),
        fixture_home=str(root / "fixture"),
        state_home=str(root / "state"),
        environment="validation",
        owner_id="fixture-owner",
        tenant_id="fixture-tenant",
        subscription_id="fixture-subscription",
        now=lambda: clock[0],
    )


def _prepare_legacy_v1_fixture(
    lifecycle: ValidationFixtureLifecycle, *, first_id: str | None = None
) -> dict:
    """Recreate the fixture record and registry rows produced by committed v1."""
    drill_id = "0123456789abcdef0123456789abcdef"
    drill_hash = hashlib.sha256(drill_id.encode()).hexdigest()
    fence = 1
    prefix = f"ontology-fixture-{drill_id[:12]}"
    connection_ids = [f"{prefix}-{role}" for role in LEGACY_ROLES]
    if first_id is not None:
        connection_ids[0] = first_id
    for index, (connection_id, role) in enumerate(
        zip(connection_ids, LEGACY_ROLES, strict=True), start=1
    ):
        lifecycle.registry.add(
            SubscriptionConnection(
                connection_id=connection_id,
                name=f"Ontology validation fixture {index}",
                tenant_id=lifecycle.tenant_id,
                subscription_id=(
                    lifecycle.subscription_id
                    if index == 1
                    else str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"{drill_id}:subscription:{index}",
                        )
                    )
                ),
                credential=CredentialReference(
                    credential_id=f"{connection_id}-managed-identity",
                    kind="managed_identity",
                    client_id=lifecycle.owner_id,
                    tenant_id=lifecycle.tenant_id,
                ),
                metadata={
                    "environment": "validation",
                    "ontology_discovery_enabled": True,
                    "fixture_drill_hash": drill_hash,
                    "fixture_role": role,
                    "fixture_owner_hash": lifecycle.owner_hash,
                    "fixture_fence": fence,
                },
            )
        )
    revision = lifecycle.registry.revision()
    epoch = lifecycle.state.ensure_eligible_epoch(
        member_ids=connection_ids,
        registry_revision=revision,
        registry_hash=_hash_json(connection_ids),
        now=NOW,
    )
    record = {
        "drill_id": drill_id,
        "drill_hash": drill_hash,
        "owner_hash": lifecycle.owner_hash,
        "fence": fence,
        "status": "prepared",
        "connection_ids": connection_ids,
        "connection_set_hash": _hash_json(connection_ids),
        "epoch_id": epoch["epoch_id"],
        "prepared_at": NOW.isoformat(),
        "expires_at": (NOW + timedelta(hours=2)).isoformat(),
        "template_hash": _hash_json(
            {"roles": LEGACY_ROLES, "count": 3, "version": 1}
        ),
        "receipts": [{"event": "prepared", "at": NOW.isoformat()}],
    }
    control = lifecycle._read_control()
    control["drills"].append(record)
    control["last_fence"] = fence
    lifecycle._write_control(control)
    return copy.deepcopy(record)


def _set_fixture_environment(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    values = {
        "AIOPS_CONNECTION_HOME": str(root / "validation"),
        "AIOPS_SOURCE_CONNECTION_HOME": str(root / "source"),
        "AIOPS_ONTOLOGY_FIXTURE_HOME": str(root / "fixture"),
        "AIOPS_ONTOLOGY_STATE_HOME": str(root / "state"),
        "AIOPS_ONTOLOGY_ENVIRONMENT": "validation",
        "AIOPS_ONTOLOGY_FIXTURE_SOURCE_MIRROR_MODE": FIXTURE_SOURCE_MIRROR_MODE,
        "AZURE_CLIENT_ID": "fixture-owner",
        "AIOPS_ONTOLOGY_FIXTURE_TENANT_ID": "fixture-tenant",
        "AIOPS_ONTOLOGY_FIXTURE_SUBSCRIPTION_ID": "fixture-subscription",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def _assert_cleanup_intent(control: dict, previous: dict) -> None:
    expected = copy.deepcopy(previous)
    expected["revision"] += 1
    record = expected["drills"][-1]
    intent = control["drills"][-1]["cleanup_intent"]
    assert len(intent["connection_hashes"]) == 3
    assert all(len(value) == 64 for value in intent["connection_hashes"])
    assert len(intent["epoch_hash"]) == 64
    record["cleanup_intent"] = {
        name: record[name]
        for name in (
            "drill_hash", "owner_hash", "fence", "connection_set_hash",
            "source_connection_hash", "source_mirror_mode", "epoch_id"
        )
    }
    record["cleanup_intent"]["connection_hashes"] = intent["connection_hashes"]
    record["cleanup_intent"]["epoch_hash"] = intent["epoch_hash"]
    record["status"] = "cleaning"
    assert control == expected


def _assert_only_retirement_added(
    current: dict, previous: dict, prepared: dict
) -> None:
    actual = copy.deepcopy(dict(current))
    retirements = actual.pop("fixture_retirements")
    assert actual.pop("schema_version") == "2.0.0"
    assert len(retirements) == 1
    retirement = retirements[0]
    assert retirement["drill_id"] == prepared["drill_id"]
    assert retirement["owner_hash"] == prepared["owner_hash"]
    assert retirement["fence"] == prepared["fence"]
    assert retirement["connection_ids"] == prepared["connection_ids"]
    assert retirement["epoch_id"] == prepared["epoch_id"]
    assert actual["revision"] == previous["revision"] + 1
    actual["revision"] = previous["revision"]
    assert actual == dict(previous)


@pytest.mark.parametrize(
    "failure_point",
    [
        "intent_ack",
        "registry",
        "registry_ack",
        "epoch",
        "epoch_ack",
        "final_control",
    ],
)
def test_interrupted_fixture_preparation_can_be_recovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    unrelated = SubscriptionConnection(
        connection_id="unrelated",
        name="Unrelated",
        tenant_id="other-tenant",
        subscription_id="other-subscription",
    )
    lifecycle.registry.add(unrelated)
    source_before = lifecycle.source_registry._read()
    if failure_point in {"intent_ack", "final_control"}:
        target, method = lifecycle, "_write_control"
    elif failure_point.startswith("registry"):
        target, method = lifecycle.registry, "add_many"
    else:
        target, method = lifecycle.state, "ensure_eligible_epoch"
    original = getattr(target, method)

    def interrupt(*args: object, **kwargs: object) -> object:
        if failure_point in {"intent_ack", "final_control"}:
            control = args[0]
            assert isinstance(control, dict)
            status = control["drills"][-1]["status"]
            if status != ("preparing" if failure_point == "intent_ack" else "prepared"):
                return original(*args, **kwargs)
        if failure_point.endswith("_ack"):
            original(*args, **kwargs)
        raise OSError("injected preparation interruption")

    monkeypatch.setattr(target, method, interrupt)
    with pytest.raises(OSError, match="preparation interruption"):
        lifecycle.prepare()
    monkeypatch.setattr(target, method, original)

    control = lifecycle._read_control()
    record = control["drills"][-1]
    assert record["status"] == "preparing"
    assert len(record["prepare_intent"]["connection_hashes"]) == 3
    observation = summarize_lifecycle_documents(
        fixture=control,
        registry=lifecycle.registry._read(),
        state=lifecycle.state._read_state(),
    )
    assert observation["fixture"]["status"] == "preparing"
    assert observation["registry"]["fixture_bindings_verified"] is False
    with pytest.raises(RuntimeError, match="fixture preparation is incomplete"):
        lifecycle.prepare()

    recovered = lifecycle.cleanup()

    assert recovered["status"] == "recovered"
    assert [receipt["event"] for receipt in recovered["receipts"]] == ["recovered"]
    assert lifecycle.registry.list() == [unrelated]
    assert lifecycle.state.active_or_latest_epoch() is None
    assert all(
        lifecycle.state.fixture_connection_retired(connection_id)
        for connection_id in record["connection_ids"]
    )
    assert lifecycle.source_registry._read() == source_before


@pytest.mark.parametrize("pause_at", ["registry", "epoch", "final_control"])
def test_recovery_fences_a_concurrent_fixture_preparer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pause_at: str
) -> None:
    _source(tmp_path)
    preparer = _lifecycle(tmp_path, [NOW])
    recovery = _lifecycle(tmp_path, [NOW])
    reached = threading.Event()
    resume = threading.Event()
    if pause_at == "registry":
        target, method = preparer.registry, "add_many"
    elif pause_at == "epoch":
        target, method = preparer.state, "ensure_eligible_epoch"
    else:
        target, method = preparer, "_write_control"
    original = getattr(target, method)

    def pause(*args: object, **kwargs: object) -> object:
        if pause_at == "final_control":
            control = args[0]
            assert isinstance(control, dict)
            if control["drills"][-1]["status"] != "prepared":
                return original(*args, **kwargs)
        reached.set()
        assert resume.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, method, pause)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(preparer.prepare)
        try:
            assert reached.wait(timeout=10)
            recovered = recovery.cleanup()
        finally:
            resume.set()
        with pytest.raises((RegistryConflictError, RunClaimConflict, RuntimeError)):
            pending.result(timeout=10)

    assert recovered["status"] == "recovered"
    assert recovery.registry.list() == []
    assert recovery.state.active_or_latest_epoch() is None
    assert recovery._read_control()["drills"][-1]["status"] == "recovered"


def test_preparation_commit_wins_over_a_stale_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    preparer = _lifecycle(tmp_path, [NOW])
    recovery = _lifecycle(tmp_path, [NOW])
    prepare_ready, abort_ready = threading.Event(), threading.Event()
    finish_prepare, finish_abort = threading.Event(), threading.Event()
    prepare_write, abort_write = preparer._write_control, recovery._write_control

    def pause_prepare(control: dict) -> None:
        if control["drills"][-1]["status"] == "prepared":
            prepare_ready.set()
            assert finish_prepare.wait(timeout=10)
        prepare_write(control)

    def pause_abort(control: dict) -> None:
        if control["drills"][-1]["status"] == "aborting":
            abort_ready.set()
            assert finish_abort.wait(timeout=10)
        abort_write(control)

    monkeypatch.setattr(preparer, "_write_control", pause_prepare)
    monkeypatch.setattr(recovery, "_write_control", pause_abort)
    with ThreadPoolExecutor(max_workers=2) as executor:
        prepare_task = executor.submit(preparer.prepare)
        try:
            assert prepare_ready.wait(timeout=10)
            abort_task = executor.submit(recovery.cleanup)
            assert abort_ready.wait(timeout=10)
            finish_prepare.set()
            prepared = prepare_task.result(timeout=10)
        finally:
            finish_prepare.set()
            finish_abort.set()
        with pytest.raises(RuntimeError, match="fixture control changed"):
            abort_task.result(timeout=10)

    assert recovery._read_control()["drills"][-1]["status"] == "prepared"
    assert len(recovery.registry.list()) == 3
    assert not any(
        recovery.state.fixture_connection_retired(value)
        for value in prepared["connection_ids"]
    )
    assert recovery.cleanup()["status"] == "cleaned"


def test_preparation_intent_binds_the_persisted_redacted_connection(
    tmp_path: Path
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    path = lifecycle.source_registry.store.path
    source = json.loads(path.read_text(encoding="utf-8"))
    source["connections"][0]["credential"]["secret_ref"] = "invalid-reference"
    path.write_text(json.dumps(source), encoding="utf-8")

    prepared = lifecycle.prepare()

    mirrored = lifecycle.registry.get(prepared["connection_ids"][0])
    assert mirrored.credential.secret_ref == "***redacted***"
    assert prepared["prepare_intent"]["connection_hashes"][0] == _hash_json(
        mirrored.to_dict()
    )
    assert lifecycle.cleanup()["status"] == "cleaned"


@pytest.mark.parametrize(
    "failure_point",
    ["abort_control", "retirement", "registry", "epoch", "final_control"],
)
def test_interrupted_preparation_recovery_is_resumable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    write_control = lifecycle._write_control

    def interrupt_prepare(control: dict) -> None:
        if control["drills"][-1]["status"] == "prepared":
            raise OSError("preparation interrupted")
        write_control(control)

    monkeypatch.setattr(lifecycle, "_write_control", interrupt_prepare)
    with pytest.raises(OSError, match="preparation interrupted"):
        lifecycle.prepare()
    monkeypatch.setattr(lifecycle, "_write_control", write_control)
    record = lifecycle._read_control()["drills"][-1]
    if failure_point in {"abort_control", "final_control"}:
        target, method = lifecycle, "_write_control"
    elif failure_point == "retirement":
        target, method = lifecycle.state, "fence_fixture_retirement"
    elif failure_point == "registry":
        target, method = lifecycle.registry, "delete_many"
    else:
        target, method = lifecycle.state, "remove_fixture_epoch"
    original = getattr(target, method)

    def lose_acknowledgment(*args: object, **kwargs: object) -> object:
        if failure_point in {"abort_control", "final_control"}:
            control = args[0]
            assert isinstance(control, dict)
            wanted = "aborting" if failure_point == "abort_control" else "recovered"
            if control["drills"][-1]["status"] != wanted:
                return original(*args, **kwargs)
        original(*args, **kwargs)
        raise OSError("recovery acknowledgment lost")

    monkeypatch.setattr(target, method, lose_acknowledgment)
    with pytest.raises(OSError, match="recovery acknowledgment lost"):
        lifecycle.cleanup()
    monkeypatch.setattr(target, method, original)

    if failure_point == "final_control":
        assert lifecycle._read_control()["drills"][-1]["status"] == "recovered"
    else:
        assert lifecycle._read_control()["drills"][-1]["status"] == "aborting"
        assert lifecycle.cleanup()["status"] == "recovered"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None
    assert all(
        lifecycle.state.fixture_connection_retired(connection_id)
        for connection_id in record["connection_ids"]
    )


def test_preparation_recovery_retries_a_committed_registry_barrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    add_many = lifecycle.registry.add_many

    def interrupt_prepare(*_args: object, **_kwargs: object) -> None:
        raise OSError("preparation interrupted")

    monkeypatch.setattr(lifecycle.registry, "add_many", interrupt_prepare)
    with pytest.raises(OSError, match="preparation interrupted"):
        lifecycle.prepare()
    monkeypatch.setattr(lifecycle.registry, "add_many", add_many)
    advance = lifecycle.registry.advance_revision

    def lose_acknowledgment(*args: object, **kwargs: object) -> None:
        advance(*args, **kwargs)
        raise OSError("registry barrier acknowledgment lost")

    monkeypatch.setattr(lifecycle.registry, "advance_revision", lose_acknowledgment)
    with pytest.raises(OSError, match="registry barrier acknowledgment lost"):
        lifecycle.cleanup()
    revision = lifecycle.registry.revision()
    monkeypatch.setattr(lifecycle.registry, "advance_revision", advance)

    assert lifecycle.cleanup()["status"] == "recovered"
    assert lifecycle.registry.revision() == revision + 1
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None


def test_expired_sweep_recovers_interrupted_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    add_many = lifecycle.registry.add_many

    def interrupt_prepare(*_args: object, **_kwargs: object) -> None:
        raise OSError("preparation interrupted")

    monkeypatch.setattr(lifecycle.registry, "add_many", interrupt_prepare)
    with pytest.raises(OSError, match="preparation interrupted"):
        lifecycle.prepare()
    monkeypatch.setattr(lifecycle.registry, "add_many", add_many)
    record = lifecycle._read_control()["drills"][-1]
    assert lifecycle.sweep_expired() == {"swept": 0}
    clock[0] = datetime.fromisoformat(record["expires_at"]) + timedelta(seconds=1)

    assert lifecycle.sweep_expired() == {"swept": 1}
    assert lifecycle._read_control()["drills"][-1]["status"] == "recovered"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None


@pytest.mark.parametrize(
    "change",
    ["epoch", "running", "terminal", "content", "partial", "intent_hash", "intent_epoch"],
)
def test_preparation_recovery_refuses_ambiguous_or_used_fixture_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    write_control = lifecycle._write_control

    def interrupt_prepare(control: dict) -> None:
        if control["drills"][-1]["status"] == "prepared":
            raise OSError("preparation interrupted")
        write_control(control)

    monkeypatch.setattr(lifecycle, "_write_control", interrupt_prepare)
    with pytest.raises(OSError, match="preparation interrupted"):
        lifecycle.prepare()
    monkeypatch.setattr(lifecycle, "_write_control", write_control)
    record = lifecycle._read_control()["drills"][-1]
    if change == "epoch":
        lifecycle.state.claim_next_epoch_member(record["epoch_id"], now=NOW)
    elif change in {"running", "terminal"}:
        run, _ = lifecycle.state.get_or_create_run(
            connection_id=record["connection_ids"][0],
            source_generation_id="premature",
            trigger="manual",
            requested_by="synthetic",
            now=NOW,
        )
        if change == "terminal":
            lifecycle.state.request_cancel(
                run["run_id"], expected_revision=run["revision"], actor="synthetic", now=NOW
            )
    elif change == "partial":
        lifecycle.registry.delete(record["connection_ids"][0])
    elif change == "content":
        path = lifecycle.registry.store.path
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["connections"][0]["metadata"]["changed"] = True
        path.write_text(json.dumps(payload), encoding="utf-8")
    else:
        control = lifecycle._read_control()
        intent = control["drills"][-1]["prepare_intent"]
        if change == "intent_hash":
            intent["connection_hashes"][0] = "0" * 64
        else:
            intent["epoch_hash"] = "0" * 64
        lifecycle._write_control(control)
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()

    with pytest.raises((RunClaimConflict, RuntimeError), match="fixture"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before


def test_cleanup_fences_a_stale_captured_connection_and_epoch(tmp_path: Path) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    captured = lifecycle.registry.get(prepared["connection_ids"][0])
    previous_epoch = lifecycle.state.inspect_fixture_epoch(
        prepared["epoch_id"], expected_member_ids=prepared["connection_ids"]
    )
    assert previous_epoch is not None

    lifecycle.cleanup()

    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        lifecycle.state.get_or_create_run(
            connection_id=captured.connection_id,
            source_generation_id="stale-generation",
            trigger="manual",
            requested_by="stale-intake",
            now=NOW,
        )
    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        lifecycle.state.ensure_eligible_epoch(
            member_ids=previous_epoch["member_order"],
            registry_revision=previous_epoch["registry_revision"],
            registry_hash=previous_epoch["registry_hash"],
            now=NOW,
        )


def test_cleanup_refuses_a_nonterminal_fixture_run(tmp_path: Path) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    lifecycle.state.get_or_create_run(
        connection_id=prepared["connection_ids"][0],
        source_generation_id="in-flight-generation",
        trigger="manual",
        requested_by="worker",
        now=NOW,
    )
    control_before = lifecycle._read_control()
    registry_before = lifecycle.registry._read()

    with pytest.raises(RunClaimConflict, match="fixture_run_not_terminal"):
        lifecycle.cleanup()

    assert lifecycle._read_control() == control_before
    assert lifecycle.registry._read() == registry_before


def test_cleanup_fence_blocks_retry_of_a_terminal_fixture_run(tmp_path: Path) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    run, _ = lifecycle.state.get_or_create_run(
        connection_id=prepared["connection_ids"][0],
        source_generation_id="cancelled-generation",
        trigger="manual",
        requested_by="worker",
        now=NOW,
    )
    cancelled = lifecycle.state.request_cancel(
        run["run_id"], expected_revision=run["revision"], actor="operator", now=NOW
    )
    lifecycle.cleanup()

    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        lifecycle.state.request_retry(
            cancelled["run_id"],
            expected_revision=cancelled["revision"],
            actor="stale-retry",
            now=NOW,
        )


@pytest.mark.parametrize("operation", ["save_existing", "save_new", "dispatch"])
def test_retired_run_cannot_write_evidence_without_an_owner(
    tmp_path: Path, operation: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    run, _ = lifecycle.state.get_or_create_run(
        connection_id=prepared["connection_ids"][0],
        source_generation_id="fixture-generation",
        trigger="manual",
        requested_by="worker",
        now=NOW,
    )
    batch = EvidenceBatch(
        batch_id="fixture-batch",
        scope="validation",
        source_generation_id=run["source_generation_id"],
        observed_at=NOW,
        freshness="current",
        coverage="complete",
    )
    persisted = lifecycle.state.save_evidence_batch(
        run_id=run["run_id"], batch=batch.to_dict(), now=NOW
    )
    lifecycle.state.request_cancel(
        run["run_id"], expected_revision=run["revision"], actor="operator", now=NOW
    )
    lifecycle.cleanup()
    before = lifecycle.state._read_state()

    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        if operation == "dispatch":
            lifecycle.state.mark_evidence_batch_dispatched(
                batch.batch_id,
                expected_revision=persisted["revision"],
                result={},
                now=NOW,
            )
        else:
            candidate = batch.to_dict()
            if operation == "save_new":
                candidate["batch_id"] = "new-fixture-batch"
            lifecycle.state.save_evidence_batch(
                run_id=run["run_id"], batch=candidate, now=NOW
            )

    assert lifecycle.state._read_state() == before


def test_interrupted_retirement_fence_is_recoverable_not_prepare_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    prepared = lifecycle.prepare()
    write_control = lifecycle._write_control

    def interrupt_before_cleanup_intent(control: dict) -> None:
        if control["drills"][-1]["status"] == "cleaning":
            raise OSError("injected control failure")
        write_control(control)

    monkeypatch.setattr(lifecycle, "_write_control", interrupt_before_cleanup_intent)
    with pytest.raises(OSError, match="injected control failure"):
        lifecycle.cleanup()
    assert lifecycle._read_control()["drills"][-1]["status"] == "prepared"
    evidence = summarize_lifecycle_documents(
        fixture=lifecycle._read_control(),
        registry=lifecycle.registry._read(),
        state=lifecycle.state._read_state(),
    )
    assert evidence["fixture"]["status"] == "retirement_pending"
    assert evidence["registry"]["fixture_bindings_verified"] is False
    with pytest.raises(EvidenceError, match="prepare_exact_one_drill"):
        derive_prepare_evidence({"facts": evidence}, now=NOW)
    with pytest.raises(EvidenceError, match="coordinator_fixture_binding_invalid"):
        derive_coordinator_selection_receipt(
            {"facts": evidence}, {"facts": evidence}, {}
        )
    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        lifecycle.state.get_or_create_run(
            connection_id=prepared["connection_ids"][0],
            source_generation_id="stale-generation",
            trigger="manual",
            requested_by="stale-intake",
            now=NOW,
        )
    clock[0] += timedelta(hours=3)
    with pytest.raises(RuntimeError, match="fixture retirement is in progress"):
        lifecycle.prepare()

    monkeypatch.setattr(lifecycle, "_write_control", write_control)
    recovered = lifecycle.cleanup()
    assert recovered["status"] == "recovered"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])


def test_committed_retirement_with_lost_acknowledgment_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    registry_before = lifecycle.registry._read()
    documents = lifecycle.state._documents
    assert documents is not None
    replace_if_match = documents.replace_if_match

    def lose_acknowledgment(name: str, payload: dict, *, expected_etag: str) -> None:
        replace_if_match(name, payload, expected_etag=expected_etag)
        if payload.get("fixture_retirements"):
            raise OSError("retirement acknowledgment lost")

    monkeypatch.setattr(documents, "replace_if_match", lose_acknowledgment)
    with pytest.raises(OSError, match="retirement acknowledgment lost"):
        lifecycle.cleanup()
    assert lifecycle._read_control()["drills"][-1]["status"] == "prepared"
    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])
    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        lifecycle.state.get_or_create_run(
            connection_id=prepared["connection_ids"][0],
            source_generation_id="stale-generation",
            trigger="manual",
            requested_by="stale-intake",
            now=NOW,
        )

    monkeypatch.setattr(documents, "replace_if_match", replace_if_match)
    assert lifecycle.cleanup()["status"] == "recovered"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])


def test_concurrent_run_wins_over_stale_retirement_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    other = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    before_registry = lifecycle.registry._read()
    before_control = lifecycle._read_control()
    started = threading.Event()
    release = threading.Event()
    write_state = lifecycle.state._write_state

    def pause_retirement(state: dict, *, expected_revision: int) -> None:
        if state.get("fixture_retirements"):
            started.set()
            assert release.wait(timeout=10)
        write_state(state, expected_revision=expected_revision)

    monkeypatch.setattr(lifecycle.state, "_write_state", pause_retirement)
    with ThreadPoolExecutor(max_workers=1) as pool:
        cleanup = pool.submit(lifecycle.cleanup)
        try:
            assert started.wait(timeout=10)
            run, created = other.state.get_or_create_run(
                connection_id=prepared["connection_ids"][0],
                source_generation_id="concurrent-generation",
                trigger="manual",
                requested_by="concurrent-intake",
                now=NOW,
            )
            assert created is True
        finally:
            release.set()
        with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
            cleanup.result(timeout=10)

    assert lifecycle.registry._read() == before_registry
    assert lifecycle._read_control() == before_control
    assert lifecycle.state.get(run["run_id"])["status"] == "queued"
    assert not lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])


def test_retirement_wins_over_concurrent_stale_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    other = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    started = threading.Event()
    release = threading.Event()
    write_state = other.state._write_state

    def pause_run(state: dict, *, expected_revision: int) -> None:
        if any(row["connection_id"] == prepared["connection_ids"][0] for row in state["runs"]):
            started.set()
            assert release.wait(timeout=10)
        write_state(state, expected_revision=expected_revision)

    monkeypatch.setattr(other.state, "_write_state", pause_run)
    with ThreadPoolExecutor(max_workers=1) as pool:
        run = pool.submit(
            other.state.get_or_create_run,
            connection_id=prepared["connection_ids"][0],
            source_generation_id="concurrent-generation",
            trigger="manual",
            requested_by="concurrent-intake",
            now=NOW,
        )
        try:
            assert started.wait(timeout=10)
            lifecycle.cleanup()
        finally:
            release.set()
        with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
            run.result(timeout=10)

    assert lifecycle.state.list_runs(connection_id=prepared["connection_ids"][0]) == []
    assert lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])


@pytest.mark.parametrize("command_type", ["manual", "maintenance"])
def test_retirement_denies_a_previously_authorized_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command_type: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    connection = lifecycle.registry.get(prepared["connection_ids"][0])
    commands = CommandIntakeService(str(tmp_path / "commands"))
    action = (
        "ontology.discovery.run"
        if command_type == "manual"
        else "ontology.discovery.maintenance"
    )
    command_values = {
        "actor_hash": "actor-hash",
        "connection_id": connection.connection_id,
        "action": action,
        "effective_scope_hash": scope_receipt(connection, action),
        "issued_at": NOW,
        "expires_at": NOW + timedelta(minutes=10),
        "idempotency_key": "stale-fixture-command",
        "reason": "validation command",
    }
    if command_type == "manual":
        command = commands.enqueue_manual_run(**command_values)
    else:
        command = commands.enqueue_mark_full_reconciliation_due(
            **command_values, expected_cadence_revision=0
        )
    intake = CoordinatorIntakeAdapter(
        registry=lifecycle.registry,
        commands=CoordinatorCommandConsumer(str(tmp_path / "commands")),
        run_store=lifecycle.state,
        source_generation=lambda _: "stale-generation",
        environment="validation",
        now=lambda: NOW,
    )
    authorize = intake._authorize

    def authorize_then_retire(*args: object) -> tuple:
        result = authorize(*args)
        lifecycle.cleanup()
        return result

    monkeypatch.setattr(intake, "_authorize", authorize_then_retire)
    assert intake.process_one() == {"accepted": 0, "denied": 1, "contended": 0}
    denied = commands.get(command["command_id"])
    assert denied["status"] == "denied"
    assert denied["reason_code"] == "authoritative_write_failed"
    assert lifecycle.state.list_runs(connection_id=connection.connection_id) == []
    assert lifecycle.state.get_reconciliation_control(connection.connection_id) is None


def test_retirement_blocks_scheduler_after_fixture_selection(tmp_path: Path) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    processed: list[str] = []

    async def process(connection: SubscriptionConnection, _run: dict) -> dict:
        processed.append(connection.connection_id)
        return {}

    def retire_after_selection(_connection: SubscriptionConnection) -> str:
        lifecycle.cleanup()
        return "stale-generation"

    scheduler = EligibleConnectionScheduler(
        registry=lifecycle.registry,
        run_store=lifecycle.state,
        processor=process,
        source_generation=retire_after_selection,
        owner="scheduler",
        environment="validation",
        now=lambda: NOW,
    )
    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        asyncio.run(scheduler.run_once())

    assert processed == []
    assert lifecycle.state.list_runs() == []
    assert lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])


def test_stale_coordinator_snapshot_cannot_erase_retirement(
    tmp_path: Path,
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    other = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    stale = other.state._read_state()
    lifecycle.cleanup()
    after = lifecycle.state._read_state()

    stale["revision"] += 1
    with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
        other.state._write_state(stale, expected_revision=stale["revision"] - 1)

    assert lifecycle.state._read_state() == after
    assert lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])


@pytest.mark.parametrize("tamper", ["remove", "modify", "downgrade", "remove_version"])
def test_retirement_records_cannot_be_changed_by_current_writer(
    tmp_path: Path, tamper: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    lifecycle.cleanup()
    state = lifecycle.state._read_state()
    persisted_before = lifecycle.state._read_state()
    if tamper == "remove":
        state["fixture_retirements"].clear()
    elif tamper == "modify":
        state["fixture_retirements"][0]["owner_hash"] = "0" * 64
    elif tamper == "downgrade":
        state["schema_version"] = "1.4.0"
    else:
        del state["schema_version"]

    with pytest.raises(ValueError, match="cannot be changed|cannot change"):
        lifecycle.state._persist_advanced(state, NOW)

    assert lifecycle.state._read_state() == persisted_before


def test_fixture_epoch_removal_requires_a_matching_retirement(tmp_path: Path) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    before = lifecycle.state._read_state()

    with pytest.raises(RunClaimConflict, match="fixture_retirement_required"):
        lifecycle.state.remove_fixture_epoch(
            prepared["epoch_id"],
            expected_member_ids=prepared["connection_ids"],
            now=NOW,
        )

    assert lifecycle.state._read_state() == before


def test_retirement_preserves_unrelated_runs_and_allows_new_unrelated_work(
    tmp_path: Path,
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    unrelated, _ = lifecycle.state.get_or_create_run(
        connection_id="unrelated",
        source_generation_id="unrelated-generation",
        trigger="manual",
        requested_by="operator",
        now=NOW,
    )

    lifecycle.cleanup()

    assert lifecycle.state.get(unrelated["run_id"]) == unrelated
    created, inserted = lifecycle.state.get_or_create_run(
        connection_id="another-unrelated",
        source_generation_id="new-generation",
        trigger="manual",
        requested_by="operator",
        now=NOW,
    )
    assert inserted is True
    assert lifecycle.state.get(created["run_id"]) == created
    assert lifecycle.state.fixture_connection_retired(prepared["connection_ids"][0])


@pytest.mark.parametrize(
    "tamper",
    [
        "missing", "owner", "connection_hash", "epoch_hash", "intent",
        "both_connection_hashes", "both_epoch_hashes",
    ],
)
def test_cleanup_evidence_requires_the_bound_retirement_record(
    tmp_path: Path, tamper: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    before = summarize_lifecycle_documents(
        fixture=lifecycle._read_control(),
        registry=lifecycle.registry._read(),
        state=lifecycle.state._read_state(),
    )
    lifecycle.cleanup()
    control = copy.deepcopy(dict(lifecycle._read_control()))
    state = copy.deepcopy(dict(lifecycle.state._read_state()))
    if tamper == "missing":
        state.pop("fixture_retirements")
        state["schema_version"] = "1.4.0"
    elif tamper == "intent":
        control["drills"][-1]["cleanup_intent"]["connection_hashes"][0] = "0" * 64
    elif tamper == "connection_hash":
        state["fixture_retirements"][0]["connection_hashes"][0] = "0" * 64
    elif tamper == "both_connection_hashes":
        state["fixture_retirements"][0]["connection_hashes"][0] = "0" * 64
        control["drills"][-1]["cleanup_intent"]["connection_hashes"][0] = "0" * 64
    elif tamper == "both_epoch_hashes":
        state["fixture_retirements"][0]["epoch_hash"] = "0" * 64
        control["drills"][-1]["cleanup_intent"]["epoch_hash"] = "0" * 64
    else:
        field = "owner_hash" if tamper == "owner" else "epoch_hash"
        state["fixture_retirements"][0][field] = "0" * 64
    after = summarize_lifecycle_documents(
        fixture=control,
        registry=lifecycle.registry._read(),
        state=state,
    )

    with pytest.raises(EvidenceError, match="cleanup_retirement_binding_unavailable"):
        derive_cleanup_evidence({"facts": before}, {"facts": after})
    assert after["fixture"]["retirement_binding_verified"] is (
        tamper.startswith("both_")
    )


@pytest.mark.parametrize("source_id", ["demo", "DEMO", "legacy/source"])
def test_source_bound_prepare_mirrors_unprefixed_source_into_isolated_fixture_root(
    tmp_path: Path, source_id: str
) -> None:
    source = _source(tmp_path, connection_id=source_id)
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    prepared = lifecycle.prepare()
    fixture_id = prepared["connection_ids"][0]
    copied = lifecycle.registry.get(fixture_id)
    source_data_root = connection_dataset_root(tmp_path / "data", source.connection_id)
    fixture_data_root = connection_dataset_root(tmp_path / "data", fixture_id)

    assert fixture_id.casefold().startswith("ontology-fixture-")
    assert fixture_id.casefold() != source.connection_id.casefold()
    assert prepared["source_connection_hash"] == _hash_json(source.connection_id)
    assert copied.tenant_id == source.tenant_id
    assert copied.subscription_id == source.subscription_id
    assert copied.credential == source.credential
    assert copied.metadata["source_connection_hash"] == prepared["source_connection_hash"]
    assert source_data_root != fixture_data_root
    assert lifecycle.source_registry._read() == source_before
    cleaned = lifecycle.cleanup()
    assert cleaned["status"] == "cleaned"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle.source_registry._read() == source_before


def test_source_bound_prepare_adds_all_connections_in_one_registry_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    write = lifecycle.registry.store.write
    committed_ids: list[list[str]] = []

    def observe(payload: dict, *, expected_revision: int, **kwargs) -> None:
        committed_ids.append([row["connection_id"] for row in payload["connections"]])
        write(payload, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(lifecycle.registry.store, "write", observe)
    prepared = lifecycle.prepare()

    assert len(committed_ids) == 1
    assert set(committed_ids[0]) == set(prepared["connection_ids"])
    assert lifecycle.registry.revision() == 1
    assert lifecycle.state.active_or_latest_epoch()["registry_revision"] == 1


@pytest.mark.parametrize("collision", ["id", "subscription"])
def test_registry_batch_add_rejects_a_later_collision_without_writes(
    tmp_path: Path, collision: str
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    existing = SubscriptionConnection(
        connection_id="existing",
        name="Existing",
        tenant_id="tenant",
        subscription_id="existing-subscription",
    )
    registry.add(existing)
    before = registry._read()
    first = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="new-subscription",
    )
    second = SubscriptionConnection(
        connection_id="NEW" if collision == "id" else "other",
        name="Collision",
        tenant_id="tenant",
        subscription_id="other-subscription" if collision == "id" else "existing-subscription",
    )

    with pytest.raises(DuplicateConnectionError):
        registry.add_many([first, second], expected_revision=registry.revision())

    assert registry._read() == before


def test_registry_batch_add_rejects_a_stale_preflight_revision(tmp_path: Path) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    expected_revision = registry.revision()
    existing = SubscriptionConnection(
        connection_id="concurrent",
        name="Concurrent",
        tenant_id="tenant",
        subscription_id="existing-subscription",
    )
    registry.add(existing)
    before = registry._read()
    fixture = SubscriptionConnection(
        connection_id="fixture",
        name="Fixture",
        tenant_id="tenant",
        subscription_id="fixture-subscription",
    )

    with pytest.raises(RegistryConflictError, match="revision"):
        registry.add_many([fixture], expected_revision=expected_revision)

    assert registry._read() == before


@pytest.mark.parametrize("invalid", ["iterator", "tuple", "empty", "item"])
def test_registry_batch_add_rejects_invalid_additions_without_writes(
    tmp_path: Path, invalid: str
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    fixture = SubscriptionConnection(
        connection_id="fixture",
        name="Fixture",
        tenant_id="tenant",
        subscription_id="fixture-subscription",
    )
    additions = {
        "iterator": iter([fixture]),
        "tuple": (fixture,),
        "empty": [],
        "item": [fixture, None],
    }[invalid]
    before = registry._read()

    with pytest.raises(ValueError, match="nonempty list"):
        registry.add_many(additions, expected_revision=0)

    assert registry._read() == before


@pytest.mark.parametrize("revision", [False, True, -1, 0.0, "0", None])
def test_registry_batch_add_rejects_invalid_revisions_without_writes(
    tmp_path: Path, revision: object
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    fixture = SubscriptionConnection(
        connection_id="fixture",
        name="Fixture",
        tenant_id="tenant",
        subscription_id="fixture-subscription",
    )
    before = registry._read()

    with pytest.raises(ValueError, match="expected_revision"):
        registry.add_many([fixture], expected_revision=revision)

    assert registry._read() == before


@pytest.mark.parametrize("revision", [False, True, -1, 0.0, "0", None])
def test_registry_batch_add_rejects_an_invalid_stored_revision(
    tmp_path: Path, revision: object
) -> None:
    store = FileRegistryStore(str(tmp_path / "validation"))
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps({"version": 1, "revision": revision, "connections": []})
    )
    registry = ConnectionRegistry(str(tmp_path / "validation"), store=store)
    fixture = SubscriptionConnection(
        connection_id="fixture",
        name="Fixture",
        tenant_id="tenant",
        subscription_id="fixture-subscription",
    )
    before = store.path.read_bytes()

    with pytest.raises(RegistryConflictError, match="registry revision"):
        registry.add_many([fixture], expected_revision=0)

    assert store.path.read_bytes() == before


def test_registry_batch_add_publishes_all_connections_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = str(tmp_path / "validation")
    registry = ConnectionRegistry(root)
    reader = ConnectionRegistry(root, require_unique_ids=True)
    fixtures = [
        SubscriptionConnection(
            connection_id=f"fixture-{index}",
            name=f"Fixture {index}",
            tenant_id="tenant",
            subscription_id=f"fixture-subscription-{index}",
        )
        for index in range(3)
    ]
    started = threading.Event()
    release = threading.Event()
    write = registry.store.write

    def wait_before_commit(payload: dict, *, expected_revision: int, **kwargs) -> None:
        started.set()
        if not release.wait(timeout=5):
            raise TimeoutError("test did not release registry writer")
        write(payload, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(registry.store, "write", wait_before_commit)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(registry.add_many, fixtures, expected_revision=0)
        try:
            assert started.wait(timeout=5)
            assert reader.list_with_revision() == ([], 0)
        finally:
            release.set()
        assert result.result(timeout=5) == fixtures

    assert reader.list_with_revision() == (fixtures, 1)


def test_registry_batch_add_does_not_overwrite_a_concurrent_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    revision = registry.revision()
    write = registry.store.write
    concurrent = SubscriptionConnection(
        connection_id="concurrent",
        name="Concurrent",
        tenant_id="tenant",
        subscription_id="concurrent-subscription",
    )
    fixtures = [
        SubscriptionConnection(
            connection_id=f"fixture-{index}",
            name=f"Fixture {index}",
            tenant_id="tenant",
            subscription_id=f"fixture-subscription-{index}",
        )
        for index in range(3)
    ]

    def commit_concurrently(payload: dict, *, expected_revision: int, **kwargs) -> None:
        write(
            {
                "version": 1,
                "revision": expected_revision + 1,
                "connections": [concurrent.to_dict()],
            },
            expected_revision=expected_revision,
        )
        write(payload, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(registry.store, "write", commit_concurrently)

    with pytest.raises(RegistryConflictError, match="revision"):
        registry.add_many(fixtures, expected_revision=revision)

    assert registry.list() == [concurrent]
    assert registry.revision() == revision + 1


@pytest.mark.parametrize(
    "operation", ["add", "add_many", "save", "delete", "delete_many", "advance_revision"]
)
def test_registry_mutation_rejects_same_revision_replacement_at_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    existing = SubscriptionConnection(
        connection_id="existing",
        name="Existing",
        tenant_id="tenant",
        subscription_id="existing-subscription",
    )
    registry.add(existing)
    original_write = registry.store.write
    replacement: dict[str, bytes] = {}

    def replace_before_write(payload: dict, *, expected_revision: int, **kwargs) -> None:
        path = registry.store.path
        current = json.loads(path.read_text())
        current["connections"][0]["metadata"]["external_update"] = "preserve"
        path.write_text(json.dumps(current))
        replacement["body"] = path.read_bytes()
        original_write(payload, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(registry.store, "write", replace_before_write)
    addition = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="new-subscription",
    )

    with pytest.raises(RegistryConflictError):
        if operation == "add":
            registry.add(addition)
        elif operation == "add_many":
            registry.add_many([addition], expected_revision=1)
        elif operation == "save":
            registry.save(replace(existing, name="Changed"), expected_revision=1)
        elif operation == "delete":
            registry.delete(existing.connection_id)
        elif operation == "delete_many":
            registry.delete_many([existing.connection_id], expected_revision=1)
        else:
            _, revision, snapshot = registry.list_with_snapshot()
            registry.advance_revision(expected_revision=revision, expected_snapshot=snapshot)

    assert registry.store.path.read_bytes() == replacement["body"]


def test_registry_revision_barrier_preserves_exact_records_and_rejects_stale_snapshot(
    tmp_path: Path
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    existing = SubscriptionConnection(
        connection_id="existing",
        name="Existing",
        tenant_id="tenant",
        subscription_id="existing-subscription",
    )
    registry.add(existing)
    path = registry.store.path
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["connections"][0]["unrecognized_legacy_field"] = {"retained": True}
    path.write_text(json.dumps(payload), encoding="utf-8")
    _, revision, snapshot = registry.list_with_snapshot()

    registry.advance_revision(expected_revision=revision, expected_snapshot=snapshot)

    after = registry._read()
    assert after["revision"] == revision + 1
    assert after["connections"] == payload["connections"]
    with pytest.raises(RegistryConflictError):
        registry.advance_revision(expected_revision=revision, expected_snapshot=snapshot)
    with pytest.raises(RegistryConflictError):
        registry.add_many(
            [SubscriptionConnection(
                connection_id="stale",
                name="Stale",
                tenant_id="tenant",
                subscription_id="stale-subscription",
            )],
            expected_revision=revision,
            expected_snapshot=snapshot,
        )
    assert registry._read() == after


def test_registry_create_rejects_same_revision_concurrent_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    original_write = registry.store.write
    replacement: dict[str, bytes] = {}

    def create_before_write(payload: dict, *, expected_revision: int, **kwargs) -> None:
        path = registry.store.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"version":1,"revision":0,"connections":[]}')
        replacement["body"] = path.read_bytes()
        original_write(payload, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(registry.store, "write", create_before_write)
    addition = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="new-subscription",
    )

    with pytest.raises(RegistryConflictError):
        registry.add(addition)

    assert registry.store.path.read_bytes() == replacement["body"]


@pytest.mark.parametrize("creating", [False, True])
def test_registry_lost_acknowledgment_cannot_reuse_stale_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, creating: bool
) -> None:
    registry = ConnectionRegistry(str(tmp_path / "validation"))
    if not creating:
        registry.add(SubscriptionConnection(
            connection_id="existing",
            name="Existing",
            tenant_id="tenant",
            subscription_id="existing-subscription",
        ))
    _, revision, snapshot = registry.list_with_snapshot()
    addition = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="new-subscription",
    )
    method = "create_only" if creating else "replace_if_match"
    commit = getattr(registry.store.documents, method)

    def commit_without_ack(*args, **kwargs):
        commit(*args, **kwargs)
        raise OSError("synthetic acknowledgment loss")

    monkeypatch.setattr(registry.store.documents, method, commit_without_ack)
    with pytest.raises(OSError, match="acknowledgment loss"):
        registry.add_many(
            [addition], expected_revision=revision, expected_snapshot=snapshot
        )
    committed = registry.store.path.read_bytes()

    with pytest.raises(RegistryConflictError):
        registry.add_many(
            [addition], expected_revision=revision, expected_snapshot=snapshot
        )

    assert registry.store.path.read_bytes() == committed
    assert sum(row.connection_id == "new" for row in registry.list()) == 1


def test_registry_snapshot_is_bound_to_its_original_root(tmp_path: Path) -> None:
    first = ConnectionRegistry(str(tmp_path / "first"))
    second = ConnectionRegistry(str(tmp_path / "second"))
    _, revision, snapshot = first.list_with_snapshot()
    addition = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="new-subscription",
    )

    with pytest.raises(RegistryConflictError):
        second.add_many(
            [addition], expected_revision=revision, expected_snapshot=snapshot
        )

    assert second.list() == []


def test_registry_snapshot_uses_store_location_not_constructor_label(tmp_path: Path) -> None:
    first = ConnectionRegistry("same-label", store=FileRegistryStore(str(tmp_path / "first")))
    second = ConnectionRegistry("same-label", store=FileRegistryStore(str(tmp_path / "second")))
    _, revision, snapshot = first.list_with_snapshot()
    addition = SubscriptionConnection(
        connection_id="new",
        name="New",
        tenant_id="tenant",
        subscription_id="new-subscription",
    )

    with pytest.raises(RegistryConflictError):
        second.add_many(
            [addition], expected_revision=revision, expected_snapshot=snapshot
        )

    assert second.list() == []


def test_fixture_prepare_rejects_same_revision_registry_replacement_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    original_add = lifecycle.registry.add_many
    unrelated = SubscriptionConnection(
        connection_id="unrelated",
        name="Unrelated",
        tenant_id="tenant",
        subscription_id="unrelated-subscription",
    )
    replacement: dict[str, bytes] = {}

    def replace_before_add(connections: list, **kwargs):
        path = lifecycle.registry.store.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "version": 1,
            "revision": 0,
            "connections": [unrelated.to_dict()],
        }))
        replacement["body"] = path.read_bytes()
        return original_add(connections, **kwargs)

    monkeypatch.setattr(lifecycle.registry, "add_many", replace_before_add)

    with pytest.raises(RegistryConflictError):
        lifecycle.prepare()

    assert lifecycle.registry.store.path.read_bytes() == replacement["body"]
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle._read_control()["drills"][-1]["status"] == "preparing"
    assert lifecycle.cleanup()["status"] == "recovered"
    assert lifecycle.registry.list() == [unrelated]


def test_fixture_cleanup_rejects_same_revision_content_change_after_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    original_delete = lifecycle.registry.delete_many
    state_before = lifecycle.state._read_state()
    replacement: dict[str, bytes] = {}

    def replace_before_delete(connection_ids: list, **kwargs):
        path = lifecycle.registry.store.path
        current = json.loads(path.read_text())
        current["connections"][0]["metadata"]["external_update"] = "preserve"
        path.write_text(json.dumps(current))
        replacement["body"] = path.read_bytes()
        return original_delete(connection_ids, **kwargs)

    monkeypatch.setattr(lifecycle.registry, "delete_many", replace_before_delete)

    with pytest.raises(RegistryConflictError):
        lifecycle.cleanup()

    assert lifecycle.registry.store.path.read_bytes() == replacement["body"]
    _assert_only_retirement_added(lifecycle.state._read_state(), state_before, prepared)
    assert lifecycle._read_control()["drills"][-1]["status"] == "cleaning"


@pytest.mark.parametrize("operation", ["cleanup", "sweep"])
@pytest.mark.parametrize(
    "source_id",
    ["demo", "ontology-fixture-0123456789ab-head-change"],
)
def test_legacy_v1_fixture_can_only_be_recovered_not_accepted(
    tmp_path: Path, operation: str, source_id: str
) -> None:
    _source(tmp_path, connection_id=source_id)
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    _prepare_legacy_v1_fixture(lifecycle)
    unrelated = SubscriptionConnection(
        connection_id="unrelated",
        name="Unrelated record",
        tenant_id="other-tenant",
        subscription_id="other-subscription",
    )
    lifecycle.registry.add(unrelated)
    source_before = lifecycle.source_registry._read()
    evidence = summarize_lifecycle_documents(
        fixture=lifecycle._read_control(),
        registry=lifecycle.registry._read(),
        state=lifecycle.state._read_state(),
    )
    assert evidence["registry"]["fixture_bindings_verified"] is False
    with pytest.raises(EvidenceError, match="prepare_fixture_binding_invalid"):
        derive_prepare_evidence({"facts": evidence}, now=NOW)

    if operation == "cleanup":
        result = lifecycle.cleanup()
    else:
        clock[0] += timedelta(hours=3)
        assert lifecycle.sweep_expired() == {"swept": 1}
        result = lifecycle._read_control()["drills"][-1]

    assert result["status"] == "recovered"
    assert result["receipts"][-1]["event"] == "recovered"
    assert lifecycle.registry.list() == [unrelated]
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle.source_registry._read() == source_before
    after = summarize_lifecycle_documents(
        fixture=lifecycle._read_control(),
        registry=lifecycle.registry._read(),
        state=lifecycle.state._read_state(),
    )
    with pytest.raises(EvidenceError, match="cleanup_precondition_unavailable"):
        derive_cleanup_evidence({"facts": evidence}, {"facts": after})


@pytest.mark.parametrize("failure_point", ["intent", "registry", "epoch", "control"])
@pytest.mark.parametrize("lost_ack", [False, True])
def test_legacy_v1_cleanup_recovers_after_interruption(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_point: str,
    lost_ack: bool,
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    _prepare_legacy_v1_fixture(lifecycle)
    source_before = lifecycle.source_registry._read()
    if failure_point == "registry":
        target = lifecycle.registry
        method = "delete_many"
    elif failure_point == "epoch":
        target = lifecycle.state
        method = "remove_fixture_epoch"
    else:
        target = lifecycle
        method = "_write_control"
    original = getattr(target, method)

    def interrupt(*args: object, **kwargs: object) -> object:
        if failure_point in {"intent", "control"}:
            control = args[0]
            assert isinstance(control, dict)
            expected_status = "cleaning" if failure_point == "intent" else "recovered"
            if control["drills"][-1]["status"] != expected_status:
                return original(*args, **kwargs)
        if lost_ack:
            original(*args, **kwargs)
        raise OSError("injected cleanup failure")

    monkeypatch.setattr(target, method, interrupt)
    with pytest.raises(OSError, match="injected cleanup failure"):
        lifecycle.cleanup()
    interrupted = lifecycle._read_control()["drills"][-1]
    expected_status = (
        "prepared"
        if failure_point == "intent" and not lost_ack
        else "recovered"
        if failure_point == "control" and lost_ack
        else "cleaning"
    )
    assert interrupted["status"] == expected_status

    monkeypatch.setattr(target, method, original)
    result = interrupted if expected_status == "recovered" else lifecycle.cleanup()
    assert result["status"] == "recovered"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle.source_registry._read() == source_before


def test_legacy_v1_expired_fixture_cannot_be_renewed_as_current(
    tmp_path: Path,
) -> None:
    _source(tmp_path)
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    _prepare_legacy_v1_fixture(lifecycle)
    clock[0] += timedelta(hours=3)
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    control_before = lifecycle._read_control()

    with pytest.raises(RuntimeError, match="legacy fixture requires cleanup"):
        lifecycle.prepare()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before
    assert lifecycle._read_control() == control_before


def test_legacy_v1_cleanup_rejects_nongenerated_prefixed_id_before_writes(
    tmp_path: Path,
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    _prepare_legacy_v1_fixture(lifecycle, first_id="ontology-fixture-unrelated")
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    control_before = lifecycle._read_control()

    with pytest.raises(RuntimeError, match="legacy fixture.*identity"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before
    assert lifecycle._read_control() == control_before


def test_source_bound_fixture_rejects_nongenerated_prefixed_id(
    tmp_path: Path,
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    control = lifecycle._read_control()
    record = control["drills"][-1]
    record["connection_ids"][0] = "ontology-fixture-unrelated"
    record["connection_set_hash"] = _hash_json(record["connection_ids"])
    lifecycle._write_control(control)
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    control_before = lifecycle._read_control()

    with pytest.raises(RuntimeError, match="fixture generated identity"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before
    assert lifecycle._read_control() == control_before


@pytest.mark.parametrize(
    "tamper",
    ["owner", "fence", "membership", "source_mode", "record_lineage",
     "credential", "subscription", "role", "source_lineage", "partial",
     "duplicate", "case_changed"],
)
def test_legacy_v1_cleanup_rejects_changed_bindings_before_writes(
    tmp_path: Path, tamper: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = _prepare_legacy_v1_fixture(lifecycle)
    first_id = prepared["connection_ids"][0]
    if tamper in {"owner", "fence", "membership", "source_mode", "record_lineage"}:
        control = lifecycle._read_control()
        if tamper == "owner":
            control["drills"][-1]["owner_hash"] = "different-owner"
        elif tamper == "fence":
            control["last_fence"] += 1
        elif tamper == "membership":
            control["drills"][-1]["connection_set_hash"] = "different-membership"
        else:
            key = "source_mirror_mode" if tamper == "source_mode" else "source_connection_hash"
            control["drills"][-1][key] = "unexpected"
        lifecycle._write_control(control)
    elif tamper == "partial":
        lifecycle.registry.delete(first_id)
    elif tamper == "duplicate":
        _insert_raw_alias(lifecycle.registry, first_id, "case")
    elif tamper == "case_changed":
        payload = lifecycle.registry._read()
        revision = payload["revision"]
        payload["connections"][0]["connection_id"] = first_id.upper()
        payload["revision"] = revision + 1
        lifecycle.registry.store.write(payload, expected_revision=revision)
    else:
        connection = lifecycle.registry.get(first_id)
        if tamper == "credential":
            assert connection.credential is not None
            connection = replace(
                connection,
                credential=replace(connection.credential, client_id="different-owner"),
            )
        elif tamper == "subscription":
            connection = replace(connection, subscription_id="different-subscription")
        else:
            key = "fixture_role" if tamper == "role" else "source_connection_hash"
            connection = replace(
                connection, metadata={**connection.metadata, key: "different"}
            )
        lifecycle.registry.save(connection)
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    control_before = lifecycle._read_control()

    with pytest.raises((PermissionError, RuntimeError)):
        lifecycle.cleanup()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before
    assert lifecycle._read_control() == control_before


@pytest.mark.parametrize(
    "field",
    ["drill_hash", "owner_hash", "fence", "connection_set_hash", "epoch_id",
     "template_hash", "connection_hashes", "epoch_hash"],
)
def test_legacy_v1_cleanup_rejects_changed_recovery_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    _prepare_legacy_v1_fixture(lifecycle)
    delete_many = lifecycle.registry.delete_many

    def interrupt(*_args: object, **_kwargs: object) -> None:
        raise OSError("injected registry failure")

    monkeypatch.setattr(lifecycle.registry, "delete_many", interrupt)
    with pytest.raises(OSError, match="injected registry failure"):
        lifecycle.cleanup()
    monkeypatch.setattr(lifecycle.registry, "delete_many", delete_many)
    control = lifecycle._read_control()
    intent = control["drills"][-1]["cleanup_intent"]
    if field == "fence":
        intent[field] += 1
    elif field == "connection_hashes":
        intent[field][0] = "0" * 64
    else:
        intent[field] = "0" * 64
    lifecycle._write_control(control)
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    control_before = lifecycle._read_control()

    with pytest.raises(RuntimeError, match="fixture"):
        lifecycle.cleanup()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before
    assert lifecycle._read_control() == control_before


@pytest.mark.parametrize("stage", ["before_cleanup", "after_registry_deletion"])
def test_legacy_v1_downgrade_cannot_bypass_current_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    if stage == "after_registry_deletion":
        remove_epoch = lifecycle.state.remove_fixture_epoch

        def interrupt(*_args: object, **_kwargs: object) -> None:
            raise OSError("injected epoch failure")

        monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", interrupt)
        with pytest.raises(OSError, match="injected epoch failure"):
            lifecycle.cleanup()
        monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", remove_epoch)

    control = lifecycle._read_control()
    record = control["drills"][-1]
    record["template_hash"] = _hash_json(
        {"roles": LEGACY_ROLES, "count": 3, "version": 1}
    )
    del record["source_connection_hash"]
    del record["source_mirror_mode"]
    lifecycle._write_control(control)
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    control_before = lifecycle._read_control()

    with pytest.raises(RuntimeError, match="fixture (source lineage|cleanup intent)"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before
    assert lifecycle._read_control() == control_before


@pytest.mark.parametrize("epoch_status", ["active", "drained"])
def test_source_bound_prepare_refuses_existing_scheduler_epoch_before_writes(
    tmp_path: Path, epoch_status: str
) -> None:
    _source(tmp_path, connection_id="demo")
    lifecycle = _lifecycle(tmp_path, [NOW])
    epoch = lifecycle.state.ensure_eligible_epoch(
        member_ids=["unrelated"],
        registry_revision=1,
        registry_hash=_hash_json(["unrelated"]),
        now=NOW,
    )
    if epoch_status == "drained":
        lifecycle.state.record_epoch_outcome(
            epoch["epoch_id"], "unrelated", outcome="succeeded", now=NOW
        )
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RuntimeError, match="fixture scheduler epoch.*empty"):
        lifecycle.prepare()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_source_bound_prepare_does_not_bind_a_concurrent_unrelated_epoch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    ensure_epoch = lifecycle.state.ensure_eligible_epoch

    def create_unrelated_epoch_first(*args: object, **kwargs: object) -> dict:
        ensure_epoch(
            member_ids=["unrelated"],
            registry_revision=1,
            registry_hash=_hash_json(["unrelated"]),
            now=NOW,
        )
        return ensure_epoch(*args, **kwargs)

    monkeypatch.setattr(lifecycle.state, "ensure_eligible_epoch", create_unrelated_epoch_first)
    with pytest.raises(RuntimeError, match="fixture scheduler epoch.*changed"):
        lifecycle.prepare()

    assert lifecycle._read_control()["drills"][-1]["status"] == "preparing"
    assert lifecycle.state.active_or_latest_epoch()["member_order"] == ["unrelated"]
    assert len(lifecycle.registry.list()) == 3
    assert lifecycle.source_registry._read() == source_before
    with pytest.raises(RunClaimConflict, match="fixture_epoch_namespace_changed"):
        lifecycle.cleanup()
    assert lifecycle.state.active_or_latest_epoch()["member_order"] == ["unrelated"]
    assert len(lifecycle.registry.list()) == 3


def test_cleanup_refuses_an_epoch_with_an_unordered_extra_member(tmp_path: Path) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_path = tmp_path / "state" / "ontology" / "coordinator-state.json"
    document = json.loads(state_path.read_text(encoding="utf-8"))
    document["eligible_epochs"][0]["members"]["unrelated"] = {
        "connection_id": "unrelated",
        "outcome": "pending",
    }
    state_path.write_text(json.dumps(document), encoding="utf-8")
    damaged_state = state_path.read_bytes()

    with pytest.raises((TypeError, ValueError), match="(?i)eligible"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert state_path.read_bytes() == damaged_state


@pytest.mark.parametrize("concurrent_change", ["registry", "epoch"])
def test_source_bound_prepare_rechecks_snapshots_before_control_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, concurrent_change: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    ensure_epoch = lifecycle.state.ensure_eligible_epoch

    def create_epoch_then_change(*args: object, **kwargs: object) -> dict:
        epoch = ensure_epoch(*args, **kwargs)
        if concurrent_change == "registry":
            lifecycle.registry.add(
                SubscriptionConnection(
                    connection_id="unrelated",
                    name="Unrelated record",
                    tenant_id="other-tenant",
                    subscription_id="other-subscription",
                )
            )
        else:
            lifecycle.state.record_epoch_outcome(
                epoch["epoch_id"],
                epoch["member_order"][0],
                outcome="succeeded",
                now=NOW,
            )
        return epoch

    monkeypatch.setattr(lifecycle.state, "ensure_eligible_epoch", create_epoch_then_change)
    with pytest.raises(RuntimeError, match=f"fixture .*{concurrent_change}.*changed"):
        lifecycle.prepare()

    assert lifecycle._read_control()["drills"][-1]["status"] == "preparing"
    assert lifecycle.source_registry._read() == source_before
    if concurrent_change == "epoch":
        with pytest.raises(RuntimeError, match="fixture preparation epoch changed"):
            lifecycle.cleanup()
        assert len(lifecycle.registry.list()) == 3
    else:
        assert lifecycle.cleanup()["status"] == "recovered"
        assert [row.connection_id for row in lifecycle.registry.list()] == ["unrelated"]


@pytest.mark.parametrize("existing_id", ["demo", "DEMO", "DeMo"])
def test_source_bound_prepare_leaves_existing_source_named_validation_record_untouched(
    tmp_path: Path, existing_id: str
) -> None:
    source = _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    unrelated = lifecycle.registry.add(
        SubscriptionConnection(
            connection_id=existing_id,
            name="Unrelated validation record",
            tenant_id="other-tenant",
            subscription_id="other-subscription",
        )
    )
    source_before = lifecycle.source_registry._read()
    prepared = lifecycle.prepare()

    assert prepared["source_connection_hash"] == _hash_json(source.connection_id)
    assert source.connection_id not in prepared["connection_ids"]
    assert lifecycle.registry.get(unrelated.connection_id) == unrelated
    assert lifecycle.source_registry._read() == source_before
    cleaned = lifecycle.cleanup()
    assert cleaned["status"] == "cleaned"
    assert lifecycle.registry.list() == [unrelated]
    assert lifecycle.source_registry._read() == source_before


def test_source_bound_prepare_refuses_a_source_id_added_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    state_before = lifecycle.state._read_state()
    add_many = lifecycle.registry.add_many
    injected_connection_id = ""

    def add_with_concurrent_alias(
        connections: list[SubscriptionConnection],
        *,
        expected_revision: int,
        **kwargs,
    ) -> list[SubscriptionConnection]:
        nonlocal injected_connection_id
        injected_connection_id = connections[0].connection_id.upper()
        lifecycle.registry.add(
            SubscriptionConnection(
                connection_id=injected_connection_id,
                name="Concurrent validation record",
                tenant_id="other-tenant",
                subscription_id="other-subscription",
            )
        )
        return add_many(connections, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(lifecycle.registry, "add_many", add_with_concurrent_alias)

    with pytest.raises(RegistryConflictError, match="revision"):
        lifecycle.prepare()

    assert [row.connection_id for row in lifecycle.registry.list()] == [
        injected_connection_id
    ]
    assert lifecycle.source_registry._read() == source_before
    assert lifecycle._read_control()["drills"][-1]["status"] == "preparing"
    assert lifecycle.state._read_state() == state_before
    with pytest.raises(RuntimeError, match="partial fixture connection set"):
        lifecycle.cleanup()
    assert [row.connection_id for row in lifecycle.registry.list()] == [
        injected_connection_id
    ]


@pytest.mark.parametrize("existing_id", ["ONTOLOGY-FIXTURE-existing", "Ontology-Fixture-other"])
def test_source_bound_prepare_rejects_case_variant_fixture_namespace(
    tmp_path: Path, existing_id: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.registry.add(
        SubscriptionConnection(
            connection_id=existing_id,
            name="Existing reserved record",
            tenant_id="other-tenant",
            subscription_id="other-subscription",
        )
    )
    registry_before = lifecycle.registry._read()

    with pytest.raises(RuntimeError, match="fixture namespace must be empty"):
        lifecycle.prepare()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control()["drills"] == []


def test_source_bound_renew_rejects_a_case_insensitive_fixture_alias(
    tmp_path: Path,
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    prepared = lifecycle.prepare()
    _insert_raw_alias(lifecycle.registry, prepared["connection_ids"][0], "case")
    clock[0] += timedelta(hours=3)
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RuntimeError, match="connection identity is ambiguous"):
        lifecycle.prepare()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_fixture_cleanup_rejects_a_case_insensitive_alias_before_deletion(
    tmp_path: Path,
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    _insert_raw_alias(lifecycle.registry, prepared["connection_ids"][0], "case")
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RuntimeError, match="connection identity is ambiguous"):
        lifecycle.cleanup()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def _insert_raw_alias(
    registry: ConnectionRegistry, connection_id: str, alias_kind: str
) -> None:
    payload = registry._read()
    revision = int(payload["revision"])
    row = next(
        row for row in payload["connections"] if row["connection_id"] == connection_id
    )
    alias = copy.deepcopy(row)
    if alias_kind == "whitespace":
        alias["connection_id"] = f" {connection_id} "
    elif alias_kind == "case":
        alias["connection_id"] = connection_id.upper()
    elif alias_kind == "legacy":
        del alias["connection_id"]
        alias["connectionId"] = connection_id
    payload["connections"].append(alias)
    payload["revision"] = revision + 1
    registry.store.write(payload, expected_revision=revision)


@pytest.mark.parametrize("require_unique", [False, True])
def test_registry_unique_id_mode_controls_case_variant_insertion(
    tmp_path: Path, require_unique: bool
) -> None:
    registry = ConnectionRegistry(str(tmp_path), require_unique_ids=require_unique)
    original = SubscriptionConnection(
        connection_id="demo",
        name="Original",
        tenant_id="first-tenant",
        subscription_id="first-subscription",
    )
    alias = replace(
        original,
        connection_id="DEMO",
        tenant_id="other-tenant",
        subscription_id="other-subscription",
    )
    registry.add(original)
    if require_unique:
        with pytest.raises(DuplicateConnectionError, match="already exists"):
            registry.add(alias)
        assert registry.list() == [original]
    else:
        registry.add(alias)
        assert {row.connection_id for row in registry.list()} == {"demo", "DEMO"}


@pytest.mark.parametrize("alias_kind", ["exact", "whitespace", "legacy", "case"])
@pytest.mark.parametrize("operation", ["renew", "cleanup", "sweep"])
def test_fixture_operations_reject_raw_duplicate_ids_before_writes(
    tmp_path: Path, alias_kind: str, operation: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    prepared = lifecycle.prepare()
    _insert_raw_alias(lifecycle.registry, prepared["connection_ids"][0], alias_kind)
    clock[0] += timedelta(hours=3)
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RuntimeError, match="connection identity is ambiguous"):
        if operation == "renew":
            lifecycle.prepare()
        elif operation == "cleanup":
            lifecycle.cleanup()
        else:
            lifecycle.sweep_expired()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


@pytest.mark.parametrize("alias_kind", ["exact", "whitespace", "legacy", "case"])
def test_source_bound_prepare_rejects_raw_duplicate_source_ids_before_writes(
    tmp_path: Path, alias_kind: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    _insert_raw_alias(lifecycle.source_registry, "demo", alias_kind)
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RuntimeError, match="connection identity is ambiguous"):
        lifecycle.prepare()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_fixture_cleanup_rejects_registry_change_after_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    validate = lifecycle._validate_fixture_record
    changed_snapshot: dict[str, object] = {}

    def validate_then_change(control: dict, record: dict) -> tuple[int, list[str], str]:
        validated = validate(control, record)
        connection = lifecycle.registry.get(prepared["connection_ids"][-1])
        lifecycle.registry.save(
            replace(
                connection,
                metadata={**connection.metadata, "fixture_owner_hash": "different-owner"},
            )
        )
        changed_snapshot["registry"] = lifecycle.registry._read()
        changed_snapshot["control"] = lifecycle._read_control()
        changed_snapshot["state"] = lifecycle.state._read_state()
        return validated

    monkeypatch.setattr(lifecycle, "_validate_fixture_record", validate_then_change)

    with pytest.raises(RuntimeError, match="revision"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == changed_snapshot["registry"]
    control_after = lifecycle._read_control()
    _assert_cleanup_intent(control_after, changed_snapshot["control"])
    state_after = lifecycle.state._read_state()
    _assert_only_retirement_added(state_after, changed_snapshot["state"], prepared)
    with pytest.raises(PermissionError, match="fixture connection ownership"):
        lifecycle.cleanup()
    assert lifecycle.registry._read() == changed_snapshot["registry"]
    assert lifecycle._read_control() == control_after
    assert lifecycle.state._read_state() == state_after


def test_fixture_cleanup_rejects_a_concurrent_write_at_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    write = lifecycle.registry.store.write
    changed_snapshot: dict[str, object] = {}
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    def concurrent_write(payload: dict, *, expected_revision: int, **kwargs) -> None:
        changed = lifecycle.registry._read()
        changed["connections"][-1]["metadata"]["fixture_owner_hash"] = "different-owner"
        changed["revision"] = expected_revision + 1
        write(changed, expected_revision=expected_revision)
        changed_snapshot["registry"] = lifecycle.registry._read()
        write(payload, expected_revision=expected_revision, **kwargs)

    monkeypatch.setattr(lifecycle.registry.store, "write", concurrent_write)

    with pytest.raises(RegistryConflictError, match="revision"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == changed_snapshot["registry"]
    control_after = lifecycle._read_control()
    _assert_cleanup_intent(control_after, control_before)
    state_after = lifecycle.state._read_state()
    _assert_only_retirement_added(state_after, state_before, prepared)
    with pytest.raises(PermissionError, match="fixture connection ownership"):
        lifecycle.cleanup()
    assert lifecycle.registry._read() == changed_snapshot["registry"]
    assert lifecycle._read_control() == control_after
    assert lifecycle.state._read_state() == state_after


def test_fixture_cleanup_preserves_unrelated_records_in_one_registry_update(
    tmp_path: Path,
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    unrelated = SubscriptionConnection(
        connection_id="unrelated",
        name="Unrelated record",
        tenant_id="other-tenant",
        subscription_id="other-subscription",
    )
    lifecycle.registry.add(unrelated)
    revision = lifecycle.registry.revision()

    lifecycle.cleanup()

    assert lifecycle.registry.list() == [unrelated]
    assert lifecycle.registry.revision() == revision + 1


@pytest.mark.parametrize("failure_point", ["registry", "epoch", "control"])
def test_interrupted_fixture_cleanup_can_recover_without_claiming_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    prepared = lifecycle.prepare()
    unrelated = SubscriptionConnection(
        connection_id="unrelated",
        name="Unrelated record",
        tenant_id="other-tenant",
        subscription_id="other-subscription",
    )
    lifecycle.registry.add(unrelated)

    if failure_point == "registry":
        target = lifecycle.registry
        method = "delete_many"
    elif failure_point == "epoch":
        target = lifecycle.state
        method = "remove_fixture_epoch"
    else:
        target = lifecycle
        method = "_write_control"
    original = getattr(target, method)

    def fail_at_selected_step(*args: object, **kwargs: object) -> object:
        if failure_point == "control":
            control = args[0]
            assert isinstance(control, dict)
            if control["drills"][-1]["status"] == "cleaning":
                return original(*args, **kwargs)
        raise OSError(f"injected {failure_point} failure")

    monkeypatch.setattr(target, method, fail_at_selected_step)
    with pytest.raises(OSError, match=f"injected {failure_point} failure"):
        lifecycle.cleanup()
    interrupted = lifecycle._read_control()["drills"][-1]
    assert interrupted["status"] == "cleaning"
    assert interrupted["connection_ids"] == prepared["connection_ids"]
    assert lifecycle.source_registry._read() == source_before

    monkeypatch.setattr(target, method, original)
    recovered = lifecycle.cleanup()

    assert recovered["status"] == "recovered"
    assert [receipt["event"] for receipt in recovered["receipts"]] == [
        "prepared",
        "recovered",
    ]
    assert lifecycle.registry.list() == [unrelated]
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle.source_registry._read() == source_before


@pytest.mark.parametrize("failure_point", ["registry", "epoch"])
def test_cleanup_recovers_when_write_commits_but_acknowledgment_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    lifecycle.prepare()
    target = lifecycle.registry if failure_point == "registry" else lifecycle.state
    method = "delete_many" if failure_point == "registry" else "remove_fixture_epoch"
    original = getattr(target, method)

    def write_then_fail(*args: object, **kwargs: object) -> None:
        original(*args, **kwargs)
        raise OSError("injected lost acknowledgment")

    monkeypatch.setattr(target, method, write_then_fail)
    with pytest.raises(OSError, match="injected lost acknowledgment"):
        lifecycle.cleanup()
    assert lifecycle._read_control()["drills"][-1]["status"] == "cleaning"

    monkeypatch.setattr(target, method, original)
    assert lifecycle.cleanup()["status"] == "recovered"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle.source_registry._read() == source_before


def test_expired_sweep_recovers_interrupted_cleanup_and_blocks_new_prepare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    prepared = lifecycle.prepare()
    remove_epoch = lifecycle.state.remove_fixture_epoch

    def interrupted(*_args: object, **_kwargs: object) -> None:
        raise OSError("injected epoch failure")

    monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", interrupted)
    with pytest.raises(OSError, match="injected epoch failure"):
        lifecycle.cleanup()
    monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", remove_epoch)
    with pytest.raises(RuntimeError, match="fixture cleanup is incomplete"):
        lifecycle.prepare()

    clock[0] = datetime.fromisoformat(prepared["expires_at"]) + timedelta(seconds=1)
    assert lifecycle.sweep_expired() == {"swept": 1}
    assert lifecycle._read_control()["drills"][-1]["status"] == "recovered"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None


def test_cleanup_recovery_rejects_a_partially_missing_fixture_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    delete_many = lifecycle.registry.delete_many

    def interrupted(*_args: object, **_kwargs: object) -> object:
        raise OSError("injected registry failure")

    monkeypatch.setattr(lifecycle.registry, "delete_many", interrupted)
    with pytest.raises(OSError, match="injected registry failure"):
        lifecycle.cleanup()
    monkeypatch.setattr(lifecycle.registry, "delete_many", delete_many)
    lifecycle.registry.delete(prepared["connection_ids"][0])
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RuntimeError, match="partial.*fixture|fixture.*partial"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_cleanup_recovery_rejects_boolean_intent_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    delete_many = lifecycle.registry.delete_many

    def interrupt(*_args: object, **_kwargs: object) -> None:
        raise OSError("cleanup interrupted")

    monkeypatch.setattr(lifecycle.registry, "delete_many", interrupt)
    with pytest.raises(OSError, match="cleanup interrupted"):
        lifecycle.cleanup()
    monkeypatch.setattr(lifecycle.registry, "delete_many", delete_many)
    control = lifecycle._read_control()
    control["drills"][-1]["cleanup_intent"]["fence"] = True
    lifecycle._write_control(control)
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RuntimeError, match="fixture cleanup intent changed"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before


@pytest.mark.parametrize(
    "tamper",
    [
        "owner", "fence", "intent", "membership", "nonfixture",
        "metadata", "source_lineage", "connection_payload", "intent_connection_hash",
        "intent_epoch_hash", "epoch", "template",
    ],
)
def test_cleanup_recovery_rejects_changed_ownership_before_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tamper: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    delete_many = lifecycle.registry.delete_many

    def interrupted(*_args: object, **_kwargs: object) -> object:
        raise OSError("injected registry failure")

    monkeypatch.setattr(lifecycle.registry, "delete_many", interrupted)
    with pytest.raises(OSError, match="injected registry failure"):
        lifecycle.cleanup()
    monkeypatch.setattr(lifecycle.registry, "delete_many", delete_many)

    if tamper in {"metadata", "source_lineage"}:
        connection = lifecycle.registry.get(prepared["connection_ids"][0])
        key = (
            "source_connection_hash"
            if tamper == "source_lineage"
            else "fixture_owner_hash"
        )
        lifecycle.registry.save(
            replace(
                connection,
                metadata={**connection.metadata, key: "different-owner"},
            )
        )
    elif tamper == "connection_payload":
        connection = lifecycle.registry.get(prepared["connection_ids"][0])
        lifecycle.registry.save(replace(connection, subscription_id="different-subscription"))
    elif tamper == "epoch":
        lifecycle.state.remove_fixture_epoch(
            prepared["epoch_id"],
            expected_member_ids=prepared["connection_ids"],
            now=NOW,
        )
    else:
        control = lifecycle._read_control()
        record = control["drills"][-1]
        if tamper == "owner":
            record["owner_hash"] = "different-owner"
        elif tamper == "fence":
            control["last_fence"] += 1
        elif tamper == "intent":
            record["cleanup_intent"]["fence"] += 1
        elif tamper == "intent_connection_hash":
            record["cleanup_intent"]["connection_hashes"][0] = "0" * 64
        elif tamper == "intent_epoch_hash":
            record["cleanup_intent"]["epoch_hash"] = "0" * 64
        elif tamper == "membership":
            record["connection_set_hash"] = "different-membership"
        elif tamper == "template":
            record["template_hash"] = "different-template"
        else:
            record["connection_ids"][0] = "demo"
        lifecycle._write_control(control)

    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()
    with pytest.raises((PermissionError, RuntimeError), match="fixture"):
        lifecycle.cleanup()
    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_cleanup_rejects_an_epoch_change_before_registry_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    registry_before = lifecycle.registry._read()
    confirm = lifecycle._confirm_cleanup_control
    changed = False

    def change_epoch_then_confirm(control: dict) -> None:
        nonlocal changed
        if not changed:
            changed = True
            lifecycle.state.record_epoch_outcome(
                prepared["epoch_id"],
                prepared["connection_ids"][0],
                outcome="succeeded",
                now=NOW,
            )
        confirm(control)

    monkeypatch.setattr(lifecycle, "_confirm_cleanup_control", change_epoch_then_confirm)
    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        lifecycle.cleanup()
    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state.active_or_latest_epoch()["epoch_id"] == prepared["epoch_id"]
    assert lifecycle._read_control()["drills"][-1]["status"] == "cleaning"


def test_cleanup_rejects_an_epoch_change_at_removal_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    remove_epoch = lifecycle.state.remove_fixture_epoch

    def change_epoch_then_remove(*args: object, **kwargs: object) -> None:
        lifecycle.state.record_epoch_outcome(
            prepared["epoch_id"],
            prepared["connection_ids"][0],
            outcome="succeeded",
            now=NOW,
        )
        remove_epoch(*args, **kwargs)

    monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", change_epoch_then_remove)
    with pytest.raises(RunClaimConflict, match="fixture_connection_retired"):
        lifecycle.cleanup()
    assert lifecycle.state.active_or_latest_epoch()["epoch_id"] == prepared["epoch_id"]
    assert lifecycle._read_control()["drills"][-1]["status"] == "cleaning"


def test_cleanup_does_not_claim_an_epoch_removed_by_another_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    delete_many = lifecycle.registry.delete_many

    def delete_then_remove_epoch(*args: object, **kwargs: object) -> object:
        deleted = delete_many(*args, **kwargs)
        lifecycle.state.remove_fixture_epoch(
            prepared["epoch_id"],
            expected_member_ids=prepared["connection_ids"],
            now=NOW,
        )
        return deleted

    monkeypatch.setattr(lifecycle.registry, "delete_many", delete_then_remove_epoch)
    with pytest.raises(RuntimeError, match="fixture scheduler epoch.*disappeared"):
        lifecycle.cleanup()
    assert lifecycle._read_control()["drills"][-1]["status"] == "cleaning"
    monkeypatch.setattr(lifecycle.registry, "delete_many", delete_many)
    assert lifecycle.cleanup()["status"] == "recovered"


@pytest.mark.parametrize("stage", ["registry", "epoch"])
def test_cleanup_requires_each_deletion_to_be_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    source_before = lifecycle.source_registry._read()
    if stage == "registry":
        def pretend_delete(ids: list[str], *, expected_revision: int, **_kwargs) -> list:
            assert expected_revision == lifecycle.registry.revision()
            return [lifecycle.registry.get(connection_id) for connection_id in ids]

        monkeypatch.setattr(lifecycle.registry, "delete_many", pretend_delete)
    else:
        def pretend_remove(*_args: object, **_kwargs: object) -> None:
            return None

        monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", pretend_remove)

    with pytest.raises(RuntimeError, match=f"fixture .*{stage}.*not.*empty"):
        lifecycle.cleanup()
    assert lifecycle._read_control()["drills"][-1]["status"] == "cleaning"
    assert lifecycle.state.active_or_latest_epoch() is not None
    assert lifecycle.source_registry._read() == source_before


def test_cleanup_stops_before_epoch_removal_if_control_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    prepared = lifecycle.prepare()
    source_before = lifecycle.source_registry._read()
    delete_many = lifecycle.registry.delete_many

    def delete_then_change_control(*args: object, **kwargs: object) -> object:
        result = delete_many(*args, **kwargs)
        control = lifecycle._read_control()
        control["last_fence"] += 1
        lifecycle._write_control(control)
        return result

    monkeypatch.setattr(lifecycle.registry, "delete_many", delete_then_change_control)
    with pytest.raises(RuntimeError, match="fixture cleanup control changed"):
        lifecycle.cleanup()
    assert lifecycle.state.active_or_latest_epoch()["epoch_id"] == prepared["epoch_id"]
    assert lifecycle._read_control()["drills"][-1]["status"] == "cleaning"
    assert lifecycle.source_registry._read() == source_before


def test_fixture_cleanup_rejects_unrelated_raw_duplicate_before_any_write(
    tmp_path: Path,
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    lifecycle.registry.add(
        SubscriptionConnection(
            connection_id="unrelated",
            name="Unrelated record",
            tenant_id="other-tenant",
            subscription_id="other-subscription",
        )
    )
    _insert_raw_alias(lifecycle.registry, "unrelated", "whitespace")
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RegistryConflictError, match="connection identity is ambiguous"):
        lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


@pytest.mark.parametrize("operation", ["prepare", "cleanup"])
def test_fixture_rejects_unidentifiable_validation_row_before_any_write(
    tmp_path: Path, operation: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    if operation == "cleanup":
        lifecycle.prepare()
    payload = lifecycle.registry._read()
    revision = int(payload.get("revision") or 0)
    payload.setdefault("connections", []).append({"unrecognized": "preserve-me"})
    payload["revision"] = revision + 1
    lifecycle.registry.store.write(payload, expected_revision=revision)
    registry_before = lifecycle.registry._read()
    source_before = lifecycle.source_registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RegistryConflictError, match="connection without an ID"):
        if operation == "prepare":
            lifecycle.prepare()
        else:
            lifecycle.cleanup()

    assert lifecycle.registry._read() == registry_before
    assert lifecycle.source_registry._read() == source_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_fixture_prepare_rejects_unidentifiable_source_row_before_any_write(
    tmp_path: Path,
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    payload = lifecycle.source_registry._read()
    revision = payload["revision"]
    payload["connections"].append({"unrecognized": "preserve-me"})
    payload["revision"] = revision + 1
    lifecycle.source_registry.store.write(payload, expected_revision=revision)
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(RegistryConflictError, match="connection without an ID"):
        lifecycle.prepare()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


@pytest.mark.parametrize("operation", ["prepare", "cleanup"])
def test_fixture_rejects_corrupt_registry_before_any_write(
    tmp_path: Path, operation: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [NOW])
    if operation == "cleanup":
        lifecycle.prepare()
    path = tmp_path / "validation" / "state" / "subscription_connections.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"connections": [')
    source_before = lifecycle.source_registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises(json.JSONDecodeError):
        if operation == "prepare":
            lifecycle.prepare()
        else:
            lifecycle.cleanup()

    assert path.read_text() == '{"connections": ['
    assert lifecycle.source_registry._read() == source_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


@pytest.mark.parametrize("invalid", [None, {}, "not-a-list"])
def test_fixture_rejects_invalid_registry_collection_before_any_write(
    tmp_path: Path, invalid: object
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    payload = {"revision": 1, "connections": invalid}
    lifecycle.registry.store.write(payload, expected_revision=0)

    with pytest.raises(RegistryConflictError, match="connections must be a list"):
        lifecycle.prepare()

    assert lifecycle.registry._read() == payload
    assert lifecycle._read_control()["drills"] == []


def test_registry_write_does_not_replace_corrupt_json_in_default_mode(
    tmp_path: Path,
) -> None:
    registry = ConnectionRegistry(str(tmp_path))
    path = tmp_path / "state" / "subscription_connections.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"connections": [')
    connection = SubscriptionConnection(
        connection_id="demo",
        name="Synthetic",
        tenant_id="tenant",
        subscription_id="subscription",
    )

    with pytest.raises(json.JSONDecodeError):
        registry.add(connection)

    assert path.read_text() == '{"connections": ['


def test_strict_onelake_registry_propagates_unreadable_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/registry"
    store = OneLakeRegistryStore(root)
    registry = ConnectionRegistry(root, store=store, require_unique_ids=True)

    def unreadable(_name: str) -> dict:
        raise ValueError("synthetic malformed document")

    monkeypatch.setattr(store.documents, "read_or_raise", unreadable)
    with pytest.raises(ValueError, match="synthetic malformed document"):
        registry.list()


def test_local_registry_compare_and_swap_serializes_concurrent_writers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stores = [FileRegistryStore(str(tmp_path)), FileRegistryStore(str(tmp_path))]
    stores[0].write({"revision": 1, "connections": []}, expected_revision=0)
    start = threading.Barrier(2)
    reads = threading.Barrier(2)

    for store in stores:
        read = store.read_or_raise

        def delayed_read(read=read):
            payload = read()
            reads.wait(timeout=3)
            return payload

        monkeypatch.setattr(store, "read_or_raise", delayed_read)

    def update(index: int) -> str:
        start.wait(timeout=3)
        try:
            stores[index].write(
                {"revision": 2, "connections": [], "writer": index},
                expected_revision=1,
            )
        except RegistryStoreConflictError:
            return "conflict"
        return "written"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, (0, 1)))

    assert sorted(results) == ["conflict", "written"]
    assert stores[0].read()["revision"] == 2


@pytest.mark.parametrize("command", ["cleanup", "sweep"])
@pytest.mark.parametrize(
    "tamper",     [
        "owner", "fence", "drill", "role", "inactive", "missing",
        "epoch", "membership", "template",
    ]
)
def test_fixture_cleanup_rejects_changed_bindings_before_deletion(
    tmp_path: Path, command: str, tamper: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    prepared = lifecycle.prepare()
    connection_id = prepared["connection_ids"][0]
    if tamper in {"owner", "fence", "epoch", "membership", "template"}:
        control = lifecycle._read_control()
        record = control["drills"][-1]
        if tamper == "owner":
            record["owner_hash"] = "other-owner"
        elif tamper == "fence":
            control["last_fence"] += 1
        elif tamper == "epoch":
            record["epoch_id"] = "other-epoch"
        elif tamper == "template":
            record["template_hash"] = "wrong-template"
        else:
            record["connection_set_hash"] = "wrong-membership"
        lifecycle._write_control(control)
    elif tamper == "missing":
        lifecycle.registry.delete(connection_id)
    else:
        connection = lifecycle.registry.get(connection_id)
        if tamper == "inactive":
            connection = replace(connection, is_active=False)
        else:
            metadata = dict(connection.metadata)
            metadata["fixture_drill_hash" if tamper == "drill" else "fixture_role"] = "wrong"
            connection = replace(connection, metadata=metadata)
        lifecycle.registry.save(connection)
    clock[0] += timedelta(hours=3)
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()

    with pytest.raises((PermissionError, RuntimeError), match="fixture"):
        if command == "cleanup":
            lifecycle.cleanup()
        else:
            lifecycle.sweep_expired()

    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_source_bound_prepare_renew_and_cleanup_preserve_source(
    tmp_path: Path,
) -> None:
    source = _source(tmp_path, connection_id="ontology-fixture-source")
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, clock)
    source_registry = ConnectionRegistry(str(tmp_path / "source"))
    source_before = source_registry._read()

    prepared = lifecycle.prepare()
    copied = lifecycle.registry.get(prepared["connection_ids"][0])
    assert prepared["connection_ids"][0].casefold().startswith("ontology-fixture-")
    assert prepared["connection_ids"][0] != source.connection_id
    assert copied.tenant_id == source.tenant_id
    assert copied.subscription_id == source.subscription_id
    assert copied.credential == source.credential
    assert copied.metadata["retained_source_tag"] == "synthetic"
    assert copied.metadata["source_connection_hash"] == _hash_json(source.connection_id)
    assert copied.metadata["environment"] == "validation"
    assert copied.metadata["fixture_role"] == "head-change"
    assert source_registry._read() == source_before
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()

    initial_evidence = summarize_lifecycle_documents(
        fixture=lifecycle._read_control(),
        registry=registry_before,
        state=state_before,
    )
    assert initial_evidence["fixture"]["ttl_bounded"] is True
    assert derive_prepare_evidence({"facts": initial_evidence}, now=clock[0])["status"] == "PASS"

    clock[0] = datetime.fromisoformat(prepared["expires_at"]) + timedelta(seconds=1)
    renewed = lifecycle.prepare()
    assert renewed["receipts"][-1]["event"] == "renewed"
    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before
    assert source_registry._read() == source_before

    renewed_evidence = summarize_lifecycle_documents(
        fixture=lifecycle._read_control(),
        registry=lifecycle.registry._read(),
        state=lifecycle.state._read_state(),
    )
    assert renewed_evidence["fixture"]["ttl_bounded"] is True
    assert renewed_evidence["fixture"]["valid_from_epoch"] == clock[0].timestamp()
    assert renewed_evidence["fixture"]["receipt_events"] == ["prepared", "renewed"]
    assert derive_prepare_evidence({"facts": renewed_evidence}, now=clock[0])["status"] == "PASS"

    cleaned = lifecycle.cleanup()
    assert cleaned["status"] == "cleaned"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None
    assert source_registry._read() == source_before


@pytest.mark.parametrize("source_count", [0, 2])
def test_source_bound_prepare_requires_one_eligible_source_before_writes(
    tmp_path: Path, source_count: int
) -> None:
    for index in range(source_count):
        _source(
            tmp_path,
            connection_id=f"source-{index}",
            subscription_id=f"source-subscription-{index}",
        )
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    validation_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    control_before = lifecycle._read_control()

    with pytest.raises(RuntimeError, match="exactly one eligible non-production source"):
        lifecycle.prepare()
    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == validation_before
    assert lifecycle.state._read_state() == state_before
    assert lifecycle._read_control() == control_before


@pytest.mark.parametrize(
    "values",
    [
        {"environment": "production"},
        {"enabled": False},
        {"active": False},
        {"credential_active": False},
        {"with_credential": False},
    ],
)
def test_source_bound_prepare_excludes_ineligible_sources(
    tmp_path: Path, values: dict[str, object]
) -> None:
    _source(tmp_path, **values)
    lifecycle = _lifecycle(tmp_path, [NOW])
    with pytest.raises(RuntimeError, match="exactly one eligible non-production source"):
        lifecycle.prepare()
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None


@pytest.mark.parametrize("source_id", ["ontology-fixture-source", "ONTOLOGY-FIXTURE-SOURCE"])
def test_prefixed_fixture_cleanup_leaves_source_registry_unchanged(
    tmp_path: Path, source_id: str
) -> None:
    source = _source(tmp_path, connection_id=source_id)
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    prepared = lifecycle.prepare()

    assert prepared["connection_ids"][0] != source.connection_id
    assert prepared["connection_ids"][0].casefold().startswith("ontology-fixture-")
    assert prepared["source_connection_hash"] == _hash_json(source.connection_id)
    cleaned = lifecycle.cleanup()
    assert cleaned["status"] == "cleaned"
    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle.source_registry._read() == source_before


@pytest.mark.parametrize("alias", ["validation", "fixture", "state"])
def test_fixture_roots_must_not_alias_source_registry(
    tmp_path: Path, alias: str
) -> None:
    source_home = str(tmp_path / alias)
    with pytest.raises(ValueError, match="pairwise distinct"):
        ValidationFixtureLifecycle(
            connection_home=str(tmp_path / "validation"),
            source_connection_home=source_home + "/",
            fixture_home=str(tmp_path / "fixture"),
            state_home=str(tmp_path / "state"),
            environment="validation",
            owner_id="fixture-owner",
            tenant_id="fixture-tenant",
            subscription_id="fixture-subscription",
            now=lambda: NOW,
        )


@pytest.mark.parametrize("alias", ["dot-segment", "symlink", "onelake-scheme"])
def test_fixture_roots_reject_equivalent_storage_aliases(
    tmp_path: Path, alias: str
) -> None:
    validation = str(tmp_path / "validation")
    if alias == "dot-segment":
        source = validation + "/../validation"
    elif alias == "symlink":
        (tmp_path / "validation").mkdir()
        (tmp_path / "validation-link").symlink_to(tmp_path / "validation")
        source = str(tmp_path / "validation-link")
    else:
        validation = (
            "abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/root"
        )
        source = validation.replace("abfss://", "abfs://", 1)

    with pytest.raises(ValueError, match="pairwise distinct"):
        ValidationFixtureLifecycle(
            connection_home=validation,
            source_connection_home=source,
            fixture_home=str(tmp_path / "fixture"),
            state_home=str(tmp_path / "state"),
            environment="validation",
            owner_id="fixture-owner",
            tenant_id="fixture-tenant",
            subscription_id="fixture-subscription",
        )


@pytest.mark.parametrize("reverse", [False, True])
def test_fixture_roots_reject_nested_source_registry(tmp_path: Path, reverse: bool) -> None:
    validation = str(tmp_path / "validation")
    source = validation + "/source"
    if reverse:
        validation, source = source, validation
    with pytest.raises(ValueError, match="pairwise distinct"):
        ValidationFixtureLifecycle(
            connection_home=validation,
            source_connection_home=source,
            fixture_home=str(tmp_path / "fixture"),
            state_home=str(tmp_path / "state"),
            environment="validation",
            owner_id="fixture-owner",
            tenant_id="fixture-tenant",
            subscription_id="fixture-subscription",
        )


def test_fixture_environment_requires_source_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_fixture_environment(tmp_path, monkeypatch)
    for missing_value in (None, ""):
        if missing_value is None:
            monkeypatch.delenv("AIOPS_SOURCE_CONNECTION_HOME", raising=False)
        else:
            monkeypatch.setenv("AIOPS_SOURCE_CONNECTION_HOME", missing_value)
        for command in ("fixture-prepare", "fixture-cleanup", "fixture-sweep"):
            with pytest.raises(ValueError, match="AIOPS_SOURCE_CONNECTION_HOME"):
                main([command])

    monkeypatch.setenv("AIOPS_SOURCE_CONNECTION_HOME", str(tmp_path / "source"))
    lifecycle = _fixture_lifecycle_from_env()
    assert lifecycle.source_registry.root == str(tmp_path / "source")


@pytest.mark.parametrize(
    "mirror_mode", [None, "generated-prefix-source-mirror-v1"]
)
def test_fixture_prepare_requires_approved_source_mirror_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mirror_mode: str | None,
) -> None:
    _set_fixture_environment(tmp_path, monkeypatch)
    if mirror_mode is None:
        monkeypatch.delenv("AIOPS_ONTOLOGY_FIXTURE_SOURCE_MIRROR_MODE")
    else:
        monkeypatch.setenv("AIOPS_ONTOLOGY_FIXTURE_SOURCE_MIRROR_MODE", mirror_mode)
    with pytest.raises(PermissionError, match="source mirror mode is not approved"):
        main(["fixture-prepare"])
    assert _fixture_lifecycle_from_env().registry.list() == []


@pytest.mark.parametrize("command", ["fixture-cleanup", "fixture-sweep"])
def test_fixture_cli_cleans_only_prefixed_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [datetime.now(UTC) - timedelta(hours=4)])
    source_before = lifecycle.source_registry._read()
    lifecycle.prepare()
    _set_fixture_environment(tmp_path, monkeypatch)

    assert main([command]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == ("cleaned" if command == "fixture-cleanup" else "completed")
    assert lifecycle.registry.list() == []
    assert lifecycle.source_registry._read() == source_before


@pytest.mark.parametrize("command", ["fixture-cleanup", "fixture-sweep"])
def test_fixture_cli_refuses_nonfixture_control_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    _source(tmp_path, connection_id="ontology-fixture-source")
    lifecycle = _lifecycle(tmp_path, [datetime.now(UTC) - timedelta(hours=4)])
    lifecycle.prepare()
    control = lifecycle._read_control()
    control["drills"][0]["connection_ids"][0] = "demo"
    lifecycle._write_control(control)
    source_before = lifecycle.source_registry._read()
    registry_before = lifecycle.registry._read()
    control_before = lifecycle._read_control()
    state_before = lifecycle.state._read_state()
    _set_fixture_environment(tmp_path, monkeypatch)

    with pytest.raises(PermissionError, match="non-fixture connections"):
        main([command])
    assert lifecycle.source_registry._read() == source_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle._read_control() == control_before
    assert lifecycle.state._read_state() == state_before


def test_fixture_prepare_cli_mirrors_nonprefixed_source_and_cleanup_preserves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path, connection_id="demo")
    lifecycle = _lifecycle(tmp_path, [NOW])
    source_before = lifecycle.source_registry._read()
    _set_fixture_environment(tmp_path, monkeypatch)

    main(["fixture-prepare"])
    fixture_ids = [
        row.connection_id for row in lifecycle.registry.list()
    ]
    assert len(fixture_ids) == 3
    assert all(value.casefold().startswith("ontology-fixture-") for value in fixture_ids)
    assert source.connection_id not in fixture_ids
    assert lifecycle._read_control()["drills"][-1]["source_connection_hash"] == _hash_json(
        source.connection_id
    )
    assert lifecycle._read_control()["drills"][-1]["source_mirror_mode"] == (
        FIXTURE_SOURCE_MIRROR_MODE
    )
    main(["fixture-cleanup"])

    assert lifecycle.registry.list() == []
    assert lifecycle.state.active_or_latest_epoch() is None
    assert lifecycle.source_registry._read() == source_before


@pytest.mark.parametrize(
    "control",
    [
        {"revision": 1, "last_fence": 1, "drills": [{"status": "preparing"}]},
        {"revision": 1, "last_fence": 1, "drills": [], "prepare_intent": {}},
        {
            "revision": 1,
            "last_fence": 1,
            "drills": [{"status": "cleaned", "future_fence": {}}],
        },
        {"revision": True, "last_fence": 0, "drills": []},
        {"revision": 0, "last_fence": None, "drills": []},
    ],
)
def test_fixture_prepare_rejects_incompatible_control_before_writes(
    tmp_path: Path, control: dict[str, object]
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.documents.create_only("ontology/validation-fixtures.json", control)
    registry_before = lifecycle.registry._read()
    state_before = lifecycle.state._read_state()
    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    control_before = path.read_bytes()

    with pytest.raises(ValueError, match="fixture control"):
        lifecycle.prepare()

    assert path.read_bytes() == control_before
    assert lifecycle.registry._read() == registry_before
    assert lifecycle.state._read_state() == state_before


@pytest.mark.parametrize(
    "change",
    ["unknown_root", "unknown_drill", "unknown_status", "invalid_revision", "invalid_fence"],
)
def test_fixture_control_commit_rejects_same_revision_state(
    tmp_path: Path, change: str
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    stale = lifecycle._read_control()
    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    current = json.loads(path.read_text(encoding="utf-8"))
    if change == "unknown_root":
        current["prepare_intent"] = {}
    elif change == "unknown_drill":
        current["drills"][0]["future_fence"] = {}
    elif change == "unknown_status":
        current["drills"][0]["status"] = "preparing"
    elif change == "invalid_revision":
        current["revision"] = str(current["revision"])
    else:
        current["last_fence"] = None
    path.write_text(json.dumps(current), encoding="utf-8")
    original = path.read_bytes()
    stale_revision = stale["revision"]

    with pytest.raises(RuntimeError, match="fixture control changed"):
        lifecycle._write_control(stale)

    assert path.read_bytes() == original
    assert stale["revision"] == stale_revision


def test_fixture_control_cannot_overwrite_known_same_revision_change(
    tmp_path: Path
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    stale = lifecycle._read_control()
    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    current = json.loads(path.read_text(encoding="utf-8"))
    current["drills"][0]["status"] = "cleaning"
    path.write_text(json.dumps(current), encoding="utf-8")
    original = path.read_bytes()

    with pytest.raises(RuntimeError, match="fixture control changed"):
        lifecycle._write_control(stale)

    assert path.read_bytes() == original


def test_fixture_control_commit_does_not_overwrite_etag_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    stale = lifecycle._read_control()
    stale_revision = stale["revision"]
    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    replace_if_match = lifecycle.documents.replace_if_match
    changed: dict[str, bytes] = {}

    def concurrent_replace(name, payload, *, expected_etag):
        current = json.loads(path.read_text(encoding="utf-8"))
        current["prepare_intent"] = {}
        path.write_text(json.dumps(current), encoding="utf-8")
        changed["bytes"] = path.read_bytes()
        return replace_if_match(name, payload, expected_etag=expected_etag)

    monkeypatch.setattr(lifecycle.documents, "replace_if_match", concurrent_replace)
    with pytest.raises(RuntimeError, match="fixture control changed"):
        lifecycle._write_control(stale)

    assert path.read_bytes() == changed["bytes"]
    assert stale["revision"] == stale_revision


def test_fixture_control_creation_race_preserves_competing_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _lifecycle(tmp_path, [NOW])
    control = lifecycle._read_control()
    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    create_only = lifecycle.documents.create_only
    competing = b'{"revision":0,"prepare_intent":{}}'

    def concurrent_create(name, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(competing)
        return create_only(name, payload)

    monkeypatch.setattr(lifecycle.documents, "create_only", concurrent_create)
    with pytest.raises(RuntimeError, match="fixture control changed"):
        lifecycle._write_control(control)

    assert path.read_bytes() == competing
    assert control["revision"] == 0


@pytest.mark.parametrize("existing", [False, True])
def test_fixture_control_lost_write_ack_cannot_overwrite_committed_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    lifecycle = _lifecycle(tmp_path, [NOW])
    if existing:
        _source(tmp_path)
        lifecycle.prepare()
    control = lifecycle._read_control()
    expected_revision = control["revision"]
    method = "replace_if_match" if existing else "create_only"
    original = getattr(lifecycle.documents, method)

    def commit_then_fail(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("injected lost acknowledgment")

    monkeypatch.setattr(lifecycle.documents, method, commit_then_fail)
    with pytest.raises(OSError, match="lost acknowledgment"):
        lifecycle._write_control(control)

    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    committed = path.read_bytes()
    assert json.loads(committed)["revision"] == expected_revision + 1
    assert control["revision"] == expected_revision
    monkeypatch.setattr(lifecycle.documents, method, original)
    with pytest.raises(RuntimeError, match="fixture control changed"):
        lifecycle._write_control(control)
    assert path.read_bytes() == committed


def test_fixture_control_concurrent_snapshots_allow_only_one_writer(
    tmp_path: Path
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    first = lifecycle._read_control()
    second = lifecycle._read_control()
    first["last_fence"] += 1
    second["last_fence"] += 2
    lifecycle._write_control(first)
    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    committed = path.read_bytes()

    with pytest.raises(RuntimeError, match="fixture control changed"):
        lifecycle._write_control(second)

    assert path.read_bytes() == committed
    assert json.loads(committed)["last_fence"] == first["last_fence"]


def test_fixture_control_writer_rejects_unknown_in_memory_fields_and_fence_regression(
    tmp_path: Path
) -> None:
    _source(tmp_path)
    lifecycle = _lifecycle(tmp_path, [NOW])
    lifecycle.prepare()
    path = tmp_path / "fixture/ontology/validation-fixtures.json"
    original = path.read_bytes()
    control = lifecycle._read_control()
    control["prepare_intent"] = {}
    with pytest.raises(ValueError, match="fixture control"):
        lifecycle._write_control(control)
    assert path.read_bytes() == original
    del control["prepare_intent"]
    control["last_fence"] = 0
    with pytest.raises(ValueError, match="fixture control.*fence"):
        lifecycle._write_control(control)
    assert path.read_bytes() == original
