from __future__ import annotations

import json
import shutil
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fabric import domain_refresh
from fabric.auth import FabricAuthConfig
from fabric.config import FabricRuntimeConfig
from fabric_pipelines.vulnerability_pipeline import EXPOSURE_GOLD_POINTER_DOCUMENT
from intelligence.inventory.combine import publish_combined_inventory_snapshot
from onboarding.config import ConnectorConfig
from onboarding.graph_normalize import Normalizer
from onboarding.ingestion_storage import DatasetStore as DiscoveryStore
from onboarding.registry import ConnectionRegistry
from onboarding.service import SubscriptionOnboardingService
from storage.datasets import DatasetStore
from storage.locking import RunLock

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "33333333-3333-3333-3333-333333333333"
SUBSCRIPTIONS = {
    "conn-a": "aaaaaaaa-1111-1111-1111-111111111111",
    "conn-b": "bbbbbbbb-2222-2222-2222-222222222222",
}


@pytest.fixture
def setup_refresh(tmp_path, monkeypatch):
    source = tmp_path / "source"
    registry_root = tmp_path / "registry"
    state_root = tmp_path / "shared-state"
    monkeypatch.setenv("AIOPS_HOME", str(state_root))
    registry = ConnectionRegistry(registry_root)
    service = SubscriptionOnboardingService(source, registry=registry)
    roots = {}
    source_runs = {}
    source_hashes = {}
    real_reader = domain_refresh._inventory_pointer_reader
    for connection_id, subscription in SUBSCRIPTIONS.items():
        service.add(
            connection_id=connection_id,
            tenant_id=TENANT,
            subscription_id=subscription,
            client_id=CLIENT,
            secret_ref="env://TEST_SECRET",
        )
        root = source / "connections" / connection_id
        manifest = DatasetStore(root).publish(
            {
                "inventory/os_observations": [],
                "inventory/source_status": [],
                "inventory/software_observations": [],
                "inventory/software_source_status": [],
                "inventory/resource_observations": [
                    {
                        "tenant_id": TENANT,
                        "subscription_id": subscription,
                        "resource_id": f"/subscriptions/{subscription}/resource",
                        "resource_name": "resource",
                        "resource_type": "microsoft.web/sites",
                        "resource_group": "rg",
                        "location": "australiaeast",
                        "family": "paas",
                        "sku": "",
                        "tier": "",
                        "runtime": "",
                        "provisioning_state": "",
                        "os_name": "",
                        "os_version": "",
                        "timestamp": "2026-01-01T00:00:00Z",
                        "change_version": "change",
                        "ingestion_run_id": f"inventory-{connection_id}",
                        "source_type": "arg",
                        "source_table": "Resources",
                        "observed_at": "2026-01-01T00:00:00Z",
                        "query_version": "resource-observation-v1",
                        "provider_payload_json": "{}",
                        "tags_json": "{}",
                        "provenance_json": "{}",
                    }
                ],
            },
            {},
            {
                "runId": f"inventory-{connection_id}",
                "status": "completed",
                "subscriptions": [subscription],
            },
            ontology={},
        )
        roots[connection_id] = str(root)
        source_runs[connection_id] = manifest["runId"]
        source_hashes[connection_id] = manifest["integrityHash"]
    inventory = publish_combined_inventory_snapshot(
        roots,
        source,
        source_run_ids=source_runs,
        source_manifest_hashes=source_hashes,
        source_connection_identities={
            name: {"tenantId": TENANT, "subscriptionId": subscription}
            for name, subscription in SUBSCRIPTIONS.items()
        },
    )
    pointer = SimpleNamespace(
        pointer=SimpleNamespace(source_generation=inventory["runId"])
    )
    reader = Mock()
    reader.read_pointer.return_value = pointer
    monkeypatch.setattr(domain_refresh, "_inventory_pointer_reader", lambda *_: reader)
    fabric_config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=source,
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_onelake_root=tmp_path / "lakehouse",
    )
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _: fabric_config)

    discovery_status: dict[str, str] = {}
    discovered = []
    fixture = Path("tests/fixtures/mock_arg_responses.json").read_text()

    def sync(self, connection, *, mode, assert_source_lock_held):
        assert mode == "scheduled"
        assert_source_lock_held()
        connection_id = connection.connection_id
        discovered.append(connection_id)
        subscription = SUBSCRIPTIONS[connection_id]
        payload = json.loads(
            fixture.replace("sub-1", subscription).replace(
                "change-1", f"change-{connection_id}"
            )
        )
        graph = Normalizer({"connection_id": connection_id}).normalize(
            payload, datetime(2026, 8, 17, tzinfo=UTC),
            run_id=f"discovery-{connection_id}",
            requested_scope={"subscription": [subscription]},
        )
        if discovery_status.get(connection_id) == "unavailable":
            graph.source_status.append({"completeness": "unavailable"})
        elif discovery_status.get(connection_id) == "missing":
            graph.source_status = []
        manifest = DiscoveryStore(self.connection_output_dir(connection)).publish(
            graph,
            payload,
            {
                "runId": f"discovery-{connection_id}",
                "status": "completed",
                "subscriptions": [subscription],
                "startedAt": "2026-08-17T00:00:00Z",
            },
        )
        return SimpleNamespace(status="succeeded", manifest=manifest), None

    monkeypatch.setattr(domain_refresh, "bootstrap_domain_connection", lambda *args, **kwargs: None)
    monkeypatch.setattr(domain_refresh.ConnectionSyncCoordinator, "run", sync)
    return SimpleNamespace(
        config=ConnectorConfig(output_dir=source),
        source=source,
        registry=registry,
        registry_root=registry_root,
        state_root=state_root,
        inventory=inventory,
        fabric_config=fabric_config,
        reader=reader,
        real_reader=real_reader,
        discovered=discovered,
        discovery_status=discovery_status,
    )


