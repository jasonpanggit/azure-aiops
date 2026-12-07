"""Azure MCP request mediation must be inert unless explicitly enabled.

Every new resource, environment variable, identity attachment, and policy
fragment hangs off one flag (``enable_azure_mcp_request_mediation`` combined
with ``enable_apim``). These tests pin that, and evaluate the real HCL
expressions with ``terraform console`` where the CLI is available.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TERRAFORM = ROOT / "infra" / "terraform"
POLICIES = TERRAFORM / "apim-policies"
MANIFEST = ROOT / "src" / "operations" / "specialists.v1.json"

LIVE_AZURE_MCP_TOOLS = [
    "advisor_recommendation_list",
    "advisor_recommendation_summary",
    "appservice_webapp_get",
    "arm_execute_query",
    "arm_get_deployment_status",
    "arm_query_costs",
    "compute_vm_get",
    "functionapp_get",
    "group_list",
    "monitor_activitylog_list",
    "monitor_resource_log_query",
    "policy_assignment_list",
    "resourcehealth_availability-status_get",
    "resourcehealth_health-events_list",
    "role_assignment_list",
    "subscription_list",
    "wellarchitectedframework_serviceguide_get",
]
CLIENT_ENV_NAMES = [
    "AIOPS_AZURE_MCP_API_CLIENT_ID",
    "AIOPS_AZURE_MCP_AUDIENCE",
    "AIOPS_AZURE_MCP_URL",
]
ACTIVE = "var.enable_azure_mcp_request_mediation && var.enable_apim"


def _read(name: str) -> str:
    return (TERRAFORM / name).read_text(encoding="utf-8")


def _block(text: str, start: str) -> str:
    begin = text.index(start)
    return text[begin : text.index("\n}", begin)]


def _console(directory: Path, expression: str) -> object:
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate the HCL expressions")
    result = subprocess.run(
        [terraform, "console", "-no-color"],
        cwd=directory,
        input=f"jsonencode({expression})\n",
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(json.loads(result.stdout.strip()))


def test_flags_default_to_false() -> None:
    variables = _read("variables.tf")
    for name in (
        "enable_azure_mcp_request_mediation",
        "azure_mcp_operation_catalog_enabled",
    ):
        block = _block(variables, f'variable "{name}"')
        assert "type        = bool" in block and "default     = false" in block


def test_every_new_resource_and_attachment_is_conditional_on_the_flag() -> None:
    server = _read("azure_mcp_server.tf")
    assert f"azure_mcp_request_mediation_active = {ACTIVE}" in server
    identity = _block(
        server, 'resource "azurerm_user_assigned_identity" "azure_mcp_api"'
    )
    assert (
        "count               = local.azure_mcp_request_mediation_active ? 1 : 0"
        in identity
    )
    assert "azurerm_role_assignment" not in identity

    apps = _read("container_apps.tf")
    api = _block(apps, 'resource "azurerm_container_app" "api"')
    assert (
        "local.azure_mcp_request_mediation_active ? "
        "[azurerm_user_assigned_identity.azure_mcp_api[0].id] : [],"
    ) in api
    env = api.split("AIOPS_AZURE_MCP_URL", 1)[0].rsplit('dynamic "env"', 1)[1]
    assert "for_each = local.azure_mcp_request_mediation_active ? {" in env
    assert "} : {}" in api.split("AIOPS_AZURE_MCP_URL", 1)[1].split("content", 1)[0]
    assert (
        "api_azure_mcp_mediation_environment_names = local.azure_mcp_request_mediation_active ? ["
        in apps
    )

    apim = _read("apim.tf")
    assert (
        'local.azure_mcp_request_mediation_active ? "azure-mcp-mediated-inbound.xml" : "azure-mcp-inbound.xml"'
        in apim
    )
    assert "caller_principal_id" in apim.split("azure_mcp_effective_policy_vars", 1)[1]
    assert apim.count("azure-mcp-inbound.xml") == 1


def test_mediation_identity_is_never_granted_anything() -> None:
    allowed = {"azure_mcp_server.tf", "apim.tf", "container_apps.tf"}
    for path in TERRAFORM.glob("*.tf"):
        text = path.read_text(encoding="utf-8")
        if "azure_mcp_api" not in text:
            continue
        assert path.name in allowed, path.name
        for line in text.splitlines():
            if "azure_mcp_api" in line:
                assert "grant" not in line.lower() and "role_assignment" not in line
    assert "azure_mcp_api" not in "".join(
        p.read_text(encoding="utf-8") for p in TERRAFORM.glob("foundry*.tf")
    )


def test_preconditions_keep_mediation_coherent() -> None:
    api = _block(_read("container_apps.tf"), 'resource "azurerm_container_app" "api"')
    assert "!var.enable_azure_mcp_request_mediation || var.enable_apim" in api
    assert (
        "!var.enable_azure_mcp_request_mediation || var.azure_mcp_operation_catalog_enabled"
        in api
    )


def test_api_environment_is_exactly_the_client_contract() -> None:
    client = (ROOT / "src" / "operations" / "azure_mcp.py").read_text(encoding="utf-8")
    consumed = sorted(set(re.findall(r'"(AIOPS_AZURE_MCP_[A-Z_]+)"', client)))
    assert consumed == CLIENT_ENV_NAMES
    api = _block(_read("container_apps.tf"), 'resource "azurerm_container_app" "api"')
    emitted = sorted(set(re.findall(r"\b(AIOPS_AZURE_MCP_[A-Z_]+)\b", api)))
    assert emitted == CLIENT_ENV_NAMES
    assert "azurerm_user_assigned_identity.azure_mcp_api[0].client_id" in api
    assert (
        "azurerm_user_assigned_identity.apps.client_id"
        not in api.split("AIOPS_AZURE_MCP_URL", 1)[1].split("content", 1)[0]
    )


def test_default_policy_is_unchanged_and_mediated_policy_only_adds() -> None:
    default = (POLICIES / "azure-mcp-inbound.xml").read_text(encoding="utf-8")
    assert "caller_principal_id" not in default and "required-claims" not in default
    mediated = (POLICIES / "azure-mcp-mediated-inbound.xml").read_text(encoding="utf-8")
    assert "${caller_principal_id}" in mediated

    def inbound(text: str) -> dict[str, str]:
        root = ET.fromstring(text.replace("${caller_principal_id}", "principal"))
        return {
            ET.tostring(element, encoding="unicode").strip(): element.tag
            for element in root.find("inbound")  # type: ignore[union-attr]
            if element.tag != "validate-azure-ad-token"
        }

    default_inbound = inbound(default)
    mediated_inbound = inbound(mediated)
    assert set(default_inbound) <= set(mediated_inbound)
    added = [tag for key, tag in mediated_inbound.items() if key not in default_inbound]
    assert added and set(added) == {"set-header"}
    assert not re.search(r'name="Authorization" exists-action="(?!delete)', mediated)
    for guard in (
        "validate-azure-ad-token",
        "authentication-managed-identity",
        "rate-limit-by-key",
    ):
        assert guard in mediated


def test_mediated_policy_restricts_callers_to_one_principal(tmp_path: Path) -> None:
    path = json.dumps(str(POLICIES / "azure-mcp-mediated-inbound.xml"))
    values = (
        'tenant_id="tenant", audience="api://a", audience_id="a", '
        'backend_url="https://backend.example.test", workload_resource="api://w", '
        'managed_identity_id="identity", caller_principal_id="caller-oid"'
    )
    rendered = _console(tmp_path, f"templatefile({path}, {{{values}}})")
    assert isinstance(rendered, str)
    validate = ET.fromstring(rendered).find("inbound/validate-azure-ad-token")
    assert validate is not None
    claim = validate.find("required-claims/claim")
    assert claim is not None and claim.attrib == {"name": "oid", "match": "all"}
    assert [value.text for value in claim.findall("value")] == ["caller-oid"]
    assert [a.text for a in validate.findall("audiences/audience")] == ["api://a", "a"]


def test_default_policy_render_is_independent_of_mediation_inputs(
    tmp_path: Path,
) -> None:
    path = json.dumps(str(POLICIES / "azure-mcp-inbound.xml"))
    base = (
        'tenant_id="t", audience="a", audience_id="a", backend_url="https://b.example.test", '
        'workload_resource="api://w", managed_identity_id="i"'
    )
    plain = _console(tmp_path, f"templatefile({path}, {{{base}}})")
    extra = _console(
        tmp_path, f'templatefile({path}, {{{base}, caller_principal_id="x"}})'
    )
    assert plain == extra
    assert "required-claims" not in plain  # type: ignore[operator]


@pytest.mark.parametrize(
    ("mediation", "apim", "active"),
    [
        (False, False, False),
        (False, True, False),
        (True, False, False),
        (True, True, True),
    ],
)
def test_real_gating_expressions_default_to_off(
    tmp_path: Path, mediation: bool, apim: bool, active: bool
) -> None:
    server = _read("azure_mcp_server.tf")
    apps = _read("container_apps.tf")
    names = re.search(
        r"api_azure_mcp_mediation_environment_names = (.*?)\n  # Per-specialist",
        apps,
        re.DOTALL,
    )
    apim_source = _read("apim.tf")
    policy_file = re.search(r"azure_mcp_policy_file = (.*)", apim_source)
    gate = re.search(r"azure_mcp_request_mediation_active = (.*)", server)
    assert names and policy_file and gate
    (tmp_path / "main.tf").write_text(
        f"""
