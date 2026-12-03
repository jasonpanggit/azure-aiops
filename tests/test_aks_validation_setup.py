"""Verify standalone AKS deployment target and identity bindings."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "aks_validation_deploy", ROOT / "infra/aks-validation/deploy.py"
)
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)

TENANT = "11111111-1111-4111-8111-111111111111"
SUBSCRIPTION = "22222222-2222-4222-8222-222222222222"
CLIENT = "33333333-3333-4333-8333-333333333333"
OTHER_TENANT = "44444444-4444-4444-8444-444444444444"
OTHER_SUBSCRIPTION = "55555555-5555-4555-8555-555555555555"
OTHER_CLIENT = "66666666-6666-4666-8666-666666666666"


def workspace(subscription: str, name: str = "ops-law") -> str:
    return (
        f"/subscriptions/{subscription}/resourceGroups/ops-rg/providers/"
        f"Microsoft.OperationalInsights/workspaces/{name}"
    )


def setup_values(tenant=TENANT, subscription=SUBSCRIPTION, client=CLIENT):
    return {
        "AZURE_TENANT_ID": tenant,
        "AZURE_SUBSCRIPTION_ID": subscription,
        "AZURE_CLIENT_ID": client,
    }


def binding(tenant=TENANT, subscription=SUBSCRIPTION, location="australiaeast"):
    return {
        "tenant_id": tenant,
        "subscription_id": subscription,
        "workspace_resource_id": workspace(subscription),
        "location": location,
    }


def account(tenant=TENANT, subscription=SUBSCRIPTION, client=CLIENT):
    return {
        "tenantId": tenant,
        "id": subscription,
        "user": {"type": "servicePrincipal", "name": client},
    }


@pytest.mark.parametrize(
    ("tenant", "subscription", "client", "location"),
    [
        (TENANT, SUBSCRIPTION, CLIENT, "australiaeast"),
        (OTHER_TENANT, OTHER_SUBSCRIPTION, OTHER_CLIENT, "westus3"),
    ],
)
def test_monitoring_binding_follows_each_setup(tenant, subscription, client, location):
    target = deploy.setup.monitoring_workspace_target(
        binding(tenant, subscription, location),
        setup_values(tenant, subscription, client),
    )
    assert target == {
        "tenant_id": tenant,
        "subscription_id": subscription,
        "client_id": client,
        "workspace_resource_id": workspace(subscription),
        "location": location,
    }
    deploy.verify_account(account(tenant, subscription, client), target)


@pytest.mark.parametrize(
    "overrides",
    [
        {"tenant_id": OTHER_TENANT},
        {"subscription_id": OTHER_SUBSCRIPTION},
        {"workspace_resource_id": workspace(OTHER_SUBSCRIPTION)},
        {"workspace_resource_id": workspace(SUBSCRIPTION) + "/unexpected"},
        {"workspace_resource_id": workspace(SUBSCRIPTION).replace("OperationalInsights", "Other")},
        {"workspace_resource_id": workspace(SUBSCRIPTION).replace("ops-law", "ops%2Flaw")},
        {"workspace_resource_id": workspace(SUBSCRIPTION).replace("ops-law", "ops\x00law")},
        {"workspace_resource_id": workspace(SUBSCRIPTION).replace(SUBSCRIPTION, SUBSCRIPTION.replace("-", ""))},
        {"workspace_resource_id": None},
        {"location": ""},
        {"location": "invalid region"},
    ],
)
def test_monitoring_binding_rejects_mismatched_or_invalid_values(overrides):
    with pytest.raises(deploy.setup.SetupError):
        deploy.setup.monitoring_workspace_target(
            {**binding(), **overrides}, setup_values()
        )


@pytest.mark.parametrize(
    "settings",
    [
        setup_values(tenant=OTHER_TENANT),
        setup_values(subscription=OTHER_SUBSCRIPTION),
        setup_values(client=""),
        setup_values(client="00000000-0000-0000-0000-000000000000"),
    ],
)
def test_monitoring_binding_rejects_wrong_or_missing_setup_values(settings):
    with pytest.raises(deploy.setup.SetupError):
        deploy.setup.monitoring_workspace_target(binding(), settings)


@pytest.mark.parametrize(
    "wrong_account",
    [
        account(tenant=OTHER_TENANT),
        account(subscription=OTHER_SUBSCRIPTION),
        account(client=OTHER_CLIENT),
        {**account(), "user": {"type": "user", "name": CLIENT}},
        {**account(), "user": {"type": "servicePrincipal", "name": "not-a-client-id"}},
        {"id": SUBSCRIPTION, "tenantId": TENANT},
    ],
)
def test_account_must_match_the_selected_service_principal(wrong_account):
    target = deploy.setup.monitoring_workspace_target(binding(), setup_values())
    with pytest.raises(deploy.setup.SetupError):
        deploy.verify_account(wrong_account, target)


@pytest.fixture
def fake_deployment_tools(tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    terraform = tools / "terraform"
    terraform.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "if os.environ.get('FAKE_TERRAFORM_FAILURE'):\n"
        "    sys.exit(1)\n"
        "print(os.environ['FAKE_BINDING'])\n"
    )
    azure = tools / "az"
    azure.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "with open(os.environ['AZ_CALLS'], 'a') as calls:\n"
        "    calls.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1:3] == ['account', 'show']:\n"
        "    print(os.environ['FAKE_ACCOUNT'])\n"
        "elif sys.argv[1:3] != ['deployment', 'sub']:\n"
        "    sys.exit(2)\n"
    )
    terraform.chmod(0o755)
    azure.chmod(0o755)
    env_file = tmp_path / "setup.env"
    env_file.write_text(
        "\n".join(f"{key}={value}" for key, value in setup_values().items()) + "\n"
    )
    calls = tmp_path / "azure-calls.jsonl"
    environment = {
        **os.environ,
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '')}",
        "FAKE_BINDING": json.dumps(binding()),
        "FAKE_ACCOUNT": json.dumps(account()),
        "AZ_CALLS": str(calls),
    }

    def run(action="what-if", *, updates=None, settings=None):
        if settings is not None:
            env_file.write_text(
                "\n".join(f"{key}={value}" for key, value in settings.items()) + "\n"
            )
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "infra/aks-validation/deploy.py"),
                action,
                "--env-file",
                str(env_file),
            ],
            env={**environment, **(updates or {})},
            text=True,
            capture_output=True,
            check=False,
        )
        invocations = (
            [json.loads(line) for line in calls.read_text().splitlines()]
            if calls.exists()
            else []
        )
        return result, invocations

    return run


@pytest.mark.parametrize("action", ["what-if", "create"])
@pytest.mark.parametrize(
    ("tenant", "subscription", "client", "location"),
    [
        (TENANT, SUBSCRIPTION, CLIENT, "australiaeast"),
        (OTHER_TENANT, OTHER_SUBSCRIPTION, OTHER_CLIENT, "westus3"),
    ],
)
def test_deployment_uses_verified_setup_workspace_and_identity(
    fake_deployment_tools, action, tenant, subscription, client, location
):
    result, calls = fake_deployment_tools(
        action,
        settings=setup_values(tenant, subscription, client),
        updates={
            "FAKE_BINDING": json.dumps(binding(tenant, subscription, location)),
            "FAKE_ACCOUNT": json.dumps(account(tenant, subscription, client)),
        },
    )
    assert result.returncode == 0, result.stderr
    assert len(calls) == 2
    assert calls[0][:2] == ["account", "show"]
    command = calls[1]
    assert command[:3] == ["deployment", "sub", action]
    assert command[command.index("--subscription") + 1] == subscription
    assert command[command.index("--location") + 1] == location
    assert command[command.index("--no-prompt") + 1] == "true"
    assert f"workspaceResourceId={workspace(subscription)}" in command
    assert f"location={location}" in command


@pytest.mark.parametrize(
    ("updates", "expected_calls"),
    [
        ({"FAKE_BINDING": json.dumps(binding(tenant=OTHER_TENANT))}, 0),
        ({"FAKE_ACCOUNT": json.dumps(account(tenant=OTHER_TENANT))}, 1),
        ({"FAKE_ACCOUNT": json.dumps(account(client=OTHER_CLIENT))}, 1),
        ({"FAKE_TERRAFORM_FAILURE": "1"}, 0),
    ],
)
def test_no_deployment_runs_when_target_cannot_be_verified(
    fake_deployment_tools, updates, expected_calls
):
    result, calls = fake_deployment_tools("create", updates=updates)
    assert result.returncode != 0
    assert result.stderr
    assert len(calls) == expected_calls
    assert not any(call[:2] == ["deployment", "sub"] for call in calls)


@pytest.fixture(scope="module")
def evaluate_monitoring_output(tmp_path_factory):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate the monitoring output")
    module = tmp_path_factory.mktemp("monitoring-output")
    source = (ROOT / "infra/terraform/outputs.tf").read_text()
    block = source.split('output "monitoring_workspace_binding" {', 1)[1].split("\n}\n", 1)[0]
    expression = block.split("  value = ", 1)[1]
    expression = expression.replace(
        "azurerm_log_analytics_workspace.main.id", "var.workspace_resource_id"
    ).replace(
        "azurerm_log_analytics_workspace.main.location", "var.workspace_location"
    )
    declarations = "\n".join(
        f'variable "{name}" {{ type = string }}'
        for name in ("tenant_id", "subscription_id", "workspace_resource_id", "workspace_location")
    )
    (module / "main.tf").write_text(
        declarations + "\nlocals {\n  monitoring = " + expression + "\n}\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }

    def evaluate(tenant, subscription, location):
        args = {
            "tenant_id": tenant,
            "subscription_id": subscription,
            "workspace_resource_id": workspace(subscription),
            "workspace_location": location,
        }
        result = subprocess.run(
            [terraform, "console", "-no-color"]
            + [f"-var={key}={value}" for key, value in args.items()],
            cwd=module,
            env=environment,
            input="jsonencode(local.monitoring)\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(json.loads(result.stdout.strip()))

    return evaluate


@pytest.mark.parametrize(
    ("tenant", "subscription", "location"),
    [(TENANT, SUBSCRIPTION, "australiaeast"), (OTHER_TENANT, OTHER_SUBSCRIPTION, "westus3")],
)
def test_terraform_monitoring_output_uses_selected_deployment(
    evaluate_monitoring_output, tenant, subscription, location
):
    assert evaluate_monitoring_output(tenant, subscription, location) == binding(
        tenant, subscription, location
    )


def test_parameter_file_does_not_store_a_deployment_workspace():
    parameters = json.loads((ROOT / "infra/aks-validation/main.parameters.json").read_text())
    assert "workspaceResourceId" not in parameters["parameters"]