def _run(case, graph_refresher=None):
    with RunLock(case.source) as lock:
        return domain_refresh.run_domain_refresh_locked(
            case.config,
            fabric_config_path="fabric.yaml",
            registry_root=str(case.registry_root),
            assert_lock_held=lock.assert_held,
            graph_refresher=graph_refresher,
        )


def test_real_domain_sync_uses_independent_snapshot_and_exposure_pointer(
    setup_refresh, monkeypatch, capsys
):
    case = setup_refresh
    from intelligence.inventory.combine import publish_combined_inventory_product

    publish_combined_inventory_product(
        case.source, "fabric.yaml", source_run_id=case.inventory["runId"]
    )
    monkeypatch.setattr(domain_refresh, "_inventory_pointer_reader", case.real_reader)
    for connection_id in SUBSCRIPTIONS:
        generation = DatasetStore(case.source / "connections" / connection_id).generation_path(
            f"inventory-{connection_id}"
        )
        assert generation is not None
        shutil.rmtree(generation)
    current = DatasetStore(case.source).current_generation()
    forbidden = Mock(side_effect=AssertionError("inventory publication must not run"))
    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_product", forbidden
    )
    monkeypatch.setattr(
        "intelligence.inventory.combine.republish_combined_snapshot_to_fabric", forbidden
    )
    graph = Mock(spec=["assert_ready", "refresh"])
    graph.refresh.return_value = {"status": "Completed"}
    for key, value in {
        "AIOPS_CONFIG_PATH": "config.yaml",
        "AIOPS_FABRIC_CONFIG": "fabric.yaml",
        "AIOPS_CONNECTION_HOME": str(case.registry_root),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ConnectorConfig, "load", lambda _: case.config)
    monkeypatch.setattr(domain_refresh, "_graph_refresher", lambda *_args: graph)
    assert domain_refresh.main() == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    stages = [
        json.loads(line)
        for line in captured.err.splitlines()
        if line.startswith('{"stage":')
    ]
    assert {"stage": "ontology_publication", "status": "completed"} in stages
    assert {"stage": "gold_staging", "status": "started"} in stages
    assert result["status"] == "completed"
    assert set(case.discovered) == set(SUBSCRIPTIONS)
    assert result["inventory_source_run"] == case.inventory["runId"]
    assert DatasetStore(case.source).current_generation() == current
    assert (case.source / "broad-domain-refresh" / "current").exists()
    combined = DatasetStore(case.source / "broad-domain-refresh").verify_generation(
        result["source_generation"]
    )
    assert combined["pinnedInventorySource"] == {
        "runId": case.inventory["runId"],
        "manifestIntegrityHash": case.inventory["integrityHash"],
    }
    assert {
        (source["connectionId"], source["runId"])
        for source in combined["sourceProvenance"]["sources"]
    } == {(name, f"discovery-{name}") for name in SUBSCRIPTIONS}
    assert (case.fabric_config.local_onelake_root / "Tables/bronze_resources/_delta_log").is_dir()
    assert (case.state_root / EXPOSURE_GOLD_POINTER_DOCUMENT).exists()
    assert not (case.registry_root / EXPOSURE_GOLD_POINTER_DOCUMENT).exists()
    from api.runtime import _exposure_generation_window

    pointer = json.loads((case.state_root / EXPOSURE_GOLD_POINTER_DOCUMENT).read_text())
    assert _exposure_generation_window().active_generation == pointer["readable_generation_id"]
    assert not list((case.fabric_config.local_onelake_root / "Tables").glob("inventory_*"))
    graph.assert_ready.assert_called_once()
    graph.refresh.assert_called_once_with(source_run_id=result["source_generation"])
    forbidden.assert_not_called()


