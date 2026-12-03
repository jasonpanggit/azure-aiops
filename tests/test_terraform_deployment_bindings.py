"""Evaluate the deployment binding expressions without Azure or Fabric access."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

RESOURCE_VALUES = {
    "fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.connection_string": "sql_server",
    "fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.id": "sql_database",
    "fabric_lakehouse.context_graph[0].id": "lakehouse_id",
    "fabric_data_agent.gold_grounding[0].id": "data_agent_id",
    "fabric_workspace.ops[0].id": "workspace_id",
    "azurerm_user_assigned_identity.ontology_publisher.client_id": "publisher_identity",
    "azurerm_user_assigned_identity.apps.client_id": "api_identity",
    "azurerm_user_assigned_identity.apps.id": "api_identity_resource",
    "azurerm_user_assigned_identity.data_agent_obo[0].client_id": "obo_identity",
    "azurerm_user_assigned_identity.data_agent_obo[0].id": "obo_identity_resource",
    "azurerm_user_assigned_identity.azure_mcp_api[0].client_id": "azure_mcp_api_identity",
    "azurerm_user_assigned_identity.azure_mcp_api[0].id": "azure_mcp_api_identity_resource",
    "azurerm_user_assigned_identity.inventory_job_trigger[0].id": "inventory_trigger_identity_resource",
    "azurerm_user_assigned_identity.inventory_job_trigger[0].client_id": "inventory_trigger_identity",
    "azurerm_fabric_capacity.main[0].name": "capacity_name",
    "azurerm_resource_group.main.name": "resource_group",
    "azurerm_key_vault.main.name": "vault_name",
    "azurerm_application_insights.main.connection_string": "insights_connection",
}

DEFAULTS = {
    "enable_fabric": True,
    "tenant_id": "tenant-one",
    "client_id": "deployment-one",
    "subscription_id": "subscription-one",
    "workspace_id": "workspace-one",
    "lakehouse_id": "lakehouse-one",
    "data_agent_id": "data-agent-one",
    "api_identity": "api-one",
    "api_identity_resource": "api-identity-resource",
    "obo_identity": "obo-one",
    "obo_identity_resource": "obo-identity-resource",
    "azure_mcp_api_identity": "azure-mcp-api-one",
    "azure_mcp_api_identity_resource": "azure-mcp-api-resource",
    "inventory_trigger_identity_resource": "inventory-trigger-resource",
    "inventory_trigger_identity": "inventory-trigger-client",
    "inventory_publication_job_name": "",
    "publisher_identity": "publisher-one",
    "sql_server": "sql-one.example.test",
    "sql_database": "database-one",
    "capacity_name": "capacity-one",
    "resource_group": "resource-group-one",
    "vault_name": "vault-one",
    "insights_connection": "InstrumentationKey=synthetic",
    "fabric_lakehouse_name": "TestLakehouse",
    "fabric_ontology_name": "TestOntology",
    "ontology_ingestion_source_home": "",
    "enable_apim": False,
    "enable_azure_mcp_request_mediation": False,
    "gateway_workload_auth_mode": "managed_identity",
    "entra_web_client_id": "44444444-4444-4444-8444-444444444444",
    "entra_api_audience": "api-audience",
    "entra_api_user_scope": "api://api-audience/access_as_user",
    "entra_data_agent_obo_audience": "",
    "entra_data_agent_obo_user_scope": "",
    "entra_grants_json": "{}",
    "enable_fabric_iq": False,
    "enable_fabric_data_agent_obo_identity": False,
    "enable_fabric_data_agent_obo_identity_attachment": False,
    "enable_fabric_data_agent_delegation_check": False,
    "exposure_rollout_authorized": False,
    "exposure_write_stage": "off",
    "exposure_read_stage": "off",
    "exposure_web_stage": "off",
    "exposure_handoff_stage": "off",
    "exposure_write_generation_id": "",
    "exposure_read_generation_id": "",
    "exposure_rollback_generation_id": "",
    "exposure_cursor_active_kid": "",
    "exposure_cursor_previous_kid": "",
    "akv_bootstrap_secrets_json": "{}",
    "agent_orchestration_mode": "maf",
    "enable_defender_configuration_execution": False,
    "nvd_api_key": "",
    "refresh_trigger_secret": "",
    "copilot_rollout_mode": "compatibility",
    "copilot_canary_percentage": 10,
    "foundry_specialists": {"network": "legacy-network"},
    "test_coordinator_version": "",
    "test_specialist_activation": {
        "network": {"name": "network-agent", "version": "", "source": "legacy"},
        "vulnerability": {"name": "vulnerability-agent", "version": "", "source": "legacy"},
    },
}


@pytest.mark.parametrize(
    ("enable_apim", "expected"),
    [
        (False, False),
        (True, True),
    ],
)
def test_apim_requires_identity_when_enabled(tmp_path, enable_apim, expected):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate APIM identity configuration")
    source = (ROOT / "infra/terraform/apim.tf").read_text()
    expression = source.split("apim_workload_identity_enabled = ", 1)[1].splitlines()[0]
    (tmp_path / "main.tf").write_text(
        'variable "enable_apim" { type = bool }\n'
        f"locals {{ apim_workload_identity_enabled = {expression} }}\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    result = subprocess.run(
        [
            terraform,
            "console",
            "-no-color",
            f"-var=enable_apim={str(enable_apim).lower()}",
        ],
        cwd=tmp_path,
        env=environment,
        input="jsonencode(local.apim_workload_identity_enabled)\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(json.loads(result.stdout.strip())) is expected


def test_existing_apim_identity_is_selected_for_import(tmp_path):
    terraform = shutil.which("terraform")
    provider_cache = ROOT / "infra/terraform/.terraform/providers"
    if not terraform or not list(provider_cache.rglob("terraform-provider-random_*")):
        pytest.skip("Terraform and an initialized random provider are required")
    source = (ROOT / "infra/terraform/apim.tf").read_text()
    import_block = "import {\n" + source.split("\nimport {\n", 1)[1].split(
        "\n}\n", 1
    )[0] + "\n}\n"
    import_block = import_block.replace(
        "azurerm_user_assigned_identity.apim", "random_id.apim"
    )
    (tmp_path / "main.tf").write_text(
        'terraform {\n required_providers {\n random = { '
        'source = "hashicorp/random", version = "~> 3.6" }\n }\n}\n'
        'variable "apim_workload_identity_import_id" { type = string }\n'
        'resource "random_id" "apim" {\n count = 1\n byte_length = 1\n}\n'
        + import_block
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_", "AZURE_", "ARM_", "FABRIC_"))
    }
    environment.update(
        HOME=str(tmp_path),
        TF_IN_AUTOMATION="1",
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        ALL_PROXY="http://127.0.0.1:9",
        NO_PROXY="127.0.0.1,localhost",
    )
    commands = (
        [terraform, "init", "-backend=false", f"-plugin-dir={provider_cache}",
         "-input=false", "-no-color"],
        [terraform, "plan", "-input=false", "-no-color",
         "-var=apim_workload_identity_import_id=YQ"],
    )
    for command in commands:
        result = subprocess.run(
            command, cwd=tmp_path, env=environment, capture_output=True,
            text=True, check=False, timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    assert "1 to import" in result.stdout


@pytest.fixture(scope="module")
def evaluate_semantic_model_definition(tmp_path_factory):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate semantic-model bindings")
    module = tmp_path_factory.mktemp("terraform-semantic-model-bindings")
    source = (ROOT / "infra/terraform/fabric.tf").read_text()
    model = source.split('resource "fabric_semantic_model" "aiops"', 1)[1]
    definition = model.split("  definition = ", 1)[1].split(
        "\n\n  lifecycle {", 1
    )[0]
    for resource, variable in (
        ("fabric_workspace.ops[0].id", "workspace_id"),
        ("fabric_lakehouse.context_graph[0].id", "lakehouse_id"),
    ):
        definition = definition.replace(resource, f"var.{variable}")
    model_dir = module / "model"
    (model_dir / "definition").mkdir(parents=True)
    original = ROOT / "infra/terraform/fabric/semantic_models/aiops_semantic_model"
    for path in ("definition/expressions.tmdl", "definition.pbism"):
        (model_dir / path).write_text((original / path).read_text())
    (module / "bindings.tf").write_text(
        'variable "workspace_id" { type = string }\n'
        'variable "lakehouse_id" { type = string }\n'
        "locals {\n"
        '  aiops_semantic_model_definition = "${path.module}/model"\n'
        f"  definition = {definition}\n"
        "}\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"

    def evaluate(workspace_id, lakehouse_id):
        result = subprocess.run(
            [
                terraform,
                "console",
                "-no-color",
                f"-var=workspace_id={workspace_id}",
                f"-var=lakehouse_id={lakehouse_id}",
            ],
            cwd=module,
            env=environment,
            input="jsonencode(local.definition)\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(json.loads(result.stdout.strip())), module

    return evaluate


@pytest.mark.parametrize(
    ("workspace_id", "lakehouse_id"),
    [
        ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"),
        ("33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444"),
    ],
)
def test_semantic_model_source_follows_each_deployment(
    evaluate_semantic_model_definition, workspace_id, lakehouse_id
):
    definition, module = evaluate_semantic_model_definition(workspace_id, lakehouse_id)
    expression = definition["definition/expressions.tmdl"]
    assert expression["processing_mode"] == "GoTemplate"
    assert expression["tokens"] == {
        "WorkspaceId": workspace_id,
        "LakehouseId": lakehouse_id,
    }
    assert definition["definition.pbism"]["processing_mode"] == "None"

    template = (module / expression["source"]).read_text()
    assert template.count("{{ .WorkspaceId }}") == 1
    assert template.count("{{ .LakehouseId }}") == 1
    rendered = template.replace("{{ .WorkspaceId }}", workspace_id).replace(
        "{{ .LakehouseId }}", lakehouse_id
    )
    assert (
        f'https://onelake.dfs.fabric.microsoft.com/{workspace_id}/{lakehouse_id}'
        in rendered
    )
    assert "{{" not in rendered and "}}" not in rendered


def test_semantic_model_adoption_ignores_changed_source_binding(tmp_path):
    terraform = shutil.which("terraform")
    provider_cache = ROOT / "infra/terraform/.terraform/providers"
    if not terraform or not list(provider_cache.rglob("terraform-provider-fabric_*")):
        pytest.skip("Terraform and an initialized Fabric provider are required")
    source = (ROOT / "infra/terraform/fabric.tf").read_text()
    model = 'resource "fabric_semantic_model" "aiops"' + source.split(
        'resource "fabric_semantic_model" "aiops"', 1
    )[1].split('resource "fabric_workspace_role_assignment"', 1)[0]
    model = model.replace(
        "var.enable_fabric && var.enable_fabric_semantic_model ? 1 : 0", "1"
    ).replace("fabric_workspace.ops[0].id", "var.workspace_id").replace(
        "fabric_lakehouse.context_graph[0].id", "var.lakehouse_id"
    )
    (tmp_path / "main.tf").write_text(
        'terraform {\n required_providers {\n fabric = { '
        'source = "microsoft/fabric", version = "~> 1.13" }\n }\n}\n'
        'provider "fabric" { endpoint = "https://127.0.0.1:9" }\n'
        'variable "workspace_id" { type = string }\n'
        'variable "lakehouse_id" { type = string }\n'
        'locals { aiops_semantic_model_definition = "${path.module}/model" }\n'
        + model
    )
    copied_model = tmp_path / "model"
    (copied_model / "definition").mkdir(parents=True)
    original_model = ROOT / "infra/terraform/fabric/semantic_models/aiops_semantic_model"
    for path in ("definition/expressions.tmdl", "definition.pbism"):
        (copied_model / path).write_text((original_model / path).read_text())

    workspace = "11111111-1111-4111-8111-111111111111"
    lakehouse = "22222222-2222-4222-8222-222222222222"
    replacement = "33333333-3333-4333-8333-333333333333"
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/adoption.tftest.hcl").write_text(
        'mock_provider "fabric" {\n'
        '  mock_resource "fabric_semantic_model" {\n'
        '    defaults = { id = "44444444-4444-4444-8444-444444444444" }\n'
        "  }\n"
        "}\n"
        'run "original" {\n'
        "  command = apply\n"
        "  variables {\n"
        f'    workspace_id = "{workspace}"\n'
        f'    lakehouse_id = "{lakehouse}"\n'
        "  }\n"
        "}\n"
        'run "changed_source" {\n'
        "  command = plan\n"
        "  variables {\n"
        f'    workspace_id = "{workspace}"\n'
        f'    lakehouse_id = "{replacement}"\n'
        "  }\n"
        "  assert {\n"
        '    condition = fabric_semantic_model.aiops[0].definition["definition/expressions.tmdl"].tokens.LakehouseId'
        f' == "{lakehouse}"\n'
        '    error_message = "The adopted model must ignore changed definition tokens."\n'
        "  }\n"
        "}\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_", "AZURE_", "ARM_", "FABRIC_"))
    }
    environment.update(
        HOME=str(tmp_path),
        PATH="/usr/bin:/bin",
        TF_IN_AUTOMATION="1",
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        ALL_PROXY="http://127.0.0.1:9",
        NO_PROXY="127.0.0.1,localhost",
    )
    for command in (
        [terraform, "init", "-backend=false", f"-plugin-dir={provider_cache}", "-input=false", "-no-color"],
        [terraform, "test", "-no-color"],
    ):
        result = subprocess.run(
            command, cwd=tmp_path, env=environment, capture_output=True,
            text=True, check=False, timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(scope="module")
def validate_fabric_principals(tmp_path_factory):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to validate Fabric principal inputs")
    module = tmp_path_factory.mktemp("terraform-fabric-principals")
    variables = (ROOT / "infra/terraform/variables.tf").read_text()
    declarations = ['variable "enable_fabric" { type = bool }']
    for name in (
        "fabric_workspace_owner_object_id",
        "fabric_workspace_provisioning_group_object_id",
    ):
        prefix = f'variable "{name}" {{'
        declarations.append(prefix + variables.split(prefix, 1)[1].split("\n}\n", 1)[0] + "\n}")
    (module / "variables.tf").write_text("\n".join(declarations))
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"
    initialized = subprocess.run(
        [terraform, "init", "-backend=false", "-input=false", "-no-color"],
        cwd=module, env=environment, capture_output=True, text=True, check=False,
    )
    assert initialized.returncode == 0, initialized.stderr

    def validate(enabled, owner, group):
        return subprocess.run(
            [
                terraform, "plan", "-input=false", "-no-color",
                f"-var=enable_fabric={str(enabled).lower()}",
                f"-var=fabric_workspace_owner_object_id={owner}",
                f"-var=fabric_workspace_provisioning_group_object_id={group}",
            ],
            cwd=module, env=environment, capture_output=True, text=True, check=False,
        )

    return validate


@pytest.mark.parametrize(
    ("enabled", "owner", "group", "valid"),
    [
        (False, "", "", True),
        (True, "11111111-1111-1111-1111-111111111111",
         "22222222-2222-2222-2222-222222222222", True),
        (True, "", "22222222-2222-2222-2222-222222222222", False),
        (True, "11111111-1111-1111-1111-111111111111", "", False),
        (True, "00000000-0000-0000-0000-000000000000",
         "22222222-2222-2222-2222-222222222222", False),
        (True, "11111111-1111-1111-1111-111111111111", "invalid", False),
    ],
)
def test_fabric_principals_are_explicit_for_each_enabled_deployment(
    validate_fabric_principals, enabled, owner, group, valid
):
    result = validate_fabric_principals(enabled, owner, group)
    assert (result.returncode == 0) is valid, result.stderr


@pytest.fixture(scope="module")
def evaluate_bindings(tmp_path_factory):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate deployment bindings")
    root = tmp_path_factory.mktemp("terraform-bindings")
    module = root / "infra" / "terraform"
    module.mkdir(parents=True)
    (root / "fabric.config.deploy.yaml").write_text(
        (ROOT / "fabric.config.deploy.yaml").read_text()
    )
    bindings = (ROOT / "infra/terraform/deployment_bindings.tf").read_text()
    for resource, variable in RESOURCE_VALUES.items():
        assert resource in bindings
        bindings = bindings.replace(resource, f"var.{variable}")
    (module / "deployment_bindings.tf").write_text(bindings)
    declarations = "\n".join(
        f'variable "{name}" {{\n  default = {json.dumps(value)}\n'
        + ("  sensitive = true\n" if name in {
            "entra_grants_json", "nvd_api_key", "refresh_trigger_secret"
        } else "")
        + "}"
        for name, value in DEFAULTS.items()
    )
    (module / "test_inputs.tf").write_text(
        declarations
        + """
