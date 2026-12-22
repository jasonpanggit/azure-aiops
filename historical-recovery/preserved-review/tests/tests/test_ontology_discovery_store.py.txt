"""Durable lifecycle contracts for autonomous ontology discovery."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from ontology_discovery.store import (
    OntologyRunStore,
    RunClaimConflict,
    RunLeaseLost,
)
from storage.onelake_documents import OneLakeDocumentStore

NOW = datetime(2026, 9, 6, 12, 0, tzinfo=UTC)


def _create(
    store: OntologyRunStore,
    *,
    trigger: str = "scheduled",
    source_generation_id: str = "inventory-generation-7",
) -> tuple[dict, bool]:
    return store.get_or_create_run(
        connection_id="prod-core",
        source_generation_id=source_generation_id,
        trigger=trigger,
        requested_by="scheduler" if trigger == "scheduled" else "operator@example.com",
        now=NOW,
    )


def test_independent_stores_converge_duplicate_triggers_and_cas_claim_once(tmp_path):
    path = tmp_path / "ontology-runs.json"
    scheduled_store = OntologyRunStore(path)
    manual_store = OntologyRunStore(path)

    scheduled, scheduled_created = _create(scheduled_store)
    manual, manual_created = _create(manual_store, trigger="manual")

    assert scheduled_created is True
    assert manual_created is False
    assert manual["run_id"] == scheduled["run_id"]
    assert manual["run_identity"] == scheduled["run_identity"]

    def claim(store: OntologyRunStore, owner: str):
        try:
            return store.claim(
                scheduled["run_id"],
                expected_revision=scheduled["revision"],
                owner=owner,
                lease_seconds=30,
                now=NOW,
            )
        except RunClaimConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = list(
            pool.map(
                lambda pair: claim(*pair),
                ((scheduled_store, "worker-a"), (manual_store, "worker-b")),
            )
        )

    winners = [record for record in claimed if record is not None]
    assert len(winners) == 1
    assert winners[0]["attempt_count"] == 1
    assert winners[0]["fencing_token"] == 1


@pytest.mark.parametrize(
    "submitted_id",
    [
        "ONTOLOGY-FIXTURE-0123456789AB-HEAD-CHANGE",
        " OnToLoGy-FiXtUrE-0123456789Ab-HeAd-ChAnGe ",
    ],
)
def test_fixture_run_identity_is_canonicalized_before_persistence(tmp_path, submitted_id):
    store = OntologyRunStore(tmp_path / "ontology-runs.json")
    canonical_id = "ontology-fixture-0123456789ab-head-change"
    first, created = store.get_or_create_run(
        connection_id=submitted_id,
        source_generation_id="generation-7",
        trigger="scheduled",
        requested_by="scheduler",
        now=NOW,
    )
    duplicate, duplicate_created = store.get_or_create_run(
        connection_id=canonical_id,
        source_generation_id="generation-7",
        trigger="scheduled",
        requested_by="scheduler",
        now=NOW,
    )

    assert created is True
    assert first["connection_id"] == canonical_id
    assert duplicate_created is False
    assert duplicate["run_id"] == first["run_id"]
    assert duplicate["connection_id"] == canonical_id


def test_reads_are_deep_copies_and_legacy_records_gain_fail_closed_defaults(tmp_path):
    path = tmp_path / "ontology-runs.json"
    path.write_text(
        """
        {
          "revision": 1,
          "runs": [{
            "run_id": "ODR-LEGACY",
            "connection_id": "prod-core",
            "source_generation_id": "generation-legacy",
            "status": "queued"
          }]
        }
        """,
        encoding="utf-8",
    )
    store = OntologyRunStore(path)

    record = store.get("ODR-LEGACY")
    assert record is not None
    assert record["revision"] == 0
    assert record["checkpoint"] == {"name": "queued", "payload": {}}
    assert record["cancel_requested"] is False
    assert record["attempt_count"] == 0
    assert record["max_attempts"] > 0
    assert record["history"] == []

    record["checkpoint"]["payload"]["tampered"] = True
    assert store.get("ODR-LEGACY")["checkpoint"]["payload"] == {}


def test_retry_backoff_and_deadline_are_durable_and_bounded(tmp_path):
    store = OntologyRunStore(
        tmp_path / "ontology-runs.json",
        max_attempts=2,
        retry_base_seconds=5,
        retry_max_seconds=30,
        default_deadline_seconds=60,
    )
    created, _ = _create(store)
    first = store.claim(
        created["run_id"],
        expected_revision=created["revision"],
        owner="worker-a",
        lease_seconds=10,
        now=NOW,
    )
    retrying = store.fail(
        first["run_id"],
        expected_revision=first["revision"],
        owner="worker-a",
        fencing_token=first["fencing_token"],
        failure_class="transient_provider",
        message="temporary outage",
        now=NOW,
    )

    assert retrying["status"] == "retrying"
    assert retrying["next_attempt_at"] == (NOW + timedelta(seconds=5)).isoformat()
    assert OntologyRunStore(store.path).list_due(now=NOW + timedelta(seconds=4)) == []

    due = OntologyRunStore(store.path).list_due(now=NOW + timedelta(seconds=5))
    assert [row["run_id"] for row in due] == [created["run_id"]]
    second = store.claim(
        created["run_id"],
        expected_revision=due[0]["revision"],
        owner="worker-b",
        lease_seconds=10,
        now=NOW + timedelta(seconds=5),
    )
    failed = store.fail(
        second["run_id"],
        expected_revision=second["revision"],
        owner="worker-b",
        fencing_token=second["fencing_token"],
        failure_class="transient_provider",
        message="still unavailable",
        now=NOW + timedelta(seconds=5),
    )

    assert failed["status"] == "failed"
    assert failed["failure_class"] == "attempts_exhausted"
    assert failed["next_attempt_at"] == ""
    assert OntologyRunStore(store.path).list_due(now=NOW + timedelta(minutes=5)) == []


def test_cancel_is_durable_and_invalidates_the_active_owner(tmp_path):
    store = OntologyRunStore(tmp_path / "ontology-runs.json")
    created, _ = _create(store)
    claimed = store.claim(
        created["run_id"],
        expected_revision=created["revision"],
        owner="worker-a",
        lease_seconds=30,
        now=NOW,
    )

    cancelled = OntologyRunStore(store.path).request_cancel(
        claimed["run_id"],
        expected_revision=claimed["revision"],
        actor="operator@example.com",
        reason="source was disabled",
        now=NOW + timedelta(seconds=1),
    )

    assert cancelled["status"] == "cancelled"
    assert cancelled["cancel_requested"] is True
    assert cancelled["lease_owner"] == ""
    assert cancelled["history"][-1]["status"] == "cancelled"
    with pytest.raises(RunLeaseLost):
        store.checkpoint(
            claimed["run_id"],
            expected_revision=cancelled["revision"],
            owner="worker-a",
            fencing_token=claimed["fencing_token"],
            name="evidence_collected",
            payload={"count": 12},
            now=NOW + timedelta(seconds=2),
        )
    assert store.get(claimed["run_id"])["checkpoint"]["name"] == "queued"


def test_expired_owner_cannot_checkpoint_after_new_fenced_claim(tmp_path):
    path = tmp_path / "ontology-runs.json"
    stale_store = OntologyRunStore(path)
    new_store = OntologyRunStore(path)
    created, _ = _create(stale_store)
    stale = stale_store.claim(
        created["run_id"],
        expected_revision=created["revision"],
        owner="worker-stale",
        lease_seconds=5,
        now=NOW,
    )
    due = new_store.list_due(now=NOW + timedelta(seconds=6))
    fresh = new_store.claim(
        created["run_id"],
        expected_revision=due[0]["revision"],
        owner="worker-fresh",
        lease_seconds=30,
        now=NOW + timedelta(seconds=6),
    )

    with pytest.raises(RunLeaseLost):
        stale_store.checkpoint(
            stale["run_id"],
            expected_revision=fresh["revision"],
            owner="worker-stale",
            fencing_token=stale["fencing_token"],
            name="evidence_collected",
            payload={"should_not_persist": True},
            now=NOW + timedelta(seconds=7),
        )

    final = new_store.get(created["run_id"])
    assert final["status"] == "running"
    assert final["lease_owner"] == "worker-fresh"
    assert final["fencing_token"] > stale["fencing_token"]
    assert final["checkpoint"]["name"] == "queued"
    assert final["history"][-1]["failure_class"] == "lease_lost"
    assert final["history"][-1]["consequential"] is False


def test_lease_renewal_is_durable_and_delays_restart_claim(tmp_path):
    path = tmp_path / "ontology-runs.json"
    store = OntologyRunStore(path)
    created, _ = _create(store)
    claimed = store.claim(
        created["run_id"],
        expected_revision=created["revision"],
        owner="worker-a",
        lease_seconds=5,
        now=NOW,
    )

    renewed = store.renew_lease(
        claimed["run_id"],
        expected_revision=claimed["revision"],
        owner="worker-a",
        fencing_token=claimed["fencing_token"],
        lease_seconds=10,
        now=NOW + timedelta(seconds=4),
    )

    restarted = OntologyRunStore(path)
    assert restarted.list_due(now=NOW + timedelta(seconds=6)) == []
    assert [row["run_id"] for row in restarted.list_due(now=NOW + timedelta(seconds=15))] == [
        created["run_id"]
    ]
    assert renewed["history"][-1]["message"] == "Lease renewed"


@pytest.fixture(params=["file", "document"])
def run_state_backend(tmp_path, request):
    if request.param == "document":
        root = tmp_path / "documents"
        path = root / "ontology" / "coordinator-state.json"
        store = OntologyRunStore(
            root / "unused.json",
            document_store=OneLakeDocumentStore(root),
        )
    else:
        path = tmp_path / "ontology-runs.json"
        store = OntologyRunStore(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return store, path


@pytest.mark.parametrize("operation", ["read", "write"])
@pytest.mark.parametrize(
    "damage",
    [
        "extra_member",
        "missing_member",
        "duplicate_order",
        "case_collision",
        "mismatched_identity",
        "invalid_member",
        "unknown_epoch_field",
        "unknown_member_field",
        "unknown_status",
        "unknown_outcome",
        "drained_pending",
        "invalid_cursor",
        "invalid_attempt",
    ],
)
def test_incompatible_epoch_state_is_never_hidden_or_overwritten(
    run_state_backend, operation, damage
):
    store, path = run_state_backend
    store.ensure_eligible_epoch(
        member_ids=["connection-a", "connection-b"],
        registry_revision=1,
        registry_hash="registry-snapshot",
        now=NOW,
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    epoch = document["eligible_epochs"][0]
    if damage == "extra_member":
        epoch["members"]["connection-c"] = {"outcome": "pending"}
    elif damage == "missing_member":
        del epoch["members"]["connection-b"]
    elif damage == "duplicate_order":
        epoch["member_order"].append("CONNECTION-A")
    elif damage == "case_collision":
        epoch["members"]["CONNECTION-A"] = dict(epoch["members"]["connection-a"])
    elif damage == "mismatched_identity":
        epoch["members"]["connection-a"]["connection_id"] = "connection-c"
    elif damage == "invalid_member":
        epoch["members"]["connection-a"] = []
    elif damage == "unknown_epoch_field":
        epoch["retirement_fence"] = 1
    elif damage == "unknown_member_field":
        epoch["members"]["connection-a"]["retirement_fence"] = 1
    elif damage == "unknown_status":
        epoch["status"] = "retiring"
    elif damage == "unknown_outcome":
        epoch["members"]["connection-a"]["outcome"] = "retiring"
    elif damage == "drained_pending":
        epoch["status"] = "drained"
    elif damage == "invalid_cursor":
        epoch["cursor"] = len(epoch["member_order"])
    else:
        epoch["members"]["connection-a"]["attempt_count"] = True
    path.write_text(json.dumps(document), encoding="utf-8")
    original = path.read_bytes()

    with pytest.raises((TypeError, ValueError), match="(?i)eligible"):
        store.active_or_latest_epoch() if operation == "read" else _create(store)

    assert path.read_bytes() == original


def test_legacy_epoch_normalizes_case_without_losing_member_data(run_state_backend):
    store, path = run_state_backend
    store.ensure_eligible_epoch(
        member_ids=["connection-a"], registry_revision=1,
        registry_hash="registry-snapshot", now=NOW,
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    epoch = document["eligible_epochs"][0]
    member = epoch["members"].pop("connection-a")
    member["connection_id"] = "Connection-A"
    member["reason_code"] = "retained-legacy-reason"
    epoch["member_order"] = ["Connection-A"]
    epoch["members"]["Connection-A"] = member
    path.write_text(json.dumps(document), encoding="utf-8")

    _create(store)

    persisted = json.loads(path.read_text(encoding="utf-8"))["eligible_epochs"][0]
    assert persisted["member_order"] == ["connection-a"]
    assert persisted["members"]["connection-a"]["reason_code"] == "retained-legacy-reason"
    assert persisted["members"]["connection-a"]["connection_id"] == "connection-a"


@pytest.mark.parametrize("version", [None, "1.3.0", "1.4.0"])
@pytest.mark.parametrize("operation", ["read", "write"])
def test_unknown_state_fields_are_not_discarded(run_state_backend, version, operation):
    store, path = run_state_backend
    payload = {
        "revision": 1,
        "runs": [],
        "fixture_retirements": {"fixture-id": {"fence": 3}},
    }
    if version is not None:
        payload["schema_version"] = version
    path.write_text(json.dumps(payload), encoding="utf-8")
    original = path.read_bytes()

    with pytest.raises(ValueError, match="unsupported fields"):
        store.list_runs() if operation == "read" else _create(store)

    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "version", ["1.4.1", "1.5.0", "2.0.0", "invalid", "", None, 1, [], {}]
)
@pytest.mark.parametrize("operation", ["read", "write"])
def test_unsupported_state_schema_cannot_be_read_or_rewritten(
    run_state_backend, version, operation
):
    store, path = run_state_backend
    path.write_text(
        json.dumps({"schema_version": version, "revision": 1, "runs": []}),
        encoding="utf-8",
    )
    original = path.read_bytes()

    with pytest.raises(ValueError, match="unsupported.*schema version"):
        store.list_runs() if operation == "read" else _create(store)

    assert path.read_bytes() == original


@pytest.mark.parametrize("version", [None, "1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"])
def test_supported_legacy_state_schemas_remain_writable(run_state_backend, version):
    store, path = run_state_backend
    payload = {"revision": 0, "runs": []}
    if version is not None:
        payload["schema_version"] = version
    path.write_text(json.dumps(payload), encoding="utf-8")

    created, inserted = _create(store)

    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert inserted is True
    assert persisted["schema_version"] == store.SCHEMA_VERSION
    assert persisted["revision"] == 1
    assert store.get(created["run_id"])["run_id"] == created["run_id"]


def test_unrecognized_in_memory_state_is_not_silently_discarded(run_state_backend):
    store, path = run_state_backend
    _create(store)
    original = path.read_bytes()
    state = store._read_state()
    state["fixture_retirements"] = {"fixture-id": {"fence": 3}}

    with pytest.raises(TypeError, match="fixture retirements must be a list"):
        store._write_state(state, expected_revision=state["revision"])

    assert path.read_bytes() == original


def test_concurrent_newer_state_wins_over_stale_writer(run_state_backend):
    store, path = run_state_backend
    _create(store)
    stale = store._read_state()
    future = json.loads(path.read_text(encoding="utf-8"))
    future["schema_version"] = "1.5.0"
    future["revision"] += 1
    future["fixture_retirements"] = {"fixture-id": {"fence": 3}}
    path.write_text(json.dumps(future), encoding="utf-8")
    original = path.read_bytes()

    stale["revision"] += 1
    with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
        store._write_state(stale, expected_revision=stale["revision"] - 1)

    assert path.read_bytes() == original


@pytest.mark.parametrize("change", ["run_message", "updated_at"])
def test_same_revision_known_field_change_cannot_be_overwritten(run_state_backend, change):
    store, path = run_state_backend
    _create(store)
    stale = store._read_state()
    current = json.loads(path.read_text(encoding="utf-8"))
    if change == "run_message":
        current["runs"][0]["message"] = "changed by another writer"
    else:
        current["updated_at"] = "2026-11-08T20:00:00+00:00"
    path.write_text(json.dumps(current), encoding="utf-8")
    competing = path.read_bytes()
    expected_revision = stale["revision"]
    stale["revision"] += 1

    with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
        store._write_state(stale, expected_revision=expected_revision)

    assert path.read_bytes() == competing


@pytest.mark.parametrize("field", ["revision", "next_fencing_token"])
@pytest.mark.parametrize("value", [True, False, -1, "1", "invalid", None, 1.5, [], {}])
@pytest.mark.parametrize("operation", ["read", "write"])
def test_invalid_state_counters_fail_closed(run_state_backend, field, value, operation):
    store, path = run_state_backend
    payload = {
        "schema_version": store.SCHEMA_VERSION,
        "revision": 0,
        "next_fencing_token": 0,
        "runs": [],
    }
    payload[field] = value
    path.write_text(json.dumps(payload), encoding="utf-8")
    original = path.read_bytes()

    with pytest.raises(ValueError, match=f"{field}.*non-negative integer"):
        store.list_runs() if operation == "read" else _create(store)

    assert path.read_bytes() == original


@pytest.mark.parametrize("field", ["revision", "next_fencing_token"])
def test_invalid_in_memory_counters_cannot_be_written(run_state_backend, field):
    store, path = run_state_backend
    _create(store)
    original = path.read_bytes()
    state = store._read_state()
    expected_revision = state["revision"]
    state[field] = False

    with pytest.raises(ValueError, match=f"{field}.*non-negative integer"):
        store._write_state(state, expected_revision=expected_revision)

    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "change", ["unknown_field", "newer_version", "invalid_revision", "invalid_fence"]
)
def test_incompatible_same_revision_state_cannot_be_overwritten(run_state_backend, change):
    store, path = run_state_backend
    _create(store)
    stale = store._read_state()
    current = json.loads(path.read_text(encoding="utf-8"))
    if change == "unknown_field":
        current["fixture_retirements"] = {"fixture-id": {"fence": 3}}
    elif change == "newer_version":
        current["schema_version"] = "1.5.0"
    elif change == "invalid_revision":
        current["revision"] = str(current["revision"])
    else:
        current["next_fencing_token"] = None
    path.write_text(json.dumps(current), encoding="utf-8")
    original = path.read_bytes()
    expected_revision = stale["revision"]
    stale["revision"] += 1

    with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
        store._write_state(stale, expected_revision=expected_revision)

    assert path.read_bytes() == original


def test_document_state_change_after_write_snapshot_is_not_overwritten(tmp_path, monkeypatch):
    root = tmp_path / "documents"
    path = root / "ontology" / "coordinator-state.json"
    documents = OneLakeDocumentStore(root)
    store = OntologyRunStore(root / "unused.json", document_store=documents)
    _create(store)
    stale = store._read_state()
    expected_revision = stale["revision"]
    stale["revision"] += 1
    replace = documents.replace_if_match
    changed = {}

    def concurrent_replace(name, payload, *, expected_etag):
        current = json.loads(path.read_text(encoding="utf-8"))
        current["fixture_retirements"] = {"fixture-id": {"fence": 3}}
        path.write_text(json.dumps(current), encoding="utf-8")
        changed["bytes"] = path.read_bytes()
        return replace(name, payload, expected_etag=expected_etag)

    monkeypatch.setattr(documents, "replace_if_match", concurrent_replace)
    with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
        store._write_state(stale, expected_revision=expected_revision)

    assert path.read_bytes() == changed["bytes"]


def test_document_creation_race_preserves_competing_state(tmp_path, monkeypatch):
    root = tmp_path / "documents"
    path = root / "ontology" / "coordinator-state.json"
    documents = OneLakeDocumentStore(root)
    store = OntologyRunStore(root / "unused.json", document_store=documents)
    state = store._read_state()
    state["revision"] += 1
    create = documents.create_only
    competing = b'{"revision": 0, "fixture_retirements": {"fixture-id": {}}}'

    def concurrent_create(name, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(competing)
        return create(name, payload)

    monkeypatch.setattr(documents, "create_only", concurrent_create)
    with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
        store._write_state(state, expected_revision=0)

    assert path.read_bytes() == competing


def test_document_write_lost_acknowledgment_reloads_before_retry(tmp_path, monkeypatch):
    root = tmp_path / "documents"
    path = root / "ontology" / "coordinator-state.json"
    documents = OneLakeDocumentStore(root)
    store = OntologyRunStore(root / "unused.json", document_store=documents)
    _create(store)
    state = store._read_state()
    revision = state["revision"]
    updated_at = state["updated_at"]
    replace = documents.replace_if_match

    def lost_ack(name, payload, *, expected_etag):
        replace(name, payload, expected_etag=expected_etag)
        raise OSError("write acknowledgment lost")

    monkeypatch.setattr(documents, "replace_if_match", lost_ack)
    with pytest.raises(OSError, match="acknowledgment lost"):
        store._persist_advanced(state, NOW)
    assert state["revision"] == revision
    assert state["updated_at"] == updated_at
    assert json.loads(path.read_text(encoding="utf-8"))["revision"] == revision + 1

    monkeypatch.setattr(documents, "replace_if_match", replace)
    with pytest.raises(RunClaimConflict, match="run_store_revision_conflict"):
        store._persist_advanced(state, NOW)
    assert state["revision"] == revision
    assert json.loads(path.read_text(encoding="utf-8"))["revision"] == revision + 1


@pytest.mark.parametrize("delta", [0, 2])
def test_state_write_must_advance_revision_once(run_state_backend, delta):
    store, path = run_state_backend
    _create(store)
    original = path.read_bytes()
    state = store._read_state()
    expected_revision = state["revision"]
    state["revision"] += delta

    with pytest.raises(ValueError, match="revision must advance exactly once"):
        store._write_state(state, expected_revision=expected_revision)

    assert path.read_bytes() == original


def test_state_write_cannot_decrease_the_fencing_counter(run_state_backend):
    store, path = run_state_backend
    created, _ = _create(store)
    store.claim(
        created["run_id"],
        expected_revision=created["revision"],
        owner="worker-a",
        lease_seconds=30,
        now=NOW,
    )
    original = path.read_bytes()
    state = store._read_state()
    expected_revision = state["revision"]
    assert state["next_fencing_token"] > 0
    state["next_fencing_token"] = 0
    state["revision"] += 1

    with pytest.raises(ValueError, match="next_fencing_token cannot decrease"):
        store._write_state(state, expected_revision=expected_revision)

    assert path.read_bytes() == original
