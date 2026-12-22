from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from api import runtime as api_runtime
from fabric import auth, runtime
from fabric.auth import FabricAuthConfig
from fabric.config import CapacityRuntimeConfig, FabricRuntimeConfig
from intelligence.inventory import combine
from onboarding import activation, inventory_refresh
from onboarding.config import ConnectorConfig

TENANT = "11111111-1111-1111-1111-111111111111"
OTHER_TENANT = "22222222-2222-2222-2222-222222222222"
CLIENT = "33333333-3333-3333-3333-333333333333"
OTHER_CLIENT = "44444444-4444-4444-4444-444444444444"
WORKSPACE = "55555555-5555-5555-5555-555555555555"
OTHER_WORKSPACE = "66666666-6666-6666-6666-666666666666"
LAKEHOUSE = "77777777-7777-7777-7777-777777777777"
OTHER_LAKEHOUSE = "88888888-8888-8888-8888-888888888888"
OTHER_SUBSCRIPTION = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
PLATFORM_SUBSCRIPTION = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


@pytest.fixture(autouse=True)
def clear_setup_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "AZURE_TENANT_ID",
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_CLIENT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
        "AIOPS_FABRIC_CONFIG",
        "AIOPS_FABRIC_CONFIG_JSON",
    ):
        monkeypatch.delenv(name, raising=False)


def _config(tmp_path: Path, *, local: bool = False) -> FabricRuntimeConfig:
    return FabricRuntimeConfig(
        auth=FabricAuthConfig(
            mode="managed_identity",
            tenant_id=TENANT,
            managed_identity_client_id=CLIENT,
        ),
        source_data_root=tmp_path,
        workspace_id=WORKSPACE,
        lakehouse_id=LAKEHOUSE,
        capacity=CapacityRuntimeConfig(subscription_id=PLATFORM_SUBSCRIPTION),
        local_onelake_root=tmp_path / "onelake" if local else None,
    )


def _set_matching_bindings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "AIOPS_DEPLOYMENT_TENANT_ID": TENANT,
        "AZURE_CLIENT_ID": CLIENT,
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": PLATFORM_SUBSCRIPTION,
        "FABRIC_WORKSPACE_ID": WORKSPACE,
        "FABRIC_LAKEHOUSE_ID": LAKEHOUSE,
    }.items():
        monkeypatch.setenv(name, value)


def _run_entrypoint(
    entrypoint: str,
    config: FabricRuntimeConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime, "_lifecycle_catalog", lambda _config: [])
    if entrypoint == "runtime":
        runtime.build_runtime(config)
    elif entrypoint == "inventory-refresh":
        monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: config)
        monkeypatch.setattr(
            ConnectorConfig, "load", lambda _path: ConnectorConfig(output_dir=tmp_path)
        )
        monkeypatch.setattr("azure.identity.DefaultAzureCredential", lambda: object())
        inventory_refresh.run_inventory_refresh("connector.yaml", fabric_config_path="fabric.yaml")
    elif entrypoint in {"combined-publication", "inventory-product"}:
        monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: config)
        monkeypatch.setattr(
            combine,
            "_load_combined_inventory_generation",
            lambda *_a, **_k: ({}, {"runId": "test-run"}),
        )
        publisher = (
            combine.publish_combined_inventory_product
            if entrypoint == "inventory-product"
            else combine.republish_combined_snapshot_to_fabric
        )
        publisher(tmp_path, "fabric.yaml")
    else:
        raise AssertionError("unknown entry point")


class _CredentialReached(Exception):
    pass


def _credential_reached(*_args: Any, **_kwargs: Any) -> None:
    raise _CredentialReached


@pytest.mark.parametrize(
    "entrypoint", ["runtime", "inventory-refresh", "combined-publication", "inventory-product"]
)
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT),
        ("AZURE_CLIENT_ID", OTHER_CLIENT),
        ("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", OTHER_SUBSCRIPTION),
        ("FABRIC_WORKSPACE_ID", OTHER_WORKSPACE),
        ("FABRIC_LAKEHOUSE_ID", OTHER_LAKEHOUSE),
    ],
)
def test_fabric_entrypoints_reject_stale_binding_before_credentials_or_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entrypoint: str,
    name: str,
    value: str,
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(auth, "build_credential", _credential_reached)
    monkeypatch.setattr(runtime, "build_credential", _credential_reached)

    with pytest.raises(ValueError, match="does not match"):
        _run_entrypoint(entrypoint, _config(tmp_path), tmp_path, monkeypatch)


@pytest.mark.parametrize(
    "entrypoint", ["runtime", "inventory-refresh", "combined-publication", "inventory-product"]
)
def test_fabric_entrypoints_accept_matching_setup_before_building_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entrypoint: str
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setattr(auth, "build_credential", _credential_reached)
    monkeypatch.setattr(runtime, "build_credential", _credential_reached)

    with pytest.raises(_CredentialReached):
        _run_entrypoint(entrypoint, _config(tmp_path), tmp_path, monkeypatch)


def test_fabric_runtime_local_fixture_ignores_remote_setup_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT)
    monkeypatch.setattr(runtime, "_lifecycle_catalog", lambda _config: [])
    monkeypatch.setattr(runtime, "build_credential", _credential_reached)
    config = _config(tmp_path, local=True)

    result = runtime.build_runtime(config)

    assert result.config is config


@pytest.mark.parametrize(
    "publisher",
    [combine.republish_combined_snapshot_to_fabric, combine.publish_combined_inventory_product],
)
def test_combined_publication_rejects_stale_binding_before_reading_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, publisher
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT)
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: _config(tmp_path))
    monkeypatch.setattr(combine, "DatasetStore", _credential_reached)

    with pytest.raises(ValueError, match="does not match"):
        publisher(tmp_path, "fabric.yaml")


@pytest.mark.parametrize("replay", [False, True])
def test_activation_rejects_stale_binding_before_source_snapshot_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replay: bool
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT)
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: _config(tmp_path))
    monkeypatch.setattr(activation, "DatasetStore", _credential_reached)
    monkeypatch.setattr(activation, "publish_combined_snapshot", _credential_reached)
    service = SimpleNamespace(
        registry=SimpleNamespace(
            list=lambda **_kwargs: [SimpleNamespace(connection_id="connection")],
        ),
        validate=lambda _connection_id: {"passed": True},
        sync=lambda _connection_id, **_kwargs: {
            "status": "succeeded",
            "manifest": {"runId": "source-run", "integrityHash": "0" * 64},
        },
    )
    events: list[dict[str, object]] = []

    with pytest.raises(activation.ActivationFailure) as exc_info:
        activation.activate_runtime(
            service,
            fabric_config="fabric.yaml",
            replay_source_run_id="source-run" if replay else "",
            progress_callback=events.append,
            heartbeat_interval=3600,
        )

    assert isinstance(exc_info.value.__cause__, ValueError)
    assert "does not match" in str(exc_info.value.__cause__)
    assert exc_info.value.error_code == "FABRIC_BINDING_INVALID"
    assert events[-1]["error_code"] == "FABRIC_BINDING_INVALID"


def test_environment_fallback_supplies_the_deployment_tenant_to_managed_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv("AIOPS_ENABLE_FABRIC", "true")
    captured: list[FabricRuntimeConfig] = []
    monkeypatch.setattr(
        api_runtime, "build_runtime", lambda config: captured.append(config) or object()
    )

    api_runtime._fabric_runtime_from_environment()

    assert captured[0].auth.tenant_id == TENANT
    assert captured[0].auth.managed_identity_client_id == CLIENT
