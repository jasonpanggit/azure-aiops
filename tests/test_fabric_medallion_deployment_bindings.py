from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from api.errors import ApiError, ErrorCode
from api.routers import fabric_medallion
from api.scope import Scope
from fabric import data_access_roles, table_maintenance
from fabric.auth import FabricAuthConfig
from fabric.config import CapacityRuntimeConfig, FabricRuntimeConfig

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
        "AIOPS_FABRIC_CAPACITY_SUBSCRIPTION_ID",
        "AIOPS_FABRIC_CAPACITY_RESOURCE_GROUP",
        "AIOPS_FABRIC_CAPACITY_NAME",
        "AIOPS_FABRIC_CONFIG_JSON",
    ):
        monkeypatch.delenv(name, raising=False)


def _config(
    tmp_path: Path, *, mode: str = "managed_identity", local: bool = False
) -> FabricRuntimeConfig:
    return FabricRuntimeConfig(
        auth=FabricAuthConfig(
            mode=mode,
            tenant_id=TENANT,
            client_id=CLIENT if mode == "service_principal" else "",
            managed_identity_client_id=CLIENT if mode == "managed_identity" else "",
        ),
        source_data_root=tmp_path,
        workspace_id=WORKSPACE,
        lakehouse_id=LAKEHOUSE,
        capacity=CapacityRuntimeConfig(
            subscription_id=PLATFORM_SUBSCRIPTION,
            resource_group="rg-platform",
            capacity_name="capacity-platform",
        ),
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


def _forbid_credential(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("a credential must not be constructed")


class _TokenCredential:
    def get_token(self, *_scopes: str, **_kwargs: Any) -> None:
        raise AssertionError("the test must not request a real token")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT),
        ("AZURE_TENANT_ID", OTHER_TENANT),
        ("AZURE_CLIENT_ID", OTHER_CLIENT),
        ("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", OTHER_SUBSCRIPTION),
        ("AZURE_SUBSCRIPTION_ID", OTHER_SUBSCRIPTION),
        ("FABRIC_WORKSPACE_ID", OTHER_WORKSPACE),
        ("FABRIC_LAKEHOUSE_ID", OTHER_LAKEHOUSE),
    ],
)
def test_remote_delta_reads_reject_mismatched_setup_before_authentication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    name: str,
    value: str,
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: _config(tmp_path))
    monkeypatch.setattr(fabric_medallion, "build_credential", _forbid_credential)

    with pytest.raises(ApiError) as exc_info:
        fabric_medallion._lakehouse_delta_rows("metadata_source_status")
    assert exc_info.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert "does not match" in caplog.text


def test_local_delta_fixture_does_not_require_matching_remote_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT)
    monkeypatch.setattr(
        fabric_medallion, "_runtime_config", lambda: _config(tmp_path, local=True)
    )
    monkeypatch.setattr(fabric_medallion, "build_credential", _forbid_credential)
    monkeypatch.setattr(
        fabric_medallion.DeltaWriter,
        "read",
        lambda _self, _uri: [{"source_family": "gold_example"}],
    )

    assert fabric_medallion._lakehouse_delta_rows("metadata_source_status") == [
        {"source_family": "gold_example"}
    ]


def test_missing_remote_workspace_id_rejects_a_bound_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_matching_bindings(monkeypatch)
    config = replace(_config(tmp_path), workspace_id="")
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: config)
    monkeypatch.setattr(fabric_medallion, "build_credential", _forbid_credential)

    with pytest.raises(ApiError) as exc_info:
        fabric_medallion._lakehouse_delta_rows("metadata_source_status")
    assert exc_info.value.code == ErrorCode.PROVIDER_UNAVAILABLE


def test_matching_remote_delta_bindings_are_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_matching_bindings(monkeypatch)
    config = _config(tmp_path)
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: config)
    captured: list[FabricAuthConfig] = []
    monkeypatch.setattr(
        fabric_medallion,
        "build_credential",
        lambda auth: captured.append(auth) or _TokenCredential(),
    )
    monkeypatch.setattr(fabric_medallion, "build_delta_storage_options", lambda _c: {})
    monkeypatch.setattr(
        fabric_medallion.DeltaWriter,
        "read",
        lambda _self, _uri: [{"source_family": "gold_example"}],
    )

    assert fabric_medallion._lakehouse_delta_rows("metadata_source_status") == [
        {"source_family": "gold_example"}
    ]
    assert captured == [config.auth]


