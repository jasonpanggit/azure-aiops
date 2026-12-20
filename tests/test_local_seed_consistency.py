from __future__ import annotations

from dataclasses import replace

import pytest

from onboarding.local_seed import inject_local_spn_connection, seed_local_environment
from onboarding.registry import ConnectionRegistry, RegistryConflictError


def test_local_seed_rejects_empty_connection_path_before_ingestion(tmp_path, monkeypatch):
    fixture = tmp_path / "fixture.json"
    fixture.write_text("{}")
    monkeypatch.setattr(
        "onboarding.local_seed.IngestionService.run",
        lambda self: pytest.fail("ingestion must not run for an invalid connection path"),
    )

    with pytest.raises(ValueError, match="nonempty dataset path"):
        seed_local_environment(root=tmp_path, fixture=fixture, connection_id="---")


def test_local_spn_update_rejects_concurrent_registry_change(tmp_path, monkeypatch):
    env = {
        "AZURE_SUBSCRIPTION_ID": "local-subscription",
        "AZURE_TENANT_ID": "local-tenant",
        "AZURE_CLIENT_ID": "local-client",
        "AZURE_CLIENT_SECRET": "synthetic",
    }
    inject_local_spn_connection(root=tmp_path, env=env)
    original_get = ConnectionRegistry.get
    original_get_with_snapshot = ConnectionRegistry.get_with_snapshot
    monkeypatch.setattr(
        ConnectionRegistry, "exists", lambda self, connection_id: connection_id == "local-spn"
    )

    def update_concurrently(registry, connection_id):
        current = original_get(registry, connection_id)
        registry.save(replace(current, metadata={**current.metadata, "concurrent": True}))

    def read_then_update(registry, connection_id):
        result = original_get(registry, connection_id)
        update_concurrently(registry, connection_id)
        return result

    def snapshot_then_update(registry, connection_id):
        result = original_get_with_snapshot(registry, connection_id)
        update_concurrently(registry, connection_id)
        return result

    monkeypatch.setattr(ConnectionRegistry, "get", read_then_update)
    monkeypatch.setattr(ConnectionRegistry, "get_with_snapshot", snapshot_then_update)

    with pytest.raises(RegistryConflictError):
        inject_local_spn_connection(root=tmp_path, env=env)

    registry = ConnectionRegistry(str(tmp_path))
    assert original_get(registry, "local-spn").metadata["concurrent"] is True
