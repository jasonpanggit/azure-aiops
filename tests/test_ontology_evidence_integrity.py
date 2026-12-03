from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from onboarding.registry import ConnectionNotFoundError, ConnectionRegistry
from ontology.subscription_connection import CredentialReference, SubscriptionConnection
from ontology_discovery.dispatch_store import PublisherDispatchStore
from ontology_discovery.runtime import (
    EligibleConnectionScheduler,
    ValidationFixtureLifecycle,
    _hash_json,
)
from ontology_discovery.store import OntologyRunStore
from scripts import collect_ontology_evidence as collector
from scripts import validate_ontology_discovery_live as live_validation
from scripts.collect_ontology_evidence import (
    EvidenceCollectionError,
    summarize_arg_observation,
    summarize_lifecycle_documents,
)
from scripts.validate_ontology_discovery_live import (
    EvidenceError,
    derive_cleanup_evidence,
    derive_coordinator_selection_receipt,
    derive_drain_evidence,
    derive_prepare_evidence,
)

NOW = datetime(2026, 9, 7, tzinfo=UTC)
ROOT_HASH = "sha256:" + "a" * 64


def _lifecycle(tmp_path: Path, *, now=lambda: NOW) -> ValidationFixtureLifecycle:
    source_home = str(tmp_path / "source")
    source = ConnectionRegistry(source_home)
    if not source.list():
        source.add(
            SubscriptionConnection(
                connection_id="ontology-fixture-source",
                name="Synthetic fixture source",
                tenant_id="synthetic-tenant",
                subscription_id="synthetic-subscription",
                credential=CredentialReference(
                    credential_id="synthetic-credential",
                    kind="managed_identity",
                    client_id="fixture-owner",
                    tenant_id="synthetic-tenant",
                ),
                metadata={
                    "business": {"environment": "validation"},
                    "ontology_discovery_enabled": True,
                },
            )
        )
    return ValidationFixtureLifecycle(
        connection_home=str(tmp_path / "connections"),
        source_connection_home=source_home,
        fixture_home=str(tmp_path / "fixture"),
        state_home=str(tmp_path / "state"),
        environment="validation",
        owner_id="fixture-owner",
        tenant_id="synthetic-tenant",
        subscription_id="synthetic-subscription",
        now=now,
    )


def _documents(lifecycle: ValidationFixtureLifecycle) -> dict[str, Any]:
    return {
        "fixture": lifecycle._read_control(),
        "registry": lifecycle.registry._read(),
        "state": lifecycle.state._read_state(),
    }


def _snapshot(documents: dict[str, Any]) -> dict[str, Any]:
    return {"facts": summarize_lifecycle_documents(**documents)}