def test_capacity_uses_platform_subscription_not_first_inventory_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: _config(tmp_path))
    scope = Scope.from_mapping(
        {"subscription": [OTHER_SUBSCRIPTION, PLATFORM_SUBSCRIPTION]}
    )

    config = fabric_medallion._capacity_config(object(), scope)

    assert config["subscription_id"] == PLATFORM_SUBSCRIPTION


def test_capacity_does_not_guess_platform_subscription_from_caller_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: None)
    scope = Scope.from_mapping({"subscription": [OTHER_SUBSCRIPTION]})

    config = fabric_medallion._capacity_config(object(), scope)

    assert config["subscription_id"] == ""


def test_capacity_uses_setup_subscription_when_legacy_capacity_override_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: None)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", PLATFORM_SUBSCRIPTION)
    monkeypatch.setenv("AIOPS_FABRIC_CAPACITY_RESOURCE_GROUP", "rg-platform")
    monkeypatch.setenv("AIOPS_FABRIC_CAPACITY_NAME", "capacity-platform")
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", WORKSPACE)

    config = fabric_medallion._capacity_config(object(), Scope.unrestricted())

    assert config["subscription_id"] == PLATFORM_SUBSCRIPTION
    assert config["resource_group"] == "rg-platform"
    assert config["capacity_name"] == "capacity-platform"


def test_capacity_rejects_environment_override_in_a_different_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: None)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", PLATFORM_SUBSCRIPTION)
    monkeypatch.setenv("AIOPS_FABRIC_CAPACITY_SUBSCRIPTION_ID", OTHER_SUBSCRIPTION)
    monkeypatch.setenv("AIOPS_FABRIC_CAPACITY_RESOURCE_GROUP", "rg-platform")
    monkeypatch.setenv("AIOPS_FABRIC_CAPACITY_NAME", "capacity-platform")

    config = fabric_medallion._capacity_config(object(), Scope.unrestricted())

    assert config["configuration_error"] == "fabric_runtime_binding_mismatch"
    assert not config["subscription_id"]


def test_runtime_json_takes_precedence_over_stale_local_fabric_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_matching_bindings(monkeypatch)
    path = tmp_path / "fabric.yaml"
    path.write_text(
        f"fabric:\n  auth:\n    mode: service_principal\n    tenant_id: {OTHER_TENANT}\n"
    )
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", str(path))
    monkeypatch.setenv(
        "AIOPS_FABRIC_CONFIG_JSON",
        json.dumps(
            {
                "fabric": {
                    "auth": {
                        "mode": "managed_identity",
                        "tenant_id": TENANT,
                        "managed_identity_client_id": CLIENT,
                    },
                    "workspace_id": WORKSPACE,
                    "lakehouse_id": LAKEHOUSE,
                    "capacity": {
                        "subscription_id": PLATFORM_SUBSCRIPTION,
                        "resource_group": "rg-platform",
                        "capacity_name": "capacity-platform",
                    },
                }
            }
        ),
    )

    config = fabric_medallion._capacity_config(object(), Scope.unrestricted())

    assert config["subscription_id"] == PLATFORM_SUBSCRIPTION
    assert config["workspace_id"] == WORKSPACE
    assert config["lakehouse_id"] == LAKEHOUSE


def test_capacity_rejects_mismatched_runtime_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT)
    monkeypatch.setattr(fabric_medallion, "_runtime_config", lambda: _config(tmp_path))

    config = fabric_medallion._capacity_config(object(), Scope.unrestricted())

    assert all(
        not config[key]
        for key in ("subscription_id", "resource_group", "capacity_name", "workspace_id", "lakehouse_id")
    )
    assert config["configuration_error"] == "fabric_runtime_binding_mismatch"
    assert fabric_medallion._capacity_state(config, Scope.unrestricted())["reason"] == (
        "fabric_runtime_binding_mismatch"
    )
    assert "does not match" in caplog.text


