"""Tests for multi-connection inventory refresh orchestration.

Confirms that ``run_inventory_refresh_all_connections`` fans out over every
active ``SubscriptionConnection`` in the onboarding registry (rather than a
single static config), isolates one connection's acquisition failure from the
others, and merges all successful connections' inventory datasets into one
combined snapshot.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from onboarding.credentials import CredentialResolver, EnvironmentSecretProvider
from onboarding.registry import ConnectionRegistry
from onboarding.service import SubscriptionOnboardingService
from onboarding.sync import ConnectionSyncCoordinator

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "33333333-3333-3333-3333-333333333333"
SUB_A = "aaaaaaaa-1111-1111-1111-111111111111"
SUB_B = "bbbbbbbb-2222-2222-2222-222222222222"


class FakeIngestion:
    def run(self, *, assert_source_lock_held=None):
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        return {}


def _build_registry(tmp_path: Path) -> None:
    resolver = CredentialResolver(
        provider=EnvironmentSecretProvider(env={"SPN_SECRET": "s3cret"}),
        credential_factory=lambda **kwargs: object(),
    )
    coordinator = ConnectionSyncCoordinator(
        tmp_path,
        ingestion_factory=lambda connection: FakeIngestion(),
    )
    service = SubscriptionOnboardingService(
        tmp_path,
        registry=ConnectionRegistry(tmp_path),
        resolver=resolver,
        sync_coordinator=coordinator,
    )
    service.add(
        connection_id="conn-a",
        tenant_id=TENANT,
        subscription_id=SUB_A,
        client_id=CLIENT,
        secret_ref="env://SPN_SECRET",
    )
    service.add(
        connection_id="conn-b",
        tenant_id=TENANT,
        subscription_id=SUB_B,
        client_id=CLIENT,
        secret_ref="env://SPN_SECRET",
    )


class FakePipeline:
    def __init__(
        self,
        root: Path,
        rows: list[dict[str, Any]],
        *,
        fail: bool = False,
        resource_rows: list[dict[str, Any]] | None = None,
    ) -> None:
        from storage.datasets import DatasetStore

        self.store = DatasetStore(root)
        self._subscription = {"conn-a": SUB_A, "conn-b": SUB_B}.get(root.name)
        self._rows = rows
        self._fail = fail
        self._resource_rows = resource_rows or []

    def refresh(self, *, assert_source_lock_held=None):
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        if self._fail:
            raise RuntimeError("acquisition boom")
        from dataclasses import dataclass

        manifest = self.store.publish(
            {
                "inventory/os_observations": self._rows,
                "inventory/source_status": [
                    {"source_type": "azure_vm", "state": "ready"}
                ],
                "inventory/software_observations": [],
                "inventory/software_source_status": [
                    {"source_type": "logs", "state": "ready"}
                ],
                "inventory/resource_observations": self._resource_rows,
            },
            {},
            {
                "runId": "run-1",
                "status": "completed",
                "startedAt": "2026-01-01T00:00:00Z",
                "subscriptions": [self._subscription] if self._subscription else [],
            },
            ontology={},
        )

        @dataclass
        class Result:
            manifest: dict[str, Any]

        return Result(manifest=manifest)


def test_refresh_does_not_start_while_shared_source_lease_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from storage.locking import RunLock

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    source_root = tmp_path / "compat"
    config_path.write_text(f"storage:\n  output_dir: {source_root}\n")
    build = Mock(side_effect=RuntimeError("acquisition should not start"))
    monkeypatch.setattr("onboarding.runtime.build_connection_inventory_pipeline", build)

    with RunLock(source_root), pytest.raises(RuntimeError, match="already running"):
        run_inventory_refresh_all_connections(
            str(config_path), registry_root=str(tmp_path)
        )
    build.assert_not_called()


def test_refresh_does_not_reconcile_another_process_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import _run_inventory_refresh_locked
    from onboarding.config import ConnectorConfig
    from ontology.subscription_connection import SyncState

    _build_registry(tmp_path)
    registry = ConnectionRegistry(tmp_path)
    registry.save(
        replace(
            registry.get("conn-a"),
            sync_state=SyncState(
                status="running",
                run_id="other-process",
                started_at="2000-01-01T00:00:00+00:00",
            ),
        )
    )
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda config, connection, _resolver: FakePipeline(
            config.output_dir / "connections" / connection.connection_id,
            [{"resource_id": f"/subscriptions/{connection.connection_id}/vm1"}],
        ),
    )

    def sync(service, connection_id, **_kwargs):
        if connection_id == "conn-a":
            assert service.registry.get(connection_id).sync_state.status == "running"
        return {"status": "succeeded"}

    monkeypatch.setattr(SubscriptionOnboardingService, "sync", sync)
    result = _run_inventory_refresh_locked(
        ConnectorConfig(output_dir=tmp_path / "source"),
        fabric_config_path="",
        registry_root=str(tmp_path),
        connection_id="",
        assert_lock_held=lambda: None,
    )

    assert result["status"] == "completed"
    assert registry.get("conn-a").sync_state.status == "running"


def test_product_refresh_publishes_inventory_without_discovery_or_broad_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from api.inventory_orchestration import _run_inventory_refresh_locked
    from fabric.config import FabricRuntimeConfig
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )
    from onboarding.config import ConnectorConfig
    from storage.datasets import DatasetStore

    _build_registry(tmp_path)
    source_root = tmp_path / "source"
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: FakePipeline(
            source_root / "connections" / connection.connection_id,
            [{"resource_id": f"/subscriptions/{connection.subscription_id}/vm1"}],
        ),
    )
    monkeypatch.setattr(
        FabricRuntimeConfig, "load", lambda _: SimpleNamespace(local_onelake_root=tmp_path)
    )
    discovery = Mock(side_effect=AssertionError("product refresh must not run discovery"))
    legacy = Mock(side_effect=AssertionError("product refresh must not write legacy tables"))
    broad = Mock(side_effect=AssertionError("product refresh must not run broad sync"))
    monkeypatch.setattr(SubscriptionOnboardingService, "sync", discovery)
    monkeypatch.setattr(
        "intelligence.inventory.combine.republish_combined_snapshot_to_fabric", legacy
    )
    monkeypatch.setattr("fabric.runtime.build_runtime", broad)

    def publish(root, _fabric_config, *, source_run_id, expected_manifest_hash, assert_lock_held):
        assert_lock_held()
        manifest, _ = DatasetStore(root).read_verified_generation(
            source_run_id, required_datasets=()
        )
        assert manifest["integrityHash"] == expected_manifest_hash
        assert {item["connectionId"] for item in manifest["inventorySourceProvenance"]["sources"]} == {
            "conn-a", "conn-b"
        }
        return {
            "status": "completed",
            "sourceRunId": source_run_id,
            "fabricTables": [item.physical_name for item in inventory_product_table_contracts()],
            "inventoryProduct": {"status": "completed", "generationId": source_run_id},
        }

    product = Mock(side_effect=publish)
    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_product", product
    )
    result = _run_inventory_refresh_locked(
        ConnectorConfig(output_dir=source_root),
        fabric_config_path="fabric.yaml",
        registry_root=str(tmp_path),
        connection_id="",
        assert_lock_held=lambda: None,
        publication_mode="product",
    )
    assert result["status"] == "completed"
    assert result["entities_manifest"] is None
    assert result["fabric_publication"]["sourceRunId"] == result["combined_manifest"]["runId"]
    product.assert_called_once()
    discovery.assert_not_called()
    legacy.assert_not_called()
    broad.assert_not_called()


def test_product_refresh_requires_all_connections_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import _run_inventory_refresh_locked
    from onboarding.config import ConnectorConfig

    _build_registry(tmp_path)
    source_root = tmp_path / "source"
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: FakePipeline(
            source_root / "connections" / connection.connection_id,
            [],
            fail=connection.connection_id == "conn-b",
        ),
    )
    product = Mock(side_effect=AssertionError("partial scope must not be published"))
    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_product", product
    )
    with pytest.raises(RuntimeError, match="requires successful acquisition"):
        _run_inventory_refresh_locked(
            ConnectorConfig(output_dir=source_root),
            fabric_config_path="fabric.yaml",
            registry_root=str(tmp_path),
            connection_id="",
            assert_lock_held=lambda: None,
            publication_mode="product",
        )
    product.assert_not_called()


def test_product_refresh_promotes_real_five_table_product(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from api.inventory_orchestration import _run_inventory_refresh_locked
    from fabric.auth import FabricAuthConfig
    from fabric.config import FabricRuntimeConfig
    from fabric.product_publisher import FabricProductPublisher
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )
    from intelligence.inventory.models import ResourceObservation
    from onboarding.config import ConnectorConfig
    from storage.datasets import DatasetStore

    _build_registry(tmp_path)
    source_root = tmp_path / "source"
    fabric_config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=source_root,
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_onelake_root=tmp_path / "lakehouse",
    )
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _: fabric_config)

    class Pipeline:
        def __init__(self, connection):
            self.connection = connection
            self.store = DatasetStore(source_root / "connections" / connection.connection_id)

        def refresh(self, *, assert_source_lock_held):
            assert_source_lock_held()
            status = {
                "state": "ready",
                "observed_at": "2026-08-31T10:00:00Z",
                "query_version": "inventory-v1",
                "row_count": 0,
                "error": "",
                "requested_scope": {"subscription": [self.connection.subscription_id]},
            }
            resource = ResourceObservation.from_provider_row(
                {
                    "id": f"/subscriptions/{self.connection.subscription_id}/resourceGroups/rg/providers/Microsoft.Test/items/item",
                    "name": "item",
                    "type": "microsoft.test/items",
                    "tenantId": self.connection.tenant_id,
                    "subscriptionId": self.connection.subscription_id,
                    "resourceGroup": "rg",
                    "properties": {"nested": {"enabled": True}},
                },
                family="paas",
                observed_at="2026-08-31T10:00:00Z",
                ingestion_run_id=f"run-{self.connection.connection_id}",
            )
            manifest = self.store.publish(
                {
                    "inventory/os_observations": [],
                    "inventory/source_status": [{
                        **status,
                        "source_type": "azure_vm",
                        "run_id": f"run-{self.connection.connection_id}",
                    }],
                    "inventory/software_observations": [],
                    "inventory/software_source_status": [
                        {**status, "source_type": "logs", "workspace_count": 0}
                    ],
                    "inventory/resource_observations": [resource.to_fabric_row()],
                },
                {},
                {
                    "runId": f"run-{self.connection.connection_id}",
                    "status": "completed",
                    "subscriptions": [self.connection.subscription_id],
                },
                ontology={},
            )
            return SimpleNamespace(manifest=manifest)

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: Pipeline(connection),
    )
    monkeypatch.setattr(
        SubscriptionOnboardingService, "sync",
        lambda *_args, **_kwargs: pytest.fail("unexpected discovery"),
    )
    result = _run_inventory_refresh_locked(
        ConnectorConfig(output_dir=source_root),
        fabric_config_path="fabric.yaml",
        registry_root=str(tmp_path),
        connection_id="",
        assert_lock_held=lambda: None,
        publication_mode="product",
    )
    publisher = FabricProductPublisher(
        DatasetStore(source_root),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    pointer = publisher.read_pointer().pointer
    assert pointer is not None
    assert pointer.source_generation == result["combined_manifest"]["runId"]
    assert len(publisher.read_manifest(pointer.active_generation).tables) == 5
    from fabric.domain_refresh import _pinned_inventory

    manifest, datasets = _pinned_inventory(
        DatasetStore(source_root),
        pointer.source_generation,
        ConnectionRegistry(tmp_path).list(include_disabled=False),
    )
    assert manifest["runId"] == result["combined_manifest"]["runId"]
    assert len(datasets["inventory/resource_observations"]) == 2


@pytest.mark.parametrize("discovery_mode", [None, "scheduled"])
def test_locked_refresh_preserves_discovery_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, discovery_mode: str | None
) -> None:
    from api.inventory_orchestration import _run_inventory_refresh_locked
    from onboarding.config import ConnectorConfig
    from storage.locking import RunLock

    _build_registry(tmp_path)
    source_root = tmp_path / "source"
    config = ConnectorConfig(output_dir=source_root)
    modes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: FakePipeline(
            source_root / "connections" / connection.connection_id,
            [{"resource_id": f"/subscriptions/{connection.connection_id}/vm1"}],
        ),
    )

    def sync(_service, connection_id, *, mode, assert_source_lock_held):
        assert_source_lock_held()
        modes.append((connection_id, mode))
        return {"status": "succeeded"}

    monkeypatch.setattr(SubscriptionOnboardingService, "sync", sync)
    extra = {} if discovery_mode is None else {"discovery_mode": discovery_mode}
    with RunLock(source_root) as lock:
        result = _run_inventory_refresh_locked(
            config,
            registry_root=str(tmp_path),
            fabric_config_path="",
            connection_id="",
            assert_lock_held=lock.assert_held,
            **extra,
        )
    expected_mode = discovery_mode or "manual"
    assert result["status"] == "completed"
    assert sorted(modes) == [("conn-a", expected_mode), ("conn-b", expected_mode)]

def test_refresh_does_not_merge_after_source_lease_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from storage.datasets import DatasetStore
    from storage.locking import LeaseLostError

    _build_registry(tmp_path)
    source_root = tmp_path / "compat"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {source_root}\n")
    lost = False

    class Guard:
        def assert_held(self):
            if lost:
                raise LeaseLostError("source lease lost")

    @contextmanager
    def lock_context(_lock):
        yield Guard()

    class ExpiringPipeline(FakePipeline):
        def refresh(self, *, assert_source_lock_held=None):
            nonlocal lost
            result = super().refresh(assert_source_lock_held=assert_source_lock_held)
            lost = True
            return result

    pipeline = ExpiringPipeline(
        tmp_path / "connection", [{"resource_id": "/subscriptions/conn-a/vm1"}]
    )
    sync = Mock()
    monkeypatch.setattr("api.inventory_orchestration.renewing_run_lock", lock_context)
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda *_args: pipeline,
    )
    monkeypatch.setattr(SubscriptionOnboardingService, "sync", sync)

    with pytest.raises(LeaseLostError, match="source lease lost"):
        run_inventory_refresh_all_connections(
            str(config_path), registry_root=str(tmp_path), connection_id="conn-a"
        )

    sync.assert_not_called()
    assert DatasetStore(source_root).current_generation() is None


@pytest.mark.parametrize("connection_lease_loss", [False, True])
def test_refresh_all_connections_merges_successful_connections_and_isolates_failure(
    tmp_path: Path, monkeypatch, connection_lease_loss: bool
) -> None:
    from api.inventory_orchestration import (
        run_inventory_refresh_all_connections,
    )
    from onboarding.config import ConnectorConfig

    _build_registry(tmp_path)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {tmp_path / 'compat'}\n", encoding="utf-8"
    )

    pipelines: dict[str, FakePipeline] = {
        "conn-a": FakePipeline(
            tmp_path / "connections" / "conn-a",
            [{"resource_id": "/subscriptions/aaa/vm1", "connection_id": "conn-a"}],
            resource_rows=[
                {
                    "resource_id": "/subscriptions/aaa/sites/app1",
                    "connection_id": "conn-a",
                    "family": "paas",
                    "resource_type": "microsoft.web/sites",
                }
            ],
        ),
        "conn-b": FakePipeline(
            tmp_path / "connections" / "conn-b",
            [],
            fail=True,
        ),
    }
    if connection_lease_loss:
        from storage.locking import LeaseLostError

        pipelines["conn-b"].refresh = Mock(side_effect=LeaseLostError("acquisition boom"))

    def fake_build(config: ConnectorConfig, connection, resolver=None):
        return pipelines[connection.connection_id]

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline", fake_build
    )
    monkeypatch.setattr(
        SubscriptionOnboardingService,
        "sync",
        lambda *_args, **_kwargs: {"status": "succeeded"},
    )

    result = run_inventory_refresh_all_connections(
        str(config_path), registry_root=str(tmp_path)
    )

    assert result["status"] == "partial"
    assert result["connections"]["conn-a"]["status"] == "completed"
    assert result["connections"]["conn-b"]["status"] == "failed"
    assert "acquisition boom" in result["connections"]["conn-b"]["error"]

    from storage.datasets import DatasetStore

    combined_store = DatasetStore(tmp_path / "compat")
    combined_os = combined_store.read_dataset("inventory/os_observations")
    assert [row["resource_id"] for row in combined_os] == ["/subscriptions/aaa/vm1"]
    combined_resources = combined_store.read_dataset("inventory/resource_observations")
    assert [row["resource_id"] for row in combined_resources] == [
        "/subscriptions/aaa/sites/app1"
    ]
    assert result["combined_manifest"]["sourceConnectionIds"] == ["conn-a"]


def test_refresh_all_connections_preserves_remote_store_uri(
    tmp_path: Path, monkeypatch
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from onboarding.config import ConnectorConfig

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {tmp_path / 'compat'}\n",
        encoding="utf-8",
    )
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "connections" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm1"}],
        )
        for connection_id in ("conn-a", "conn-b")
    }
    expected_roots = {
        connection_id: f"abfss://workspace@onelake.dfs.fabric.microsoft.com/lakehouse/Files/aiops/connections/{connection_id}"
        for connection_id in pipelines
    }
    for connection_id, pipeline in pipelines.items():
        pipeline.store.uri_root = expected_roots[connection_id]
    captured_roots: dict[str, str | Path] = {}

    def fake_build(config: ConnectorConfig, connection, resolver=None):
        return pipelines[connection.connection_id]

    def fake_combine(
        connection_output_dirs, _target_root, *, connection_ids=None, **_kwargs
    ):
        captured_roots.update(connection_output_dirs)
        return {
            "runId": "combined-run",
            "sourceConnectionIds": sorted(connection_ids or []),
        }

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        fake_build,
    )
    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_snapshot",
        fake_combine,
    )
    monkeypatch.setattr(
        SubscriptionOnboardingService,
        "sync",
        lambda *_args, **_kwargs: {"status": "succeeded"},
    )

    result = run_inventory_refresh_all_connections(
        str(config_path),
        registry_root=str(tmp_path),
    )

    assert result["status"] == "completed"
    assert captured_roots == expected_roots


def test_fabric_refresh_rejects_stale_binding_before_combined_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from fabric.auth import FabricAuthConfig
    from fabric.config import FabricRuntimeConfig

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {tmp_path / 'compat'}\n")
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "connections" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm1"}],
        )
        for connection_id in ("conn-a", "conn-b")
    }
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: pipelines[connection.connection_id],
    )
    monkeypatch.setattr(
        SubscriptionOnboardingService,
        "sync",
        lambda _self, connection_id, **_kwargs: {
            "status": "succeeded",
            "manifest": {
                "runId": f"discovery-{connection_id}",
                "integrityHash": "0" * 64,
            },
        },
    )
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", TENANT)
    monkeypatch.setattr(
        FabricRuntimeConfig,
        "load",
        lambda _path: FabricRuntimeConfig(
            auth=FabricAuthConfig(mode="service_principal", tenant_id=SUB_A, client_id=CLIENT),
            source_data_root=tmp_path,
        ),
    )
    combine = Mock(side_effect=AssertionError("combined publication must not start"))
    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_snapshot", combine
    )

    with pytest.raises(ValueError, match="does not match"):
        run_inventory_refresh_all_connections(
            str(config_path), registry_root=str(tmp_path), fabric_config_path="fabric.yaml"
        )

    combine.assert_not_called()


@pytest.mark.parametrize("failure_stage", ["inventory", "discovery", "all-inventory"])
def test_fabric_refresh_refuses_partial_connection_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_stage: str
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {tmp_path / 'compat'}\n", encoding="utf-8"
    )
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "connections" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm1"}],
            fail=(
                failure_stage == "all-inventory"
                or connection_id == "conn-b" and failure_stage == "inventory"
            ),
        )
        for connection_id in ("conn-a", "conn-b")
    }
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: pipelines[connection.connection_id],
    )
    monkeypatch.setattr(
        SubscriptionOnboardingService,
        "sync",
        lambda _self, connection_id, **_kwargs: {
            "status": (
                "failed"
                if connection_id == "conn-b" and failure_stage == "discovery"
                else "succeeded"
            ),
            "manifest": {
                "runId": f"discovery-{connection_id}",
                "integrityHash": "0" * 64,
            },
        },
    )
    combine = Mock()
    publish = Mock()
    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_snapshot", combine
    )
    monkeypatch.setattr(
        "intelligence.inventory.combine.republish_combined_snapshot_to_fabric", publish
    )

    with pytest.raises(RuntimeError, match="all active connections"):
        run_inventory_refresh_all_connections(
            str(config_path),
            registry_root=str(tmp_path),
            fabric_config_path="fabric.yaml",
        )

    combine.assert_not_called()
    publish.assert_not_called()


def test_fabric_refresh_refuses_a_single_connection_from_a_larger_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {tmp_path / 'compat'}\n", encoding="utf-8"
    )
    build = Mock()
    monkeypatch.setattr("onboarding.runtime.build_connection_inventory_pipeline", build)

    with pytest.raises(RuntimeError, match="all active connections"):
        run_inventory_refresh_all_connections(
            str(config_path),
            registry_root=str(tmp_path),
            fabric_config_path="fabric.yaml",
            connection_id="conn-a",
        )

    build.assert_not_called()


def test_local_refresh_retains_successful_connections_after_discovery_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from storage.datasets import DatasetStore

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {tmp_path / 'compat'}\n", encoding="utf-8"
    )
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "connections" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm1"}],
        )
        for connection_id in ("conn-a", "conn-b")
    }
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: pipelines[connection.connection_id],
    )
    monkeypatch.setattr(
        SubscriptionOnboardingService,
        "sync",
        lambda _self, connection_id, **_kwargs: {
            "status": "succeeded" if connection_id == "conn-a" else "failed"
        },
    )

    result = run_inventory_refresh_all_connections(
        str(config_path), registry_root=str(tmp_path)
    )

    assert result["status"] == "partial"
    assert result["connections"]["conn-b"]["status"] == "failed"
    assert "Discovery did not succeed" in result["connections"]["conn-b"]["error"]
    assert result["combined_manifest"]["sourceConnectionIds"] == ["conn-a"]
    rows = DatasetStore(tmp_path / "compat").read_dataset("inventory/os_observations")
    assert [row["resource_id"] for row in rows] == ["/subscriptions/conn-a/vm1"]


@pytest.mark.parametrize("change", ["added", "removed", "definition"])
def test_fabric_refresh_refuses_changed_connection_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {tmp_path / 'compat'}\n", encoding="utf-8"
    )
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "connections" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm1"}],
        )
        for connection_id in ("conn-a", "conn-b")
    }
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: pipelines[connection.connection_id],
    )
    monkeypatch.setattr(
        SubscriptionOnboardingService,
        "sync",
        lambda _self, connection_id, **_kwargs: {
            "status": "succeeded",
            "manifest": {
                "runId": f"discovery-{connection_id}",
                "integrityHash": "0" * 64,
            },
        },
    )
    real_list = ConnectionRegistry.list
    active_reads = 0

    def changed_list(registry: ConnectionRegistry, *, include_disabled: bool = True):
        nonlocal active_reads
        connections = real_list(registry, include_disabled=include_disabled)
        if include_disabled:
            return connections
        active_reads += 1
        if active_reads == 1:
            return connections
        if change == "added":
            return [*connections, replace(connections[0], connection_id="conn-c")]
        if change == "removed":
            return connections[:1]
        return [replace(connections[0], name="changed"), *connections[1:]]

    monkeypatch.setattr(ConnectionRegistry, "list", changed_list)
    combine = Mock()
    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_snapshot", combine
    )

    with pytest.raises(RuntimeError, match="definitions changed"):
        run_inventory_refresh_all_connections(
            str(config_path),
            registry_root=str(tmp_path),
            fabric_config_path="fabric.yaml",
        )

    assert active_reads == 2
    combine.assert_not_called()


def test_fabric_refresh_stops_connection_write_after_scope_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import _run_inventory_refresh_locked
    from onboarding.config import ConnectorConfig

    _build_registry(tmp_path)
    registry = ConnectionRegistry(tmp_path)
    writes = []

    class ChangingPipeline:
        def refresh(self, *, assert_source_lock_held):
            assert_source_lock_held()
            connection = registry.get("conn-a")
            registry.save(replace(connection, name="changed"))
            assert_source_lock_held()
            writes.append("published")

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda *_args: ChangingPipeline(),
    )
    with pytest.raises(RuntimeError, match="definitions changed"):
        _run_inventory_refresh_locked(
            ConnectorConfig(output_dir=tmp_path / "source", max_query_workers=1),
            fabric_config_path="fabric.yaml",
            registry_root=str(tmp_path),
            connection_id="",
            assert_lock_held=lambda: None,
        )
    assert writes == []


def test_fabric_refresh_allows_status_changes_at_guarded_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.inventory_orchestration import _run_inventory_refresh_locked
    from onboarding.config import ConnectorConfig
    from ontology.subscription_connection import SyncState

    _build_registry(tmp_path)
    registry = ConnectionRegistry(tmp_path)
    writes = []

    class StatusPipeline:
        def refresh(self, *, assert_source_lock_held):
            connection = registry.get("conn-a")
            registry.save(replace(connection, sync_state=SyncState(status="running")))
            assert_source_lock_held()
            writes.append("guarded")
            raise RuntimeError("stop before publication")

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda *_args: StatusPipeline(),
    )
    with pytest.raises(RuntimeError, match="requires successful acquisition"):
        _run_inventory_refresh_locked(
            ConnectorConfig(output_dir=tmp_path / "source", max_query_workers=1),
            fabric_config_path="fabric.yaml",
            registry_root=str(tmp_path),
            connection_id="",
            assert_lock_held=lambda: None,
        )
    assert writes == ["guarded", "guarded"]


class FakeDiscoveryIngestion:
    """Writes a minimal ``entities/*.jsonl`` discovery generation.

    Mirrors the real per-connection discovery ingestion
    (``build_connection_ingestion``) closely enough for
    ``onboarding.activation.publish_combined_snapshot`` to find a valid
    generation to merge, without any real ARG/network dependency.
    """

    def __init__(self, root: Path, resource_id: str, connection_id: str) -> None:
        from storage.datasets import DatasetStore

        self.store = DatasetStore(root)
        self._resource_id = resource_id
        self._connection_id = connection_id

    def run(self, *, assert_source_lock_held=None):
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        return self.store.publish(
            {
                "entities/Resource": [
                    {
                        "id": self._resource_id,
                        "resourceId": self._resource_id,
                        "connection_id": self._connection_id,
                    }
                ],
                "entities/Subscription": [],
                "entities/ResourceGroup": [],
                "entities/VirtualMachine": [],
                "entities/ArcServer": [],
                "entities/ManagementGroup": [],
                "entities/PatchAssessment": [],
                "entities/PatchAssessmentDetail": [],
                "entities/PatchInstallation": [],
                "entities/AdvisorRecommendation": [],
                "entities/CostActual": [],
                "entities/RoleAssignment": [],
                "entities/RoleDefinition": [],
                "entities/ManagedIdentity": [],
                "entities/DefenderAssessment": [],
                "relationships/relationships": [],
                "changes/resource_changes": [],
            },
            {},
            {
                "runId": f"discovery-{self._connection_id}",
                "status": "completed",
                "startedAt": "2026-01-01T00:00:00Z",
            },
            ontology={},
        )


@pytest.mark.parametrize("has_last_known_good", [False, True])
def test_fabric_refresh_retains_graph_only_for_unavailable_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_last_known_good: bool
) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from intelligence.vulnerability.acquisition import (
        AcquisitionFailure,
        AcquisitionFailureCode,
        AcquisitionSuccess,
        PagingProof,
    )
    from onboarding.ingestion_service import activate_source_partitions
    from storage.datasets import DatasetStore

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {tmp_path / 'compat'}\n")
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "inventory" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm1"}],
        )
        for connection_id in ("conn-a", "conn-b")
    }
    now = datetime.now(UTC)
    common = {
        "connection_id": "conn-b",
        "query_name": "resources",
        "source_family": "resources",
        "scope": (SUB_B,),
        "attempted_at": now,
        "completed_at": now,
    }
    failure = AcquisitionFailure(
        **common,
        error_code=AcquisitionFailureCode.PROVIDER_UNAVAILABLE,
        error_summary="Provider query failed.",
    )
    previous = None
    if has_last_known_good:
        success = AcquisitionSuccess(
            **common,
            paging=PagingProof(1, 1000, 1, 1, True),
            watermark=None,
            sequence="v1:1:1",
            rows=({"id": f"/subscriptions/{SUB_B}/vm1"},),
        )
        previous = activate_source_partitions(
            outcomes={"resources": success},
            attempted_generation="previous",
            completed_at=now.isoformat(),
        )
    projection = activate_source_partitions(
        outcomes={"resources": failure},
        attempted_generation="discovery-conn-b",
        completed_at=now.isoformat(),
        previous_partition_rows=previous.partition_rows if previous else (),
        previous_statuses=previous.statuses if previous else (),
    )

    class FailedDiscovery:
        def run(self, *, assert_source_lock_held=None):
            if assert_source_lock_held is not None:
                assert_source_lock_held()
            return DatasetStore(tmp_path / "compat" / "connections" / "conn-b").publish(
                {
                    "entities/Resource": projection.rows_by_query["resources"],
                    "situations/source_status": list(projection.statuses),
                    "exposure/source_partition_rows": list(projection.partition_rows),
                },
                {},
                {"runId": "discovery-conn-b", "status": "completed"},
                ontology={},
            )

    ingestions = {
        "conn-a": FakeDiscoveryIngestion(
            tmp_path / "compat" / "connections" / "conn-a",
            f"/subscriptions/{SUB_A}/vm1",
            "conn-a",
        ),
        "conn-b": FailedDiscovery(),
    }
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: pipelines[connection.connection_id],
    )
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_ingestion",
        lambda _config, connection, _resolver: ingestions[connection.connection_id],
    )

    @dataclass(frozen=True)
    class FabricConfig:
        source_data_root: Path
        local_onelake_root: Path

    monkeypatch.setattr(
        "fabric.config.FabricRuntimeConfig.load",
        lambda _path: FabricConfig(tmp_path / "compat", tmp_path / "onelake"),
    )
    inventory_publish = Mock(return_value={"status": "completed"})
    monkeypatch.setattr(
        "intelligence.inventory.combine.republish_combined_snapshot_to_fabric",
        inventory_publish,
    )
    graph_publish = Mock(return_value=SimpleNamespace(
        run_id="fabric-run", source_run_id="source-run", status="completed", tables=()
    ))
    def build_publisher_runtime(_config, *, mode):
        from fabric.runtime import FabricRuntimeMode

        assert mode is FabricRuntimeMode.PUBLISH
        return SimpleNamespace(service=SimpleNamespace(sync=graph_publish))

    monkeypatch.setattr("fabric.runtime.build_runtime", build_publisher_runtime)

    result = run_inventory_refresh_all_connections(
        str(config_path),
        fabric_config_path="fabric.yaml",
        registry_root=str(tmp_path),
    )

    assert inventory_publish.call_count == 1
    assert result["status"] == ("completed" if has_last_known_good else "partial")
    assert graph_publish.call_count == int(has_last_known_good)
    if not has_last_known_good:
        assert result["fabric_publication"]["status"] == "incomplete_source"
        assert result["entities_manifest"] is None


@pytest.mark.parametrize("duplicate_source", ["inventory", "discovery"])
def test_fabric_refresh_rejects_reused_source_run_before_table_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, duplicate_source: str
) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {tmp_path / 'compat'}\n")
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "inventory" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm1"}],
        )
        for connection_id in ("conn-a", "conn-b")
    }
    ingestions = {
        connection_id: FakeDiscoveryIngestion(
            tmp_path / "compat" / "connections" / connection_id,
            f"/subscriptions/{connection_id}/vm1",
            connection_id,
        )
        for connection_id in ("conn-a", "conn-b")
    }
    if duplicate_source == "inventory":
        previous = FakePipeline(
            tmp_path / "inventory" / "conn-a",
            [{"resource_id": "/subscriptions/conn-a/previous"}],
        )
        previous.refresh()
    else:
        ingestions["conn-a"].store.publish(
            {"entities/Resource": [{"id": "/subscriptions/conn-a/previous"}]},
            {},
            {"runId": "discovery-conn-a", "status": "completed"},
            ontology={},
        )

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda _config, connection, _resolver: pipelines[connection.connection_id],
    )
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_ingestion",
        lambda _config, connection, _resolver: ingestions[connection.connection_id],
    )

    @dataclass(frozen=True)
    class FabricConfig:
        source_data_root: Path
        local_onelake_root: Path

    monkeypatch.setattr(
        "fabric.config.FabricRuntimeConfig.load",
        lambda _path: FabricConfig(tmp_path / "compat", tmp_path / "onelake"),
    )
    publish = Mock(return_value={"status": "completed"})
    monkeypatch.setattr(
        "intelligence.inventory.combine.republish_combined_snapshot_to_fabric",
        publish,
    )

    with pytest.raises(ValueError, match="source run manifest"):
        run_inventory_refresh_all_connections(
            str(config_path),
            fabric_config_path="fabric.yaml",
            registry_root=str(tmp_path),
        )

    publish.assert_not_called()


@pytest.mark.parametrize(
    ("inventory_status", "fabric_status"),
    [("completed", "completed"), ("failed", "completed"), ("completed", "failed")],
)
@pytest.mark.parametrize("runner", ["api", "scheduled_job"])
def test_refresh_all_connections_publishes_fabric_from_resolved_generation(
    tmp_path: Path, monkeypatch, capsys, inventory_status: str, fabric_status: str, runner: str
) -> None:
    from api.inventory_orchestration import (
        run_inventory_refresh_all_connections,
    )
    from onboarding.config import ConnectorConfig
    from storage.datasets import DatasetStore

    _build_registry(tmp_path)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"storage:\n  output_dir: {tmp_path / 'compat'}\n", encoding="utf-8"
    )
    pipelines: dict[str, FakePipeline] = {
        "conn-a": FakePipeline(
            tmp_path / "connections" / "conn-a",
            [{"resource_id": "/subscriptions/aaa/vm1", "connection_id": "conn-a"}],
        ),
        "conn-b": FakePipeline(
            tmp_path / "connections" / "conn-b",
            [{"resource_id": "/subscriptions/bbb/vm2", "connection_id": "conn-b"}],
        ),
    }
    ingestions: dict[str, FakeDiscoveryIngestion] = {
        "conn-a": FakeDiscoveryIngestion(
            tmp_path / "compat" / "connections" / "conn-a",
            "/subscriptions/aaa/vm1",
            "conn-a",
        ),
        "conn-b": FakeDiscoveryIngestion(
            tmp_path / "compat" / "connections" / "conn-b",
            "/subscriptions/bbb/vm2",
            "conn-b",
        ),
    }
    calls: list[Path | str] = []
    replay_calls: list[str] = []
    scope_calls: list[dict[str, list[str]] | None] = []
    pointer_store_calls: list[Any] = []

    def fake_build(config: ConnectorConfig, connection, resolver=None):
        return pipelines[connection.connection_id]

    def fake_build_ingestion(config: ConnectorConfig, connection, resolver=None):
        connection_id = connection.connection_id
        ingestion = ingestions[connection_id]

        class RacingIngestion:
            def run(self, *, assert_source_lock_held=None):
                manifest = ingestion.run(assert_source_lock_held=assert_source_lock_held)
                pipelines[connection_id].store.publish(
                    {
                        "inventory/os_observations": [],
                        "inventory/source_status": [],
                        "inventory/software_observations": [],
                        "inventory/software_source_status": [],
                        "inventory/resource_observations": [],
                    },
                    {},
                    {"runId": f"concurrent-inventory-{connection_id}", "status": "completed"},
                    ontology={},
                )
                ingestion.store.publish(
                    {"entities/Resource": [{"id": f"concurrent-{connection_id}"}]},
                    {},
                    {"runId": f"concurrent-discovery-{connection_id}", "status": "completed"},
                    ontology={},
                )
                return manifest

        return RacingIngestion()

    class FakeRuntime:
        def __init__(self, source_root: Path) -> None:
            self.source_root = source_root
            self.service = self

        def sync(
            self,
            *,
            replay_source_run_id="",
            requested_scope=None,
            exposure_pointer_store=None,
            assert_source_lock_held=None,
        ):
            assert assert_source_lock_held is not None
            assert_source_lock_held()
            calls.append(self.source_root)
            replay_calls.append(replay_source_run_id)
            scope_calls.append(requested_scope)
            pointer_store_calls.append(exposure_pointer_store)
            return type(
                "Publication",
                (),
                {
                    "run_id": "fabric-run",
                    "source_run_id": replay_source_run_id,
                    "status": fabric_status,
                    "tables": ("metadata_source_status",),
                },
            )()

    @dataclass(frozen=True)
    class FabricConfig:
        source_data_root: Path
        local_onelake_root: Path

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline", fake_build
    )
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_ingestion", fake_build_ingestion
    )

    def fake_republish(root, *_args, assert_lock_held=None, **_kwargs):
        assert assert_lock_held is not None
        assert_lock_held()
        DatasetStore(root).publish(
            {
                "inventory/os_observations": [],
                "inventory/source_status": [],
                "inventory/software_observations": [],
                "inventory/software_source_status": [],
                "inventory/resource_observations": [],
            },
            {},
            {
                "runId": "concurrent-empty-publication",
                "status": "completed",
                "startedAt": "2026-01-01T00:00:01Z",
            },
            ontology={},
        )
        return {"status": inventory_status}

    monkeypatch.setattr(
        "intelligence.inventory.combine.republish_combined_snapshot_to_fabric",
        fake_republish,
    )
    monkeypatch.setattr(
        "fabric.config.FabricRuntimeConfig.load",
        lambda _path: FabricConfig(
            source_data_root=tmp_path / "stale-current-alias",
            local_onelake_root=tmp_path / "onelake",
        ),
    )
    def build_publisher_runtime(config, *, mode):
        from fabric.runtime import FabricRuntimeMode

        assert mode is FabricRuntimeMode.PUBLISH
        return FakeRuntime(config.source_data_root)

    monkeypatch.setattr("fabric.runtime.build_runtime", build_publisher_runtime)

    graph_calls: list[str] = []
    if runner == "scheduled_job":
        from intelligence.inventory import publication_cli

        monkeypatch.setenv("AIOPS_CONFIG_PATH", str(config_path))
        monkeypatch.setenv("AIOPS_FABRIC_CONFIG", "fabric.yaml")
        monkeypatch.setenv("AIOPS_CONNECTION_HOME", str(tmp_path))
        monkeypatch.setenv(
            "AIOPS_INVENTORY_PUBLICATION_MODE", "legacy_full_sync_rollback"
        )
        original_refresh = publication_cli._run_inventory_refresh_locked
        job_results: list[dict[str, Any]] = []

        def capture_locked(*args, **kwargs):
            assert kwargs["discovery_mode"] == "scheduled"
            result = original_refresh(*args, **kwargs)
            job_results.append(result)
            return result

        def graph_refresher(root, guard):
            assert root == str(tmp_path)

            class Graph:
                def assert_ready(self):
                    guard()
                    graph_calls.append("preflight")

                def refresh(self, *, source_run_id):
                    guard()
                    graph_calls.append(source_run_id)
                    return {"status": "Completed"}

            return Graph()

        monkeypatch.setattr(publication_cli, "_run_inventory_refresh_locked", capture_locked)
        monkeypatch.setattr(publication_cli, "_graph_refresher", graph_refresher)

    def run():
        if runner == "api":
            return run_inventory_refresh_all_connections(
                str(config_path), fabric_config_path="fabric.yaml", registry_root=str(tmp_path)
            )
        assert publication_cli.main() == 0
        summary = json.loads(capsys.readouterr().out)
        assert summary["graph_refresh"]["status"] == "Completed"
        return job_results[0]

    if inventory_status != "completed" or fabric_status != "completed":
        expected = (
            "inventory table publication" if inventory_status != "completed"
            else "Fabric publication"
        )
        with pytest.raises(RuntimeError, match=expected):
            run()
        assert len(calls) == (0 if inventory_status != "completed" else 1)
        assert graph_calls == (["preflight"] if runner == "scheduled_job" else [])
        return

    result = run()

    sources = {
        row["connectionId"]: row
        for row in result["combined_manifest"]["inventorySourceProvenance"]["sources"]
    }
    for connection_id, subscription in (("conn-a", SUB_A), ("conn-b", SUB_B)):
        acquisition = result["connections"][connection_id]["manifest"]
        assert sources[connection_id] == {
            "connectionId": connection_id,
            "tenantId": TENANT,
            "subscriptionId": subscription,
            "runId": acquisition["runId"],
            "manifestIntegrityHash": acquisition["integrityHash"],
        }
    assert result["fabric_publication"]["fabricTables"] == ["metadata_source_status"]
    assert calls == [tmp_path / "compat"]
    assert replay_calls == [result["entities_manifest"]["runId"]]
    assert graph_calls == (
        ["preflight", result["entities_manifest"]["runId"]]
        if runner == "scheduled_job" else []
    )
    assert scope_calls == [{"subscription": [SUB_A, SUB_B]}]
    assert len(pointer_store_calls) == 1
    assert pointer_store_calls[0] is not None
    assert str(pointer_store_calls[0].root) == str(tmp_path)
    store = DatasetStore(tmp_path / "compat")
    expected_generation = Path(
        store.generation_path(str(result["entities_manifest"]["runId"])) or ""
    )
    assert (expected_generation / "manifest.json").is_file()
    pinned_inventory = store.read_datasets(
        (
            "inventory/os_observations",
            "inventory/source_status",
            "inventory/software_observations",
            "inventory/software_source_status",
            "inventory/resource_observations",
        ),
        generation=expected_generation,
    )
    assert {
        row["resource_id"] for row in pinned_inventory["inventory/os_observations"]
    } == {"/subscriptions/aaa/vm1", "/subscriptions/bbb/vm2"}
    assert len(pinned_inventory["inventory/source_status"]) == 2
    assert len(pinned_inventory["inventory/software_source_status"]) == 2
    assert result["entities_manifest"]["sourceRunIds"] == [
        "discovery-conn-a",
        "discovery-conn-b",
    ]
    assert {
        row["id"]
        for row in store.read_datasets(("entities/Resource",), generation=expected_generation)[
            "entities/Resource"
        ]
    } == {"/subscriptions/aaa/vm1", "/subscriptions/bbb/vm2"}
