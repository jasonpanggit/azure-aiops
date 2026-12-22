"""Independent domain history migration and change-window regressions."""

import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_onboarding_inventory_identity_run import InventoryPort, RecordingSource, _vm
from test_ontology_inventory_coverage import (
    CONNECTION,
    NOW,
    TypedSource,
    _service,
    _validate,
)

from fabric import domain_refresh
from fabric.auth import FabricAuthConfig
from fabric.config import FabricRuntimeConfig
from fabric.domain_bootstrap import bootstrap_domain_connection
from intelligence.inventory.fabric_publication import InventoryFabricPublisher
from intelligence.inventory.query_adapter import InventoryScanBatch
from onboarding.arg_partitioning import hash_partition_index
from onboarding.config import ConnectorConfig
from onboarding.ingestion_state import StateStore
from onboarding.inventory_coverage import InventoryCoverageError
from onboarding.paths import connection_dataset_root
from storage.datasets import COMBINED_ACTIVATION_QUERY_VERSION, DatasetStore
from storage.locking import RunLock, RunLockContended


def _roots(tmp_path):
    shared, domain = tmp_path / "shared", tmp_path / "domain"
    return (
        shared,
        domain,
        connection_dataset_root(shared, CONNECTION.connection_id),
        connection_dataset_root(domain, CONNECTION.connection_id),
    )


def _bootstrap(shared, domain):
    bootstrap_domain_connection(str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None)


def _inventory_service(root, source):
    service = _service(root, source, lambda: NOW)
    service.config = replace(service.config, identity_source="inventory")
    service.inventory_read_port = InventoryPort([
        InventoryScanBatch([_vm()], "product-generation", 1, True),
    ])
    return service


def test_bootstrap_retains_verified_history_and_does_not_change_shared_state(tmp_path):
    shared, domain, old_root, new_root = _roots(tmp_path)
    source = RecordingSource()
    query_windows = []
    fetch = source.fetch

    def record_windows(specs, subscriptions):
        query_windows.append(next(spec.query for spec in specs if spec.name == "resource_changes"))
        return fetch(specs, subscriptions)

    source.fetch = record_windows
    old = _service(old_root, source, lambda: NOW)
    previous = old.run()
    previous_state = copy.deepcopy(old.state.load())
    old_generation = old.store.current_generation()
    old_manifest, old_data = old.store.read_verified_generation(previous["runId"])

    # A product refresh may advance the shared pointer while retaining domain rows.
    InventoryFabricPublisher(DatasetStore(old_root)).publish(
        {"inventory/os_observations": []},
        run_metadata={"runId": "inventory-refresh", "status": "completed", "subscriptions": ["sub-1"]},
    )
    product_generation = old.store.current_generation()
    _bootstrap(shared, domain)
    owner = _inventory_service(new_root, source)
    bootstrap = owner.store.read_verified_generation(previous["runId"])[0]
    assert bootstrap["domainBootstrap"]["source_integrity_hash"] == old_manifest["integrityHash"]
    assert owner.store.read_dataset("changes/resource_changes") == old_data["changes/resource_changes"]
    assert owner.store.read_dataset("exposure/source_partition_rows") == old_data["exposure/source_partition_rows"]
    assert owner.state.load()["resourceChangesWatermark"] == previous_state["resourceChangesWatermark"]

    source.payload["resource_changes"][0]["properties"]["changeAttributes"]["timestamp"] = "2026-09-07T06:00:00Z"
    first = owner.run()
    assert owner.state.load()["resourceChangesWatermark"] == "2026-09-07T06:00:00Z"
    first_state = copy.deepcopy(owner.state.load())
    shared_owner = _service(old_root, RecordingSource(), lambda: NOW)
    shared_owner.run()
    assert owner.state.load() == first_state
    shared_state_after_run = copy.deepcopy(old.state.load())
    shared_pointer_after_run = old.store.current_generation()
    second = owner.run()
    assert second["ontologyInventory"]["previous_generation_id"] == first["runId"]
    assert owner.state.load()["resourceChangesWatermark"] == "2026-09-07T06:00:00Z"
    assert "2026-09-07T05:50:00Z" in query_windows[-1]
    assert old.state.load() == shared_state_after_run
    assert old.store.current_generation() == shared_pointer_after_run != product_generation
    assert product_generation != old_generation
    assert old.store.read_verified_generation(previous["runId"])[0] == old_manifest
    with pytest.raises(InventoryCoverageError, match="scope_or_generation_conflict"):
        _validate(second, {
            name: owner.store.read_dataset(name)
            for name in ("situations/source_status", "exposure/source_partition_rows", "entities/CostActual")
        })