@pytest.mark.parametrize(
    "scope",
    [
        Scope.unrestricted(),
        Scope.from_mapping({"subscription": [PLATFORM_SUBSCRIPTION]}),
        Scope.from_mapping(
            {"subscription": [OTHER_SUBSCRIPTION, PLATFORM_SUBSCRIPTION.upper()]}
        ),
    ],
)
def test_capacity_queries_only_the_configured_authorized_platform_target(
    monkeypatch: pytest.MonkeyPatch, scope: Scope
) -> None:
    config = {
        "subscription_id": PLATFORM_SUBSCRIPTION,
        "resource_group": "rg-platform",
        "capacity_name": "capacity-platform",
    }
    calls: list[dict[str, str]] = []
    monkeypatch.setattr(
        fabric_medallion,
        "check_capacity_state",
        lambda **kwargs: calls.append(kwargs) or {"state": "healthy"},
    )

    assert fabric_medallion._capacity_state(config, scope)["state"] == "healthy"
    assert calls == [{
        "subscription_id": PLATFORM_SUBSCRIPTION,
        "resource_group": "rg-platform",
        "capacity_name": "capacity-platform",
    }]


@pytest.mark.parametrize(
    ("config", "scope", "reason"),
    [
        (
            {"subscription_id": PLATFORM_SUBSCRIPTION},
            Scope.from_mapping({"subscription": [OTHER_SUBSCRIPTION]}),
            "platform_subscription_outside_effective_scope",
        ),
        (
            {"subscription_id": PLATFORM_SUBSCRIPTION},
            Scope.from_mapping({"business_service": ["payments"]}),
            "platform_scope_not_established",
        ),
        (
            {"subscription_id": PLATFORM_SUBSCRIPTION},
            Scope.from_mapping({"subscription": [OTHER_SUBSCRIPTION]}).intersect(
                Scope.from_mapping({"subscription": [PLATFORM_SUBSCRIPTION]})
            ),
            "effective_scope_unsatisfiable",
        ),
        ({}, Scope.unrestricted(), "platform_subscription_not_configured"),
        (
            {"subscription_id": PLATFORM_SUBSCRIPTION},
            Scope.unrestricted(),
            "capacity_target_not_configured",
        ),
    ],
)
def test_capacity_does_not_query_when_target_or_scope_is_unverified(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, str], scope: Scope, reason: str
) -> None:
    monkeypatch.setattr(fabric_medallion, "check_capacity_state", _forbid_credential)

    assert fabric_medallion._capacity_state(config, scope) == {
        "state": "unknown",
        "reason": reason,
    }


@pytest.mark.parametrize("module", [data_access_roles, table_maintenance])
@pytest.mark.parametrize("mode", ["service_principal", "managed_identity"])
@pytest.mark.parametrize("name,value", [
    ("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT),
    ("AZURE_CLIENT_ID", OTHER_CLIENT),
])
def test_default_fabric_clients_reject_mismatched_setup_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    mode: str,
    name: str,
    value: str,
) -> None:
    _set_matching_bindings(monkeypatch)
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        module.FabricRuntimeConfig, "load", lambda _path: _config(tmp_path, mode=mode)
    )
    monkeypatch.setattr(module, "build_credential", _forbid_credential)

    with pytest.raises(ValueError, match="does not match"):
        module._default_fabric_client()


@pytest.mark.parametrize("module", [data_access_roles, table_maintenance])
@pytest.mark.parametrize("mode", ["service_principal", "managed_identity"])
def test_default_fabric_clients_accept_matching_setup_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: Any, mode: str
) -> None:
    _set_matching_bindings(monkeypatch)
    config = _config(tmp_path, mode=mode)
    monkeypatch.setattr(module.FabricRuntimeConfig, "load", lambda _path: config)
    captured: list[FabricAuthConfig] = []
    monkeypatch.setattr(module, "build_credential", lambda auth: captured.append(auth) or object())
    monkeypatch.setattr(module, "FabricClient", lambda credential: credential)

    module._default_fabric_client()

    assert captured == [config.auth]


class _ExplicitClient:
    def request(self, _method: str, _path: str) -> dict[str, str]:
        return {"type": "MirroredWarehouse"}

    def iter_items(self, _path: str):
        yield {"name": "reader"}


def test_explicit_clients_keep_support_for_arbitrary_mirrored_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AIOPS_DEPLOYMENT_TENANT_ID", OTHER_TENANT)
    monkeypatch.setattr(data_access_roles, "_default_fabric_client", _forbid_credential)
    monkeypatch.setattr(table_maintenance, "_default_fabric_client", _forbid_credential)
    client = _ExplicitClient()

    assert data_access_roles.list_roles("other-workspace", "other-item", client=client) == [
        {"name": "reader"}
    ]
    assert table_maintenance.last_maintenance_status(
        "other-workspace", "other-item", client=client
    )["status"] == "no_runs_recorded"
