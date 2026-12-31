"""Evaluate the API environment snapshot contract without Azure or Fabric access.

The Terraform expressions under test are sliced out of the real sources and
evaluated with ``terraform console`` against stubbed resource references.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TERRAFORM = ROOT / "infra" / "terraform"

RESOURCE_VALUES = {
    "azurerm_user_assigned_identity.apps.client_id": "api_identity",
    "fabric_workspace.ops[0].id": "workspace_id",
    "fabric_lakehouse.context_graph[0].id": "lakehouse_id",
}

DEFAULTS = {
    "enable_fabric": True,
    "tenant_id": "tenant-one",
    "subscription_id": "subscription-one",
    "workspace_id": "workspace-one",
    "lakehouse_id": "lakehouse-one",
    "api_identity": "api-one",
    "fabric_ontology_name": "TestOntology",
    "deployment_source_revision": "",
    "fabric_iq_graph_model_id": "",
    "mediation_active": False,
    "attestation_active": False,
}

HOMES = {
    "AIOPS_HOME": "/home",
    "AIOPS_CONNECTION_HOME": "/connections",
    "AIOPS_ONTOLOGY_COMMAND_HOME": "/commands",
    "AIOPS_ONTOLOGY_STATE_HOME": "/state",
    "AIOPS_ONTOLOGY_PUBLICATION_HOME": "/publication",
    "AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME": "/validation/connections",
    "AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME": "/validation/fixtures",
}


def _api_resource() -> str:
    text = (TERRAFORM / "container_apps.tf").read_text(encoding="utf-8")
    start = text.index('resource "azurerm_container_app" "api"')
    end = text.index("\nresource ", start + 10)
    return text[start:end]


def _snapshot_locals() -> str:
    text = (TERRAFORM / "container_apps.tf").read_text(encoding="utf-8")
    start = text.index("  api_managed_environment_names = [")
    end = text.index("  # The existing revision", start)
    return text[start:end]


def _emitted_names() -> set[str]:
    source = re.sub(r"#.*", "", _api_resource())
    return set(re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", source))


def test_managed_names_cover_everything_the_api_container_can_emit():
    managed = set(
        re.findall(
            r'"([A-Z0-9_]+)"',
            _snapshot_locals().split("api_managed_environment_pattern", 1)[0],
        )
    )
    assert managed == _emitted_names()


def test_generated_specialist_names_are_managed_by_pattern():
    source = _api_resource()
    assert 'name  = "FOUNDRY_${upper(env.key)}_AGENT_NAME"' in source
    assert 'name  = "FOUNDRY_${upper(env.key)}_AGENT_VERSION"' in source
    assert 'api_managed_environment_pattern = "^FOUNDRY_.+_AGENT_(NAME|VERSION)$"' in (
        _snapshot_locals()
    )


def test_snapshot_entries_are_emitted_last_and_source_revision_is_conditional():
    source = _api_resource()
    live = source.index("for_each = local.api_live_environment_entries")
    assert live > source.index('name  = "AIOPS_FABRIC_CONFIG"')
    assert live < source.index("liveness_probe")
    assert source.count("local.api_live_environment_entries") == 1
    assert "for_each = local.api_source_revision_preserved ? [] : [1]" in source


def test_precondition_requires_explicit_authorization_for_an_empty_snapshot():
    source = _api_resource()
    assert (
        "length(local.api_live_environment_names) > 0 || var.allow_empty_api_environment"
        in source
    )
    assert "ignore_changes = [secret]" in source
    variables = (TERRAFORM / "variables.tf").read_text(encoding="utf-8")
    block = variables.split('variable "allow_empty_api_environment"', 1)[1].split("\n}", 1)[0]
    assert "default     = false" in block
    snapshot = variables.split('variable "api_live_environment"', 1)[1].split(
        'variable "allow_empty_api_environment"', 1
    )[0]
    assert "sensitive = true" in snapshot and "default" not in snapshot.split("type", 1)[1]


@pytest.fixture(scope="module")
def evaluate(tmp_path_factory):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate the snapshot expressions")
    module = tmp_path_factory.mktemp("terraform-snapshot")
    bindings = (TERRAFORM / "deployment_bindings.tf").read_text(encoding="utf-8")
    for resource, variable in RESOURCE_VALUES.items():
        assert resource in bindings
        bindings = bindings.replace(resource, f"var.{variable}")
    (module / "deployment_bindings.tf").write_text(bindings, encoding="utf-8")
    declarations = "\n".join(
        f'variable "{name}" {{\n  default = {json.dumps(value)}\n}}'
        for name, value in DEFAULTS.items()
    )
    (module / "snapshot.tf").write_text(
        declarations
        + """
