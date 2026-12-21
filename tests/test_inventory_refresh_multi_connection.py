"""Tests for multi-connection inventory refresh orchestration.

Confirms that ``run_inventory_refresh_all_connections`` fans out over every
active ``SubscriptionConnection`` in the onboarding registry (rather than a
single static config), isolates one connection's acquisition failure from the
others, and merges all successful connections' inventory datasets into one
combined snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from onboarding.credentials import CredentialResolver, EnvironmentSecretProvider
from onboarding.registry import ConnectionRegistry
from onboarding.service import SubscriptionOnboardingService
from onboarding.sync import ConnectionSyncCoordinator
from storage.locking import LeaseLostError

TENANT = "11111111-1111-1111-1111-111111111111"
CLIENT = "33333333-3333-3333-3333-333333333333"
SUB_A = "aaaaaaaa-1111-1111-1111-111111111111"
SUB_B = "bbbbbbbb-2222-2222-2222-222222222222"


class FakeIngestion:
    def run(self):  # pragma: no cover - not exercised, sync_coordinator required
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
        entity_rows: list[dict[str, Any]] | None = None,
        subscriptions: list[str] | None = None,
    ) -> None:
        from storage.datasets import DatasetStore

        self.store = DatasetStore(root)
        self._rows = rows
        self._fail = fail
        self._resource_rows = resource_rows or []
        self._entity_rows = entity_rows
        self._subscriptions = subscriptions

    def refresh(self, *, assert_source_lock_held=None):
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        if self._fail:
            raise RuntimeError("acquisition boom")

        entities = (
            {"entities/Resource": self._entity_rows}
            if self._entity_rows is not None
            else {}
        )
        manifest = self.store.publish(
            {
                **entities,
                "inventory/os_observations": self._rows,
                "inventory/source_status": [
                    {"source_type": "azure_vm", "state": "ready"}
                ],
                "inventory/software_observations": [],
                "inventory/software_source_status": [{"state": "ready"}],
                "inventory/resource_observations": self._resource_rows,
            },
            {},
            {
                "runId": "run-1",
                "status": "completed",
                "startedAt": "2026-01-01T00:00:00Z",
                **({"subscriptions": self._subscriptions} if self._subscriptions else {}),
            },
            ontology={},
        )

        @dataclass
        class Result:
            manifest: dict[str, Any]

        return Result(manifest=manifest)


def test_refresh_stops_before_combined_promotion_when_outer_lease_is_lost(tmp_path, monkeypatch):
    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from storage.datasets import DatasetStore

    _build_registry(tmp_path)
    combined_root = tmp_path / "compat"
    store = DatasetStore(combined_root)
    store.publish({"inventory/os_observations": [{"resource_id": "last-good"}]}, {}, {"runId": "old"})
    generation = store.current_generation()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {combined_root}\n")
    lost = False

    class LosingPipeline(FakePipeline):
        def refresh(self, *, assert_source_lock_held=None):
            nonlocal lost
            result = super().refresh(assert_source_lock_held=assert_source_lock_held)
            lost = True
            return result

    def build(config, connection, resolver=None):
        return LosingPipeline(
            tmp_path / "connections" / connection.connection_id,
            [{"resource_id": connection.connection_id}],
        )

    def assert_held():
        if lost:
            raise LeaseLostError("outer_lease_lost")

    monkeypatch.setattr("onboarding.runtime.build_connection_inventory_pipeline", build)
    with pytest.raises(LeaseLostError, match="outer_lease_lost"):
        run_inventory_refresh_all_connections(
            str(config_path), registry_root=str(tmp_path), assert_lock_held=assert_held,
        )
    assert store.current_generation() == generation
    assert store.read_dataset("inventory/os_observations") == [{"resource_id": "last-good"}]


def test_refresh_passes_outer_lease_to_connections_and_propagates_loss(tmp_path, monkeypatch):
    from api.inventory_orchestration import run_inventory_refresh_all_connections

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {tmp_path / 'compat'}\n")
    lost = False
    checks = []

    def assert_held():
        checks.append("outer")
        if lost:
            raise LeaseLostError("outer_lease_lost")

    class LosingPipeline:
        def refresh(self, *, assert_source_lock_held):
            nonlocal lost
            lost = True
            assert_source_lock_held()

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda *_args, **_kwargs: LosingPipeline(),
    )
    with pytest.raises(LeaseLostError, match="outer_lease_lost"):
        run_inventory_refresh_all_connections(
            str(config_path), registry_root=str(tmp_path), assert_lock_held=assert_held,
        )
    assert len(checks) >= 2
    assert not (tmp_path / "compat" / "current").exists()


@pytest.mark.parametrize("require_all_connections", [False, True])
def test_connection_lease_loss_aborts_combined_refresh(
    tmp_path, monkeypatch, require_all_connections
):
    from api.inventory_orchestration import run_inventory_refresh_all_connections
    from storage.datasets import DatasetStore

    _build_registry(tmp_path)
    combined_root = tmp_path / "compat"
    store = DatasetStore(combined_root)
    store.publish({"inventory/os_observations": [{"resource_id": "last-good"}]}, {}, {"runId": "old"})
    generation = store.current_generation()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {combined_root}\n")

    class LostConnection(FakePipeline):
        def refresh(self, *, assert_source_lock_held=None):
            raise LeaseLostError("connection_lease_lost")

    def build(_config, connection, _resolver):
        kind = LostConnection if connection.connection_id == "conn-b" else FakePipeline
        return kind(
            tmp_path / "connections" / connection.connection_id,
            [{"resource_id": connection.connection_id}],
            subscriptions=[connection.subscription_id],
        )

    monkeypatch.setattr("onboarding.runtime.build_connection_inventory_pipeline", build)
    with pytest.raises(LeaseLostError, match="connection_lease_lost"):
        run_inventory_refresh_all_connections(
            str(config_path),
            registry_root=str(tmp_path),
            require_all_connections=require_all_connections,
        )
    assert store.current_generation() == generation
    assert store.read_dataset("inventory/os_observations") == [{"resource_id": "last-good"}]


@pytest.mark.parametrize("require_all_connections", [False, True])
def test_refresh_all_connections_merges_successful_connections_and_isolates_failure(
    tmp_path: Path, monkeypatch, require_all_connections: bool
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
            subscriptions=[SUB_A],
        ),
        "conn-b": FakePipeline(
            tmp_path / "connections" / "conn-b",
            [],
            fail=True,
        ),
    }

    def fake_build(config: ConnectorConfig, connection, resolver=None):
        return pipelines[connection.connection_id]

    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline", fake_build
    )

    result = run_inventory_refresh_all_connections(
        str(config_path), registry_root=str(tmp_path),
        require_all_connections=require_all_connections,
    )

    assert result["status"] == "partial"
    assert result["connections"]["conn-a"]["status"] == "completed"
    assert result["connections"]["conn-b"]["status"] == "failed"
    assert "acquisition boom" in result["connections"]["conn-b"]["error"]
    if require_all_connections:
        assert not (tmp_path / "compat" / "current").exists()
        assert "combined_manifest" not in result
        assert "fabric_publication" not in result
        return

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
        connection_output_dirs, _target_root, *, connection_ids=None, assert_lock_held=None,
        **_bound_sources,
    ):
        assert_lock_held()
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

    result = run_inventory_refresh_all_connections(
        str(config_path),
        registry_root=str(tmp_path),
    )

    assert result["status"] == "completed"
    assert captured_roots == expected_roots


def test_publishes_only_the_inventory_product(tmp_path: Path, monkeypatch) -> None:
    from api.inventory_orchestration import run_inventory_refresh_all_connections

    _build_registry(tmp_path)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(f"storage:\n  output_dir: {tmp_path / 'compat'}\n", encoding="utf-8")
    pipelines = {
        connection_id: FakePipeline(
            tmp_path / "connections" / connection_id,
            [{"resource_id": f"/subscriptions/{connection_id}/vm", "connection_id": connection_id}],
            subscriptions=[subscription],
        )
        for connection_id, subscription in (("conn-a", SUB_A), ("conn-b", SUB_B))
    }
    monkeypatch.setattr(
        "onboarding.runtime.build_connection_inventory_pipeline",
        lambda config, connection, resolver=None: pipelines[connection.connection_id],
    )
    published: dict[str, Any] = {}

    def publish_product(root, fabric_config, **kwargs):
        published.update(kwargs)
        return {
            "status": "completed",
            "sourceRunId": kwargs["source_run_id"],
            "inventoryProduct": {"status": "completed", "generationId": kwargs["source_run_id"]},
            "fabricTables": [],
        }

    monkeypatch.setattr(
        "intelligence.inventory.combine.publish_combined_inventory_product", publish_product
    )
    monkeypatch.setattr(
        "fabric.runtime.build_runtime",
        lambda *_a, **_k: pytest.fail("inventory publication must not run the full Fabric sync"),
    )

    with pytest.raises(RuntimeError, match="invalid receipt"):
        run_inventory_refresh_all_connections(
            str(config_path),
            fabric_config_path="fabric.yaml",
            registry_root=str(tmp_path),
        )
    assert published["source_run_id"].startswith("inventory-activation-")
    assert published["expected_manifest_hash"]