@pytest.mark.parametrize("status", ["unavailable", "missing"])
def test_unavailable_discovery_prevents_combined_and_fabric_writes(
    setup_refresh, monkeypatch, status
):
    case = setup_refresh
    case.discovery_status["conn-b"] = status
    runtime = Mock()
    monkeypatch.setattr(domain_refresh, "build_runtime", runtime)
    with pytest.raises(RuntimeError, match="Discovery source unavailable"):
        _run(case)
    runtime.assert_not_called()
    assert not (case.source / "broad-domain-refresh" / "current").exists()


def test_changed_connection_scope_prevents_publication(setup_refresh, monkeypatch):
    case = setup_refresh
    original = domain_refresh.ConnectionSyncCoordinator.run

    def change_scope(self, connection, **kwargs):
        result = original(self, connection, **kwargs)
        case.registry.save(replace(case.registry.get(connection.connection_id), name="changed"))
        return result

    monkeypatch.setattr(domain_refresh.ConnectionSyncCoordinator, "run", change_scope)
    runtime = Mock()
    monkeypatch.setattr(domain_refresh, "build_runtime", runtime)
    with pytest.raises(RuntimeError, match="definitions changed"):
        _run(case)
    runtime.assert_not_called()


def test_inventory_source_scope_mismatch_stops_before_discovery(setup_refresh):
    case = setup_refresh
    case.registry.save(
        replace(case.registry.get("conn-b"), subscription_id=SUBSCRIPTIONS["conn-a"])
    )
    with pytest.raises(ValueError, match="identity does not match active scope"):
        _run(case)
    assert case.discovered == []


def test_reused_connection_with_changed_tenant_is_rejected(setup_refresh):
    case = setup_refresh
    connection = case.registry.get("conn-b")
    case.registry.save(replace(connection, tenant_id="99999999-9999-9999-9999-999999999999"))
    assert case.registry.get("conn-b").subscription_id == SUBSCRIPTIONS["conn-b"]
    with pytest.raises(ValueError, match="identity does not match active scope"):
        _run(case)
    assert case.discovered == []