variable "api_live_environment" {
  type = list(object({
    name        = string
    value       = optional(string)
    secret_name = optional(string)
  }))
  default   = []
  sensitive = true
}
locals {
"""
        + _snapshot_locals()
        + f"""
  onelake_aiops_home                  = {json.dumps(HOMES["AIOPS_HOME"])}
  ontology_connection_home            = {json.dumps(HOMES["AIOPS_CONNECTION_HOME"])}
  ontology_command_home               = {json.dumps(HOMES["AIOPS_ONTOLOGY_COMMAND_HOME"])}
  ontology_state_home                 = {json.dumps(HOMES["AIOPS_ONTOLOGY_STATE_HOME"])}
  ontology_publication_home           = {json.dumps(HOMES["AIOPS_ONTOLOGY_PUBLICATION_HOME"])}
  ontology_validation_connection_home = {json.dumps(HOMES["AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME"])}
  ontology_fixture_home               = {json.dumps(HOMES["AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME"])}
  foundry_project_endpoint            = "https://foundry.example.test"
  azure_mcp_request_mediation_active  = var.mediation_active
  inventory_attestation_api_env = var.attestation_active ? {{
    AIOPS_INVENTORY_ATTESTATION_SIGNING_KEY_ID = "https://vault.example.test/keys/k"
    AIOPS_INVENTORY_ATTESTATION_SIGNATURE_MODE = "off"
  }} : {{}}
}}
""",
        encoding="utf-8",
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"

    def run(snapshot, **inputs):
        (module / "test.auto.tfvars.json").write_text(
            json.dumps({"api_live_environment": snapshot, **inputs}), encoding="utf-8"
        )
        expression = """nonsensitive(jsonencode({
          entries = local.api_live_environment_entries,
          bindings_match = local.api_snapshot_bindings_match,
          capabilities_match = local.api_snapshot_capabilities_match,
          bindings = local.api_deployment_binding_values,
          preserved = local.api_source_revision_preserved
        }))"""
        result = subprocess.run(
            [terraform, "console", "-no-color"],
            cwd=module,
            env=environment,
            input=" ".join(expression.split()) + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(json.loads(result.stdout.strip()))

    return run


def _entry(name, value=None, secret_name=None):
    return {"name": name, "value": value, "secret_name": secret_name}


def _compact(entries):
    return [
        {key: item[key] for key in ("name", "value", "secret_name") if item.get(key) is not None}
        for item in entries
    ]


def test_managed_names_are_dropped_and_live_only_names_keep_order_and_secret_refs(evaluate):
    managed = sorted(
        name
        for name in re.findall(r'"([A-Z0-9_]+)"', _snapshot_locals().split("mediation_environment_names", 1)[0])
        if name != "AIOPS_SOURCE_REVISION"
    )
    live_only = [
        _entry("AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME", HOMES["AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME"]),
        _entry("AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME", HOMES["AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME"]),
        _entry("LEGACY_SECRET_SETTING", secret_name="legacy-secret"),
        _entry("LEGACY_PLAIN_SETTING", "keep me"),
    ]
    stale = [_entry(name, "stale") for name in managed]
    stale += [
        _entry("NVD_API_KEY", secret_name="nvd-api-key"),
        _entry("FOUNDRY_NETWORK_AGENT_NAME", "stale-network"),
        _entry("FOUNDRY_VULNERABILITY_AGENT_VERSION", "7"),
    ]
    snapshot = live_only[:2] + stale + live_only[2:]
    result = evaluate(snapshot)
    assert _compact(result["entries"]) == _compact(live_only)
    names = [item["name"] for item in result["entries"]]
    assert len(names) == len(set(names))


MEDIATION_NAMES = [
    "AIOPS_AZURE_MCP_API_CLIENT_ID",
    "AIOPS_AZURE_MCP_AUDIENCE",
    "AIOPS_AZURE_MCP_URL",
]


def test_azure_mcp_names_are_snapshot_preserved_unless_mediation_is_active(evaluate):
    snapshot = [_entry(name, "from-snapshot") for name in MEDIATION_NAMES]
    assert _compact(evaluate(snapshot)["entries"]) == _compact(snapshot)
    assert evaluate(snapshot, mediation_active=True)["entries"] == []


def test_attestation_names_are_snapshot_preserved_unless_the_key_is_enabled(evaluate):
    snapshot = [
        _entry("AIOPS_INVENTORY_ATTESTATION_SIGNING_KEY_ID", "from-snapshot"),
        _entry("AIOPS_INVENTORY_ATTESTATION_SIGNATURE_MODE", "from-snapshot"),
    ]
    assert _compact(evaluate(snapshot)["entries"]) == _compact(snapshot)
    assert evaluate(snapshot, attestation_active=True)["entries"] == []


def test_source_revision_is_preserved_only_when_terraform_has_no_value(evaluate):
    snapshot = [_entry("AIOPS_SOURCE_REVISION", "a" * 40), _entry("OTHER", "x")]
    unset = evaluate(snapshot)
    assert unset["preserved"] is True
    assert _compact(unset["entries"]) == _compact(snapshot)
    managed = evaluate(snapshot, deployment_source_revision="b" * 40)
    assert managed["preserved"] is False
    assert _compact(managed["entries"]) == [{"name": "OTHER", "value": "x"}]
    fresh = evaluate([_entry("OTHER", "x")])
    assert fresh["preserved"] is False


def test_empty_snapshot_emits_no_live_only_entries(evaluate):
    result = evaluate([])
    assert result["entries"] == []
    assert result["bindings_match"] is True
    assert result["capabilities_match"] is True


def test_matching_deployment_bindings_are_accepted(evaluate):
    snapshot = [
        _entry("AIOPS_DEPLOYMENT_TENANT_ID", "TENANT-ONE"),
        _entry("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", "subscription-one"),
        _entry("AZURE_CLIENT_ID", "api-one"),
        _entry("FOUNDRY_PROJECT_ENDPOINT", "https://foundry.example.test/"),
        _entry("AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME", "/validation/connections/"),
        _entry("FABRIC_WORKSPACE_ID", "workspace-one"),
    ]
    assert evaluate(snapshot)["bindings_match"] is True


@pytest.mark.parametrize(
    "item",
    [
        _entry("AIOPS_DEPLOYMENT_TENANT_ID", "tenant-two"),
        _entry("AIOPS_DEPLOYMENT_SUBSCRIPTION_ID", "subscription-two"),
        _entry("AZURE_CLIENT_ID", "api-two"),
        _entry("FABRIC_WORKSPACE_ID", "workspace-two"),
        _entry("FABRIC_LAKEHOUSE_ID", "lakehouse-two"),
        _entry("FABRIC_ONTOLOGY_NAME", "testontology"),
        _entry("FOUNDRY_PROJECT_ENDPOINT", "https://other.example.test"),
        _entry("AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME", "/other/fixtures"),
        _entry("AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME", "/VALIDATION/connections"),
        _entry("AIOPS_HOME", secret_name="secret-backed"),
    ],
)
def test_snapshot_bound_to_another_deployment_is_rejected(evaluate, item):
    assert evaluate([item])["bindings_match"] is False


def test_disabled_fabric_requires_blank_fabric_bindings(evaluate):
    assert evaluate([_entry("FABRIC_WORKSPACE_ID", "")], enable_fabric=False)["bindings_match"]
    assert not evaluate(
        [_entry("FABRIC_WORKSPACE_ID", "workspace-one")], enable_fabric=False
    )["bindings_match"]


@pytest.mark.parametrize(
    "name",
    ["AIOPS_ONTOLOGY_DISPATCH_HOME", "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID"],
)
def test_snapshot_cannot_grant_publisher_capabilities(evaluate, name):
    assert evaluate([_entry(name, "x")])["capabilities_match"] is False