variable "api_live_environment" {
  type = list(object({
    name = string
    value = optional(string)
    secret_name = optional(string)
  }))
  default = []
  sensitive = true
}
variable "foundry_specialist_activation_target" {
  type = string
  default = "preserve"
}
locals {
  api_live_environment_names = nonsensitive([for item in var.api_live_environment : item.name])
  fabric_workspace_name = "TestWorkspace"
  web_base_url = "https://web.example.test"
  ontology_connection_home = "/connections"
  ontology_command_home = "/commands"
  ontology_state_home = "/state"
  ontology_publication_home = "/publication"
  ontology_validation_connection_home = "/validation/connections"
  ontology_fixture_home = "/validation/fixtures"
  foundry_project_endpoint = "https://foundry.example.test"
  foundry_azure_mcp_server_url = "https://gateway.example.test/azure-mcp"
  apim_audience = "api://gateway"
  foundry_coordinator_activation = {name = "coordinator", version = var.test_coordinator_version}
  foundry_specialist_activation = var.test_specialist_activation
  foundry_specialist_activation_source = "legacy_unversioned"
  foundry_version_pinning_required = false
  specialist_manifest_digest = "sha256-manifest"
  ontology_effective_entra_grants_json = var.entra_grants_json
  copilot_canary_percentage = (
    var.copilot_rollout_mode == "canary" ? var.copilot_canary_percentage :
    var.copilot_rollout_mode == "default" ? 100 : 0
  )
  copilot_rollback_mode = "compatibility"
}
"""
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"

    def evaluate(**inputs):
        variables = module / "test.auto.tfvars.json"
        variables.write_text(json.dumps(inputs))
        expression = """nonsensitive(jsonencode({
          api = local.api_fabric_config == "" ? null : jsondecode(local.api_fabric_config),
          publisher = local.publisher_fabric_config == "" ? null : jsondecode(local.publisher_fabric_config),
          fabric_iq_supported = local.api_fabric_iq_supported,
          data_agent_obo_supported = local.api_data_agent_obo_supported,
          data_agent_obo_distinct_deployer = local.api_data_agent_obo_distinct_deployer,
          data_agent_obo_attachment_supported = local.api_data_agent_obo_attachment_supported,
          data_agent_delegation_check_supported = local.api_data_agent_delegation_check_supported,
          data_agent_obo_dedicated_requested = local.api_data_agent_obo_dedicated_requested,
          data_agent_obo_application_id = local.api_data_agent_obo_application_id,
          api_identity_ids = local.api_user_assigned_identity_ids,
          bindings = local.api_deployment_binding_values,
          missing = local.api_missing_deployment_binding_names,
          bindings_match = local.api_snapshot_bindings_match,
          setup_matches = local.api_snapshot_setup_matches,
          specialists_match = local.api_snapshot_specialists_match,
          fabric_matches = local.api_snapshot_fabric_matches,
          capabilities_match = local.api_snapshot_capabilities_match,
          bootstrap = local.api_bootstrap_environment,
          bootstrap_names = local.api_bootstrap_environment_names,
          secret_references = local.api_bootstrap_secret_references,
          secret_mapping_matches = local.api_bootstrap_secret_mapping_matches,
          snapshot = var.api_live_environment
        }))\n"""
        result = subprocess.run(
            [terraform, "console", "-no-color"],
            cwd=module,
            env=environment,
            input=" ".join(expression.splitlines()) + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(json.loads(result.stdout.strip()))

    return evaluate


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {
            "tenant_id": "tenant-two",
            "subscription_id": "subscription-two",
            "workspace_id": "workspace-two",
            "lakehouse_id": "lakehouse-two",
            "api_identity": "api-two",
            "publisher_identity": "publisher-two",
            "sql_server": "sql-two.example.test",
            "sql_database": "database-two",
            "capacity_name": "capacity-two",
            "resource_group": "resource-group-two",
        },
    ],
)
def test_fresh_bindings_come_from_each_deployment(evaluate_bindings, changes):
    values = {**DEFAULTS, **changes}
    result = evaluate_bindings(**changes)
    api = result["api"]["fabric"]
    publisher = result["publisher"]["fabric"]
    root = (
        f"abfss://{values['workspace_id']}@onelake.dfs.fabric.microsoft.com/"
        f"{values['lakehouse_id']}/Files/aiops"
    )
    assert api["auth"] == {
        "mode": "managed_identity",
        "tenant_id": values["tenant_id"],
        "managed_identity_client_id": values["api_identity"],
    }
    assert publisher["auth"]["managed_identity_client_id"] == values["publisher_identity"]
    assert api["workspace_id"] == values["workspace_id"]
    assert api["lakehouse_id"] == values["lakehouse_id"]
    assert api["source_data_root"] == root
    assert publisher["source_data_root"] == f"{root}/inventory-source"
    assert api["capacity"] == {
        "subscription_id": values["subscription_id"],
        "resource_group": values["resource_group"],
        "capacity_name": values["capacity_name"],
    }
    assert api["sql_endpoint"]["server"] == values["sql_server"]
    assert api["sql_endpoint"]["database"] == values["sql_database"]
    assert result["bindings"]["AIOPS_DEPLOYMENT_TENANT_ID"] == values["tenant_id"]
    assert result["bindings"]["AIOPS_DEPLOYMENT_SUBSCRIPTION_ID"] == values["subscription_id"]
    assert result["bindings"]["AIOPS_HOME"] == root
    assert result["bindings"]["FABRIC_GOLD_GROUNDING_AGENT_ID"] == values["data_agent_id"]
    assert (
        result["bindings"]["FABRIC_GOLD_GROUNDING_TOOL_NAME"]
        == "DataAgent_AI_Ops_Data_Agent"
    )
    assert result["bindings"]["AIOPS_ONTOLOGY_COMMAND_HOME"] == "/commands"
    assert result["bindings"]["AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME"] == "/validation/fixtures"
    assert result["bootstrap"]["AIOPS_EXPOSURE_ROLLOUT_AUTHORIZED"] == "false"
    assert result["bootstrap"]["AIOPS_EXPOSURE_WRITE_STAGE"] == "off"
    assert result["bootstrap"]["AIOPS_EXPOSURE_READ_STAGE"] == "off"
    assert result["bootstrap"]["AIOPS_ARG_CONFIG"] == "/app/config.yaml"
    assert result["bootstrap"]["FOUNDRY_NETWORK_AGENT_NAME"] == "network-agent"
    assert result["bootstrap"]["AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED"] == "false"
    assert result["bootstrap"]["AIOPS_SPECIALIST_MANIFEST_DIGEST"] == "sha256-manifest"
    assert result["bootstrap"]["AIOPS_COPILOT_ROLLOUT_MODE"] == "compatibility"
    assert "FOUNDRY_NETWORK_AGENT_VERSION" not in result["bootstrap"]
    assert "FOUNDRY_AGENT_VERSION" not in result["bootstrap"]
    assert result["bootstrap_names"]
    assert set(result["bootstrap_names"]).isdisjoint(result["missing"])
    assert all(result[key] for key in (
        "bindings_match", "fabric_matches", "capabilities_match", "setup_matches",
        "specialists_match", "secret_mapping_matches",
    ))


def test_inventory_job_binding_uses_selected_setup_and_dedicated_identity(evaluate_bindings):
    disabled = evaluate_bindings()
    assert "AIOPS_INVENTORY_PUBLICATION_JOB_ID" not in disabled["bindings"]
    assert "inventory-trigger-resource" not in disabled["api_identity_ids"]

    enabled = evaluate_bindings(
        inventory_publication_job_name="inventory-publisher",
        subscription_id="subscription-two",
        resource_group="resource-group-two",
    )
    assert enabled["bindings"]["AIOPS_INVENTORY_PUBLICATION_JOB_ID"] == (
        "/subscriptions/subscription-two/resourceGroups/resource-group-two/"
        "providers/Microsoft.App/jobs/inventory-publisher"
    )
    assert enabled["bindings"]["AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID"] == (
        "inventory-trigger-client"
    )
    assert "inventory-trigger-resource" in enabled["api_identity_ids"]


def test_fresh_bootstrap_preserves_pinned_versions_and_secret_references(evaluate_bindings):
    specialists = {
        "network": {"name": "network-agent", "version": "provider-7", "source": "validated"},
        "vulnerability": {
            "name": "vulnerability-agent", "version": "provider-9", "source": "validated",
        },
    }
    result = evaluate_bindings(
        test_specialist_activation=specialists,
        test_coordinator_version="provider-4",
        nvd_api_key="synthetic-key",
        refresh_trigger_secret="synthetic-trigger",
        exposure_cursor_active_kid="active-kid",
        exposure_cursor_previous_kid="previous-kid",
        akv_bootstrap_secrets_json=json.dumps({"nvd": "NVD_API_KEY"}),
    )
    bootstrap = result["bootstrap"]
    assert bootstrap["FOUNDRY_NETWORK_AGENT_VERSION"] == "provider-7"
    assert bootstrap["FOUNDRY_VULNERABILITY_AGENT_VERSION"] == "provider-9"
    assert bootstrap["FOUNDRY_AGENT_VERSION"] == "provider-4"
    assert result["secret_references"] == {
        "NVD_API_KEY": "nvd-api-key",
        "AIOPS_REFRESH_TRIGGER_SECRET": "refresh-trigger-secret",
        "EXPOSURE_CURSOR_ACTIVE_KEY": "cursor-active",
        "EXPOSURE_CURSOR_PREVIOUS_KEY": "cursor-previous",
    }
    assert bootstrap["AIOPS_AKV_BOOTSTRAP_ENABLED"] == "true"
    assert result["secret_mapping_matches"]
    assert not evaluate_bindings(
        akv_bootstrap_secrets_json=json.dumps({"missing": "MISSING_SECRET"})
    )["secret_mapping_matches"]
    assert evaluate_bindings(akv_bootstrap_secrets_json=" { } ")["bootstrap"][
        "AIOPS_AKV_BOOTSTRAP_ENABLED"
    ] == "false"


def test_snapshot_setup_and_specialists_must_match_deployment(evaluate_bindings):
    fresh = evaluate_bindings(foundry_specialist_activation_target="legacy")
    snapshot = [
        {"name": name, "value": value}
        for name, value in {**fresh["bootstrap"], **fresh["bindings"]}.items()
    ]
    result = evaluate_bindings(api_live_environment=snapshot)
    assert result["setup_matches"] and result["specialists_match"]
    for name in (
        "AIOPS_API_AUTH",
        "AIOPS_ENTRA_AUDIENCE", "AIOPS_API_GATEWAY_GRANTS",
        "AIOPS_AGENT_ORCHESTRATION_MODE", "FOUNDRY_PROJECT_ENDPOINT",
        "AIOPS_API_CORS_ORIGINS", "AIOPS_COPILOT_ROLLOUT_MODE",
    ):
        changed = [
            {**entry, "value": "other-deployment"} if entry["name"] == name else entry
            for entry in snapshot
        ]
        assert not evaluate_bindings(
            api_live_environment=changed,
            foundry_specialist_activation_target="legacy",
        )["setup_matches"]
    for name in (
        "FOUNDRY_NETWORK_AGENT_NAME", "AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED",
        "AIOPS_SPECIALIST_MANIFEST_DIGEST",
    ):
        changed = [
            {**entry, "value": "other-activation"} if entry["name"] == name else entry
            for entry in snapshot
        ]
        assert not evaluate_bindings(
            api_live_environment=changed,
            foundry_specialist_activation_target="legacy",
        )["specialists_match"]
    changed = snapshot + [{"name": "FOUNDRY_NETWORK_AGENT_VERSION", "value": "stale"}]
    assert not evaluate_bindings(
        api_live_environment=changed,
        foundry_specialist_activation_target="legacy",
    )["specialists_match"]


def test_preserve_specialist_target_accepts_live_snapshot_without_drift(evaluate_bindings):
    fresh = evaluate_bindings(foundry_specialist_activation_target="legacy")
    snapshot = [
        {"name": name, "value": value}
        for name, value in {**fresh["bootstrap"], **fresh["bindings"]}.items()
    ]
    changed = [
        {**entry, "value": "live-validated-promotion"}
        if entry["name"] == "AIOPS_SPECIALIST_ACTIVATION_SOURCE"
        else entry
        for entry in snapshot
    ]

    result = evaluate_bindings(api_live_environment=changed)

    assert result["specialists_match"]
    assert {
        entry["name"]: entry["value"] for entry in result["snapshot"]
    } == {entry["name"]: entry["value"] for entry in changed}


def test_rollout_snapshot_tracks_mode_canary_and_rollback(evaluate_bindings):
    fresh = evaluate_bindings()
    snapshot = [
        {"name": name, "value": value}
        for name, value in {**fresh["bootstrap"], **fresh["bindings"]}.items()
    ]
    rollout_names = {
        "AIOPS_COPILOT_ROLLOUT_MODE",
        "AIOPS_COPILOT_CANARY_PERCENTAGE",
        "AIOPS_COPILOT_ROLLBACK_MODE",
    }
    without_rollout = [entry for entry in snapshot if entry["name"] not in rollout_names]
    assert evaluate_bindings(api_live_environment=without_rollout)["setup_matches"]
    for mode in ("shadow", "canary", "default"):
        assert not evaluate_bindings(
            api_live_environment=snapshot, copilot_rollout_mode=mode
        )["setup_matches"]
        selected = evaluate_bindings(copilot_rollout_mode=mode)
        selected_snapshot = [
            {"name": name, "value": value}
            for name, value in {**selected["bootstrap"], **selected["bindings"]}.items()
        ]
        assert evaluate_bindings(
            api_live_environment=selected_snapshot, copilot_rollout_mode=mode
        )["setup_matches"]
    canary = evaluate_bindings(copilot_rollout_mode="canary")
    canary_snapshot = [
        {"name": name, "value": value}
        for name, value in {**canary["bootstrap"], **canary["bindings"]}.items()
    ]
    assert not evaluate_bindings(
        api_live_environment=canary_snapshot,
        copilot_rollout_mode="canary",
        copilot_canary_percentage=25,
    )["setup_matches"]
    for name in rollout_names:
        changed = [
            {**entry, "value": "unexpected"} if entry["name"] == name else entry
            for entry in snapshot
        ]
        assert not evaluate_bindings(api_live_environment=changed)["setup_matches"]


def test_existing_snapshot_is_preserved_including_secret_references(evaluate_bindings):
    fresh = evaluate_bindings()
    snapshot = [
        {"name": "CUSTOM_VALUE", "value": "keep"},
        {"name": "EXPOSURE_CURSOR_ACTIVE_KEY", "secret_name": "cursor-active"},
        {"name": "AZURE_CLIENT_ID", "value": DEFAULTS["api_identity"]},
        {"name": "AIOPS_FABRIC_CONFIG_JSON", "value": json.dumps(fresh["api"])},
    ]
    result = evaluate_bindings(api_live_environment=snapshot)
    assert result["bindings_match"] and result["fabric_matches"]
    assert result["snapshot"] == [
        {"name": "CUSTOM_VALUE", "value": "keep", "secret_name": None},
        {"name": "EXPOSURE_CURSOR_ACTIVE_KEY", "value": None, "secret_name": "cursor-active"},
        {"name": "AZURE_CLIENT_ID", "value": DEFAULTS["api_identity"], "secret_name": None},
        {"name": "AIOPS_FABRIC_CONFIG_JSON", "value": json.dumps(fresh["api"]), "secret_name": None},
    ]
    assert "AZURE_CLIENT_ID" not in result["missing"]
    assert "AIOPS_FABRIC_CONFIG_JSON" not in result["missing"]
    assert {
        "AIOPS_FABRIC_CONFIG", "AIOPS_ENABLE_FABRIC",
        "AIOPS_ENABLE_FABRIC_IQ", "AIOPS_API_CORS_ORIGINS",
        "FOUNDRY_PROJECT_ENDPOINT",
    }.issubset(result["missing"])
    assert not result["bootstrap_names"]


def test_fabric_disabled_overrides_the_image_config_path(evaluate_bindings, monkeypatch):
    from api import runtime

    result = evaluate_bindings(enable_fabric=False)
    assert result["api"] is None and result["publisher"] is None
    assert result["bindings"]["AIOPS_HOME"] == "/tmp/aiops"
    assert result["bindings"]["AIOPS_FABRIC_CONFIG"] == ""
    assert result["bindings"]["AIOPS_ENABLE_FABRIC"] == "false"
    for name in (
        "AIOPS_FABRIC_CONFIG", "AIOPS_ENABLE_FABRIC", "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID", "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ):
        monkeypatch.setenv(name, result["bindings"].get(name, ""))
    assert not runtime._fabric_is_configured()
    assert runtime._fabric_runtime_from_environment() is None
    assert "AIOPS_FABRIC_CONFIG_JSON" not in result["bindings"]
    assert "FABRIC_WORKSPACE_ID" not in result["bindings"]


@pytest.mark.parametrize(
    ("fabric", "fabric_iq", "expected"),
    [(False, False, True), (False, True, False), (True, True, True)],
)
def test_fabric_iq_requires_the_deployment_fabric_target(
    evaluate_bindings, fabric, fabric_iq, expected
):
    assert evaluate_bindings(
        enable_fabric=fabric, enable_fabric_iq=fabric_iq
    )["fabric_iq_supported"] is expected
    assert "condition     = local.api_fabric_iq_supported" in (
        ROOT / "infra/terraform/container_apps.tf"
    ).read_text()


def test_data_agent_obo_identity_is_opt_in_and_requires_fabric(evaluate_bindings):
    disabled = evaluate_bindings()
    assert disabled["data_agent_obo_supported"]
    assert disabled["api_identity_ids"] == [DEFAULTS["api_identity_resource"]]
    assert "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID" not in disabled["bindings"]
    assert "AIOPS_ENTRA_REQUIRED_USER_SCOPE" not in disabled["bindings"]
    assert not evaluate_bindings(
        enable_fabric=False, enable_fabric_data_agent_obo_identity=True
    )["data_agent_obo_supported"]

    provisioned = evaluate_bindings(
        enable_fabric_data_agent_obo_identity=True,
        obo_identity="setup-derived-obo",
        obo_identity_resource="setup-derived-obo-resource",
    )
    assert provisioned["data_agent_obo_supported"]
    assert provisioned["data_agent_obo_attachment_supported"]
    assert provisioned["api_identity_ids"] == [DEFAULTS["api_identity_resource"]]
    assert "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID" not in provisioned["bindings"]
    assert "AIOPS_ENTRA_REQUIRED_USER_SCOPE" not in provisioned["bindings"]

    enabled = evaluate_bindings(
        enable_fabric_data_agent_obo_identity=True,
        enable_fabric_data_agent_obo_identity_attachment=True,
        obo_identity="setup-derived-obo",
        obo_identity_resource="setup-derived-obo-resource",
    )
    assert enabled["data_agent_obo_supported"]
    assert enabled["api_identity_ids"] == [
        DEFAULTS["api_identity_resource"], "setup-derived-obo-resource"
    ]
    assert enabled["bindings"]["AZURE_CLIENT_ID"] == DEFAULTS["api_identity"]
    assert enabled["bindings"]["AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID"] == (
        "setup-derived-obo"
    )
    assert enabled["bindings"]["AIOPS_ENTRA_REQUIRED_USER_SCOPE"] == DEFAULTS[
        "entra_api_user_scope"
    ]
    assert "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID" in enabled["missing"]
    assert "AIOPS_ENTRA_REQUIRED_USER_SCOPE" in enabled["missing"]
    assert "AIOPS_ENABLE_DATA_AGENT_GROUNDING" not in enabled["bindings"]

    source = (ROOT / "infra/terraform/container_apps.tf").read_text()
    api, other_apps = source.split('resource "azurerm_container_app" "web"', 1)
    assert "condition     = local.api_data_agent_obo_supported" in api
    assert "condition     = local.api_data_agent_obo_distinct_deployer" in api
    assert "condition     = local.api_data_agent_obo_attachment_supported" in api
    assert "identity_ids = local.api_user_assigned_identity_ids" in api
    assert "local.api_user_assigned_identity_ids" not in other_apps
    assert "condition     = local.api_data_agent_obo_distinct_deployer" in (
        ROOT / "infra/terraform/data_agent_obo_identity.tf"
    ).read_text()


def test_data_agent_obo_attachment_requires_provisioned_identity(evaluate_bindings):
    result = evaluate_bindings(
        enable_fabric_data_agent_obo_identity=False,
        enable_fabric_data_agent_obo_identity_attachment=True,
    )
    assert not result["data_agent_obo_attachment_supported"]
    assert result["api_identity_ids"] == [DEFAULTS["api_identity_resource"]]
    assert "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID" not in result["bindings"]


def test_azure_mcp_mediation_binds_dedicated_api_identity(evaluate_bindings):
    result = evaluate_bindings(
        enable_apim=True,
        enable_azure_mcp_request_mediation=True,
    )

    assert result["api_identity_ids"] == [
        DEFAULTS["api_identity_resource"],
        DEFAULTS["azure_mcp_api_identity_resource"],
    ]
    assert result["bindings"]["AIOPS_AZURE_MCP_API_CLIENT_ID"] == (
        DEFAULTS["azure_mcp_api_identity"]
    )
    assert result["bindings"]["AIOPS_AZURE_MCP_URL"] == (
        "https://gateway.example.test/azure-mcp"
    )
    assert result["bindings"]["AIOPS_AZURE_MCP_AUDIENCE"] == "api://gateway"


def test_data_agent_obo_attachment_precondition_rejects_an_invalid_plan(tmp_path):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate the attachment precondition")
    bindings = (ROOT / "infra/terraform/deployment_bindings.tf").read_text()
    start = bindings.index("  api_data_agent_obo_attachment_supported = (")
    end = bindings.index("  api_data_agent_obo_identity_attached = (", start)
    container = (ROOT / "infra/terraform/container_apps.tf").read_text()
    start_condition = container.index(
        "    precondition {\n"
        "      condition     = local.api_data_agent_obo_attachment_supported"
    )
    end_condition = container.index("\n    }", start_condition) + len("\n    }")
    (tmp_path / "main.tf").write_text(
        'variable "enable_fabric_data_agent_obo_identity" {\n type = bool\n default = false\n}\n'
        'variable "enable_fabric_data_agent_obo_identity_attachment" {\n type = bool\n default = false\n}\n'
        "locals {\n" + bindings[start:end] + "}\n"
        'resource "terraform_data" "api" {\n lifecycle {\n'
        + container[start_condition:end_condition]
        + "\n }\n}\n"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/attachment.tftest.hcl").write_text(
        'run "unprovisioned" {\n'
        " command = plan\n variables {\n"
        "  enable_fabric_data_agent_obo_identity_attachment = true\n"
        " }\n expect_failures = [terraform_data.api]\n}\n"
        'run "provisioned_only" {\n'
        " command = plan\n variables {\n"
        "  enable_fabric_data_agent_obo_identity = true\n"
        " }\n}\n"
        'run "attached" {\n'
        " command = plan\n variables {\n"
        "  enable_fabric_data_agent_obo_identity = true\n"
        "  enable_fabric_data_agent_obo_identity_attachment = true\n"
        " }\n}\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_", "AZURE_", "ARM_", "FABRIC_"))
    }
    environment.update(HOME=str(tmp_path), TF_IN_AUTOMATION="1")
    for command in (
        [terraform, "init", "-backend=false", "-input=false", "-no-color"],
        [terraform, "test", "-no-color"],
    ):
        result = subprocess.run(
            command, cwd=tmp_path, env=environment, capture_output=True,
            text=True, check=False, timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("enabled", "audience", "deployer", "expected"),
    [
        (False, "api://deploy-one", "DEPLOY-ONE", True),
        (True, "api://deploy-one", "DEPLOY-ONE", False),
        (True, "DEPLOY-ONE", "deploy-one", False),
        (True, "API://Deploy-One", " deploy-one ", False),
        (True, "api://another-app", "deploy-one", True),
        (True, "api://", "deploy-one", False),
        (True, "api://another-app", "", False),
    ],
)
def test_data_agent_obo_application_cannot_be_the_deployer(
    evaluate_bindings, enabled, audience, deployer, expected
):
    result = evaluate_bindings(
        enable_fabric_data_agent_obo_identity=enabled,
        entra_api_audience=audience,
        client_id=deployer,
    )
    assert result["data_agent_obo_distinct_deployer"] is expected


def test_data_agent_obo_identity_resource_rejects_deployer_audience(tmp_path):
    terraform = shutil.which("terraform")
    provider_cache = ROOT / "infra/terraform/.terraform/providers"
    if not terraform or not list(provider_cache.rglob("terraform-provider-azurerm_*")):
        pytest.skip("Terraform and an initialized Azure provider are required")
    bindings = (ROOT / "infra/terraform/deployment_bindings.tf").read_text()
    start = bindings.index("  api_user_scope_audiences =")
    end = bindings.index("  api_user_assigned_identity_ids =", start)
    identity = (ROOT / "infra/terraform/data_agent_obo_identity.tf").read_text()
    identity = (
        identity.replace("azurerm_resource_group.main.name", '"test-rg"')
        .replace("azurerm_resource_group.main.location", '"australiaeast"')
    )
    (tmp_path / "main.tf").write_text(
        'terraform {\n required_providers {\n azurerm = { '
        'source = "hashicorp/azurerm", version = "~> 5.1" }\n }\n}\n'
        'variable "enable_fabric_data_agent_obo_identity" { type = bool }\n'
        'variable "enable_fabric_data_agent_obo_identity_attachment" {\n type = bool\n default = false\n}\n'
        'variable "enable_fabric_data_agent_delegation_check" {\n type = bool\n default = false\n}\n'
        'variable "enable_fabric" {\n type = bool\n default = true\n}\n'
        'variable "entra_api_audience" { type = string }\n'
        'variable "entra_api_user_scope" {\n type = string\n default = ""\n}\n'
        'variable "entra_data_agent_obo_audience" {\n type = string\n default = ""\n}\n'
        'variable "entra_data_agent_obo_user_scope" {\n type = string\n default = ""\n}\n'
        'variable "entra_web_client_id" {\n type = string\n default = "44444444-4444-4444-8444-444444444444"\n}\n'
        'variable "client_id" { type = string }\n'
        'locals {\n  base = "test"\n  tags = {}\n'
        + bindings[start:end] + "}\n" + identity
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/obo.tftest.hcl").write_text(
        'mock_provider "azurerm" {}\n'
        'run "same_app_is_blocked" {\n'
        "  command = plan\n"
        "  variables {\n"
        "    enable_fabric_data_agent_obo_identity = true\n"
        '    entra_api_audience = "api://deployer-one"\n'
        '    entra_api_user_scope = "api://deployer-one/access_as_user"\n'
        '    client_id = "DEPLOYER-ONE"\n'
        "  }\n"
        "  expect_failures = [azurerm_user_assigned_identity.data_agent_obo]\n"
        "}\n"
        'run "separate_app_is_allowed" {\n'
        "  command = plan\n"
        "  variables {\n"
        "    enable_fabric_data_agent_obo_identity = true\n"
        '    entra_api_audience = "api://different-app"\n'
        '    entra_api_user_scope = "api://different-app/access_as_user"\n'
        '    client_id = "deployer-one"\n'
        "  }\n"
        "}\n"
        'run "dedicated_app_is_allowed_when_primary_is_deployer" {\n'
        "  command = plan\n"
        "  variables {\n"
        "    enable_fabric_data_agent_obo_identity = true\n"
        '    entra_api_audience = "api://11111111-1111-4111-8111-111111111111"\n'
        '    entra_api_user_scope = "api://11111111-1111-4111-8111-111111111111/access_as_user"\n'
        '    client_id = "11111111-1111-4111-8111-111111111111"\n'
        '    entra_data_agent_obo_audience = "api://22222222-2222-4222-8222-222222222222"\n'
        '    entra_data_agent_obo_user_scope = "api://22222222-2222-4222-8222-222222222222/delegate"\n'
        "  }\n"
        "}\n"
        'run "dedicated_deployer_is_blocked" {\n'
        "  command = plan\n"
        "  variables {\n"
        "    enable_fabric_data_agent_obo_identity = true\n"
        '    entra_api_audience = "api://11111111-1111-4111-8111-111111111111"\n'
        '    entra_api_user_scope = "api://11111111-1111-4111-8111-111111111111/access_as_user"\n'
        '    client_id = "22222222-2222-4222-8222-222222222222"\n'
        '    entra_data_agent_obo_audience = "api://22222222-2222-4222-8222-222222222222"\n'
        '    entra_data_agent_obo_user_scope = "api://22222222-2222-4222-8222-222222222222/delegate"\n'
        "  }\n"
        "  expect_failures = [azurerm_user_assigned_identity.data_agent_obo]\n"
        "}\n"
        'run "partial_dedicated_configuration_is_blocked" {\n'
        "  command = plan\n"
        "  variables {\n"
        "    enable_fabric_data_agent_obo_identity = true\n"
        '    entra_api_audience = "api://11111111-1111-4111-8111-111111111111"\n'
        '    entra_api_user_scope = "api://11111111-1111-4111-8111-111111111111/access_as_user"\n'
        '    client_id = "33333333-3333-4333-8333-333333333333"\n'
        '    entra_data_agent_obo_audience = "api://22222222-2222-4222-8222-222222222222"\n'
        "  }\n"
        "  expect_failures = [azurerm_user_assigned_identity.data_agent_obo]\n"
        "}\n"
        'run "disabled_is_unchanged" {\n'
        "  command = plan\n"
        "  variables {\n"
        "    enable_fabric_data_agent_obo_identity = false\n"
        '    entra_api_audience = "api://deployer-one"\n'
        '    client_id = "deployer-one"\n'
        "  }\n"
        "  assert {\n"
        "    condition = length(azurerm_user_assigned_identity.data_agent_obo) == 0\n"
        '    error_message = "The disabled identity must not be provisioned."\n'
        "  }\n"
        "}\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_", "AZURE_", "ARM_", "FABRIC_"))
    }
    environment.update(
        HOME=str(tmp_path),
        PATH="/usr/bin:/bin",
        TF_IN_AUTOMATION="1",
        HTTP_PROXY="http://127.0.0.1:9",
        HTTPS_PROXY="http://127.0.0.1:9",
        ALL_PROXY="http://127.0.0.1:9",
        NO_PROXY="127.0.0.1,localhost",
    )
    for command in (
        [terraform, "init", "-backend=false", f"-plugin-dir={provider_cache}", "-input=false", "-no-color"],
        [terraform, "test", "-no-color"],
    ):
        result = subprocess.run(
            command, cwd=tmp_path, env=environment, capture_output=True,
            text=True, check=False, timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr


PRIMARY_APP = "11111111-1111-4111-8111-111111111111"
DEDICATED_APP = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
WEB_APP = DEFAULTS["entra_web_client_id"]


def _dedicated_inputs(**overrides):
    return {
        "enable_fabric_data_agent_obo_identity": True,
        "enable_fabric_data_agent_obo_identity_attachment": True,
        "client_id": PRIMARY_APP,
        "entra_api_audience": f"api://{PRIMARY_APP}",
        "entra_api_user_scope": f"api://{PRIMARY_APP}/access_as_user",
        "entra_data_agent_obo_audience": f"api://{DEDICATED_APP}",
        "entra_data_agent_obo_user_scope": f"api://{DEDICATED_APP}/delegate",
        **overrides,
    }


def test_dedicated_audience_is_setup_bound_without_changing_primary(
    evaluate_bindings,
):
    result = evaluate_bindings(**_dedicated_inputs())
    assert result["data_agent_obo_supported"]
    assert result["data_agent_obo_distinct_deployer"]
    assert result["data_agent_obo_dedicated_requested"]
    assert result["data_agent_obo_application_id"] == DEDICATED_APP
    assert result["bindings"]["AIOPS_DATA_AGENT_OBO_AUDIENCE"] == f"api://{DEDICATED_APP}"
    assert result["bindings"]["AIOPS_DATA_AGENT_OBO_SCOPE"] == f"api://{DEDICATED_APP}/delegate"
    assert json.loads(result["bindings"]["AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS"]) == [WEB_APP]
    assert result["bindings"]["AIOPS_ENTRA_REQUIRED_USER_SCOPE"] == (
        f"api://{PRIMARY_APP}/access_as_user"
    )
    assert "AIOPS_ENABLE_DATA_AGENT_GROUNDING" not in result["bindings"]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", "obo-one"),
        ("AIOPS_DATA_AGENT_OBO_AUDIENCE", f"api://{DEDICATED_APP}"),
        ("AIOPS_DATA_AGENT_OBO_SCOPE", f"api://{DEDICATED_APP}/delegate"),
        ("AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS", json.dumps([WEB_APP])),
    ],
)
def test_provisioned_but_unattached_identity_rejects_stale_runtime_bindings(
    evaluate_bindings, name, value
):
    result = evaluate_bindings(
        **_dedicated_inputs(
            enable_fabric_data_agent_obo_identity_attachment=False,
            api_live_environment=[{"name": name, "value": value}],
        )
    )
    assert not result["bindings_match"]
    assert result["api_identity_ids"] == [DEFAULTS["api_identity_resource"]]


def test_data_agent_delegation_check_is_opt_in_and_requires_dedicated_obo(
    evaluate_bindings,
):
    disabled = evaluate_bindings()
    assert disabled["data_agent_delegation_check_supported"]
    assert "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK" not in disabled["bindings"]
    assert not evaluate_bindings(
        enable_fabric_data_agent_delegation_check=True,
    )["data_agent_delegation_check_supported"]
    assert not evaluate_bindings(
        enable_fabric_data_agent_obo_identity=True,
        enable_fabric_data_agent_delegation_check=True,
    )["data_agent_delegation_check_supported"]
    assert not evaluate_bindings(
        **_dedicated_inputs(
            enable_fabric_data_agent_obo_identity_attachment=False,
            enable_fabric_data_agent_delegation_check=True,
        )
    )["data_agent_delegation_check_supported"]

    enabled = evaluate_bindings(
        **_dedicated_inputs(
            client_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            enable_fabric_data_agent_delegation_check=True,
        )
    )
    assert enabled["data_agent_delegation_check_supported"]
    assert enabled["bindings"]["AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK"] == "true"
    assert "AIOPS_ENABLE_DATA_AGENT_GROUNDING" not in enabled["bindings"]
    assert "condition     = local.api_data_agent_delegation_check_supported" in (
        ROOT / "infra/terraform/container_apps.tf"
    ).read_text()


@pytest.mark.parametrize(
    ("enabled", "snapshot", "expected"),
    [
        (False, "", True),
        (False, "false", True),
        (False, "true", False),
        (False, "1", False),
        (False, "invalid", False),
        (True, "true", True),
        (True, "false", False),
        (True, "", False),
    ],
)
def test_data_agent_delegation_check_snapshot_cannot_enable_stale_configuration(
    evaluate_bindings, enabled, snapshot, expected
):
    result = evaluate_bindings(
        **_dedicated_inputs(
            client_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            enable_fabric_data_agent_delegation_check=enabled,
            api_live_environment=[
                {"name": "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK", "value": snapshot}
            ],
        )
    )
    assert result["bindings_match"] is expected


@pytest.mark.parametrize("enabled", [False, True])
def test_data_agent_delegation_check_snapshot_rejects_secret_backed_flags(
    evaluate_bindings, enabled
):
    result = evaluate_bindings(
        **_dedicated_inputs(
            client_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            enable_fabric_data_agent_delegation_check=enabled,
            api_live_environment=[
                {"name": "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK", "secret_name": "flag"}
            ],
        )
    )
    assert not result["bindings_match"]


def test_terraform_bindings_drive_only_the_signed_dedicated_obo_exchange(
    evaluate_bindings, monkeypatch, tmp_path
):
    import asyncio
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi.testclient import TestClient
    from test_fabric_iq_dedicated_audience import (
        API,
        CLIENT,
        DEDICATED_API,
        DEDICATED_SCOPE,
        IDENTITY,
        SHARED_IDENTITY,
        TENANT,
        _authenticator,
        _request,
    )

    from api.app import create_app
    from api.dependencies import ApiContext
    from api.fabric_iq_auth import (
        FABRIC_TOKEN_SCOPE,
        FEDERATED_ASSERTION_SCOPE,
        FabricDelegationUnavailable,
        create_dedicated_fabric_user_delegation,
        create_fabric_user_delegation,
    )
    from api.rbac import Authorizer
    from api.telemetry import ApiTelemetry
    from onboarding.service import SubscriptionOnboardingService

    result = evaluate_bindings(
        **_dedicated_inputs(
            tenant_id=TENANT,
            enable_fabric_data_agent_delegation_check=True,
            client_id=API,
            entra_api_audience=f"api://{API}",
            entra_api_user_scope=f"api://{API}/access_as_user",
            entra_data_agent_obo_audience=f"api://{DEDICATED_API}",
            entra_data_agent_obo_user_scope=f"api://{DEDICATED_API}/{DEDICATED_SCOPE}",
            entra_web_client_id=CLIENT,
            obo_identity=IDENTITY,
            api_identity=SHARED_IDENTITY,
        )
    )
    assert result["data_agent_obo_supported"]
    assert result["data_agent_obo_distinct_deployer"]
    assert result["data_agent_delegation_check_supported"]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    authenticators = (
        _authenticator(key, audience=API),
        _authenticator(key, audience=DEDICATED_API, scope=DEDICATED_SCOPE),
    )
    request = _request(key, authenticators)
    request["environment"] = result["bindings"]
    captured = {}

    class Identity:
        def __init__(self, *, client_id):
            assert client_id == IDENTITY

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, scope):
            assert scope == FEDERATED_ASSERTION_SCOPE
            return SimpleNamespace(token="synthetic-federated-assertion")

    class Obo:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get_token(self, scope):
            assert scope == FABRIC_TOKEN_SCOPE
            return SimpleNamespace(token="synthetic-delegated-fabric-token")

    monkeypatch.setattr("api.fabric_iq_auth.ManagedIdentityCredential", Identity)
    monkeypatch.setattr("api.fabric_iq_auth.OnBehalfOfCredential", Obo)
    with pytest.raises(FabricDelegationUnavailable, match="not configured"):
        create_fabric_user_delegation(
            headers=request["headers"],
            authenticator=request["authenticator"],
            principal=request["principal"],
            effective_scope=request["effective_scope"],
            environment=result["bindings"],
        )
    delegation = create_dedicated_fabric_user_delegation(**request)
    assert asyncio.run(delegation.get_fabric_token()) == "synthetic-delegated-fabric-token"
    assert captured["client_id"] == DEDICATED_API
    assert captured["user_assertion"] == request["dedicated_user_assertion"]

    for name in (
        "AZURE_CLIENT_ID",
        "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID",
        "AIOPS_DATA_AGENT_OBO_AUDIENCE",
        "AIOPS_DATA_AGENT_OBO_SCOPE",
        "AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS",
        "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK",
    ):
        monkeypatch.setenv(name, result["bindings"][name])
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "aiops"),
        authenticator=authenticators[0],
        authorizer=Authorizer(),
        telemetry=ApiTelemetry(),
    )
    response = TestClient(create_app(context), raise_server_exceptions=False).post(
        "/api/v1/fabric-data-agent/delegation-check",
        headers={
            **request["headers"],
            "X-AIops-Data-Agent-Authorization": (
                f"Bearer {request['dedicated_user_assertion']}"
            ),
        },
    )
    assert response.status_code == 204
    assert response.content == b""
    assert captured["client_id"] == DEDICATED_API
    assert captured["user_assertion"] == request["dedicated_user_assertion"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"entra_data_agent_obo_audience": ""},
        {"entra_data_agent_obo_user_scope": ""},
        {"entra_data_agent_obo_audience": " "},
        {"entra_data_agent_obo_audience": f"API://{DEDICATED_APP}"},
        {"entra_data_agent_obo_audience": f"api://{DEDICATED_APP.upper()}"},
        {"entra_data_agent_obo_audience": "api://not-a-guid"},
        {"entra_data_agent_obo_audience": "api://00000000-0000-0000-0000-000000000000"},
        {
            "entra_data_agent_obo_audience": f"api://{PRIMARY_APP}",
            "entra_data_agent_obo_user_scope": f"api://{PRIMARY_APP}/delegate",
        },
        {
            "entra_data_agent_obo_audience": f"api://{WEB_APP}",
            "entra_data_agent_obo_user_scope": f"api://{WEB_APP}/delegate",
        },
        {"entra_data_agent_obo_user_scope": f"api://{PRIMARY_APP}/delegate"},
        {"entra_data_agent_obo_user_scope": f"api://{DEDICATED_APP}/.default"},
        {"entra_data_agent_obo_user_scope": f"api://{DEDICATED_APP}/invalid scope"},
        {"entra_api_audience": "api://not-a-guid", "entra_api_user_scope": "api://not-a-guid/scope"},
        {"entra_web_client_id": "not-a-guid"},
        {"entra_web_client_id": "00000000-0000-0000-0000-000000000000"},
        {"client_id": DEDICATED_APP},
    ],
)
def test_invalid_or_privileged_dedicated_audience_is_blocked(
    evaluate_bindings, overrides
):
    result = evaluate_bindings(**_dedicated_inputs(**overrides))
    assert not (
        result["data_agent_obo_supported"] and result["data_agent_obo_distinct_deployer"]
    )


@pytest.mark.parametrize(
    ("name", "value", "secret", "expected"),
    [
        ("AIOPS_DATA_AGENT_OBO_AUDIENCE", f"api://{DEDICATED_APP}", None, True),
        ("AIOPS_DATA_AGENT_OBO_AUDIENCE", f"api://{PRIMARY_APP}", None, False),
        ("AIOPS_DATA_AGENT_OBO_SCOPE", f"api://{DEDICATED_APP}/delegate", None, True),
        ("AIOPS_DATA_AGENT_OBO_SCOPE", f"api://{DEDICATED_APP}/other", None, False),
        ("AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS", json.dumps([WEB_APP], separators=(",", ":")), None, True),
        ("AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS", json.dumps([PRIMARY_APP]), None, False),
        ("AIOPS_DATA_AGENT_OBO_AUDIENCE", f"api://{DEDICATED_APP}", "secret-ref", False),
    ],
)
def test_dedicated_environment_snapshot_is_exact_and_nonsecret(
    evaluate_bindings, name, value, secret, expected
):
    entry = {"name": name, "value": value}
    if secret:
        entry["secret_name"] = secret
    result = evaluate_bindings(**_dedicated_inputs(api_live_environment=[entry]))
    assert result["bindings_match"] is expected


@pytest.mark.parametrize(
    "name",
    [
        "AIOPS_DATA_AGENT_OBO_AUDIENCE",
        "AIOPS_DATA_AGENT_OBO_SCOPE",
        "AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS",
    ],
)
def test_disabled_identity_rejects_stale_dedicated_snapshot(evaluate_bindings, name):
    result = evaluate_bindings(api_live_environment=[{"name": name, "value": "stale"}])
    assert not result["bindings_match"]


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ("", False),
        ("api://wrong/access_as_user", False),
        ("api://api-audience/", False),
        ("api://api-audience/.default", False),
        ("api://api-audience/.private", False),
        ("api://api-audience/access as user", False),
        ("api://api-audience/access\\user", False),
        ('api://api-audience/access"user', False),
        ("api://api-audience/é", False),
        ("api://api-audience/" + "a" * 121, False),
        ("api://api-audience/" + "a" * 120, True),
        ("api://api-audience/Records.Read/write:1!", True),
    ],
)
def test_data_agent_obo_requires_a_valid_setup_scope(evaluate_bindings, scope, expected):
    result = evaluate_bindings(
        enable_fabric_data_agent_obo_identity=True,
        entra_api_user_scope=scope,
    )
    assert result["data_agent_obo_supported"] is expected


@pytest.mark.parametrize(
    ("enabled", "snapshot", "expected"),
    [
        (True, {"name": "AIOPS_ENTRA_REQUIRED_USER_SCOPE", "value": DEFAULTS["entra_api_user_scope"]}, True),
        (True, {"name": "AIOPS_ENTRA_REQUIRED_USER_SCOPE", "value": "api://api-audience/ACCESS_AS_USER"}, False),
        (True, {"name": "AIOPS_ENTRA_REQUIRED_USER_SCOPE", "value": ""}, False),
        (True, {"name": "AIOPS_ENTRA_REQUIRED_USER_SCOPE", "secret_name": "old"}, False),
        (False, {"name": "AIOPS_ENTRA_REQUIRED_USER_SCOPE", "value": DEFAULTS["entra_api_user_scope"]}, True),
        (False, {"name": "AIOPS_ENTRA_REQUIRED_USER_SCOPE", "value": "api://other/access_as_user"}, False),
        (False, {"name": "AIOPS_ENTRA_REQUIRED_USER_SCOPE", "value": ""}, True),
    ],
)
def test_delegated_scope_snapshot_is_exact_and_nonsecret(
    evaluate_bindings, enabled, snapshot, expected
):
    result = evaluate_bindings(
        enable_fabric_data_agent_obo_identity=enabled,
        enable_fabric_data_agent_obo_identity_attachment=enabled,
        api_live_environment=[snapshot],
    )
    assert result["bindings_match"] is expected


@pytest.mark.parametrize(
    ("enabled", "snapshot", "expected"),
    [
        (True, {"name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", "value": "obo-one"}, True),
        (True, {"name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", "value": "api-one"}, False),
        (True, {"name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", "secret_name": "old"}, False),
        (
            True,
            {
                "name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID",
                "value": "obo-one",
                "secret_name": "old",
            },
            False,
        ),
        (False, {"name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", "value": "obo-one"}, False),
        (False, {"name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", "secret_name": "old"}, False),
        (
            False,
            {
                "name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID",
                "value": "",
                "secret_name": "old",
            },
            False,
        ),
        (False, {"name": "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID", "value": ""}, True),
    ],
)
def test_data_agent_obo_identity_snapshot_must_match(
    evaluate_bindings, enabled, snapshot, expected
):
    result = evaluate_bindings(
        enable_fabric_data_agent_obo_identity=True,
        enable_fabric_data_agent_obo_identity_attachment=enabled,
        api_live_environment=[snapshot],
    )
    assert result["bindings_match"] is expected
    assert result["snapshot"][0]["name"] == snapshot["name"]


@pytest.mark.parametrize(
    "name",
    [
        "AIOPS_FABRIC_CONFIG", "AIOPS_FABRIC_CONFIG_JSON", "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID", "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME", "AIOPS_ENABLE_FABRIC",
        "AIOPS_ENABLE_FABRIC_IQ",
    ],
)
def test_fabric_disabled_rejects_stale_snapshot_bindings(evaluate_bindings, name):
    result = evaluate_bindings(
        enable_fabric=False,
        api_live_environment=[{"name": name, "value": "old-target"}],
    )
    assert not result["bindings_match"]


def test_gateway_auth_snapshot_rejects_legacy_assertion(evaluate_bindings):
    fresh = evaluate_bindings(enable_apim=True)
    snapshot = [
        {"name": name, "value": value}
        for name, value in {**fresh["bootstrap"], **fresh["bindings"]}.items()
    ]
    assert evaluate_bindings(
        enable_apim=True, api_live_environment=snapshot
    )["setup_matches"]
    changed = [
        {**entry, "value": "different"} if entry["name"] == "AIOPS_API_AUTH" else entry
        for entry in snapshot
    ]
    assert not evaluate_bindings(
        enable_apim=True, api_live_environment=changed
    )["setup_matches"]
    for assertion in (
        {"name": "AIOPS_GATEWAY_ASSERTION", "value": "synthetic"},
        {"name": "AIOPS_GATEWAY_ASSERTION", "secret_name": "opaque-existing-secret"},
    ):
        assert not evaluate_bindings(
            enable_apim=True, api_live_environment=[*snapshot, assertion]
        )["setup_matches"]


@pytest.mark.parametrize(
    "path",
    [
        ("auth", "tenant_id"),
        ("auth", "managed_identity_client_id"),
        ("workspace_id",),
        ("lakehouse_id",),
        ("source_data_root",),
        ("ontology", "ontology_name"),
        ("capacity", "subscription_id"),
        ("capacity", "resource_group"),
        ("capacity", "capacity_name"),
        ("sql_endpoint", "server"),
        ("sql_endpoint", "database"),
    ],
)
def test_existing_snapshot_rejects_mismatched_target(evaluate_bindings, path):
    payload = evaluate_bindings()["api"]
    target = payload["fabric"]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = "other-deployment"
    result = evaluate_bindings(
        api_live_environment=[
            {"name": "AIOPS_FABRIC_CONFIG_JSON", "value": json.dumps(payload)}
        ]
    )
    assert not result["fabric_matches"]


@pytest.mark.parametrize(
    "name",
    [
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "AZURE_CLIENT_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
        "FABRIC_GOLD_GROUNDING_AGENT_ID",
        "FABRIC_GOLD_GROUNDING_TOOL_NAME",
        "AIOPS_HOME",
        "AIOPS_CONNECTION_HOME",
        "AIOPS_ONTOLOGY_COMMAND_HOME",
        "AIOPS_ONTOLOGY_STATE_HOME",
        "AIOPS_ONTOLOGY_PUBLICATION_HOME",
        "AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME",
        "AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME",
        "FABRIC_ONTOLOGY_NAME",
        "AIOPS_ENABLE_FABRIC",
        "AIOPS_ENABLE_FABRIC_IQ",
        "FOUNDRY_PROJECT_ENDPOINT",
        "AIOPS_API_CORS_ORIGINS",
    ],
)
def test_existing_snapshot_rejects_mismatched_environment(evaluate_bindings, name):
    result = evaluate_bindings(
        api_live_environment=[{"name": name, "value": "other-deployment"}]
    )
    assert not result["bindings_match"]


def test_snapshot_root_path_case_is_not_normalized(evaluate_bindings):
    result = evaluate_bindings(
        api_live_environment=[
            {"name": "AIOPS_ONTOLOGY_COMMAND_HOME", "value": "/COMMANDS"}
        ]
    )
    assert not result["bindings_match"]


@pytest.mark.parametrize(
    "name", ["AIOPS_ONTOLOGY_DISPATCH_HOME", "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID"]
)
def test_existing_snapshot_cannot_add_publisher_capabilities(evaluate_bindings, name):
    result = evaluate_bindings(
        api_live_environment=[{"name": name, "value": "unexpected"}]
    )
    assert not result["capabilities_match"]
