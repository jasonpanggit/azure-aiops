"""Runtime Fabric targets must not silently revert to baked image IDs."""

from __future__ import annotations

import json

import pytest

from fabric.auth import FabricAuthConfig
from fabric.config import FabricRuntimeConfig
from fabric.deployment_bindings import (
    FabricDeploymentBindingError,
    validate_setup_fabric_runtime,
)
from ontology_discovery.publisher_cli import publisher_fabric_config


def test_runtime_json_overrides_baked_target_and_keeps_publisher_identity(
    tmp_path, monkeypatch
) -> None:
    path = tmp_path / "fabric.yaml"
    baked = (
        "fabric:\n"
        "  workspace_id: old-workspace\n"
        "  workspace_name: Old workspace\n"
        "  lakehouse_id: old-lakehouse\n"
    )
    path.write_text(baked)
    monkeypatch.setenv(
        "AIOPS_FABRIC_CONFIG_JSON",
        json.dumps(
            {
                "fabric": {
                    "workspace_id": "current-workspace",
                    "lakehouse_id": "current-lakehouse",
                    "source_data_root": (
                        "abfss://current-workspace@onelake.dfs.fabric.microsoft.com/"
                        "current-lakehouse/Files/inventory"
                    ),
                    "auth": {
                        "mode": "managed_identity",
                        "tenant_id": "current-tenant",
                        "managed_identity_client_id": "other-identity",
                    },
                }
            }
        ),
    )

    config = publisher_fabric_config(FabricRuntimeConfig.load(path), "publisher")

    assert config.workspace_id == "current-workspace"
    assert config.workspace_name == ""
    assert config.lakehouse_id == "current-lakehouse"
    assert str(config.source_data_root).startswith("abfss://current-workspace@")
    assert config.auth.managed_identity_client_id == "publisher"
    assert config.auth.tenant_id == "current-tenant"
    validate_setup_fabric_runtime(
        config,
        env={"AIOPS_DEPLOYMENT_TENANT_ID": "current-tenant", "AZURE_CLIENT_ID": "publisher"},
    )
    assert path.read_text() == baked


def test_publisher_rebinding_does_not_hide_a_stale_tenant() -> None:
    config = FabricRuntimeConfig(
        auth=FabricAuthConfig(
            mode="service_principal", tenant_id="old-tenant", client_id="old-client"
        ),
        source_data_root="/source",
    )

    rebound = publisher_fabric_config(config, "publisher")

    assert rebound.auth.mode == "managed_identity"
    assert rebound.auth.client_id == ""
    assert rebound.auth.tenant_id == "old-tenant"
    with pytest.raises(FabricDeploymentBindingError, match="AIOPS_DEPLOYMENT_TENANT_ID"):
        validate_setup_fabric_runtime(
            rebound,
            env={"AIOPS_DEPLOYMENT_TENANT_ID": "current-tenant", "AZURE_CLIENT_ID": "publisher"},
        )


@pytest.mark.parametrize(
    "raw", ["{", "[]", "null", "{}", '{"fabric": []}', '{"fabric": null}', " "]
)
def test_invalid_runtime_json_never_falls_back_to_baked_target(
    tmp_path, monkeypatch, raw: str
) -> None:
    path = tmp_path / "fabric.yaml"
    path.write_text(
        "fabric:\n  workspace_id: old-workspace\n  lakehouse_id: old-lakehouse\n"
    )
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", raw)

    with pytest.raises(ValueError):
        FabricRuntimeConfig.load(path)


def test_file_config_remains_supported_without_runtime_json(tmp_path, monkeypatch) -> None:
    path = tmp_path / "fabric.yaml"
    path.write_text(
        "fabric:\n  workspace_id: file-workspace\n  lakehouse_id: file-lakehouse\n"
    )
    monkeypatch.delenv("AIOPS_FABRIC_CONFIG_JSON", raising=False)

    assert FabricRuntimeConfig.load(path).workspace_id == "file-workspace"


def test_explicit_environment_mapping_isolated_from_ambient_override(
    tmp_path, monkeypatch
) -> None:
    path = tmp_path / "fabric.yaml"
    path.write_text(
        "fabric:\n  workspace_id: file-workspace\n  lakehouse_id: file-lakehouse\n"
    )
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", "not valid json")

    assert FabricRuntimeConfig.load(path, env={}).workspace_id == "file-workspace"