def test_bootstrap_refuses_concurrent_shared_writer(tmp_path):
    shared, domain, old_root, _ = _roots(tmp_path)
    old = _service(old_root, RecordingSource(), lambda: NOW)
    old.run()
    before = old.state.load()
    with RunLock(old_root), pytest.raises(RunLockContended):
        _bootstrap(shared, domain)
    assert old.state.load() == before


@pytest.mark.parametrize(
    "damage", ["missing", "deleted-generation", "missing-ancestor", "retained-conflict"]
)
def test_bootstrap_fails_without_verified_complete_shared_history(tmp_path, damage):
    shared, domain, old_root, new_root = _roots(tmp_path)
    source = RecordingSource()
    old = _service(old_root, source, lambda: NOW)
    if damage != "missing":
        previous = old.run()
        if damage == "deleted-generation":
            import shutil
            shutil.rmtree(old.store.generation_path(previous["runId"]))
        elif damage == "missing-ancestor":
            import shutil
            old.run()
            shutil.rmtree(old.store.generation_path(previous["runId"]))
        else:
            DatasetStore(old_root).publish(
                {"changes/resource_changes": []}, {},
                {"runId": "different", "status": "completed", "subscriptions": ["sub-1"]},
            )
    state_before = old.state.load()
    pointer_before = old.store.current_generation()
    with pytest.raises(ValueError, match="domain_bootstrap_"):
        _bootstrap(shared, domain)
    assert old.state.load() == state_before
    assert old.store.current_generation() == pointer_before
    assert DatasetStore(new_root).current_generation() is None


@pytest.mark.parametrize("failure", ["failed", "incomplete", "wrong-scope", "bad-row"])
def test_inventory_change_query_failure_never_advances_watermark(tmp_path, failure):
    shared, domain, old_root, new_root = _roots(tmp_path)
    source = RecordingSource()
    old = _service(old_root, source, lambda: NOW)
    old.run()
    _bootstrap(shared, domain)
    old_watermark = old.state.load()["resourceChangesWatermark"]
    source.payload["resource_changes"][0]["properties"]["changeAttributes"]["timestamp"] = "2026-09-07T06:00:00Z"
    fetch = source.fetch

    def broken(specs, subscriptions):
        if failure == "failed":
            source.failure = "resource_changes"
        result = fetch(specs, subscriptions)
        if failure == "incomplete":
            result["resource_changes"] = replace(
                result["resource_changes"],
                paging=replace(result["resource_changes"].paging, provider_verified=False),
            )
        elif failure == "wrong-scope":
            result["resource_changes"] = replace(result["resource_changes"], scope=("foreign",))
        elif failure == "bad-row":
            result["resource_changes"] = replace(
                result["resource_changes"],
                rows=({**result["resource_changes"].rows[0], "tenantId": "foreign"},),
            )
        return result

    source.fetch = broken
    owner = _inventory_service(new_root, source)
    if failure == "wrong-scope":
        with pytest.raises(ValueError, match="change_query_outcome_scope_unproved"):
            owner.run()
        assert owner.state.load()["resourceChangesWatermark"] == old_watermark
        return
    manifest = owner.run()
    assert owner.state.load()["resourceChangesWatermark"] == old_watermark
    query = next(
        row for row in manifest["ontologyInventory"]["queries"]
        if row["query_name"] == "resource_changes"
    )
    assert query["status"] == "failed"
    status = next(
        row for row in owner.store.read_dataset("situations/source_status")
        if row.get("source_family") == "resource_changes"
    )
    assert status["completeness"] == "stale"


