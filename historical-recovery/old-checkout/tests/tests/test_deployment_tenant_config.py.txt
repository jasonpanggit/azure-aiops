"""Deployment templates must follow the selected setup, not one tenant."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from api.akv_bootstrap import sync_fabric_config
from fabric.config import FabricRuntimeConfig
from onboarding.config import ConnectorConfig
from onboarding.runtime import build_connection_ingestion
from ontology.subscription_connection import SubscriptionConnection

ROOT = Path(__file__).parents[1]
BUILD_VARIABLES = {
    "NEXT_PUBLIC_ENTRA_CLIENT_ID": "workbench-client",
    "NEXT_PUBLIC_ENTRA_TENANT_ID": "current-tenant",
    "NEXT_PUBLIC_ENTRA_API_SCOPE": "api://api-client/access_as_user",
}


DEPLOYMENTS = [
    {
        "tenant": "11111111-1111-1111-1111-111111111111",
        "subscription": "22222222-2222-2222-2222-222222222222",
        "workspace": "33333333-3333-3333-3333-333333333333",
        "lakehouse": "44444444-4444-4444-4444-444444444444",
        "api_identity": "55555555-5555-5555-5555-555555555555",
        "publisher_identity": "66666666-6666-6666-6666-666666666666",
    },
    {
        "tenant": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "subscription": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "workspace": "cccccccc-cccc-cccc-cccc-cccccccccccc",
        "lakehouse": "dddddddd-dddd-dddd-dddd-dddddddddddd",
        "api_identity": "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
        "publisher_identity": "ffffffff-ffff-ffff-ffff-ffffffffffff",
    },
]


def _fabric_binding(deployment: dict[str, str], identity: str) -> dict:
    payload = yaml.safe_load((ROOT / "fabric.config.deploy.yaml").read_text())
    fabric = payload["fabric"]
    fabric.update(
        require_runtime_bindings=False,
        workspace_id=deployment["workspace"],
        lakehouse_id=deployment["lakehouse"],
        source_data_root=(
            f"abfss://{deployment['workspace']}@onelake.dfs.fabric.microsoft.com/"
            f"{deployment['lakehouse']}/Files/aiops"
        ),
    )
    fabric["auth"].update(
        tenant_id=deployment["tenant"], managed_identity_client_id=identity
    )
    fabric["capacity"]["subscription_id"] = deployment["subscription"]
    return payload


def test_deployment_templates_contain_no_target_identifiers() -> None:
    connector = yaml.safe_load((ROOT / "arg.config.deploy.yaml").read_text())["azure"]
    fabric = yaml.safe_load((ROOT / "fabric.config.deploy.yaml").read_text())["fabric"]

    assert connector["use_deployment_scope"] is True
    assert not connector["tenant_id"] and not connector["subscriptions"]
    assert fabric["require_runtime_bindings"] is True
    assert not fabric["auth"]["tenant_id"]
    assert not fabric["auth"]["managed_identity_client_id"]
    assert not fabric["workspace_id"] and not fabric["lakehouse_id"]
    assert not fabric["source_data_root"]
    assert not any(fabric["capacity"].values())


@pytest.mark.parametrize("deployment", DEPLOYMENTS)
def test_connector_scope_and_fabric_binding_follow_each_deployment(
    deployment: dict[str, str], tmp_path: Path
) -> None:
    connector = ConnectorConfig.load(
        ROOT / "arg.config.deploy.yaml",
        env={
            "AIOPS_DEPLOYMENT_TENANT_ID": deployment["tenant"],
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": deployment["subscription"],
        },
    )
    assert connector.tenant_id == deployment["tenant"]
    assert connector.subscriptions == (deployment["subscription"],)

    path = tmp_path / "fabric.yaml"
    payload = _fabric_binding(deployment, deployment["api_identity"])
    environment = {
        "AIOPS_FABRIC_CONFIG": str(path),
        "AIOPS_FABRIC_CONFIG_JSON": json.dumps(payload),
        "AIOPS_DEPLOYMENT_TENANT_ID": deployment["tenant"],
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": deployment["subscription"],
        "AZURE_CLIENT_ID": deployment["api_identity"],
        "FABRIC_WORKSPACE_ID": deployment["workspace"],
        "FABRIC_LAKEHOUSE_ID": deployment["lakehouse"],
    }
    assert sync_fabric_config(env=environment)
    fabric = FabricRuntimeConfig.load(path, env={})
    assert fabric.auth.tenant_id == deployment["tenant"]
    assert fabric.auth.managed_identity_client_id == deployment["api_identity"]
    assert fabric.workspace_id == deployment["workspace"]
    assert fabric.lakehouse_id == deployment["lakehouse"]
    assert fabric.capacity.subscription_id == deployment["subscription"]
    assert str(fabric.source_data_root) == payload["fabric"]["source_data_root"]


@pytest.mark.parametrize("deployment", DEPLOYMENTS)
def test_publisher_binding_uses_its_own_identity(deployment: dict[str, str]) -> None:
    payload = _fabric_binding(deployment, deployment["publisher_identity"])
    config = FabricRuntimeConfig.load(
        ROOT / "fabric.config.deploy.yaml",
        env={"AIOPS_FABRIC_CONFIG_JSON": json.dumps(payload)},
    )
    assert config.auth.managed_identity_client_id == deployment["publisher_identity"]
    assert config.auth.managed_identity_client_id != deployment["api_identity"]


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"AIOPS_DEPLOYMENT_TENANT_ID": DEPLOYMENTS[0]["tenant"]},
        {
            "AIOPS_DEPLOYMENT_TENANT_ID": DEPLOYMENTS[0]["tenant"],
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": "invalid",
        },
        {
            "AIOPS_DEPLOYMENT_TENANT_ID": "00000000-0000-0000-0000-000000000000",
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": DEPLOYMENTS[0]["subscription"],
        },
    ],
)
def test_missing_or_invalid_deployment_scope_fails_closed(env: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="AIOPS_DEPLOYMENT_"):
        ConnectorConfig.load(ROOT / "arg.config.deploy.yaml", env=env)


def test_deployment_fabric_template_cannot_run_without_bindings() -> None:
    with pytest.raises(ValueError, match="requires a complete"):
        FabricRuntimeConfig.load(ROOT / "fabric.config.deploy.yaml", env={})


@pytest.mark.parametrize(
    "field", ["tenant", "subscription", "workspace", "lakehouse", "source", "ontology"]
)
def test_api_rejects_mismatched_fabric_binding(field: str, tmp_path: Path) -> None:
    deployment, wrong = DEPLOYMENTS
    path = tmp_path / "fabric.yaml"
    path.write_text("unchanged")
    environment = {
        "AIOPS_FABRIC_CONFIG": str(path),
        "AIOPS_FABRIC_CONFIG_JSON": json.dumps(
            _fabric_binding(deployment, deployment["api_identity"])
        ),
        "AIOPS_DEPLOYMENT_TENANT_ID": deployment["tenant"],
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": deployment["subscription"],
        "AZURE_CLIENT_ID": deployment["api_identity"],
        "FABRIC_WORKSPACE_ID": deployment["workspace"],
        "FABRIC_LAKEHOUSE_ID": deployment["lakehouse"],
    }
    names = {
        "tenant": "AIOPS_DEPLOYMENT_TENANT_ID",
        "subscription": "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "workspace": "FABRIC_WORKSPACE_ID",
        "lakehouse": "FABRIC_LAKEHOUSE_ID",
        "source": "AIOPS_HOME",
        "ontology": "FABRIC_ONTOLOGY_NAME",
    }
    environment[names[field]] = wrong.get(field, "different-target")
    with pytest.raises(RuntimeError, match="does not match"):
        sync_fabric_config(env=environment)
    assert path.read_text() == "unchanged"


def test_api_rejects_partial_deployment_scope(tmp_path: Path) -> None:
    deployment = DEPLOYMENTS[0]
    path = tmp_path / "fabric.yaml"
    path.write_text("unchanged")
    with pytest.raises(RuntimeError, match="tenant and subscription"):
        sync_fabric_config(
            env={
                "AIOPS_FABRIC_CONFIG": str(path),
                "AIOPS_FABRIC_CONFIG_JSON": json.dumps(
                    _fabric_binding(deployment, deployment["api_identity"])
                ),
                "AZURE_CLIENT_ID": deployment["api_identity"],
                "AIOPS_DEPLOYMENT_TENANT_ID": deployment["tenant"],
            }
        )
    assert path.read_text() == "unchanged"


def test_registered_connection_keeps_its_own_scope(tmp_path: Path, monkeypatch) -> None:
    from onboarding import runtime

    platform, connection_deployment = DEPLOYMENTS
    config = ConnectorConfig.load(
        ROOT / "arg.config.deploy.yaml",
        env={
            "AIOPS_DEPLOYMENT_TENANT_ID": platform["tenant"],
            "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": platform["subscription"],
            "AIOPS_CONNECTOR_OUTPUT_DIR": str(tmp_path),
        },
    )
    monkeypatch.setattr(runtime, "build_connection_arg_client", lambda *args: object())
    monkeypatch.setattr(runtime, "build_connection_logs_client", lambda *args: None)
    monkeypatch.setattr(runtime, "build_connection_cost_client", lambda *args: object())
    connection = SubscriptionConnection(
        connection_id="other",
        name="Other connection",
        tenant_id=connection_deployment["tenant"],
        subscription_id=connection_deployment["subscription"],
    )
    inventory_read_port = object()
    ingestion = build_connection_ingestion(
        config, connection, inventory_read_port=inventory_read_port
    )
    assert ingestion.config.tenant_id == connection_deployment["tenant"]
    assert ingestion.config.subscriptions == (connection_deployment["subscription"],)
    assert ingestion.inventory_read_port is inventory_read_port


def test_connector_identity_source_can_be_selected_per_workload(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text("azure:\n  identity_source: arg\n")
    assert ConnectorConfig.load(config_path, env={}).identity_source == "arg"
    assert ConnectorConfig.load(
        config_path, env={"AIOPS_IDENTITY_SOURCE": "inventory"}
    ).identity_source == "inventory"
    with pytest.raises(ValueError, match="identity_source"):
        ConnectorConfig.load(config_path, env={"AIOPS_IDENTITY_SOURCE": "invalid"})


def test_web_image_validates_explicit_entra_build_arguments() -> None:
    dockerfile = (ROOT / "web/Dockerfile").read_text()

    for name in BUILD_VARIABLES:
        assert f"ARG {name}\n" in dockerfile
    assert "COPY validate-entra-build.sh ./validate-entra-build.sh" in dockerfile
    assert "RUN sh ./validate-entra-build.sh" in dockerfile


@pytest.mark.parametrize("invalid", BUILD_VARIABLES)
@pytest.mark.parametrize("value", [None, "", " \t"])
def test_web_build_validation_rejects_blank_entra_arguments(
    invalid: str, value: str | None
) -> None:
    env = {**BUILD_VARIABLES}
    if value is None:
        env.pop(invalid)
    else:
        env[invalid] = value
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "web/validate-entra-build.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert invalid in result.stderr


def test_web_build_validation_accepts_explicit_entra_arguments() -> None:
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "web/validate-entra-build.sh")],
        env=BUILD_VARIABLES,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