@pytest.mark.parametrize(
    "tamper", ["missing", "tenant", "run", "hash", "rows", "status", "serialized-status"]
)
def test_untrusted_or_unscoped_inventory_provenance_is_rejected(setup_refresh, tamper):
    case = setup_refresh
    store = DatasetStore(case.source)
    manifest, datasets = store.read_verified_generation(
        case.inventory["runId"],
        required_datasets=domain_refresh._INVENTORY_DATASETS,
    )
    metadata = {
        "runId": f"tampered-{tamper}",
        "status": "completed",
        "queryVersion": manifest["queryVersion"],
        "sourceConnectionIds": manifest["sourceConnectionIds"],
        "sourceRunIds": manifest["sourceRunIds"],
        "inventorySourceProvenance": manifest["inventorySourceProvenance"],
    }
    if tamper == "missing":
        del metadata["inventorySourceProvenance"]
    elif tamper == "tenant":
        metadata["inventorySourceProvenance"]["sources"][0]["tenantId"] = "another-tenant"
    elif tamper == "run":
        metadata["inventorySourceProvenance"]["sources"][0]["runId"] = "different-run"
    elif tamper == "hash":
        metadata["inventorySourceProvenance"]["sources"][0]["manifestIntegrityHash"] = "invalid"
    elif tamper == "rows":
        datasets["inventory/resource_observations"][0]["subscription_id"] = "out-of-scope"
    else:
        scope = {
            "subscription_connection": ["conn-a"],
            "subscription": [SUBSCRIPTIONS["conn-b"]],
        }
        datasets["inventory/source_status"].append({
            "requested_scope": json.dumps(scope) if tamper == "serialized-status" else scope
        })
    forged = store.publish(datasets, {}, metadata, ontology={})
    case.reader.read_pointer.return_value.pointer.source_generation = forged["runId"]
    with pytest.raises((TypeError, ValueError), match="provenance|scope|integrity hash"):
        _run(case)
    assert case.discovered == []


def test_provenance_tampered_without_rehash_is_rejected(setup_refresh):
    case = setup_refresh
    generation = DatasetStore(case.source).generation_path(case.inventory["runId"])
    assert generation is not None
    manifest_path = Path(generation) / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["inventorySourceProvenance"]["sources"][0]["tenantId"] = "different-tenant"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="integrity hash mismatch"):
        _run(case)
    assert case.discovered == []


def test_shared_source_lease_blocks_cli(setup_refresh, monkeypatch):
    case = setup_refresh
    for key, value in {
        "AIOPS_CONFIG_PATH": "config.yaml",
        "AIOPS_FABRIC_CONFIG": "fabric.yaml",
        "AIOPS_CONNECTION_HOME": str(case.registry_root),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ConnectorConfig, "load", lambda _: case.config)
    work = Mock()
    monkeypatch.setattr(domain_refresh, "run_domain_refresh_locked", work)
    with RunLock(case.source), pytest.raises(RuntimeError, match="already running"):
        domain_refresh.main()
    work.assert_not_called()