def _combined(
    shared, now, *, bad_scope=False, old=False, missing_tenant=False,
    subscription_scope=False, scope_damage="", missing_source_completed=False,
):
    observed = now - timedelta(days=8 if old else 1)
    historical = now - timedelta(days=30)
    changes = [{
        "id": "historic-change",
        "connection_id": "foreign" if bad_scope else CONNECTION.connection_id,
        "targetResourceId": "/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm",
        "changedAt": historical.isoformat(),
        "changeType": "Update",
        "properties": {},
    }]
    source_status = {
        "connection_id": CONNECTION.connection_id,
        "requested_scope": {"subscription": [CONNECTION.subscription_id]},
        "source_family": "historical-source",
    }
    if not missing_tenant:
        source_status["tenant_id"] = CONNECTION.tenant_id
    statuses = [source_status]
    subscriptions = []
    if subscription_scope:
        statuses = [{
            "connection_id": CONNECTION.connection_id,
            "source_family": "resource_containers",
            "requested_scope": {"subscription": [CONNECTION.subscription_id]},
            "status": "succeeded",
            "completeness": "complete",
            "run_id": "missing-source",
            "attempted_generation": "missing-source",
            "effective_generation": "missing-source",
            "observed_at": observed.isoformat(),
        }]
        subscriptions = [{
            "id": "/subscriptions/sub-1",
            "sourceId": "/subscriptions/sub-1",
            "sourceSystem": "arg:ResourceContainers",
            "tenantId": CONNECTION.tenant_id,
            "subscriptionId": CONNECTION.subscription_id,
            "connection_id": CONNECTION.connection_id,
            "lastObservedTimestamp": observed.isoformat(),
        }]
        if scope_damage == "tenant":
            subscriptions[0]["tenantId"] = "foreign"
        elif scope_damage == "source":
            subscriptions[0]["sourceSystem"] = "unknown"
        elif scope_damage == "subscription":
            subscriptions[0]["id"] = "/subscriptions/foreign"
        elif scope_damage == "source-id":
            subscriptions[0]["sourceId"] = "/subscriptions/foreign"
        elif scope_damage == "subscription-id":
            subscriptions[0]["subscriptionId"] = "foreign"
        elif scope_damage == "observation":
            subscriptions[0]["lastObservedTimestamp"] = (observed - timedelta(days=1)).isoformat()
        elif scope_damage == "connection":
            statuses[0]["connection_id"] = "foreign"
        elif scope_damage == "scope":
            statuses[0]["requested_scope"] = {"subscription": ["foreign"]}
        elif scope_damage == "status":
            statuses[0]["status"] = "failed"
        elif scope_damage == "incomplete":
            statuses[0]["completeness"] = "stale"
        elif scope_damage == "attempt":
            statuses[0]["attempted_generation"] = "previous-source"
        elif scope_damage == "run":
            statuses[0]["run_id"] = "previous-source"
        elif scope_damage == "effective":
            statuses[0]["effective_generation"] = "previous-source"
        elif scope_damage == "observed":
            statuses[0]["observed_at"] = (observed - timedelta(days=1)).isoformat()
        elif scope_damage == "duplicate":
            statuses.append(copy.deepcopy(statuses[0]))
    manifest = DatasetStore(shared).publish(
        {"changes/resource_changes": changes, "situations/source_status": statuses,
         "entities/Subscription": subscriptions,
         "exposure/source_partition_rows": []},
        {},
        {
            "runId": "combined-history", "status": "completed",
            "queryVersion": COMBINED_ACTIVATION_QUERY_VERSION,
            "startedAt": observed.isoformat(), "completedAt": observed.isoformat(),
            "sourceConnectionIds": [CONNECTION.connection_id], "sourceRunIds": ["missing-source"],
            "sourceProvenance": {
                "contract": "combined-source-provenance/v1",
                "sources": [{
                    "connectionId": CONNECTION.connection_id, "runId": "missing-source",
                    "manifestIntegrityHash": "1" * 64, "startedAt": observed.isoformat(),
                    "completedAt": None if missing_source_completed else observed.isoformat(),
                    "subscriptions": ["sub-1"],
                    "queryVersion": "1", "representation": "normalized_snapshot",
                }],
            },
        },
        ontology={},
    )
    DatasetStore(connection_dataset_root(shared, CONNECTION.connection_id)).publish(
        {"inventory/os_observations": []}, {},
        {"runId": "inventory-current", "status": "completed", "subscriptions": ["sub-1"]},
    )
    return manifest, changes