variable "enable_apim" {{ default = {str(apim).lower()} }}
variable "enable_azure_mcp_request_mediation" {{ default = {str(mediation).lower()} }}
locals {{
  azure_mcp_request_mediation_active = {gate.group(1)}
  api_azure_mcp_mediation_environment_names = {names.group(1)}
  azure_mcp_policy_file = {policy_file.group(1)}
  identity_count = local.azure_mcp_request_mediation_active ? 1 : 0
}}
""",
        encoding="utf-8",
    )
    result = _console(
        tmp_path,
        "{active = local.azure_mcp_request_mediation_active, names = "
        "local.api_azure_mcp_mediation_environment_names, policy = "
        "local.azure_mcp_policy_file, identities = local.identity_count}",
    )
    assert result == {
        "active": active,
        "names": CLIENT_ENV_NAMES if active else [],
        "policy": "azure-mcp-mediated-inbound.xml"
        if active
        else "azure-mcp-inbound.xml",
        "identities": 1 if active else 0,
    }


def test_manifest_derived_allowlist_matches_the_live_tool_set(tmp_path: Path) -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    derived = sorted(
        {
            tool
            for item in manifest["specialists"]
            for tool in item.get("azure_mcp_tools", [])
        }
    )
    assert derived == sorted(LIVE_AZURE_MCP_TOOLS)

    server = _read("azure_mcp_server.tf")
    expression = re.search(
        r"azure_mcp_operation_tools = (sort\(distinct\(flatten\(\[.*?\]\)\)\))",
        server,
        re.DOTALL,
    )
    assert expression
    hcl = expression.group(1).replace(
        "values(local.specialists_by_id)", "local.specialists"
    )
    (tmp_path / "main.tf").write_text(
        f"""
locals {{
  specialists = jsondecode(file({json.dumps(str(MANIFEST))})).specialists
  azure_mcp_operation_tools = {hcl}
}}
""",
        encoding="utf-8",
    )
    assert _console(tmp_path, "local.azure_mcp_operation_tools") == sorted(
        LIVE_AZURE_MCP_TOOLS
    )