def test_main_passes_selected_history_bootstrap_generation(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv("AIOPS_CONFIG_PATH", "config.yaml")
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", "fabric.yaml")
    monkeypatch.setenv("AIOPS_CONNECTION_HOME", str(tmp_path / "connections"))
    monkeypatch.setenv(
        "AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION", "activation-history_1"
    )
    config = ConnectorConfig(output_dir=tmp_path / "source")
    monkeypatch.setattr(ConnectorConfig, "load", lambda _: config)
    monkeypatch.setattr(domain_refresh, "_graph_refresher", lambda *_: None)
    run = Mock(return_value={"status": "completed"})
    monkeypatch.setattr(domain_refresh, "run_domain_refresh_locked", run)

    assert domain_refresh.main() == 0
    capsys.readouterr()
    assert run.call_args.kwargs["combined_bootstrap_generation"] == "activation-history_1"


def test_changed_inventory_pointer_blocks_domain_writes(setup_refresh, monkeypatch):
    case = setup_refresh
    original = case.reader.read_pointer.return_value
    case.reader.read_pointer.side_effect = [
        original, SimpleNamespace(pointer=SimpleNamespace(source_generation="other"))
    ]
    runtime = Mock()
    monkeypatch.setattr(domain_refresh, "build_runtime", runtime)
    with pytest.raises(RuntimeError, match="Inventory product changed"):
        _run(case)
    runtime.assert_not_called()
    assert not (case.source / "broad-domain-refresh" / "current").exists()


def test_inventory_identity_uses_pinned_sql_product_for_each_connection(
    setup_refresh, monkeypatch
):
    case = setup_refresh
    case.config = replace(case.config, identity_source="inventory")
    case.reader.read_pointer.return_value.pointer.active_generation = "product-1"
    adapter = Mock()
    adapter.source_generation.return_value = case.inventory["runId"]
    build_adapter = Mock(return_value=adapter)
    monkeypatch.setattr(domain_refresh, "build_inventory_sql_adapter", build_adapter)
    sql_reader = object()

    def publish(**kwargs):
        return SimpleNamespace(
            status="completed", source_run_id=kwargs["replay_source_run_id"], tables=[]
        )

    reader_runtime = SimpleNamespace(service=SimpleNamespace(sql_reader=sql_reader))
    publisher_runtime = SimpleNamespace(service=SimpleNamespace(sync=publish))
    build_runtime = Mock(side_effect=[reader_runtime, publisher_runtime])
    monkeypatch.setattr(domain_refresh, "build_runtime", build_runtime)
    build_ingestion = Mock()
    monkeypatch.setattr(domain_refresh, "build_connection_ingestion", build_ingestion)
    original_sync = domain_refresh.ConnectionSyncCoordinator.run

    def sync_with_factory(self, connection, **kwargs):
        self.ingestion_factory(connection)
        return original_sync(self, connection, **kwargs)

    monkeypatch.setattr(domain_refresh.ConnectionSyncCoordinator, "run", sync_with_factory)
    result = _run(case)

    assert result["status"] == "completed"
    build_adapter.assert_called_once_with(
        case.reader, sql_reader, expected_generation="product-1"
    )
    assert [call.kwargs["mode"].value for call in build_runtime.call_args_list] == [
        "read",
        "publish",
    ]
    assert len(build_ingestion.call_args_list) == len(SUBSCRIPTIONS)
    for call in build_ingestion.call_args_list:
        assert call.kwargs["inventory_read_port"].service is adapter


def test_inventory_identity_rejects_sql_source_mismatch_before_discovery(
    setup_refresh, monkeypatch
):
    case = setup_refresh
    case.config = replace(case.config, identity_source="inventory")
    case.reader.read_pointer.return_value.pointer.active_generation = "product-1"
    adapter = Mock()
    adapter.source_generation.return_value = "wrong-source"
    monkeypatch.setattr(domain_refresh, "build_inventory_sql_adapter", lambda *a, **k: adapter)
    monkeypatch.setattr(
        domain_refresh, "build_runtime",
        lambda *a, **k: SimpleNamespace(service=SimpleNamespace(sql_reader=object())),
    )
    with pytest.raises(RuntimeError, match="does not match the pinned source"):
        _run(case)
    assert case.discovered == []
    assert not (case.source / "broad-domain-refresh" / "current").exists()


@pytest.mark.parametrize("failure", ["publication", "wrong_generation", "graph"])
def test_domain_or_graph_failure_propagates(setup_refresh, monkeypatch, failure):
    case = setup_refresh

    def sync(**kwargs):
        kwargs["assert_source_lock_held"]()
        return SimpleNamespace(
            status="failed" if failure == "publication" else "completed",
            source_run_id=(
                "wrong" if failure == "wrong_generation" else kwargs["replay_source_run_id"]
            ),
            tables=[],
        )

    monkeypatch.setattr(
        domain_refresh, "build_runtime", lambda *_args, **_kwargs: SimpleNamespace(
            service=SimpleNamespace(sync=sync)
        )
    )
    graph = Mock(spec=["assert_ready", "refresh"])
    graph.refresh.return_value = {"status": "Failed" if failure == "graph" else "Completed"}
    with pytest.raises(RuntimeError):
        _run(case, graph)
    if failure != "graph":
        graph.refresh.assert_not_called()


def test_expired_inventory_source_generation_is_not_needed(setup_refresh):
    case = setup_refresh
    store = DatasetStore(case.source / "connections" / "conn-b")
    generation = store.generation_path("inventory-conn-b")
    assert generation is not None
    shutil.rmtree(generation)
    manifest, datasets = domain_refresh._pinned_inventory(
        DatasetStore(case.source),
        case.inventory["runId"],
        case.registry.list(include_disabled=False),
    )
    assert manifest["runId"] == case.inventory["runId"]
    assert len(datasets["inventory/resource_observations"]) == 2


def test_corrupt_inventory_generation_stops_before_discovery(setup_refresh):
    case = setup_refresh
    generation = DatasetStore(case.source).generation_path(case.inventory["runId"])
    assert generation is not None
    (Path(generation) / "inventory/resource_observations.jsonl").write_text("{}\n")
    with pytest.raises(ValueError, match="mismatch"):
        _run(case)
    assert case.discovered == []


def test_discovery_manifest_mismatch_stops_domain_publication(setup_refresh, monkeypatch):
    case = setup_refresh
    original = domain_refresh.ConnectionSyncCoordinator.run

    def tamper(self, connection, **kwargs):
        result, state = original(self, connection, **kwargs)
        result.manifest["integrityHash"] = "0" * 64
        return result, state

    monkeypatch.setattr(domain_refresh.ConnectionSyncCoordinator, "run", tamper)
    with pytest.raises(RuntimeError, match="does not match acquisition"):
        _run(case)
    assert not (case.source / "broad-domain-refresh" / "current").exists()


def test_graph_preflight_blocks_discovery(setup_refresh):
    case = setup_refresh
    graph = Mock(spec=["assert_ready", "refresh"])
    graph.assert_ready.side_effect = RuntimeError("unresolved graph refresh")
    with pytest.raises(RuntimeError, match="unresolved graph refresh"):
        _run(case, graph)
    assert case.discovered == []
    graph.refresh.assert_not_called()


def test_graph_configuration_requires_both_ids(monkeypatch, tmp_path):
    monkeypatch.setenv("AIOPS_GRAPH_REFRESH_WORKSPACE_ID", "workspace")
    monkeypatch.delenv("AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID", raising=False)
    with pytest.raises(ValueError, match="requires both"):
        domain_refresh._graph_refresher(str(tmp_path), lambda: None)


def test_missing_qualified_product_stops_before_discovery(setup_refresh, monkeypatch):
    case = setup_refresh
    monkeypatch.setattr(domain_refresh, "_inventory_pointer_reader", case.real_reader)
    with pytest.raises(RuntimeError, match="No qualified inventory product"):
        _run(case)
    assert case.discovered == []


def test_lost_source_lease_stops_before_domain_publication(setup_refresh, monkeypatch):
    case = setup_refresh
    runtime = Mock()
    monkeypatch.setattr(domain_refresh, "build_runtime", runtime)

    def guard():
        if case.discovered:
            raise RuntimeError("source lease lost")

    with pytest.raises(RuntimeError, match="source lease lost"):
        domain_refresh.run_domain_refresh_locked(
            case.config,
            fabric_config_path="fabric.yaml",
            registry_root=str(case.registry_root),
            assert_lock_held=guard,
        )
    runtime.assert_not_called()
    assert not (case.source / "broad-domain-refresh" / "current").exists()
