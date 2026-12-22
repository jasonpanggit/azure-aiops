import json
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).parents[1]
TF = ROOT / "infra" / "terraform"


def test_apim_is_opt_in_and_exposes_only_mcp_proxy():
    source = (TF / "apim.tf").read_text()
    assert "enable_apim" in source
    assert 'path' in source and '"mcp"' in source
    assert "subscription_required = true" in source
    assert "service_url" in source
    assert "mcp_policy_vars" in source
    assert 'resource "azurerm_api_management_api_operation" ' not in source


def test_azure_mcp_request_mediation_uses_api_only_identity():
    variables = (TF / "variables.tf").read_text()
    identity = (TF / "azure_mcp_server.tf").read_text()
    bindings = (TF / "deployment_bindings.tf").read_text()
    apim = (TF / "apim.tf").read_text()
    azure_policy = (TF / "apim-policies" / "azure-mcp-inbound.xml").read_text()
    foundry_tf = (TF / "foundry.tf").read_text()
    api = (TF / "container_apps.tf").read_text().split(
        'resource "azurerm_container_app" "web"', 1
    )[0]
    foundry = (TF / "foundry.tf").read_text()

    assert 'variable "enable_azure_mcp_request_mediation"' in variables
    assert 'resource "azurerm_user_assigned_identity" "azure_mcp_api"' in identity
    assert "identity_ids = local.api_user_assigned_identity_ids" in api
    assert "AIOPS_AZURE_MCP_API_CLIENT_ID" in bindings
    assert "AIOPS_AZURE_MCP_URL" in bindings
    assert "AIOPS_AZURE_MCP_AUDIENCE" in bindings
    assert "azurerm_user_assigned_identity.azure_mcp_api[0].principal_id" in apim
    assert "var.enable_azure_mcp_request_mediation && var.enable_apim" in apim
    assert "${caller_identity_claims}" in azure_policy
    assert "condition     = !var.enable_azure_mcp_request_mediation || var.enable_apim" in api
    assert 'resource "azapi_resource" "azure_mcp_server_policy"' in apim
    policy_resource = apim.split(
        'resource "azapi_resource" "azure_mcp_server_policy"', 1
    )[1].split('\nresource "', 1)[0]
    assert "depends_on = [azurerm_container_app.api]" in policy_resource
    assert (
        "azapi_resource.azure_mcp_server_policy,\n"
        "    azapi_resource.foundry_ai_search_connection"
    ) in foundry_tf
    assert "specialist.azure_mcp_tools" in foundry
    assert "var.enable_azure_mcp_request_mediation" in foundry
    assert "var.enable_apim && !var.enable_azure_mcp_request_mediation" in foundry


def test_apim_policy_validates_token_limits_and_replaces_identity_headers():
    policy = (TF / "apim-policies" / "mcp-inbound.xml").read_text()
    for marker in (
        "validate-azure-ad-token",
        "rate-limit-by-key",
        "quota-by-key",
        "X-AIOps-Validated-Gateway",
        "X-AIOps-Gateway-Assertion",
        "exists-action=\"delete\"",
        "StartsWith",
        "application/json",
        "Unsupported Media Type",
    ):
        assert marker in policy
    assert "OneLake" not in policy
    assert "client_secret" not in policy
    assert "remediation" not in policy


@pytest.mark.parametrize("policy", ["mcp-inbound.xml", "azure-mcp-inbound.xml"])
def test_gateway_policy_uses_managed_identity_without_forwarding_legacy_headers(
    policy, tmp_path
):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to render the APIM policy")
    path = json.dumps(str(TF / "apim-policies" / policy))
    template_inputs = (
        'tenant_id="tenant", audience="audience", audience_id="audience", '
        'backend_url="https://backend.example.test", '
        'workload_resource="api://application", managed_identity_id="identity", '
    )
    if policy == "azure-mcp-inbound.xml":
        template_inputs += (
            'caller_identity_claims="<required-claims><claim name=\\"oid\\" '
            'match=\\"all\\"><value>expected-principal</value></claim>'
            '</required-claims>", '
        )
    expression = f"jsonencode(templatefile({path}, {{{template_inputs}}}))\n"
    result = subprocess.run(
        [terraform, "console", "-no-color"],
        cwd=tmp_path,
        input=expression,
        capture_output=True,
        text=True,
        check=True,
    )
    rendered = json.loads(json.loads(result.stdout.strip()))
    root = ElementTree.fromstring(rendered)
    inbound = root.find("inbound")
    if policy == "azure-mcp-inbound.xml":
        required_claims = inbound.find("validate-azure-ad-token/required-claims")
        assert required_claims is not None
        claim = required_claims.find("claim")
        assert claim.attrib == {"name": "oid", "match": "all"}
        assert claim.findtext("value") == "expected-principal"
    managed = inbound.find("authentication-managed-identity")
    assert managed is not None
    headers = {
        entry.attrib["name"]: entry
        for entry in inbound.findall("set-header")
    }
    assert headers["X-AIOps-Workload-Authorization"].attrib["exists-action"] == "override"
    assert headers["X-AIOps-Gateway-Assertion"].attrib["exists-action"] == "delete"
    assert headers["Authorization"].attrib["exists-action"] == "delete"
    assert list(inbound).index(headers["Authorization"]) > list(inbound).index(managed)


