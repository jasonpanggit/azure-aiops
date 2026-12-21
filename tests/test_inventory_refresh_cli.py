from __future__ import annotations

import json
from pathlib import Path

import pytest
from deltalake import DeltaTable

from onboarding import cli
from onboarding.inventory_refresh import run_inventory_refresh


def test_remote_refresh_rejects_mismatched_fabric_binding_before_connecting(
    tmp_path, monkeypatch
) -> None:
    from fabric.auth import FabricAuthConfig
    from fabric.config import FabricRuntimeConfig
    from fabric.deployment_bindings import FabricDeploymentBindingError
    from onboarding.config import ConnectorConfig

    config = ConnectorConfig(output_dir=tmp_path)
    fabric_config = FabricRuntimeConfig(
        workspace_id="11111111-1111-4111-8111-111111111111",
        lakehouse_id="33333333-3333-4333-8333-333333333333",
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=tmp_path,
    )
    monkeypatch.setattr(ConnectorConfig, "load", lambda _path: config)
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: fabric_config)
    for variable in ("AZURE_TENANT_ID", "AIOPS_DEPLOYMENT_TENANT_ID", "AZURE_CLIENT_ID"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", "22222222-2222-4222-8222-222222222222")
    for path in (
        "onboarding.azure_clients.AzureMcpClient",
        "onboarding.azure_clients.AzureCliArgClient",
        "onboarding.discovery_source.AzureResourceGraphSource",
        "onboarding.monitor_logs.AzureMonitorLogsClient",
        "azure.identity.DefaultAzureCredential",
    ):
        monkeypatch.setattr(path, lambda *args, **kwargs: object())
    monkeypatch.setattr(
        "fabric.auth.build_credential",
        lambda *_args: pytest.fail("remote Fabric credential must not be constructed"),
    )

    with pytest.raises(FabricDeploymentBindingError, match="FABRIC_WORKSPACE_ID"):
        run_inventory_refresh("config.yaml", fabric_config_path="fabric.yaml")


def test_selected_connection_refresh_uses_registered_connection_orchestrator(
    monkeypatch,
) -> None:
    captured: dict[str, str] = {}

    def run_registered(config_path, *, fabric_config_path="", connection_id=""):
        captured.update(
            config_path=config_path,
            fabric_config_path=fabric_config_path,
            connection_id=connection_id,
        )
        return {"status": "completed"}

    monkeypatch.setattr(
        "onboarding.inventory_refresh.run_inventory_refresh_all_connections",
        run_registered,
    )
    monkeypatch.setattr(
        "azure.identity.DefaultAzureCredential",
        lambda: (_ for _ in ()).throw(
            AssertionError("selected connection refresh must not use managed identity")
        ),
    )

    result = run_inventory_refresh(
        "config.yaml",
        fabric_config_path="fabric.yaml",
        connection_id="conn-selected",
    )

    assert result == {"status": "completed"}
    assert captured == {
        "config_path": "config.yaml",
        "fabric_config_path": "fabric.yaml",
        "connection_id": "conn-selected",
    }


def test_inventory_refresh_cli_publishes_to_configured_local_onelake(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    class AzureClient:
        def __init__(self, **_kwargs) -> None:
            pass

        def list_subscriptions(self):
            return [{"subscriptionId": "sub-a"}, {"subscriptionId": "sub-b"}]

        def fetch(self, specs, _subscriptions):
            fixture = json.loads(
                (Path(__file__).parent / "fixtures" / "mock_inventory_arg.json").read_text()
            )
            fixture.setdefault(
                "inventory_log_analytics_workspaces",
                [{"workspaceId": "workspace-1"}],
            )
            return {spec.name: list(fixture.get(spec.name, [])) for spec in specs}

    class LogsClient:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def query_configuration_data(self, _workspace_id: str):
            return json.loads(
                (Path(__file__).parent / "fixtures" / "mock_configurationdata.json").read_text()
            )

    class Credential:
        pass

    monkeypatch.setattr("onboarding.discovery_source.AzureResourceGraphSource", AzureClient)
    monkeypatch.setattr("onboarding.monitor_logs.AzureMonitorLogsClient", LogsClient)
    monkeypatch.setattr("azure.identity.DefaultAzureCredential", Credential)

    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                "storage:",
                f"  output_dir: {tmp_path / 'compat'}",
                "azure:",
                "  subscriptions:",
                "    - sub-a",
                "    - sub-b",
            ]
        )
    )
    fabric_config = tmp_path / "fabric.config.yaml"
    fabric_config.write_text(
        "\n".join(
            [
                "fabric:",
                "  workspace_id: workspace",
                "  lakehouse_id: lakehouse",
                f"  local_onelake_root: {tmp_path / 'lakehouse'}",
            ]
        )
    )

    assert cli.main(
        [
            "inventory-refresh",
            "--config",
            str(config),
            "--fabric-config",
            str(fabric_config),
        ]
    ) == 0

    manifest = json.loads(capsys.readouterr().out)

    assert manifest["fabricTableWrites"]["inventory_os_observations"]["rowsProcessed"] > 0
    assert manifest["fabricTableWrites"]["inventory_software_observations"]["rowsProcessed"] > 0
    assert (
        DeltaTable(str(tmp_path / "lakehouse" / "Tables" / "inventory_os_observations"))
        .to_pyarrow_table()
        .num_rows
        > 0
    )