def _publish_unproved_initial_shared_history(old_root, *, bad_scope=False):
    import shutil

    source_root = f"{old_root}-stale"
    old = _service(source_root, RecordingSource(), lambda: NOW)
    old.run()
    store = DatasetStore(source_root)
    original, datasets = store.read_verified_generation(old.state.load()["lastRunId"])
    ontology = datasets.pop("ontology/ontology")[0]
    generation = "unproved-initial-history"
    metadata = {
        key: value for key, value in original.items()
        if key not in {"datasets", "changedDatasets", "contentHash", "integrityHash"}
    }
    proof = copy.deepcopy(metadata["ontologyInventory"])
    proof.update(
        generation_id=generation,
        previous_generation_id="",
        predecessor_consistent=False,
        history_lineage_id=generation,
        history_ancestors=[],
    )
    if bad_scope:
        proof["connection_id"] = "foreign"
    metadata.update(runId=generation, ontologyInventory=proof)
    manifest = store.publish(datasets, {}, metadata, ontology=ontology)
    shutil.copytree(
        store.generation_path(manifest["runId"]),
        Path(old_root) / "generations" / manifest["runId"],
    )
    shared_state = StateStore(old_root)
    shared_state.save({
        "lastRunId": manifest["runId"],
        "lastSuccessfulRun": manifest["runId"],
        "resourceChangesWatermark": manifest["resourceChangesWatermark"],
        "watermarkVersion": 2,
        "contentHash": manifest["contentHash"],
        "subscriptions": [CONNECTION.subscription_id],
    })
    return DatasetStore(old_root), shared_state