@pytest.mark.parametrize(
    ("filename", "digest_variable", "repository"),
    [
        ("mcp_server.tf", "mcp_server_image_digest", "mcp-server"),
        ("azure_mcp_server.tf", "azure_mcp_image_digest", "azure-mcp"),
    ],
)
def test_gateway_images_can_be_pinned_independently(
    tmp_path, filename, digest_variable, repository
):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate image selection")
    source = (TF / filename).read_text()
    expression = next(
        line.split("=", 1)[1].strip()
        for line in source.splitlines()
        if line.strip().startswith("image  =")
    )
    (tmp_path / "main.tf").write_text(
        'variable "deploy_images" { type = bool }\n'
        'variable "image_tag" { type = string }\n'
        f'variable "{digest_variable}" {{ type = string }}\n'
        'locals {\n registry_server = "registry.example"\n'
        ' placeholder_image = "placeholder"\n}\n'
    )
    digest = "sha256:" + "a" * 64
    for selected_digest, expected in (
        (digest, f"registry.example/{repository}@{digest}"),
        ("", f"registry.example/{repository}:existing"),
    ):
        result = subprocess.run(
            [
                terraform, "console", "-no-color",
                "-var=deploy_images=true", "-var=image_tag=existing",
                f"-var={digest_variable}={selected_digest}",
            ],
            cwd=tmp_path,
            input=f"{expression}\n",
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(result.stdout.strip()) == expected


@pytest.mark.parametrize(
    ("enable_apim", "expected_names"),
    [
        (False, ["OTHER"]),
        (True, ["AIOPS_WORKLOAD_AUTH_MODE", "OTHER"]),
    ],
)
def test_api_snapshot_does_not_restore_obsolete_workload_mode(
    tmp_path, enable_apim, expected_names
):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate environment preservation")
    source = (TF / "container_apps.tf").read_text()
    start = source.index("  api_live_environment_entries = [")
    end = source.index("\n  ]", start) + len("\n  ]")
    (tmp_path / "main.tf").write_text(
        'variable "enable_apim" { type = bool }\n'
        'variable "api_live_environment" { type = list(object({ name = string, value = string, secret_name = string })) }\n'
        'locals {\n'
        f'{source[start:end]}\n'
        '}\n'
    )
    result = subprocess.run(
        [
            terraform,
            "console",
            "-no-color",
            f"-var=enable_apim={str(enable_apim).lower()}",
            '-var=api_live_environment=[{name="AIOPS_WORKLOAD_AUTH_MODE",value="legacy",secret_name=""},{name="OTHER",value="configured",secret_name=""}]',
        ],
        cwd=tmp_path,
        input="jsonencode([for item in local.api_live_environment_entries : item.name])\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(json.loads(result.stdout.strip())) == expected_names


def test_outputs_are_identifiers_only_and_smoke_script_does_not_persist_token():
    outputs = (TF / "outputs.tf").read_text()
    script = (ROOT / "infra" / "scripts" / "validate-apim-mcp.sh").read_text()
    assert "apim_gateway_url" in outputs
    assert "sensitive" not in outputs
    assert "AIOPS_MCP_BEARER_TOKEN" in script
    assert "unsupported method" in script
    assert "X-AIOps-Scope: attacker" in script
    assert "tee" not in script
    assert "AIOPS_DEPLOY_ARTIFACT_DIR" not in script


@pytest.mark.parametrize(
    ("enabled", "expected"),
    [(True, "https://gateway.example/operations-mcp"), (False, None)],
)
def test_operations_gateway_output_uses_foundry_route(tmp_path, enabled, expected):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate the gateway output")

    outputs = (TF / "outputs.tf").read_text().split('output "apim_gateway_url" {', 1)[1]
    output_expr = next(
        line.split("=", 1)[1].strip()
        for line in outputs.splitlines()
        if line.strip().startswith("value ")
    )
    foundry = (TF / "foundry.tf").read_text()
    route_expr = next(
        line.split("=", 1)[1].strip()
        for line in foundry.splitlines()
        if line.strip().startswith("foundry_mcp_server_url ")
    )
    resource = "azurerm_api_management.main[0].gateway_url"
    (tmp_path / "main.tf").write_text(
        'variable "enable_apim" { type = bool }\n'
        'locals {\n'
        '  gateway_url = "https://gateway.example"\n'
        f'  foundry_mcp_server_url = {route_expr.replace(resource, "local.gateway_url")}\n'
        '}\n'
    )
    result = subprocess.run(
        [terraform, "console", "-no-color", f"-var=enable_apim={str(enabled).lower()}"],
        cwd=tmp_path,
        input=f"jsonencode({output_expr.replace(resource, 'local.gateway_url')})\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(json.loads(result.stdout.strip())) == expected


def test_rollback_artifact_is_declared_and_secret_safe():
    deploy = (ROOT / "infra" / "scripts" / "deploy.sh").read_text()
    rollback = (ROOT / "infra" / "scripts" / "rollback-apim-mcp.sh").read_text()
    runbook = (ROOT / ".planning" / "phases" / "09-consumer-pivot" / "09-APIM-ROLLBACK.md").read_text()
    assert "AIOPS_DEPLOY_ARTIFACT_DIR" in deploy
    assert "capture_apim_snapshot" in deploy
    assert "terraform.tfstate" in runbook
    assert "AIOPS_APIM_ROLLBACK_SNAPSHOT" in rollback
    assert "Authorization" not in rollback