def test_fixture_dispatch_observation_includes_publish_and_rollback_without_checkpoints(
    tmp_path: Path,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
    dispatch_store = PublisherDispatchStore(str(tmp_path / "dispatch"))
    publish, _ = dispatch_store.coordinator().create_publish(
        run_id="uncheckpointed-run",
        connection_id=connection_id,
        source_generation_id="publish-source",
        candidate={},
        now=NOW,
        staged=True,
    )
    rollback, _ = dispatch_store.publisher().create_rollback(
        source_command_id="rollback-command",
        connection_id=connection_id,
        target_generation_id="rollback-target",
        source_generation_id="rollback-source",
        observed_active_generation="active-generation",
        observed_pointer_etag="pointer-etag",
        reason_hash="reason-hash",
        authorization_audit={},
        now=NOW,
    )
    publish["connection_id"] = f" {connection_id.upper()} "
    rollback["connection_id"] = connection_id.upper()
    documents["dispatch"] = {
        "revision": 2,
        "dispatches": [
            publish,
            rollback,
            {
                "dispatch_id": "unrelated-dispatch",
                "connection_id": "unrelated-connection",
                "type": "publish",
                "status": "pending",
            },
        ],
    }

    snapshot = _snapshot(documents)
    dispatch = snapshot["facts"]["dispatch"]
    activity = dispatch["fixture_activity"]
    assert dispatch["count"] == 1
    assert dispatch["records"][0]["connection_hash"] == collector._hash(connection_id)
    assert activity["observed"] is True
    assert activity["unidentified_count"] == 0
    assert activity["count"] == 2
    assert {(row["type"], row["status"]) for row in activity["records"]} == {
        ("publish", "staged"),
        ("rollback", "pending"),
    }
    assert all(
        row["connection_hash"] == collector._hash(connection_id)
        for row in activity["records"]
    )
    rendered = json.dumps(snapshot)
    for raw in (
        connection_id,
        connection_id.upper(),
        "uncheckpointed-run",
        "rollback-command",
        publish["dispatch_id"],
        rollback["dispatch_id"],
    ):
        assert raw not in rendered


def test_fixture_dispatch_observation_is_bounded_without_truncating(
    tmp_path: Path,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
    documents["dispatch"] = {
        "dispatches": [
            {
                "dispatch_id": f"fixture-dispatch-{index}",
                "connection_id": connection_id,
                "type": "rollback",
                "status": "succeeded",
            }
            for index in range(collector.MAX_FIXTURE_DISPATCH_OBSERVATIONS)
        ],
    }

    snapshot = _snapshot(documents)
    activity = snapshot["facts"]["dispatch"]["fixture_activity"]
    assert activity["count"] == collector.MAX_FIXTURE_DISPATCH_OBSERVATIONS
    assert len(activity["records"]) == collector.MAX_FIXTURE_DISPATCH_OBSERVATIONS
    live_validation._require_fixture_dispatch_observation(snapshot)

    documents["dispatch"]["dispatches"].append({
        "dispatch_id": "one-over-the-bound",
        "connection_id": connection_id,
        "type": "rollback",
        "status": "succeeded",
    })
    with pytest.raises(EvidenceCollectionError, match="fixture_dispatch_activity_exceeds_bound"):
        _snapshot(documents)


def test_fixture_publish_summary_redacts_unknown_status(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
    documents["dispatch"] = {
        "dispatches": [{
            "dispatch_id": "fixture-dispatch",
            "connection_id": connection_id,
            "type": "publish",
            "status": "sensitive-unrecognized-status",
        }],
    }

    snapshot = _snapshot(documents)
    assert snapshot["facts"]["dispatch"]["records"][0]["status"] == "unknown"
    assert "sensitive-unrecognized-status" not in json.dumps(snapshot)
    with pytest.raises(EvidenceError, match="fixture_dispatch_observation_invalid"):
        live_validation._require_fixture_dispatch_observation(snapshot)


def test_fixture_dispatch_observation_is_bound_to_the_closed_evidence_record(
    tmp_path: Path,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
    documents["dispatch"] = {
        "dispatches": [{
            "dispatch_id": "fixture-dispatch",
            "connection_id": connection_id,
            "type": "rollback",
            "status": "pending",
        }],
    }
    identity = {name: ROOT_HASH for name in collector.IDENTITY_HASH_KEYS}
    observations = {
        name: {"count": 0, "hashes": []}
        for name in collector.OBSERVATION_NAMES
    }
    record = collector.build_closed_record(
        identity=identity,
        observations=observations,
        capabilities=collector.EXPECTED_CAPABILITIES,
        facts=_snapshot(documents)["facts"],
    )

    receipt = live_validation.validate_evidence_job_record(
        record, expected_object_id_hash=ROOT_HASH,
    )
    assert receipt["record_hash"] == record["record_hash"]
    with pytest.raises(EvidenceError, match="fixture_dispatch_work_pending"):
        live_validation._require_fixture_dispatch_observation(record)
    assert connection_id not in json.dumps(record)

    altered = copy.deepcopy(record)
    altered["facts"]["dispatch"]["fixture_activity"]["records"][0]["status"] = (
        "succeeded"
    )
    with pytest.raises(EvidenceError, match="signature binding"):
        live_validation.validate_evidence_job_record(
            altered, expected_object_id_hash=ROOT_HASH,
        )


@pytest.mark.parametrize("dispatch_type", ["publish", "rollback"])
@pytest.mark.parametrize("status", ["staged", "pending", "retrying", "claimed"])
def test_fixture_dispatch_observation_rejects_nonterminal_work(
    tmp_path: Path, dispatch_type: str, status: str,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
    documents["dispatch"] = {
        "dispatches": [{
            "dispatch_id": "fixture-dispatch",
            "connection_id": connection_id.upper(),
            "type": dispatch_type,
            "status": status,
        }],
    }

    with pytest.raises(EvidenceError, match="fixture_dispatch_work_pending"):
        live_validation._require_fixture_dispatch_observation(_snapshot(documents))


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_terminal_dispatch_observation_does_not_prove_quiescence(
    tmp_path: Path, status: str,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
    documents["dispatch"] = {
        "dispatches": [{
            "dispatch_id": "fixture-dispatch",
            "connection_id": connection_id,
            "type": "rollback",
            "status": status,
        }],
    }

    live_validation._require_fixture_dispatch_observation(_snapshot(documents))
    with pytest.raises(EvidenceError, match="fixture_cleanup_quiescence_unavailable"):
        live_validation._require_fixture_cleanup_quiescence()


@pytest.mark.parametrize(
    ("tamper", "expected_error"),
    [
        ("missing-ledger", "fixture_dispatch_observation_unavailable"),
        ("missing-ledger-field", "fixture_dispatch_observation_unavailable"),
        ("missing-identity", "fixture_dispatch_observation_invalid"),
        ("unknown-type", "fixture_dispatch_observation_invalid"),
        ("unknown-status", "fixture_dispatch_observation_invalid"),
        ("unhashable-type", "fixture_dispatch_observation_invalid"),
        ("unhashable-status", "fixture_dispatch_observation_invalid"),
        ("missing-dispatch-id", "fixture_dispatch_observation_invalid"),
        ("duplicate-dispatch-id", "fixture_dispatch_observation_invalid"),
        ("boolean-count", "fixture_dispatch_observation_invalid"),
        ("boolean-unidentified-count", "fixture_dispatch_observation_invalid"),
        ("boolean-observed", "fixture_dispatch_observation_unavailable"),
        ("excess-record-count", "fixture_dispatch_observation_invalid"),
        ("unbound-connection", "fixture_dispatch_observation_invalid"),
    ],
)
def test_fixture_dispatch_observation_rejects_missing_or_ambiguous_evidence(
    tmp_path: Path, tamper: str, expected_error: str,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
    row: dict[str, Any] = {
        "dispatch_id": "fixture-dispatch",
        "connection_id": connection_id,
        "type": "publish",
        "status": "succeeded",
    }
    if tamper == "missing-identity":
        row["connection_id"] = None
    elif tamper == "unknown-type":
        row["type"] = "unexpected"
    elif tamper == "unknown-status":
        row["status"] = "unexpected"
    elif tamper == "unhashable-type":
        row["type"] = []
    elif tamper == "unhashable-status":
        row["status"] = []
    elif tamper == "missing-dispatch-id":
        row["dispatch_id"] = ""
    if tamper != "missing-ledger":
        rows = [row, copy.deepcopy(row)] if tamper == "duplicate-dispatch-id" else [row]
        documents["dispatch"] = (
            {} if tamper == "missing-ledger-field" else {"dispatches": rows}
        )
    snapshot = _snapshot(documents)
    if tamper == "boolean-count":
        snapshot["facts"]["dispatch"]["fixture_activity"]["count"] = True
    elif tamper == "boolean-unidentified-count":
        snapshot["facts"]["dispatch"]["fixture_activity"]["unidentified_count"] = False
    elif tamper == "boolean-observed":
        snapshot["facts"]["dispatch"]["fixture_activity"]["observed"] = 1
    elif tamper == "excess-record-count":
        activity = snapshot["facts"]["dispatch"]["fixture_activity"]
        activity["records"] *= collector.MAX_FIXTURE_DISPATCH_OBSERVATIONS + 1
        activity["count"] = len(activity["records"])
    elif tamper == "unbound-connection":
        snapshot["facts"]["dispatch"]["fixture_activity"]["records"][0][
            "connection_hash"
        ] = ROOT_HASH

    with pytest.raises(EvidenceError, match=expected_error):
        live_validation._require_fixture_dispatch_observation(snapshot)


def _source_named_copy(
    documents: dict[str, Any], replacement: str = "demo"
) -> None:
    fixture = documents["fixture"]["drills"][-1]
    original = fixture["connection_ids"][0]
    fixture["connection_ids"][0] = replacement
    fixture["connection_set_hash"] = _hash_json(fixture["connection_ids"])
    connection = next(
        row
        for row in documents["registry"]["connections"]
        if row["connection_id"] == original
    )
    connection["connection_id"] = replacement
    epoch = documents["state"]["eligible_epochs"][-1]
    epoch["member_order"] = sorted(
        replacement if member == original else member for member in epoch["member_order"]
    )
    member = epoch["members"].pop(original)
    member["connection_id"] = replacement
    epoch["members"][replacement] = member


@pytest.mark.parametrize("replacement", ["demo", "ontology-fixture-unrelated"])
def test_prepare_rejects_noncanonical_source_fixture_identity(
    tmp_path: Path, replacement: str
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    _source_named_copy(documents, replacement)

    snapshot = _snapshot(documents)
    with pytest.raises(EvidenceError, match="prepare_fixture_binding_invalid"):
        derive_prepare_evidence(snapshot, now=NOW)

    assert snapshot["facts"]["registry"]["fixture_bindings_verified"] is False
    assert snapshot["facts"]["registry"]["active_fixture_count"] == 3
    assert replacement not in json.dumps(snapshot)


@pytest.mark.parametrize(
    ("alias", "field"),
    [
        ("DEMO", "connection_id"),
        ("DeMo", "connection_id"),
        ("DEMO", "connectionId"),
        ("demo", "connectionId"),
        (" DEMO ", "connection_id"),
        (" demo ", "connectionId"),
    ],
)
def test_prepare_rejects_unbound_case_insensitive_source_alias(
    tmp_path: Path, alias: str, field: str
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    _source_named_copy(documents)
    source_copy = next(
        row
        for row in documents["registry"]["connections"]
        if row["connection_id"] == "demo"
    )
    unrelated = copy.deepcopy(source_copy)
    del unrelated["connection_id"]
    unrelated[field] = alias
    unrelated["tenant_id"] = "other-tenant"
    unrelated["subscription_id"] = "other-subscription"
    unrelated["metadata"] = {"environment": "development"}
    documents["registry"]["connections"].append(unrelated)

    with pytest.raises(EvidenceCollectionError, match="registry_invalid"):
        _snapshot(documents)


@pytest.mark.parametrize(
    "tamper",
    [
        "inactive",
        "inactive-string",
        "owner",
        "drill",
        "fence",
        "control-fence",
        "role",
        "environment",
        "disabled",
        "membership",
        "template",
        "credential",
        "credential-id",
        "duplicate",
        "malformed-row",
    ],
)
def test_prepare_rejects_unbound_fixture_records(
    tmp_path: Path, tamper: str
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    connection = documents["registry"]["connections"][0]
    metadata = connection["metadata"]
    if tamper == "inactive":
        connection["is_active"] = False
    elif tamper == "inactive-string":
        connection["is_active"] = "true"
    elif tamper == "owner":
        metadata["fixture_owner_hash"] = "wrong-owner"
    elif tamper == "drill":
        metadata["fixture_drill_hash"] = "wrong-drill"
    elif tamper == "fence":
        metadata["fixture_fence"] += 1
    elif tamper == "control-fence":
        documents["fixture"]["last_fence"] += 1
    elif tamper == "role":
        metadata["fixture_role"] = "wrong-role"
    elif tamper == "environment":
        metadata["environment"] = "production"
    elif tamper == "disabled":
        metadata["ontology_discovery_enabled"] = False
    elif tamper == "membership":
        documents["fixture"]["drills"][-1]["connection_set_hash"] = "wrong-set"
    elif tamper == "template":
        documents["fixture"]["drills"][-1]["template_hash"] = "wrong-template"
    elif tamper == "credential":
        connection["credential"]["active"] = False
    elif tamper == "credential-id":
        connection["credential"]["credential_id"] = ""
    elif tamper == "duplicate":
        documents["registry"]["connections"].append(copy.deepcopy(connection))
    else:
        documents["registry"]["connections"].append("invalid-row")

    if tamper in {"inactive-string", "duplicate", "malformed-row"}:
        with pytest.raises(EvidenceCollectionError, match="registry_invalid"):
            _snapshot(documents)
    else:
        with pytest.raises(EvidenceError, match="prepare_fixture_binding_invalid"):
            derive_prepare_evidence(_snapshot(documents), now=NOW)


def test_prepare_rejects_expired_fixture_at_validation_time(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()

    with pytest.raises(EvidenceError, match="prepare_fixture_expired"):
        derive_prepare_evidence(
            _snapshot(_documents(lifecycle)), now=NOW + timedelta(hours=2)
        )


def test_prepare_rejects_future_fixture_at_validation_time(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()

    with pytest.raises(EvidenceError, match="prepare_fixture_not_yet_valid"):
        derive_prepare_evidence(
            _snapshot(_documents(lifecycle)), now=NOW - timedelta(seconds=1)
        )


def test_prepare_rejects_overflowing_fixture_time(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    drill = documents["fixture"]["drills"][-1]
    drill["prepared_at"] = "9999-12-31T23:59:59+00:00"
    drill["expires_at"] = "9999-12-31T23:59:59+00:00"
    drill["receipts"][0]["at"] = drill["prepared_at"]

    with pytest.raises(EvidenceError, match="prepare_ttl_unavailable"):
        derive_prepare_evidence(_snapshot(documents), now=NOW)


def test_prepare_rejects_duplicate_epoch_member(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    snapshot = _snapshot(_documents(lifecycle))
    members = snapshot["facts"]["epoch"]["members"]
    members.append(copy.deepcopy(members[0]))

    with pytest.raises(EvidenceError, match="prepare_exact_three_records"):
        derive_prepare_evidence(snapshot, now=NOW)


@pytest.mark.parametrize(
    "command_connection_id", ["maintenance-connection", "MAINTENANCE-CONNECTION"]
)
def test_prepare_accepts_unrelated_historical_maintenance_run(
    tmp_path: Path, command_connection_id: str,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    historical_time = NOW - timedelta(minutes=5)
    run, _ = lifecycle.state.get_or_create_run(
        connection_id="maintenance-connection",
        source_generation_id="historical",
        trigger="manual",
        requested_by="operator",
        now=historical_time,
    )
    claimed = lifecycle.state.claim(
        run["run_id"],
        expected_revision=run["revision"],
        owner="historical-worker",
        lease_seconds=60,
        now=historical_time,
    )
    lifecycle.state.succeed(
        claimed["run_id"],
        expected_revision=claimed["revision"],
        owner=claimed["lease_owner"],
        fencing_token=claimed["fencing_token"],
        checkpoint="completed",
        now=historical_time,
    )
    lifecycle.prepare()
    documents = _documents(lifecycle)
    documents["commands"] = {
        "commands": [{
            "type": "mark_full_reconciliation_due",
            "reason": "phase-13-plan-20-direct-maintenance-evidence",
            "connection_id": command_connection_id,
            "command_id": "historical-command",
            "status": "completed",
        }],
    }

    snapshot = _snapshot(documents)

    assert snapshot["facts"]["runs"]["count"] == 1
    assert derive_prepare_evidence(snapshot, now=NOW)["status"] == "PASS"
    assert snapshot["facts"]["runs"]["fixture_count"] == 0
    assert "maintenance-connection" not in json.dumps(snapshot).casefold()


@pytest.mark.parametrize(
    "change",
    ["missing_fixture_count", "boolean_fixture_count", "hidden_fixture_run",
     "count_mismatch", "unbound_run"],
)
def test_prepare_rejects_invalid_fixture_run_projection(
    tmp_path: Path, change: str,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    snapshot = _snapshot(_documents(lifecycle))
    runs = snapshot["facts"]["runs"]
    if change == "missing_fixture_count":
        runs.pop("fixture_count", None)
    elif change == "boolean_fixture_count":
        runs["fixture_count"] = False
    elif change == "hidden_fixture_run":
        runs["count"] = 1
        runs["records"] = [{
            "connection_hash": snapshot["facts"]["fixture"]["record_hashes"][0],
        }]
    elif change == "count_mismatch":
        runs["count"] = 1
    else:
        runs["count"] = 1
        runs["records"] = [{}]

    with pytest.raises(EvidenceError, match="prepare_intent_binding_unavailable"):
        derive_prepare_evidence(snapshot, now=NOW)


def test_prepare_counts_case_insensitive_fixture_run(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)
    prepared = lifecycle.prepare()
    lifecycle.state.get_or_create_run(
        connection_id=prepared["connection_ids"][0],
        source_generation_id="premature",
        trigger="manual",
        requested_by="operator",
        now=NOW,
    )
    documents = _documents(lifecycle)
    documents["state"]["runs"][0]["connection_id"] = (
        prepared["connection_ids"][0].upper()
    )

    snapshot = _snapshot(documents)

    assert snapshot["facts"]["runs"]["fixture_count"] == 1
    with pytest.raises(EvidenceError, match="prepare_intent_binding_unavailable"):
        derive_prepare_evidence(snapshot, now=NOW)


@pytest.mark.parametrize("connection_id", [None, "", "   ", 1, {}])
def test_prepare_rejects_unidentifiable_coordinator_run(
    tmp_path: Path, connection_id: object,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    documents["state"]["runs"].append({"connection_id": connection_id})

    with pytest.raises(EvidenceCollectionError, match="coordinator_run_identity_invalid"):
        _snapshot(documents)


def _fixture_after_one_selection(
    tmp_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    prepared = _snapshot(_documents(lifecycle))

    async def process(_connection: SubscriptionConnection, _run: dict[str, Any]) -> dict[str, str]:
        return {"status": "succeeded"}

    scheduler = EligibleConnectionScheduler(
        registry=lifecycle.registry,
        run_store=lifecycle.state,
        processor=process,
        source_generation=lambda connection: f"source-{connection.connection_id}",
        owner="worker-one",
        environment="validation",
        now=lambda: NOW,
    )
    asyncio.run(scheduler.run_once(limit=1))
    return prepared, _documents(lifecycle)


def test_fixture_continuation_preserves_pristine_proof_and_progress(
    tmp_path: Path,
) -> None:
    prepared, documents = _fixture_after_one_selection(tmp_path)
    progressed = _snapshot(documents)

    proof = live_validation._validate_fixture_continuation(
        prepared, progressed, now=NOW + timedelta(minutes=1)
    )

    assert proof["preparation_intent_hash"] == (
        prepared["facts"]["fixture"]["preparation_intent_hash"]
    )
    with pytest.raises(EvidenceError, match="prepare_intent_binding_unavailable"):
        derive_prepare_evidence(progressed, now=NOW)


@pytest.mark.parametrize(
    "change",
    [
        "control_intent", "control_receipt", "missing_control_hash",
        "registry_revision", "registry_content", "epoch_snapshot", "foreign_epoch",
        "member_order",
        "history_cursor", "history_process", "member_attempt", "epoch_status",
        "fixture_run_count",
    ],
)
def test_fixture_continuation_rejects_changed_or_unbound_state(
    tmp_path: Path, change: str,
) -> None:
    prepared, documents = _fixture_after_one_selection(tmp_path)
    if change == "control_intent":
        documents["fixture"]["drills"][-1]["prepare_intent"]["connection_hashes"][0] = (
            "0" * 64
        )
    elif change == "control_receipt":
        documents["fixture"]["drills"][-1]["receipts"][0]["at"] = (
            (NOW + timedelta(seconds=1)).isoformat()
        )
    elif change == "foreign_epoch":
        documents["state"]["eligible_epochs"].append(
            OntologyRunStore.build_eligible_epoch(
                member_ids=["unrelated"],
                registry_revision=0,
                registry_hash="unrelated-registry",
                now=NOW,
            )
        )
    current = _snapshot(documents)
    fixture = current["facts"]["fixture"]
    registry = current["facts"]["registry"]
    epoch = current["facts"]["epoch"]
    if change == "missing_control_hash":
        fixture.pop("control_hash", None)
    elif change == "registry_revision":
        registry["revision"] += 1
    elif change == "registry_content":
        registry["fixture_content_hashes"][0] = ROOT_HASH
    elif change == "epoch_snapshot":
        epoch["snapshot_hash"] = ROOT_HASH
    elif change == "member_order":
        epoch["members"].reverse()
    elif change == "history_cursor":
        epoch["selection_history"][0]["cursor_before"] = 2
    elif change == "history_process":
        epoch["selection_history"][0]["process_hash"] = ""
    elif change == "member_attempt":
        epoch["members"][0]["attempt_count"] = 2
    elif change == "epoch_status":
        epoch["status"] = "unknown"
    elif change == "fixture_run_count":
        current["facts"]["runs"]["fixture_count"] = 0

    with pytest.raises(
        EvidenceError,
        match="coordinator_snapshot_lineage|coordinator_selection_history_invalid",
    ):
        live_validation._validate_fixture_continuation(
            prepared, current, now=NOW + timedelta(minutes=1)
        )


def test_fixture_continuation_rejects_expired_initial_proof(tmp_path: Path) -> None:
    prepared, documents = _fixture_after_one_selection(tmp_path)
    with pytest.raises(EvidenceError, match="prepare_fixture_expired"):
        live_validation._validate_fixture_continuation(
            prepared, _snapshot(documents), now=NOW + timedelta(hours=2)
        )


@pytest.mark.parametrize(
    "change", ["missing_intent", "connection", "epoch", "epoch_and_intent", "run"]
)
def test_prepare_rejects_unbound_or_already_selected_initial_state(
    tmp_path: Path, change: str
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    drill = documents["fixture"]["drills"][-1]
    if change == "missing_intent":
        del drill["prepare_intent"]
    elif change == "connection":
        documents["registry"]["connections"][0]["metadata"]["changed"] = True
    elif change == "run":
        lifecycle.state.get_or_create_run(
            connection_id=drill["connection_ids"][0],
            source_generation_id="premature",
            trigger="manual",
            requested_by="synthetic",
            now=NOW,
        )
        documents = _documents(lifecycle)
    else:
        epoch = documents["state"]["eligible_epochs"][-1]
        epoch["cursor"] = 1
        epoch["revision"] = 1
        if change == "epoch_and_intent":
            drill["prepare_intent"]["epoch_hash"] = _hash_json(epoch)

    snapshot = _snapshot(documents)
    with pytest.raises(EvidenceError, match="prepare_intent_binding_unavailable"):
        derive_prepare_evidence(snapshot, now=NOW)
    assert snapshot["facts"]["fixture"]["preparation_binding_verified"] is False


def test_prepare_accepts_fenced_renewal_without_changing_connections(
    tmp_path: Path,
) -> None:
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, now=lambda: clock[0])
    lifecycle.prepare()
    before = _documents(lifecycle)
    clock[0] += timedelta(hours=2, seconds=1)
    lifecycle.prepare()
    after = _documents(lifecycle)

    evidence = derive_prepare_evidence(_snapshot(after), now=clock[0])

    assert evidence["status"] == "PASS"
    assert after["registry"] == before["registry"]
    assert after["state"] == before["state"]


def test_prepare_rejects_discontinuous_renewal_history(tmp_path: Path) -> None:
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, now=lambda: clock[0])
    lifecycle.prepare()
    clock[0] += timedelta(hours=2, seconds=1)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    documents["fixture"]["drills"][-1]["receipts"][-1][
        "previous_expires_at"
    ] = (NOW + timedelta(hours=1)).isoformat()

    with pytest.raises(EvidenceError, match="prepare_ttl_unavailable"):
        derive_prepare_evidence(_snapshot(documents), now=clock[0])


def test_prepare_validates_every_renewal_link(tmp_path: Path) -> None:
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, now=lambda: clock[0])
    lifecycle.prepare()
    for _ in range(2):
        clock[0] += timedelta(hours=2, seconds=1)
        lifecycle.prepare()
    documents = _documents(lifecycle)
    assert derive_prepare_evidence(_snapshot(documents), now=clock[0])["status"] == "PASS"

    documents["fixture"]["drills"][-1]["receipts"][1]["expires_at"] = (
        clock[0] - timedelta(hours=1)
    ).isoformat()
    with pytest.raises(EvidenceError, match="prepare_ttl_unavailable"):
        derive_prepare_evidence(_snapshot(documents), now=clock[0])


@pytest.mark.parametrize("renewed", [False, True])
def test_prepare_rejects_shortened_runtime_ttl(
    tmp_path: Path, renewed: bool
) -> None:
    clock = [NOW]
    lifecycle = _lifecycle(tmp_path, now=lambda: clock[0])
    lifecycle.prepare()
    if renewed:
        clock[0] += timedelta(hours=2, seconds=1)
        lifecycle.prepare()
    documents = _documents(lifecycle)
    drill = documents["fixture"]["drills"][-1]
    drill["expires_at"] = (clock[0] + timedelta(hours=1)).isoformat()
    if renewed:
        drill["receipts"][-1]["expires_at"] = drill["expires_at"]

    with pytest.raises(EvidenceError, match="prepare_ttl_unavailable"):
        derive_prepare_evidence(_snapshot(documents), now=clock[0])


def test_selection_rejects_member_diff_without_scheduler_history(
    tmp_path: Path,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    before = _snapshot(documents)
    epoch = documents["state"]["eligible_epochs"][-1]
    member = epoch["members"][epoch["member_order"][0]]
    member.update(
        outcome="succeeded",
        attempt_count=1,
        reason_code="synthetic",
        updated_at="synthetic-time",
    )
    epoch["cursor"] = 1
    after = _snapshot(documents)

    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_coordinator_selection_receipt(
            before, after, {"execution_hash": ROOT_HASH}
        )


def test_selection_distinguishes_idle_pass_from_corrupt_history(
    tmp_path: Path,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    before = _snapshot(_documents(lifecycle))
    with pytest.raises(EvidenceError, match="coordinator_no_member_selected"):
        derive_coordinator_selection_receipt(
            before, copy.deepcopy(before), {"execution_hash": ROOT_HASH}
        )

    after = copy.deepcopy(before)
    after["facts"]["epoch"]["selection_history"].append({"outcome": "succeeded"})
    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_coordinator_selection_receipt(
            before, after, {"execution_hash": ROOT_HASH}
        )


def test_selection_rejects_unbound_scheduler_authorization(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    before = _snapshot(_documents(lifecycle))

    async def process(_connection: object, _run: object) -> dict[str, str]:
        return {"status": "succeeded"}

    scheduler = EligibleConnectionScheduler(
        registry=lifecycle.registry,
        run_store=lifecycle.state,
        processor=process,
        source_generation=lambda _connection: "synthetic-source",
        owner="synthetic-worker",
        environment="validation",
        now=lambda: NOW + timedelta(seconds=1),
    )
    asyncio.run(scheduler.run_once(limit=1))
    after_documents = _documents(lifecycle)
    after_documents["state"]["eligible_epochs"][-1]["selection_history"][-1][
        "authorization_receipt"
    ] = "unrelated-receipt"

    with pytest.raises(EvidenceError, match="coordinator_reauthorization_unavailable"):
        derive_coordinator_selection_receipt(
            before, _snapshot(after_documents), {"execution_hash": ROOT_HASH}
        )


def test_injection_lineage_uses_the_real_scheduler_completion_actor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    prepared = _snapshot(_documents(lifecycle))
    member_order = lifecycle.state.active_or_latest_epoch()["member_order"]
    retry_connection = member_order[1]
    resource_id = (
        "/subscriptions/synthetic-subscription/resourceGroups/test/providers/"
        "Microsoft.ManagedIdentity/userAssignedIdentities/test"
    )
    tags = {"aiops_validation_fixture": live_validation.EXPECTED_INJECTION_TAG_VALUE}
    attempts: dict[str, int] = {}

    async def process(connection: SubscriptionConnection, run: dict[str, Any]) -> dict[str, str]:
        connection_id = connection.connection_id
        attempts[connection_id] = attempts.get(connection_id, 0) + 1
        if connection_id == retry_connection and attempts[connection_id] == 1:
            raise RuntimeError("synthetic retry")
        if connection_id == member_order[0]:
            lifecycle.state.bind_source_snapshot(
                run["run_id"],
                expected_revision=run["revision"],
                owner=run["lease_owner"],
                fencing_token=run["fencing_token"],
                inputs={
                    "datasets": {
                        "ontology_entities": [{"resource_id": resource_id, "tags": tags}],
                    },
                },
                now=moment,
            )
        return {"status": "succeeded", "dispatch_id": f"dispatch-{run['run_id']}"}

    receipts = []
    for index in range(4):
        before = _snapshot(_documents(lifecycle))
        moment = NOW + timedelta(minutes=index + 1)
        scheduler = EligibleConnectionScheduler(
            registry=lifecycle.registry,
            run_store=lifecycle.state,
            processor=process,
            source_generation=lambda _connection: "synthetic-source",
            owner=f"synthetic-worker-{index}",
            environment="validation",
            now=lambda moment=moment: moment,
        )
        asyncio.run(scheduler.run_once(limit=1))
        after = _snapshot(_documents(lifecycle))
        receipts.append(
            derive_coordinator_selection_receipt(
                before, after, {"execution_hash": ROOT_HASH}
            )
        )
    drain = derive_drain_evidence(
        preflight={"contract": {"validation_connection_root_hash": ROOT_HASH}},
        prepared=prepared,
        receipts=receipts,
        final_snapshot=after,
        now=NOW + timedelta(minutes=5),
    )
    assert [row["outcome"] for row in receipts] == [
        "succeeded", "retrying", "succeeded", "succeeded",
    ]

    documents = _documents(lifecycle)
    selected_run = next(
        row
        for row in documents["state"]["runs"]
        if row["connection_id"]
        == documents["state"]["eligible_epochs"][-1]["member_order"][0]
    )
    documents["state"]["evidence_batches"].append(
        {
            "batch_id": "synthetic-batch",
            "run_id": selected_run["run_id"],
            "source_generation_id": selected_run["source_generation_id"],
            "scope": "synthetic-scope",
            "status": "dispatched",
            "batch": {
                "changed_entities": [{"resource_id": resource_id, "tags": tags}],
            },
            "result": {},
        }
    )
    documents["dispatch"] = {
        "dispatches": [{
            "dispatch_id": "synthetic-dispatch",
            "run_id": selected_run["run_id"],
            "connection_id": selected_run["connection_id"],
            "source_generation_id": selected_run["source_generation_id"],
            "type": "publish",
            "status": "pending",
            "attempt_count": 0,
            "receipts": [],
            "candidate": {},
        }],
    }
    arg = summarize_arg_observation(
        [{
            "id": resource_id,
            "type": "Microsoft.ManagedIdentity/userAssignedIdentities",
            "tags": tags,
        }],
        subscription_scope="synthetic-subscription",
    )
    preflight = {
        "injection_contract": {
            "resource_hash": live_validation._full_opaque(resource_id.casefold()),
            "tag_hash": live_validation._full_opaque(
                live_validation.EXPECTED_INJECTION_TAG_VALUE
            ),
            "scope_hash": live_validation._full_opaque("synthetic-subscription"),
            "configured_tools": list(live_validation.EXPECTED_CURATOR_TOOLS),
        }
    }
    snapshot = _snapshot(documents)
    snapshot["facts"]["arg"] = arg

    class LocalSnapshotClient:
        def get_file_client(self, path: str) -> Any:
            prefix = "lakehouse/Files/aiops/ontology/state/"
            assert path.startswith(prefix)
            content = (tmp_path / "state" / path.removeprefix(prefix)).read_bytes()

            def download_file(**kwargs: object) -> Any:
                assert kwargs["etag"] == "synthetic-etag"
                assert kwargs["offset"] == 0
                assert kwargs["match_condition"] is not None
                return SimpleNamespace(readall=lambda: content)

            return SimpleNamespace(
                get_file_properties=lambda: SimpleNamespace(
                    size=len(content), etag="synthetic-etag",
                ),
                download_file=download_file,
            )

    read_document = collector._read_json_document
    reads: list[str] = []

    def read_fixed(_client: object, path: str, *, max_bytes: int = 2_000_000) -> Any:
        reads.append(path)
        if path.endswith("validation-fixtures.json"):
            return documents["fixture"]
        if path.endswith("subscription_connections.json"):
            return documents["registry"]
        if path.endswith("coordinator-state.json"):
            return documents["state"]
        if path.endswith("command-intake.json"):
            return {}
        if path.endswith("publisher-dispatches.json"):
            return documents["dispatch"]
        if "/source-snapshots/" in path:
            return read_document(LocalSnapshotClient(), path, max_bytes=max_bytes)
        pytest.fail("unexpected evidence document")

    monkeypatch.setattr(collector, "FileSystemClient", lambda **_kwargs: object())
    monkeypatch.setattr(collector, "_list_fixed_paths", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(collector, "_read_json_document", read_fixed)
    env = {
        f"AIOPS_EVIDENCE_{root.upper()}_{name}": (
            "lakehouse" if name == "LAKEHOUSE_ID" else "workspace"
        )
        for root in collector.ROOT_NAMES
        for name in ("LAKEHOUSE_ID", "WORKSPACE_ID")
    }
    _, collected = collector._collect_onelake(env, object())
    snapshot["facts"]["inventory_sources"] = collected["inventory_sources"]
    injection = live_validation.derive_injection_evidence(
        preflight, snapshot, drain=drain
    )
    assert injection["status"] == "INCOMPLETE"
    assert "inventory" in injection["lineage"]
    assert injection["source_snapshot_hash"].startswith("sha256:")
    assert injection["connection_hash"] == receipts[0]["record_hash"]
    assert injection["selection_process_hash"] == receipts[0]["process_hash"]

    connections = documents["registry"]["connections"]
    documents["registry"]["connections"] = []
    _, removed_connections = collector._collect_onelake(env, object())
    assert removed_connections["inventory_sources"] == collected["inventory_sources"]
    documents["registry"]["connections"] = connections

    original_drill = dict(documents["fixture"]["drills"][-1])
    for field, invalid in (
        ("drill_id", "noncanonical"),
        ("connection_ids", [*member_order[:-1], member_order[-1] + "-unrelated"]),
    ):
        documents["fixture"]["drills"][-1] = {**original_drill, field: invalid}
        reads.clear()
        _, invalid_fixture = collector._collect_onelake(env, object())
        assert invalid_fixture["inventory_sources"]["records"] == []
        assert not any("/source-snapshots/" in path for path in reads)

    selected_run["history"][-1]["actor"] = "unrelated-worker"
    documents["fixture"] = lifecycle._read_control()
    altered = _snapshot(documents)
    altered["facts"]["arg"] = arg
    with pytest.raises(EvidenceError, match="injection_completed_lineage_unbound"):
        live_validation.derive_injection_evidence(preflight, altered, drain=drain)


def test_selection_verifies_real_scheduler_denial_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    before = _snapshot(_documents(lifecycle))

    def missing_connection(_connection_id: str) -> object:
        raise ConnectionNotFoundError("synthetic absence")

    async def never_process(_connection: object, _run: object) -> dict[str, str]:
        pytest.fail("an excluded connection must not be processed")

    monkeypatch.setattr(lifecycle.registry, "get", missing_connection)
    scheduler = EligibleConnectionScheduler(
        registry=lifecycle.registry,
        run_store=lifecycle.state,
        processor=never_process,
        source_generation=lambda _connection: "synthetic-source",
        owner="synthetic-worker",
        environment="validation",
        now=lambda: NOW + timedelta(seconds=1),
    )
    asyncio.run(scheduler.run_once(limit=1))
    after_documents = _documents(lifecycle)
    receipt = derive_coordinator_selection_receipt(
        before, _snapshot(after_documents), {"execution_hash": ROOT_HASH}
    )
    assert receipt["outcome"] == "excluded"
    assert receipt["authorization_verified"] is True

    epoch = after_documents["state"]["eligible_epochs"][-1]
    member = epoch["members"][epoch["selection_history"][-1]["connection_id"]]
    member["reason_code"] = "connection_inactive"
    with pytest.raises(EvidenceError, match="coordinator_reauthorization_unavailable"):
        derive_coordinator_selection_receipt(
            before, _snapshot(after_documents), {"execution_hash": ROOT_HASH}
        )


def test_drain_rejects_fabricated_receipts_without_durable_history(
    tmp_path: Path,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    prepared = _snapshot(documents)
    working = copy.deepcopy(documents)
    epoch = working["state"]["eligible_epochs"][-1]
    order = epoch["member_order"]
    prepared_epoch = prepared["facts"]["epoch"]
    record_hashes = [row["record_hash"] for row in prepared_epoch["members"]]
    receipts = []
    for index, member_index, outcome in (
        (0, 0, "succeeded"),
        (1, 1, "pending"),
        (2, 2, "succeeded"),
        (3, 1, "exhausted_failure"),
    ):
        member = epoch["members"][order[member_index]]
        member["outcome"] = outcome
        member["attempt_count"] += 1
        member["updated_at"] = f"synthetic-time-{index}"
        cursor_before = epoch["cursor"]
        epoch["cursor"] = (member_index + 1) % 3
        receipts.append(
            {
                "record_hash": record_hashes[member_index],
                "epoch_hash": prepared_epoch["epoch_hash"],
                "snapshot_hash": prepared_epoch["snapshot_hash"],
                "cursor_before": cursor_before,
                "cursor_after": epoch["cursor"],
                "attempt": member["attempt_count"],
                "outcome": "retrying" if outcome == "pending" else outcome,
                "authorization_hash": ROOT_HASH,
                "process_hash": "sha256:" + ("a" if index < 2 else "b") * 64,
            }
        )
    epoch["status"] = "drained"

    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_drain_evidence(
            preflight={"contract": {"validation_connection_root_hash": ROOT_HASH}},
            prepared=prepared,
            receipts=receipts,
            final_snapshot=_snapshot(working),
            now=NOW,
        )


def _offline_lifecycle_stage(
    monkeypatch: pytest.MonkeyPatch,
    snapshot: dict[str, Any],
    *,
    source_bound: bool | str | None,
    source_mirror_mode: str | None = live_validation.FIXTURE_SOURCE_MIRROR_MODE,
    maintenance_evidence: Path | None = None,
    bypass_trace_gate: bool = True,
    bypass_edge_gate: bool = True,
    bypass_role_gate: bool = True,
) -> tuple[list[str], Callable[[], None]]:
    jobs_started: list[str] = []
    if bypass_trace_gate:
        monkeypatch.setattr(
            live_validation, "_require_curator_runtime_trace_qualification", lambda: None
        )
    if bypass_edge_gate:
        monkeypatch.setattr(
            live_validation, "_require_model_edge_evidence_qualification", lambda: None
        )
    if bypass_role_gate:
        monkeypatch.setattr(
            live_validation, "_require_runtime_role_qualification", lambda: None
        )
    monkeypatch.setattr(live_validation, "_deployed_resource_group", lambda: "synthetic")
    monkeypatch.setattr(
        live_validation, "_expected_template_hash", lambda *_args: ROOT_HASH
    )
    monkeypatch.setattr(
        live_validation, "_run_evidence_snapshot", lambda **_kwargs: (snapshot, {})
    )
    monkeypatch.setattr(
        live_validation,
        "run_fixed_job",
        lambda **kwargs: jobs_started.append(kwargs["job_name"]) or {},
    )
    args = SimpleNamespace(maintenance_evidence=maintenance_evidence, max_wait_seconds=1)
    contexts = SimpleNamespace(deployer=Path("/synthetic"))
    artifact = {
        "stages": {
            "preflight": {
                "status": "PASS",
                "templates": {},
                "evidence_job": {"identity_hash": ROOT_HASH},
                "fixture_prepare_source_bound": source_bound,
                "fixture_prepare_source_mirror_marker_matches": (
                    source_mirror_mode == live_validation.FIXTURE_SOURCE_MIRROR_MODE
                ),
            }
        }
    }

    def run() -> None:
        live_validation._run_lifecycle_stage(args, contexts, None, artifact)

    return jobs_started, run


@pytest.mark.parametrize(
    "scenario",
    [
        "drain",
        "control_tamper",
        "unproved_quiescence",
        "pending_publish",
        "pending_rollback",
        "missing_dispatch",
    ],
)
def test_lifecycle_rechecks_progressed_fixture_before_each_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    clock = [datetime.now(UTC)]
    lifecycle = _lifecycle(tmp_path, now=lambda: clock[0])
    lifecycle.prepare()
    members = lifecycle.state.active_or_latest_epoch()["member_order"]
    attempts: dict[str, int] = {}
    jobs_started: list[str] = []

    async def process(connection: SubscriptionConnection, _run: dict[str, Any]) -> dict[str, str]:
        connection_id = connection.connection_id
        attempts[connection_id] = attempts.get(connection_id, 0) + 1
        if connection_id == members[1] and attempts[connection_id] == 1:
            raise RuntimeError("synthetic retry")
        return {"status": "succeeded"}

    def run_local_job(**kwargs: Any) -> dict[str, str]:
        assert kwargs["job_name"] == live_validation.FIXED_JOB_NAMES["coordinator"]
        jobs_started.append(kwargs["job_name"])
        clock[0] += timedelta(seconds=10)
        scheduler = EligibleConnectionScheduler(
            registry=lifecycle.registry,
            run_store=lifecycle.state,
            processor=process,
            source_generation=lambda connection: f"source-{connection.connection_id}",
            owner=f"worker-{len(jobs_started)}",
            environment="validation",
            now=lambda: clock[0],
        )
        asyncio.run(scheduler.run_once(limit=1))
        return {"execution_hash": ROOT_HASH}

    def injection_check(*_args: object, **_kwargs: object) -> dict[str, str]:
        if scenario in {"drain", "control_tamper"}:
            raise EvidenceError("synthetic_stage_stop_after_drain")
        return {"status": "PASS"}

    def read_local_snapshot(**_kwargs: object) -> tuple[dict[str, Any], dict[str, Any]]:
        documents = _documents(lifecycle)
        if scenario != "missing_dispatch":
            documents["dispatch"] = {"dispatches": []}
        if scenario in {"pending_publish", "pending_rollback"}:
            connection_id = documents["fixture"]["drills"][-1]["connection_ids"][0]
            documents["dispatch"]["dispatches"].append({
                "dispatch_id": "uncheckpointed-dispatch",
                "connection_id": connection_id.upper(),
                "type": scenario.removeprefix("pending_"),
                "status": "pending",
            })
        if scenario == "control_tamper" and len(jobs_started) == 1:
            documents["fixture"]["drills"][-1]["prepare_intent"]["connection_hashes"][0] = (
                "0" * 64
            )
        return _snapshot(documents), {}

    for gate in (
        "_require_curator_runtime_trace_qualification",
        "_require_model_edge_evidence_qualification",
        "_require_runtime_role_qualification",
        "_require_existing_fixture_resume_qualification",
    ):
        monkeypatch.setattr(live_validation, gate, lambda: None)
    monkeypatch.setattr(live_validation, "_deployed_resource_group", lambda: "synthetic")
    monkeypatch.setattr(live_validation, "_expected_template_hash", lambda *_args: ROOT_HASH)
    monkeypatch.setattr(
        live_validation,
        "_run_evidence_snapshot",
        read_local_snapshot,
    )
    monkeypatch.setattr(live_validation, "run_fixed_job", run_local_job)
    monkeypatch.setattr(live_validation, "derive_injection_evidence", injection_check)
    maintenance_path = tmp_path / "maintenance.json"
    maintenance_path.write_text(
        json.dumps({
            "source": "authenticated_api",
            "target_environment": "active_validation_fixture",
        }),
        encoding="utf-8",
    )
    args = SimpleNamespace(maintenance_evidence=maintenance_path, max_wait_seconds=1)
    artifact = {
        "stages": {
            "preflight": {
                "status": "PASS",
                "templates": {},
                "evidence_job": {"identity_hash": ROOT_HASH},
                "contract": {"validation_connection_root_hash": ROOT_HASH},
            },
        },
    }

    expected_error = {
        "drain": "synthetic_stage_stop_after_drain",
        "control_tamper": "coordinator_snapshot_lineage",
        "unproved_quiescence": "fixture_cleanup_quiescence_unavailable",
        "pending_publish": "fixture_dispatch_work_pending",
        "pending_rollback": "fixture_dispatch_work_pending",
        "missing_dispatch": "fixture_dispatch_observation_unavailable",
    }[scenario]
    with pytest.raises(EvidenceError, match=expected_error):
        live_validation._run_lifecycle_stage(
            args, SimpleNamespace(deployer=Path("/synthetic")), None, artifact,
        )

    assert len(jobs_started) == (1 if scenario == "control_tamper" else 4)
    assert lifecycle.state.active_or_latest_epoch()["status"] == (
        "active" if scenario == "control_tamper" else "drained"
    )


def test_missing_curator_trace_blocks_all_lifecycle_job_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot(
        {
            "fixture": {"drills": []},
            "registry": {"connections": []},
            "state": {"eligible_epochs": []},
        }
    )
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True, bypass_trace_gate=False
    )
    monkeypatch.setattr(
        live_validation,
        "_run_evidence_snapshot",
        lambda **_kwargs: pytest.fail("evidence Job must not start"),
    )

    with pytest.raises(EvidenceError, match="curator_runtime_trace_unavailable"):
        run()
    assert jobs_started == []


def test_missing_model_edge_evidence_blocks_all_lifecycle_job_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot(
        {
            "fixture": {"drills": []},
            "registry": {"connections": []},
            "state": {"eligible_epochs": []},
        }
    )
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True, bypass_edge_gate=False
    )
    monkeypatch.setattr(
        live_validation,
        "_run_evidence_snapshot",
        lambda **_kwargs: pytest.fail("evidence Job must not start"),
    )

    with pytest.raises(EvidenceError, match="authoritative_model_edges_unavailable"):
        run()
    assert jobs_started == []


def test_missing_runtime_role_evidence_blocks_all_lifecycle_job_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot(
        {
            "fixture": {"drills": []},
            "registry": {"connections": []},
            "state": {"eligible_epochs": []},
        }
    )
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True, bypass_role_gate=False
    )
    monkeypatch.setattr(
        live_validation,
        "_run_evidence_snapshot",
        lambda **_kwargs: pytest.fail("evidence Job must not start"),
    )

    with pytest.raises(EvidenceError, match="runtime_role_evidence_unavailable"):
        run()
    assert jobs_started == []


def test_cleaning_fixture_remains_active_for_live_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    documents = _documents(lifecycle)
    documents["fixture"]["drills"][-1]["status"] = "cleaning"
    documents["registry"]["connections"] = []
    documents["state"]["eligible_epochs"] = []
    snapshot = _snapshot(documents)

    assert snapshot["facts"]["fixture"]["active_drill_count"] == 1
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True
    )
    with pytest.raises(EvidenceError):
        run()
    assert jobs_started == []


@pytest.mark.parametrize(
    "status", ["preparing", "aborting", "retiring", "unrecognized-status"]
)
def test_unrecognized_intermediate_drill_cannot_hide_behind_cleaned_latest(
    tmp_path: Path, status: str
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    before = _snapshot(_documents(lifecycle))
    lifecycle.cleanup()
    documents = _documents(lifecycle)
    assert derive_cleanup_evidence(before, _snapshot(documents))["status"] == "PASS"
    documents["fixture"]["drills"].insert(0, {"status": status})
    if status in {"preparing", "aborting"}:
        with pytest.raises(EvidenceCollectionError, match="fixture_control_invalid"):
            _snapshot(documents)
        return

    after = _snapshot(documents)

    assert after["facts"]["fixture"]["active_drill_count"] == 1
    with pytest.raises(EvidenceError, match="cleanup_registry_not_empty"):
        derive_cleanup_evidence(before, after)


def test_unrecognized_fixture_status_is_not_emitted_as_raw_evidence(
    tmp_path: Path,
) -> None:
    documents = _documents(_lifecycle(tmp_path))
    documents["fixture"]["drills"] = [{"status": "sensitive-unrecognized-status"}]

    snapshot = _snapshot(documents)

    assert snapshot["facts"]["fixture"]["active_drill_count"] == 1
    assert snapshot["facts"]["fixture"]["status"] == "unknown"
    assert "sensitive-unrecognized-status" not in json.dumps(snapshot)


@pytest.mark.parametrize(
    "control",
    [
        {"drills": None},
        {"drills": ["malformed"]},
        {"drills": [{}]},
        {"drills": [{"status": None}]},
        {"drills": [{"status": "cleaned", "future_fence": {}}]},
        {"drills": [{"status": "cleaned", "cleanup_intent": {"future": {}}}]},
        {"drills": [{"status": "cleaned", "receipts": [{"event": []}]}]},
        {"drills": [{"status": "cleaned", "receipts": [{"event": "future"}]}]},
        {"drills": [], "prepare_intent": {}},
        {"revision": True, "drills": []},
        {"last_fence": "1", "drills": []},
    ],
)
def test_malformed_fixture_control_cannot_produce_empty_evidence(
    tmp_path: Path, control: dict[str, Any]
) -> None:
    documents = _documents(_lifecycle(tmp_path))
    documents["fixture"] = control
    with pytest.raises(EvidenceCollectionError, match="fixture_control"):
        _snapshot(documents)


def test_drained_epoch_blocks_live_prepare_before_any_job_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.state.ensure_eligible_epoch(
        member_ids=[],
        registry_revision=0,
        registry_hash=_hash_json([]),
        now=NOW,
    )
    snapshot = _snapshot(_documents(lifecycle))
    assert snapshot["facts"]["epoch"]["active_epoch_count"] == 0
    assert snapshot["facts"]["epoch"]["epoch_count"] == 1
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True
    )
    with pytest.raises(EvidenceError, match="fixture_namespace_not_empty"):
        run()
    assert jobs_started == []


def test_unrelated_drained_epoch_blocks_live_prepare_before_any_job_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    lifecycle = _lifecycle(tmp_path)
    epoch = lifecycle.state.ensure_eligible_epoch(
        member_ids=["unrelated"],
        registry_revision=0,
        registry_hash=_hash_json(["unrelated"]),
        now=NOW,
    )
    lifecycle.state.claim_next_epoch_member(epoch["epoch_id"], now=NOW)
    lifecycle.state.record_epoch_outcome(
        epoch["epoch_id"],
        "unrelated",
        outcome="excluded",
        reason_code="synthetic",
        actor="synthetic",
        authorization_receipt="synthetic",
        now=NOW,
    )
    snapshot = _snapshot(_documents(lifecycle))
    assert snapshot["facts"]["epoch"]["active_epoch_count"] == 0
    assert snapshot["facts"]["epoch"]["epoch_count"] == 0
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True
    )

    with pytest.raises(EvidenceError, match="fixture_namespace_not_empty"):
        run()
    assert jobs_started == []


def test_recovered_cleanup_does_not_count_as_lifecycle_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _lifecycle(tmp_path)
    lifecycle.prepare()
    before = _snapshot(_documents(lifecycle))
    remove_epoch = lifecycle.state.remove_fixture_epoch

    def interrupted(*_args: object, **_kwargs: object) -> None:
        raise OSError("injected epoch failure")

    monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", interrupted)
    with pytest.raises(OSError, match="injected epoch failure"):
        lifecycle.cleanup()
    monkeypatch.setattr(lifecycle.state, "remove_fixture_epoch", remove_epoch)
    assert lifecycle.cleanup()["status"] == "recovered"

    with pytest.raises(EvidenceError, match="cleanup_retained_audit_unavailable"):
        live_validation.derive_cleanup_evidence(
            before, _snapshot(_documents(lifecycle))
        )


def test_unqualified_source_mirror_does_not_start_prepare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot(
        {
            "fixture": {"drills": []},
            "registry": {"connections": []},
            "state": {"eligible_epochs": []},
        }
    )
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch,
        snapshot,
        source_bound=True,
        source_mirror_mode=None,
    )
    with pytest.raises(EvidenceError, match="fixture_prepare_cleanup_safety_unverified"):
        run()
    assert jobs_started == []


def test_source_mirror_marker_alone_does_not_qualify_prepare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot(
        {
            "fixture": {"drills": []},
            "registry": {"connections": []},
            "state": {"eligible_epochs": []},
        }
    )
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True
    )
    with pytest.raises(EvidenceError, match="fixture_prepare_cleanup_safety_unverified"):
        run()
    assert jobs_started == []


@pytest.mark.parametrize("source_bound", [False, None, "true"])
@pytest.mark.parametrize(
    "source_mirror_mode", [None, live_validation.FIXTURE_SOURCE_MIRROR_MODE]
)
def test_unqualified_fixture_prepare_is_blocked_without_source_binding(
    monkeypatch: pytest.MonkeyPatch,
    source_bound: bool | str | None,
    source_mirror_mode: str | None,
) -> None:
    snapshot = _snapshot(
        {
            "fixture": {"drills": []},
            "registry": {"connections": []},
            "state": {"eligible_epochs": []},
        }
    )
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch,
        snapshot,
        source_bound=source_bound,
        source_mirror_mode=source_mirror_mode,
    )

    with pytest.raises(EvidenceError, match="fixture_prepare_cleanup_safety_unverified"):
        run()
    assert jobs_started == []


@pytest.mark.parametrize("source_bound", [False, True])
@pytest.mark.parametrize("drained", [False, True])
def test_existing_source_mirror_never_starts_an_unqualified_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_bound: bool,
    drained: bool,
) -> None:
    lifecycle = _lifecycle(tmp_path, now=lambda: datetime.now(UTC))
    lifecycle.prepare()
    snapshot = _snapshot(_documents(lifecycle))
    if drained:
        for member in snapshot["facts"]["epoch"]["members"]:
            member["outcome"] = "succeeded"
    maintenance = tmp_path / "maintenance.json"
    maintenance.write_text(
        json.dumps(
            {
                "source": "authenticated_api",
                "target_environment": "active_validation_fixture",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(live_validation, "derive_drain_evidence", lambda **_kwargs: {})
    monkeypatch.setattr(live_validation, "derive_injection_evidence", lambda *_args: {})
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=source_bound, maintenance_evidence=maintenance
    )

    with pytest.raises(EvidenceError, match="fixture_resume_safety_unverified"):
        run()
    assert jobs_started == []


def test_old_evidence_image_does_not_start_fixture_prepare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _snapshot(
        {
            "fixture": {"drills": []},
            "registry": {"connections": []},
            "state": {"eligible_epochs": []},
        }
    )
    del snapshot["facts"]["fixture"]["valid_from_epoch"]
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True
    )
    with pytest.raises(EvidenceError, match="fixture_evidence_contract_unavailable"):
        run()
    assert jobs_started == []


def test_source_named_fixture_never_starts_coordinator_or_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _lifecycle(tmp_path, now=lambda: datetime.now(UTC))
    lifecycle.prepare()
    documents = _documents(lifecycle)
    _source_named_copy(documents)
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, _snapshot(documents), source_bound=True
    )
    with pytest.raises(EvidenceError, match="fixture_cleanup_unsafe_nonfixture_connection"):
        run()
    assert jobs_started == []


def test_failed_drain_does_not_start_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise downstream drain checks independently of the closed resume gate.
    monkeypatch.setattr(
        live_validation, "_require_existing_fixture_resume_qualification", lambda: None
    )
    lifecycle = _lifecycle(tmp_path, now=lambda: datetime.now(UTC))
    lifecycle.prepare()
    snapshot = _snapshot(_documents(lifecycle))
    prepare = derive_prepare_evidence(snapshot)
    for member in snapshot["facts"]["epoch"]["members"]:
        member["outcome"] = "succeeded"
    maintenance = tmp_path / "maintenance.json"
    maintenance.write_text(
        json.dumps(
            {
                "source": "authenticated_api",
                "target_environment": "active_validation_fixture",
            }
        ),
        encoding="utf-8",
    )

    def fail_drain(**_kwargs: object) -> dict[str, object]:
        raise EvidenceError("synthetic_drain_failure")

    monkeypatch.setattr(live_validation, "derive_prepare_evidence", lambda *_args: prepare)
    monkeypatch.setattr(live_validation, "derive_drain_evidence", fail_drain)
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, snapshot, source_bound=True, maintenance_evidence=maintenance
    )
    with pytest.raises(EvidenceError, match="synthetic_drain_failure"):
        run()
    assert jobs_started == []


def test_multiple_member_changes_stop_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise downstream selection checks independently of the closed resume gate.
    monkeypatch.setattr(
        live_validation, "_require_existing_fixture_resume_qualification", lambda: None
    )
    lifecycle = _lifecycle(tmp_path, now=lambda: datetime.now(UTC))
    lifecycle.prepare()
    maintenance = tmp_path / "maintenance.json"
    maintenance.write_text(
        json.dumps(
            {
                "source": "authenticated_api",
                "target_environment": "active_validation_fixture",
            }
        ),
        encoding="utf-8",
    )

    def reject_selection(*_args: object) -> dict[str, object]:
        raise EvidenceError("coordinator_exactly_one_member")

    monkeypatch.setattr(
        live_validation, "derive_coordinator_selection_receipt", reject_selection
    )
    jobs_started, run = _offline_lifecycle_stage(
        monkeypatch, _snapshot(_documents(lifecycle)),
        source_bound=True, maintenance_evidence=maintenance,
    )
    with pytest.raises(EvidenceError, match="coordinator_exactly_one_member"):
        run()
    assert jobs_started == [live_validation.FIXED_JOB_NAMES["coordinator"]]