def test_combined_generation_bootstraps_empty_domain_with_only_unproved_initial_history(
    tmp_path,
):
    shared, domain, old_root, new_root = _roots(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    combined, changes = _combined(shared, now)
    shared_store, shared_state = _publish_unproved_initial_shared_history(old_root)
    state_before = copy.deepcopy(shared_state.load())
    pointer_before = shared_store.current_generation()

    bootstrap_domain_connection(
        str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
        combined_source_generation=combined["runId"],
    )

    target_state = StateStore(new_root).load()
    manifest, datasets = DatasetStore(new_root).read_verified_generation(
        target_state["lastRunId"]
    )
    assert manifest["domainBootstrap"]["source_run_id"] == combined["runId"]
    assert manifest["domainBootstrap"]["scope_evidence"] == "tenant-bound-source-status"
    assert datasets["changes/resource_changes"] == changes
    assert shared_state.load() == state_before
    assert shared_store.current_generation() == pointer_before


def test_combined_bootstrap_preserves_current_only_domain_datasets(tmp_path):
    shared, domain, old_root, new_root = _roots(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    combined, _ = _combined(shared, now)
    shared_store, shared_state = _publish_unproved_initial_shared_history(old_root)
    retained = {
        "situations/situations": [{
            "situation_id": "retained-situation",
            "scope": {"subscription": [CONNECTION.subscription_id]},
        }],
        "situations/evidence": [{
            "evidence_id": "retained-evidence",
            "situation_id": "retained-situation",
        }],
        "situations/links": [{
            "link_id": "retained-link",
            "situation_id": "retained-situation",
            "entity_id": f"/subscriptions/{CONNECTION.subscription_id}/resourceGroups/rg/providers/example/type/name",
        }],
        "situations/audit_events": [{
            "event_id": "retained-audit",
            "situation_id": "retained-situation",
            "evidence_ids": ["retained-evidence"],
        }],
    }
    retained_manifest = shared_store.publish(
        retained, {},
        {"runId": "retained-current", "status": "completed", "subscriptions": ["sub-1"]},
    )
    state_before = copy.deepcopy(shared_state.load())
    pointer_before = shared_store.current_generation()

    bootstrap_domain_connection(
        str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
        combined_source_generation=combined["runId"],
    )

    target_manifest, target_datasets = DatasetStore(new_root).read_verified_generation(
        StateStore(new_root).load()["lastRunId"]
    )
    recovery = target_manifest["domainBootstrap"]
    assert recovery["retained_shared_generation_id"] == retained_manifest["runId"]
    assert recovery["retained_shared_integrity_hash"] == retained_manifest["integrityHash"]
    assert recovery["retained_dataset_integrity_hashes"] == {
        name: retained_manifest["datasets"][name]["integrityHash"] for name in retained
    }
    assert {name: target_datasets[name] for name in retained} == retained
    assert shared_state.load() == state_before
    assert shared_store.current_generation() == pointer_before


def test_combined_generation_does_not_override_shared_scope_conflict(tmp_path):
    shared, domain, old_root, _new_root = _roots(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    combined, _ = _combined(shared, now)
    shared_store, shared_state = _publish_unproved_initial_shared_history(
        old_root, bad_scope=True
    )
    state_before = copy.deepcopy(shared_state.load())
    pointer_before = shared_store.current_generation()

    with pytest.raises(ValueError, match="domain_bootstrap_history_unverified"):
        bootstrap_domain_connection(
            str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
            combined_source_generation=combined["runId"],
        )

    assert shared_state.load() == state_before
    assert shared_store.current_generation() == pointer_before
    assert DatasetStore(connection_dataset_root(domain, CONNECTION.connection_id)).current_generation() is None


def test_tenant_status_bootstrap_accepts_missing_source_completion_time(tmp_path):
    shared, domain, _, new_root = _roots(tmp_path)
    combined, changes = _combined(
        shared, datetime.now(UTC).replace(microsecond=0), missing_source_completed=True
    )
    bootstrap_domain_connection(
        str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
        combined_source_generation=combined["runId"],
    )
    assert DatasetStore(new_root).read_dataset("changes/resource_changes") == changes


@pytest.mark.parametrize("subscription_scope", [False, True])
def test_combined_bootstrap_retains_older_changes_with_fresh_proven_scan(
    tmp_path, subscription_scope
):
    shared, domain, old_root, new_root = _roots(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    combined, changes = _combined(
        shared, now, missing_tenant=subscription_scope, subscription_scope=subscription_scope
    )
    old = _service(old_root, TypedSource(lambda: now), lambda: now)
    assert not old.state.fs.exists(old.state.path)
    bootstrap_domain_connection(
        str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
        combined_source_generation=combined["runId"],
    )
    source = TypedSource(lambda: now)
    source.payload["resource_changes"][0]["properties"]["changeAttributes"]["timestamp"] = (
        now - timedelta(hours=1)
    ).isoformat()
    owner = _service(new_root, source, lambda: now)
    owner.config = replace(owner.config, identity_source="inventory")
    owner.inventory_read_port = InventoryPort([
        InventoryScanBatch([_vm()], "product-generation", 1, True),
    ])
    before = owner.store.read_dataset("changes/resource_changes")
    assert before == changes
    assert owner.state.load()["resourceChangesWatermark"] is None
    manifest = owner.run()
    assert {row["id"] for row in owner.store.read_dataset("changes/resource_changes")} == {
        "historic-change", "change-1"
    }
    assert next(
        row for row in owner.store.read_dataset("changes/resource_changes")
        if row["id"] == "historic-change"
    ) == changes[0]
    assert datetime.fromisoformat(owner.state.load()["resourceChangesWatermark"]) == (
        now - timedelta(hours=1)
    )
    assert manifest["ontologyInventory"]["identity_source"] == "inventory"
    assert manifest["domainHistoryOrigin"]["source_integrity_hash"] == combined["integrityHash"]
    assert manifest["domainHistoryOrigin"]["scope_evidence"] == (
        "same-run-arg-subscription-observation" if subscription_scope
        else "tenant-bound-source-status"
    )
    for _ in range(4):
        manifest = owner.run()
    assert manifest["domainHistoryOrigin"]["kind"] == "combined-retained-history"
    assert next(
        row for row in owner.store.read_dataset("changes/resource_changes")
        if row["id"] == "historic-change"
    ) == changes[0]
    owner.config = replace(owner.config, identity_source="arg")
    with pytest.raises(ValueError, match="combined_bootstrap_arg_identity_forbidden"):
        owner.run()
    assert not old.state.fs.exists(old.state.path)
    assert DatasetStore(shared).read_verified_generation(combined["runId"])[0] == combined


@pytest.mark.parametrize(
    "damage", [
        "tenant", "source", "subscription", "source-id", "subscription-id", "observation",
        "connection", "scope", "status", "incomplete", "run", "attempt", "effective",
        "observed", "duplicate",
    ]
)
def test_combined_bootstrap_rejects_unbound_subscription_evidence(tmp_path, damage):
    shared, domain, _, new_root = _roots(tmp_path)
    combined, _ = _combined(
        shared, datetime.now(UTC).replace(microsecond=0), missing_tenant=True,
        subscription_scope=True, scope_damage=damage,
    )
    with pytest.raises(ValueError, match="domain_bootstrap_combined_tenant_unproved"):
        bootstrap_domain_connection(
            str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
            combined_source_generation=combined["runId"],
        )
    assert DatasetStore(new_root).current_generation() is None


@pytest.mark.parametrize("fail_change_scan", [False, True])
@pytest.mark.parametrize("subscription_scope", [False, True])
def test_domain_owner_end_to_end_preserves_combined_history_and_shared_registry(
    tmp_path, monkeypatch, fail_change_scan, subscription_scope
):
    shared, _, old_root, _ = _roots(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    combined, changes = _combined(
        shared, now, missing_tenant=subscription_scope, subscription_scope=subscription_scope
    )
    registry = Mock()
    registry.list.return_value = [CONNECTION]
    registry.get.return_value = CONNECTION
    monkeypatch.setattr(domain_refresh, "ConnectionRegistry", lambda *a, **k: registry)
    fabric_config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=shared, workspace_id="workspace", lakehouse_id="lakehouse",
        local_onelake_root=tmp_path / "lakehouse",
    )
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _: fabric_config)
    pointer = SimpleNamespace(
        pointer=SimpleNamespace(source_generation="inventory-run", active_generation="product"),
    )
    reader = Mock()
    reader.read_pointer.return_value = pointer
    monkeypatch.setattr(domain_refresh, "_inventory_pointer_reader", lambda *a: reader)
    inventory = {name: [] for name in domain_refresh._INVENTORY_DATASETS}
    inventory_manifest = {"runId": "inventory-run", "integrityHash": "1" * 64}
    monkeypatch.setattr(
        domain_refresh, "_pinned_inventory",
        lambda *a: (inventory_manifest, inventory),
    )
    adapter = InventoryPort([InventoryScanBatch([_vm()], "product-generation", 1, True)])
    adapter.source_generation = lambda: "inventory-run"
    monkeypatch.setattr(domain_refresh, "build_inventory_sql_adapter", lambda *a, **k: adapter)
    publication = Mock(side_effect=lambda **kwargs: SimpleNamespace(
        status="completed", source_run_id=kwargs["replay_source_run_id"], tables=[],
    ))
    runtime = SimpleNamespace(service=SimpleNamespace(sql_reader=object(), sync=publication))
    monkeypatch.setattr(domain_refresh, "build_runtime", lambda *a, **k: runtime)
    source = TypedSource(lambda: now, failure="resource_changes" if fail_change_scan else "")
    source.payload["resource_changes"][0]["properties"]["changeAttributes"]["timestamp"] = (
        now - timedelta(hours=1)
    ).isoformat()
    requested = []
    change_queries = []
    fetch = source.fetch

    def recording(specs, subscriptions):
        requested.append([spec.name for spec in specs])
        change_queries.append(next(spec.query for spec in specs if spec.name == "resource_changes"))
        return fetch(specs, subscriptions)

    source.fetch = recording

    def make_ingestion(config, connection, resolver, *, inventory_read_port, retirement_safe_partitioning):
        assert retirement_safe_partitioning is True
        root = connection_dataset_root(config.output_dir, connection.connection_id)
        service = _service(root, source, lambda: now)
        service.config = replace(service.config, identity_source="inventory")
        service.inventory_read_port = inventory_read_port
        return service

    monkeypatch.setattr(domain_refresh, "build_connection_ingestion", make_ingestion)
    config = ConnectorConfig(output_dir=shared, identity_source="inventory")
    arguments = {
        "fabric_config_path": "unused",
        "registry_root": str(tmp_path / "registry"),
        "assert_lock_held": lambda: None,
        "combined_bootstrap_generation": combined["runId"],
    }
    if fail_change_scan:
        with pytest.raises(RuntimeError, match="combined_bootstrap_change_scan_unproved"):
            domain_refresh.run_domain_refresh_locked(config, **arguments)
        publication.assert_not_called()
        assert DatasetStore(shared / "broad-domain-refresh").current_generation() is None
        registry.save.assert_not_called()
        return
    result = domain_refresh.run_domain_refresh_locked(config, **arguments)
    assert result["status"] == "completed"
    assert "resources" not in requested[0] and "resource_containers" in requested[0]
    assert "ago(" not in change_queries[0]
    assert (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ") in change_queries[0]
    published = DatasetStore(shared / "broad-domain-refresh").read_dataset("changes/resource_changes")
    assert next(row for row in published if row["id"] == "historic-change") == changes[0]
    assert not _service(old_root, source, lambda: now).state.fs.exists(
        _service(old_root, source, lambda: now).state.path
    )
    registry.save.assert_not_called()
    publication.assert_called_once()


def test_inventory_watermark_requires_proven_multi_page_partition_counts(tmp_path):
    shared, domain, old_root, new_root = _roots(tmp_path)
    source = RecordingSource()
    _service(old_root, source, lambda: NOW).run()
    _bootstrap(shared, domain)
    source.payload["resource_changes"][0]["properties"]["changeAttributes"]["timestamp"] = "2026-09-07T06:00:00Z"
    extra = copy.deepcopy(source.payload["resource_changes"][0])
    extra["id"] = "change-2"
    source.payload["resource_changes"].append(extra)
    fetch = source.fetch
    counts = [0] * 16
    for row in source.payload["resource_changes"]:
        counts[hash_partition_index(row["id"], 16)] += 1

    def partitioned(specs, subscriptions):
        result = fetch(specs, subscriptions)
        outcome = result["resource_changes"]
        result["resource_changes"] = replace(
            outcome,
            sequence="1.0.0:16:2",
            paging=replace(
                outcome.paging, pages_fetched=16, max_pages=16,
                hash_partition_counts=tuple(counts),
                hash_partition_initial_total=2, hash_partition_final_total=2,
            ),
        )
        return result

    source.fetch = partitioned
    owner = _inventory_service(new_root, source)
    owner.run()
    assert owner.state.load()["resourceChangesWatermark"] == "2026-09-07T06:00:00Z"


@pytest.mark.parametrize(
    "damage", ["scope", "window", "missing-tenant", "newer-domain", "failed", "incomplete"]
)
def test_combined_bootstrap_fails_closed_for_unproved_scope_or_overlap(tmp_path, damage):
    shared, domain, old_root, new_root = _roots(tmp_path)
    now = datetime.now(UTC).replace(microsecond=0)
    combined, _ = _combined(
        shared,
        now,
        bad_scope=damage == "scope",
        old=damage == "window",
        missing_tenant=damage == "missing-tenant",
    )
    if damage == "newer-domain":
        DatasetStore(old_root).publish(
            {"changes/resource_changes": [{"id": "unreconciled"}]}, {},
            {"runId": "newer", "status": "completed", "subscriptions": ["sub-1"]},
        )
    if damage in {"scope", "window", "missing-tenant", "newer-domain"}:
        expected_error = (
            "domain_bootstrap_combined_tenant_unproved"
            if damage == "missing-tenant"
            else "domain_bootstrap_combined_"
        )
        with pytest.raises(ValueError, match=expected_error):
            bootstrap_domain_connection(
                str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
                combined_source_generation=combined["runId"],
            )
        return
    bootstrap_domain_connection(
        str(shared), str(domain), CONNECTION, assert_lock_held=lambda: None,
        combined_source_generation=combined["runId"],
    )
    source = TypedSource(lambda: now, failure="resource_changes" if damage == "failed" else "")
    if damage == "incomplete":
        fetch = source.fetch

        def incomplete(specs, subscriptions):
            result = fetch(specs, subscriptions)
            result["resource_changes"] = replace(
                result["resource_changes"],
                paging=replace(result["resource_changes"].paging, provider_verified=False),
            )
            return result
        source.fetch = incomplete
    owner = _service(new_root, source, lambda: now)
    owner.config = replace(owner.config, identity_source="inventory")
    owner.inventory_read_port = InventoryPort([
        InventoryScanBatch([_vm()], "product-generation", 1, True),
    ])
    state = copy.deepcopy(owner.state.load())
    with pytest.raises(InventoryCoverageError, match="combined_bootstrap_change_scan_unproved"):
        owner.run()
    assert owner.state.load() == state
    assert owner.store.read_dataset("changes/resource_changes")[0]["id"] == "historic-change"
