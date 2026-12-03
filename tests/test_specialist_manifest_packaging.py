"""Packaging and infrastructure-projection parity for the specialist manifest.

The committed manifest (``src/operations/specialists.v1.json``) is the single
source of truth for the twelve reviewed specialists. These tests fail closed
whenever a deployment boundary -- Terraform, Container Apps, the Python wheel,
or the API container image -- restates specialist identity, grants, or
versions instead of deriving them from that one file.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.error
import zipfile
from pathlib import Path

import pytest

from operations import specialist_manifest as manifest_module
from operations.specialist_manifest import (
    LOCKED_SPECIALIST_IDS,
    load_specialist_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "src" / "operations" / "specialists.v1.json"

# Stable path the loader resolves inside an installed distribution and inside
# the API container image. Packaging must place the manifest here exactly.
PACKAGED_MANIFEST_PATH = "operations/specialists.v1.json"
CONTAINER_MANIFEST_PATH = "/app/src/operations/specialists.v1.json"
PROJECT_CONNECTIONS = (
    "/subscriptions/11111111-1111-1111-1111-111111111111"
    "/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/ai"
    "/projects/ops/connections/"
)
OPERATIONS_CONNECTION_ID = PROJECT_CONNECTIONS + "ops-mcp"
AZURE_CONNECTION_ID = PROJECT_CONNECTIONS + "azure-mcp"
SEARCH_CONNECTION_ID = PROJECT_CONNECTIONS + "ai-search"

# Legacy eight-specialist Terraform input retained for one migration window so
# existing tfvars keep planning and the previous revision stays selectable.
LEGACY_SPECIALIST_IDS = (
    "network",
    "vulnerability",
    "patch",
    "incident",
    "change",
    "governance",
    "remediation",
    "executive_summary",
)


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def _pyproject() -> dict:
    return tomllib.loads(_read("pyproject.toml"))


def _manifest_tool_names() -> set[str]:
    manifest = load_specialist_manifest()
    return {
        tool
        for specialist in manifest.specialists
        for tool in (*specialist.operations_mcp_tools, *specialist.azure_mcp_tools)
    }


def _hcl_block(source: str, header: str) -> str:
    """Return the body of an HCL block introduced by ``header`` up to its close."""

    start = source.index(header)
    end = source.index("\n}\n", start) if header.startswith("variable") else source.index(
        "\n  }\n", start
    )
    return source[start:end]


def _terraform_tool_registry_keys() -> set[str]:
    block = _hcl_block(_read("infra/terraform/foundry.tf"), "  foundry_tool_registry = {")
    return set(
        re.findall(
            r"^\s{4}([a-z][a-z0-9_-]*)\s*=\s*\{\s*server\s*=",
            block,
            flags=re.MULTILINE,
        )
    )


def _local_block(source: str, name: str) -> str:
    """Return one top-level ``locals`` assignment, whatever its shape.

    Slices from ``  <name> =`` up to the next sibling assignment at the same
    indentation or the end of the ``locals`` block, so it works for maps,
    ternaries, and single-expression locals alike.
    """

    start = re.search(rf"^  {re.escape(name)}\s*=", source, flags=re.MULTILINE)
    assert start, f"local {name} not found"
    tail = source[start.end() :]
    end = re.search(r"^(  [a-z_][a-z0-9_]*\s*=|\}|resource )", tail, flags=re.MULTILINE)
    return source[start.start() : start.end() + (end.start() if end else len(tail))]


# ---------------------------------------------------------------------------
# Wheel packaging
# ---------------------------------------------------------------------------


def test_loader_resolves_the_stable_packaged_manifest_path():
    loader_path = Path(manifest_module.__file__).with_name("specialists.v1.json")

    assert loader_path.exists()
    assert loader_path.as_posix().endswith(PACKAGED_MANIFEST_PATH)
    assert load_specialist_manifest().specialist_ids == LOCKED_SPECIALIST_IDS


def test_wheel_packaging_declares_the_manifest_at_the_loader_path():
    wheel = _pyproject()["tool"]["hatch"]["build"]["targets"]["wheel"]

    assert "src/operations" in wheel["packages"]
    assert (
        wheel["force-include"]["src/operations/specialists.v1.json"]
        == PACKAGED_MANIFEST_PATH
    )


@pytest.mark.skipif(
    importlib.util.find_spec("build") is None,
    reason="python -m build is not installed in this environment",
)
def test_built_wheel_contains_the_manifest_at_the_loader_path(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--outdir", str(tmp_path)],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    )
    wheels = sorted(tmp_path.glob("*.whl"))

    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as archive:
        assert PACKAGED_MANIFEST_PATH in archive.namelist()
        packaged = json.loads(archive.read(PACKAGED_MANIFEST_PATH).decode("utf-8"))

    assert packaged == json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Container image
# ---------------------------------------------------------------------------


def test_container_image_carries_and_verifies_the_manifest():
    dockerfile = _read("Dockerfile")
    dockerignore = {
        line.strip()
        for line in _read(".dockerignore").splitlines()
        if line.strip() and not line.startswith("#")
    }

    assert "COPY src/ /app/src/" in dockerfile
    # Build-time assertion: a missing or unparseable manifest must fail the
    # image build rather than surface as a runtime import error in production.
    assert CONTAINER_MANIFEST_PATH in dockerfile
    # The build context must actually carry the manifest.
    assert not {"src", "src/", "src/operations", "*.json"} & dockerignore


def test_azure_mcp_image_pins_and_checks_the_reviewed_server_version():
    dockerfile = _read("Dockerfile.azure-mcp")

    assert "ARG AZURE_MCP_VERSION=3.0.0-beta.42" in dockerfile
    assert 'npm install --save-exact "@azure/mcp@${AZURE_MCP_VERSION}"' in dockerfile
    assert "require('./node_modules/@azure/mcp/package.json').version" in dockerfile
    assert "./node_modules/.bin/azmcp --version" in dockerfile
    assert '"${AZURE_MCP_VERSION}"|"${AZURE_MCP_VERSION}"+*)' in dockerfile


# ---------------------------------------------------------------------------
# Terraform projection
# ---------------------------------------------------------------------------


def test_terraform_decodes_the_committed_manifest():
    foundry = _read("infra/terraform/foundry.tf")

    assert 'jsondecode(file(local.specialist_manifest_path))' in foundry
    assert '"${path.module}/../../src/operations/specialists.v1.json"' in foundry


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("invalid", [None, "empty", "malformed"])
def test_azure_mcp_catalog_projects_manifest_operations(tmp_path, enabled, invalid):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate specialist projections")

    source = _read("infra/terraform/azure_mcp_server.tf")
    projection = "\n".join(
        _local_block(source, name)
        for name in (
            "azure_mcp_operation_tools",
            "azure_mcp_operation_tools_valid",
            "azure_mcp_catalog_args",
        )
    )
    precondition = re.search(r"precondition\s*\{[^}]*\}", source)
    assert precondition
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if invalid == "empty":
        for specialist in manifest["specialists"]:
            specialist["azure_mcp_tools"] = []
    elif invalid == "malformed":
        manifest["specialists"][0]["azure_mcp_tools"] = ["group_list --mode all"]
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "main.tf").write_text(
        """
variable "azure_mcp_operation_catalog_enabled" { type = bool }
locals {
  foundry_azure_mcp_specialist_tools = {
    for specialist in jsondecode(file(MANIFEST)).specialists :
    specialist.id => specialist.azure_mcp_tools
  }
""".replace("MANIFEST", json.dumps(str(manifest_path)))
        + projection
        + '\n}\nresource "terraform_data" "catalog" {\n'
        + '  input = "catalog"\n'
        + "  lifecycle {\n"
        + precondition.group(0)
        + "\n  }\n}\n",
        encoding="utf-8",
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"
    result = subprocess.run(
        [terraform, "console", "-no-color",
         f"-var=azure_mcp_operation_catalog_enabled={str(enabled).lower()}"],
        cwd=tmp_path,
        env=environment,
        input="jsonencode({args = local.azure_mcp_catalog_args, valid = local.azure_mcp_operation_tools_valid})\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    projection_result = json.loads(json.loads(result.stdout))
    assert projection_result["valid"] is (invalid is None)
    if enabled and invalid is None:
        expected = sorted({
            tool
            for specialist in manifest["specialists"]
            for tool in specialist["azure_mcp_tools"]
        })
        assert projection_result["args"].split() == [
            item for tool in expected for item in ("--tool", tool)
        ]
    elif not enabled:
        assert projection_result["args"] == "--mode namespace"

    subprocess.run(
        [terraform, "init", "-backend=false", "-input=false", "-no-color"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    plan = subprocess.run(
        [terraform, "plan", "-input=false", "-lock=false", "-no-color",
         f"-var=azure_mcp_operation_catalog_enabled={str(enabled).lower()}"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if enabled and invalid is not None:
        assert plan.returncode != 0
        assert "requires nonempty, valid manifest tool names" in plan.stderr
    else:
        assert plan.returncode == 0, plan.stderr


def test_terraform_holds_no_hardcoded_specialist_tool_grants():
    foundry = _read("infra/terraform/foundry.tf")

    duplicated = sorted(
        tool for tool in _manifest_tool_names() if f'"{tool}"' in foundry
    )

    assert duplicated == [], (
        "Terraform must project grants from the manifest, not restate them"
    )


def test_terraform_tool_registry_covers_every_manifest_tool_exactly():
    assert _terraform_tool_registry_keys() == _manifest_tool_names()


def test_terraform_projects_twelve_distinct_specialist_deployments():
    foundry = _read("infra/terraform/foundry.tf")
    variables = _read("infra/terraform/variables.tf")

    for local_name in (
        "foundry_specialist_agent_names",
        "foundry_specialist_agent_versions",
        "foundry_specialist_deployment",
        "foundry_specialist_role_prompts",
    ):
        assert f"  {local_name} = {{" in foundry
        assert "for id, specialist in local.specialists_by_id" in foundry

    for variable_name in (
        "foundry_agent_name_prefix",
        "foundry_agent_name_suffix",
        "foundry_specialist_release",
    ):
        assert f'variable "{variable_name}"' in variables


@pytest.mark.parametrize("enable_apim", [False, True])
@pytest.mark.parametrize("enable_search", [False, True])
@pytest.mark.parametrize("enable_mediation", [False, True])
def test_terraform_projects_only_explicit_nonempty_tool_grants(
    tmp_path, enable_apim, enable_search, enable_mediation
):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate specialist projections")

    foundry = _read("infra/terraform/foundry.tf")
    projection = "\n".join(
        _local_block(foundry, name)
        for name in (
            "foundry_specialist_knowledge_search",
            "foundry_specialist_tool_guide",
            "foundry_specialist_behavior_rule",
            "foundry_executive_behavior_rule",
            "foundry_specialist_domain_directives",
            "foundry_specialist_role_prompts",
            "foundry_specialist_instructions",
            "foundry_specialists_json",
        )
    )
    (tmp_path / "main.tf").write_text(
        """
variable "enable_apim" { type = bool }
variable "enable_foundry_knowledge_search" { type = bool }
variable "enable_azure_mcp_request_mediation" { type = bool }
variable "foundry_selective_executive_agent_name" { default = "" }
locals {
  specialists_by_id = { for specialist in jsondecode(file(MANIFEST)).specialists : specialist.id => specialist }
  foundry_specialist_tools = { for id, specialist in local.specialists_by_id : id => specialist.operations_mcp_tools }
  foundry_azure_mcp_specialist_tools = { for id, specialist in local.specialists_by_id : id => var.enable_azure_mcp_request_mediation ? [] : specialist.azure_mcp_tools }
  foundry_specialist_deployment = { for id in keys(local.specialists_by_id) : id => { name = id } }
  foundry_mcp_routing_rule = "mcp routing rule"
  foundry_effective_mcp_routing_rule = var.enable_azure_mcp_request_mediation ? "mediated Azure retrieval" : local.foundry_mcp_routing_rule
  foundry_tool_registry = {
    for name in toset(flatten([
      for specialist in values(local.specialists_by_id) :
      concat(specialist.operations_mcp_tools, specialist.azure_mcp_tools)
    ])) : name => { server = "fixture", purpose = "fixture" }
  }
  foundry_mcp_tool_config = var.enable_apim ? { type = "mcp", server_label = "operations-mcp" } : null
  foundry_azure_mcp_tool_config = var.enable_apim && !var.enable_azure_mcp_request_mediation ? { type = "mcp", server_label = "azure-mcp" } : null
  foundry_ai_search_tool_config = var.enable_foundry_knowledge_search ? { type = "azure_ai_search" } : null
"""
        .replace("MANIFEST", json.dumps(str(MANIFEST_PATH)))
        + projection
        + "\n}\n",
        encoding="utf-8",
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"
    result = subprocess.run(
        [
            terraform,
            "console",
            "-no-color",
            f"-var=enable_apim={str(enable_apim).lower()}",
            f"-var=enable_foundry_knowledge_search={str(enable_search).lower()}",
            f"-var=enable_azure_mcp_request_mediation={str(enable_mediation).lower()}",
        ],
        cwd=tmp_path,
        env=environment,
        input="local.foundry_specialists_json\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    deployments = json.loads(json.loads(result.stdout))

    for specialist in load_specialist_manifest().specialists:
        deployment = deployments[specialist.id]
        mcp_tools = {
            tool["server_label"]: tool["allowed_tools"]
            for tool in deployment["tools"]
            if tool["type"] == "mcp"
        }
        expected = {}
        if enable_apim and specialist.operations_mcp_tools:
            expected["operations-mcp"] = list(specialist.operations_mcp_tools)
        if enable_apim and not enable_mediation and specialist.azure_mcp_tools:
            expected["azure-mcp"] = list(specialist.azure_mcp_tools)
        assert mcp_tools == expected

        search = [tool for tool in deployment["tools"] if tool["type"] == "azure_ai_search"]
        assert bool(search) is (enable_search and specialist.id != "executive_summary")
        if specialist.id == "executive_summary":
            assert deployment["tools"] == []
            assert "- none:" in deployment["prompt"]
            assert "mcp routing rule" not in deployment["prompt"]
            assert "knowledge search" not in deployment["prompt"]
            assert "call every tool" not in deployment["prompt"]
            assert "cite the supplied finding" in deployment["prompt"]
        else:
            assert "call every tool" in deployment["prompt"]
            if enable_mediation:
                assert "mediated Azure retrieval" in deployment["prompt"]


def test_mediated_foundry_removes_direct_tools_but_keeps_bridge_catalog(tmp_path):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate specialist projections")

    foundry = _read("infra/terraform/foundry.tf")
    azure_mcp = _read("infra/terraform/azure_mcp_server.tf")
    projection = "\n".join(
        _local_block(foundry, name)
        for name in ("foundry_azure_mcp_specialist_tools",)
    )
    bridge_catalog = _local_block(azure_mcp, "azure_mcp_operation_tools")
    (tmp_path / "main.tf").write_text(
        """
variable "enable_azure_mcp_request_mediation" { type = bool }
locals {
  specialists_by_id = {
    for specialist in jsondecode(file(MANIFEST)).specialists :
    specialist.id => specialist
  }
"""
        .replace("MANIFEST", json.dumps(str(MANIFEST_PATH)))
        + projection
        + "\n"
        + bridge_catalog
        + "\n}\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            terraform,
            "console",
            "-no-color",
            "-var=enable_azure_mcp_request_mediation=true",
        ],
        cwd=tmp_path,
        input="jsonencode({direct = local.foundry_azure_mcp_specialist_tools, bridge = local.azure_mcp_operation_tools})\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    evaluated = json.loads(json.loads(result.stdout))
    expected_bridge = sorted(
        {
            tool
            for specialist in load_specialist_manifest().specialists
            for tool in specialist.azure_mcp_tools
        }
    )
    assert all(not tools for tools in evaluated["direct"].values())
    assert evaluated["bridge"] == expected_bridge


def test_terraform_stages_executive_without_changing_active_projection(tmp_path):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate specialist projections")

    foundry = _read("infra/terraform/foundry.tf")
    projection = "\n".join(
        _local_block(foundry, name)
        for name in ("foundry_specialist_agent_names", "foundry_specialists_json")
    )
    (tmp_path / "main.tf").write_text(
        """
variable "foundry_agent_name_prefix" { default = "aiops-" }
variable "foundry_agent_name_suffix" { default = "-agent" }
variable "foundry_executive_agent_name_override" { default = "" }
variable "foundry_selective_executive_agent_name" { default = "isolated-executive" }
locals {
  specialists_by_id = { for specialist in jsondecode(file(MANIFEST)).specialists : specialist.id => specialist }
  foundry_specialist_deployment = { for id in keys(local.specialists_by_id) : id => { name = local.foundry_specialist_agent_names[id] } }
  foundry_specialist_instructions = { for id in keys(local.specialists_by_id) : id => "prompt" }
  foundry_specialist_tools = { for id in keys(local.specialists_by_id) : id => [] }
  foundry_azure_mcp_specialist_tools = { for id in keys(local.specialists_by_id) : id => [] }
  foundry_specialist_knowledge_search = { for id in keys(local.specialists_by_id) : id => false }
  foundry_mcp_tool_config = null
  foundry_azure_mcp_tool_config = null
  foundry_ai_search_tool_config = null
""".replace("MANIFEST", json.dumps(str(MANIFEST_PATH)))
        + projection
        + "\n}\n",
        encoding="utf-8",
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    outputs = []
    for selected_name in ("", "isolated-executive"):
        result = subprocess.run(
            [
                terraform, "console", "-no-color",
                f"-var=foundry_executive_agent_name_override={selected_name}",
            ],
            cwd=tmp_path,
            env=environment,
            input="jsonencode({ active = local.foundry_specialist_agent_names, candidate = local.foundry_specialists_json })\n",
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        outputs.append(json.loads(json.loads(result.stdout)))

    staged, selected = outputs
    assert staged["active"]["executive_summary"] == "aiops-executive-summary-agent"
    assert selected["active"]["executive_summary"] == "isolated-executive"
    assert json.loads(staged["candidate"])["executive_summary"]["name"] == "isolated-executive"
    assert staged["candidate"] == selected["candidate"]


def test_terraform_agent_name_projection_reproduces_the_deployed_names():
    manifest = load_specialist_manifest()
    variables = _read("infra/terraform/variables.tf")

    prefix = re.search(
        r'variable "foundry_agent_name_prefix".*?default\s*=\s*"([^"]*)"',
        variables,
        flags=re.DOTALL,
    )
    suffix = re.search(
        r'variable "foundry_agent_name_suffix".*?default\s*=\s*"([^"]*)"',
        variables,
        flags=re.DOTALL,
    )
    assert prefix and suffix

    derived = {
        specialist.id: f"{prefix.group(1)}{specialist.foundry.name}{suffix.group(1)}"
        for specialist in manifest.specialists
    }

    assert len(set(derived.values())) == 12
    # The eight already-deployed agent names must be reproduced exactly so the
    # migration adds four agents instead of orphaning eight.
    assert {
        specialist_id: derived[specialist_id] for specialist_id in LEGACY_SPECIALIST_IDS
    } == {
        "network": "aiops-network-agent",
        "vulnerability": "aiops-vulnerability-agent",
        "patch": "aiops-patch-agent",
        "incident": "aiops-incident-agent",
        "change": "aiops-change-agent",
        "governance": "aiops-governance-agent",
        "remediation": "aiops-remediation-agent",
        "executive_summary": "aiops-executive-summary-agent",
    }


@pytest.mark.parametrize(
    ("override", "isolated"),
    [
        ("", True),
        ("aiops-executive-summary-isolated-agent", True),
        ("AIOPS-EXECUTIVE-SUMMARY-AGENT", False),
        ("aiops-network-agent", False),
        ("operations-copilot", False),
        ("aiops-ontology-curator-agent", False),
        ("custom-legacy-agent", False),
    ],
)
def test_executive_name_override_is_isolated_without_renaming_other_specialists(
    tmp_path, override, isolated
):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate specialist projections")

    foundry = _read("infra/terraform/foundry.tf")
    projection = "\n".join(
        _local_block(foundry, name)
        for name in (
            "foundry_specialist_agent_names",
            "foundry_executive_reserved_names",
            "foundry_executive_name_isolated",
            "foundry_selective_executive_name_isolated",
            "ontology_curator_agent_name",
        )
    )
    (tmp_path / "main.tf").write_text(
        """
variable "foundry_executive_agent_name_override" { type = string }
variable "foundry_selective_executive_agent_name" { type = string }
variable "foundry_agent_name_prefix" { default = "aiops-" }
variable "foundry_agent_name_suffix" { default = "-agent" }
variable "foundry_agent_name" { default = "operations-copilot" }
variable "foundry_specialists" {
  default = { legacy = { name = "custom-legacy-agent", version = "1" } }
}
locals {
  specialists_by_id = { for specialist in jsondecode(file(MANIFEST)).specialists : specialist.id => specialist }
"""
        .replace("MANIFEST", json.dumps(str(MANIFEST_PATH)))
        + projection
        + "\n}\n",
        encoding="utf-8",
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"
    result = subprocess.run(
        [
            terraform,
            "console",
            "-no-color",
            f"-var=foundry_executive_agent_name_override={override}",
            f"-var=foundry_selective_executive_agent_name={override}",
        ],
        cwd=tmp_path,
        env=environment,
        input="jsonencode({ names = local.foundry_specialist_agent_names, isolated = local.foundry_executive_name_isolated, selective_isolated = local.foundry_selective_executive_name_isolated })\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    evaluated = json.loads(json.loads(result.stdout))
    expected_names = {
        specialist.id: f"aiops-{specialist.foundry.name}-agent"
        for specialist in load_specialist_manifest().specialists
    }
    if override:
        expected_names["executive_summary"] = override
    assert evaluated == {
        "names": expected_names,
        "isolated": isolated,
        "selective_isolated": isolated,
    }

    publisher = foundry[foundry.index('resource "terraform_data" "foundry_agent"') :]
    publisher = publisher[: publisher.index('\nresource "', 1)]
    gate = foundry[foundry.index(PROMOTION_GATE_RESOURCE) :]
    assert "condition     = local.foundry_executive_name_isolated" in publisher
    assert "condition     = local.foundry_executive_name_isolated" in gate


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("", True),
        ("executive-isolated-1", True),
        ("invalid/name", False),
        (" invalid", False),
        ("a" * 64, False),
    ],
)
def test_executive_name_override_validates_agent_identifiers(tmp_path, name, valid):
    terraform = shutil.which("terraform")
    if not terraform:
        pytest.skip("Terraform is required to evaluate specialist projections")

    variables = _read("infra/terraform/variables.tf")
    declaration = _hcl_block(
        variables, 'variable "foundry_executive_agent_name_override"'
    )
    (tmp_path / "main.tf").write_text(
        declaration + '\n}\noutput "name" { value = var.foundry_executive_agent_name_override }\n',
        encoding="utf-8",
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TF_VAR_", "TF_CLI_ARGS", "TF_LOG"))
        and key not in {"TF_DATA_DIR", "TF_WORKSPACE"}
    }
    environment["TF_IN_AUTOMATION"] = "1"
    result = subprocess.run(
        [
            terraform,
            "plan",
            "-no-color",
            "-input=false",
            f"-var=foundry_executive_agent_name_override={name}",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert (result.returncode == 0) is valid, result.stderr
    if not valid:
        assert "Invalid value for variable" in result.stderr


# ---------------------------------------------------------------------------
# Container Apps metadata
# ---------------------------------------------------------------------------


def test_container_apps_env_is_manifest_derived_for_all_twelve_specialists():
    container_app = _read("infra/terraform/container_apps.tf")
    container_apps = container_app + _read("infra/terraform/deployment_bindings.tf")

    # The active revision reads the *promoted* mapping, never the candidate
    # deployment projection this plan would publish.
    assert "local.foundry_specialist_activation" in container_apps
    assert "local.foundry_specialist_deployment" not in container_apps
    assert "AIOPS_SPECIALIST_MANIFEST_DIGEST" in container_apps
    assert "for_each = local.api_bootstrap_environment_names" in container_app
    assert "value = local.api_bootstrap_environment[env.value]" in container_app
    assert "local.api_snapshot_specialists_match" in container_app
    # The per-specialist name/version env pairs the API runtime reads must be
    # generated, not hand-listed for eight of twelve specialists.
    hardcoded = sorted(
        specialist_id
        for specialist_id in LOCKED_SPECIALIST_IDS
        if f'"FOUNDRY_{specialist_id.upper()}_AGENT_NAME"' in container_apps
    )

    assert hardcoded == []
    assert 'lookup(var.foundry_specialists, "network"' not in container_apps


def test_legacy_eight_specialist_terraform_inputs_remain_accepted():
    variables = _read("infra/terraform/variables.tf")
    container_apps = _read("infra/terraform/deployment_bindings.tf")

    block = _hcl_block(variables, 'variable "foundry_specialists"')
    for specialist_id in LEGACY_SPECIALIST_IDS:
        assert f"{specialist_id} " in block or f"{specialist_id}=" in block

    # Retained for one migration window: the previous revision's values stay
    # visible to the app so a rollback does not need a Terraform edit.
    assert "FOUNDRY_SPECIALISTS_LEGACY_JSON" in container_apps
    assert "jsonencode(var.foundry_specialists)" in container_apps


# ---------------------------------------------------------------------------
# Offline / live parity gate
# ---------------------------------------------------------------------------


def _parity_module():
    spec = importlib.util.spec_from_file_location(
        "validate_specialist_parity",
        REPO_ROOT / "scripts" / "validate_specialist_parity.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _flatten(value) -> list[str]:
    if isinstance(value, dict):
        return [str(key) for key in value] + [
            item for child in value.values() for item in _flatten(child)
        ]
    if isinstance(value, (list, tuple)):
        return [item for child in value for item in _flatten(child)]
    return [str(value)]


def test_offline_parity_passes_and_reports_only_controlled_identifiers():
    report = _parity_module().run_offline()

    assert report["mode"] == "offline"
    assert report["status"] == "pass"
    assert report["specialist_count"] == 12
    assert report["failures"] == []
    assert sorted(report["specialists"]) == sorted(LOCKED_SPECIALIST_IDS)
    assert all(check["status"] == "pass" for check in report["checks"])


def test_parity_report_never_carries_credentials(monkeypatch):
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "super-secret-value")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "")

    module = _parity_module()
    tokens = " ".join(
        _flatten(module.run_offline()) + _flatten(module.run_live(env={}))
    ).casefold()

    assert "super-secret-value" not in tokens
    for marker in ("client_secret=", "access_token", "authorization", "bearer "):
        assert marker not in tokens


def test_live_parity_without_configuration_is_blocked_not_passed():
    module = _parity_module()

    report = module.run_live(env={})

    assert report["mode"] == "live"
    assert report["status"] == "blocked"
    assert report["reason"] == "live_parity_not_configured"
    assert "FOUNDRY_PROJECT_ENDPOINT" in report["missing_configuration"]
    assert module.exit_code(report) == module.EXIT_BLOCKED == 3
    # A blocked gate must never be reported as a green promotion signal.
    assert module.exit_code(report) != module.EXIT_PASS


def test_live_catalog_comparison_rejects_extra_missing_and_mutation_grants():
    module = _parity_module()

    assert (
        module.compare_grants(
            specialist_id="network",
            server="operations-mcp",
            expected=("network_topology", "hub_dependents"),
            granted=("network_topology", "hub_dependents"),
            live_catalog=("network_topology", "hub_dependents", "unused_tool"),
        )
        == []
    )

    extra = module.compare_grants(
        specialist_id="network",
        server="operations-mcp",
        expected=("network_topology",),
        granted=("network_topology", "hub_dependents"),
        live_catalog=("network_topology", "hub_dependents"),
    )
    missing = module.compare_grants(
        specialist_id="network",
        server="operations-mcp",
        expected=("network_topology", "hub_dependents"),
        granted=("network_topology",),
        live_catalog=("network_topology", "hub_dependents"),
    )
    nonexistent = module.compare_grants(
        specialist_id="network",
        server="operations-mcp",
        expected=("network_topology",),
        granted=("network_topology",),
        live_catalog=("hub_dependents",),
    )
    mutating = module.compare_grants(
        specialist_id="network",
        server="azure-mcp",
        expected=("advisor_recommendation_apply",),
        granted=("advisor_recommendation_apply",),
        live_catalog=("advisor_recommendation_apply",),
    )

    assert [failure["kind"] for failure in extra] == ["extra_grant"]
    assert [failure["kind"] for failure in missing] == ["missing_grant"]
    assert [failure["kind"] for failure in nonexistent] == ["nonexistent_live_tool"]
    assert "mutation_capable_grant" in {failure["kind"] for failure in mutating}
    assert all(
        set(failure) <= {"kind", "specialist", "server", "tools"}
        for failure in extra + missing + nonexistent + mutating
    )


def test_parity_cli_offline_exits_zero_and_live_unconfigured_exits_blocked():
    offline = subprocess.run(
        [sys.executable, "scripts/validate_specialist_parity.py", "--offline"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    live = subprocess.run(
        [sys.executable, "scripts/validate_specialist_parity.py", "--live"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "HOME": str(REPO_ROOT)},
    )

    assert offline.returncode == 0
    assert json.loads(offline.stdout)["status"] == "pass"
    assert live.returncode == 3
    assert json.loads(live.stdout)["status"] == "blocked"


# ---------------------------------------------------------------------------
# Additive rollout ordering
# ---------------------------------------------------------------------------


def test_rollout_creates_immutable_versions_before_any_metadata_switch():
    script = _read("infra/scripts/create-foundry-agent.sh")

    # Textual order inside the catalog branch is the execution order: offline
    # parity gates the run before anything is published, the recursive
    # per-specialist invocation then publishes every new immutable version,
    # the *live* gate validates those exact published versions, and only then
    # is the promotion record written.
    offline_at = script.index('"${parity_validator}" --offline')
    create_at = script.index('FOUNDRY_SPECIALISTS_JSON=""')
    live_at = script.index('"${parity_validator}" --live')
    promote_at = script.index("promotion_record_path")

    assert offline_at < create_at < live_at < promote_at
    assert 'agents/${FOUNDRY_AGENT_NAME}/versions?api-version=' in script
    # Versions are additive: nothing in the rollout may delete or overwrite a
    # published agent version, so the previous one stays selectable.
    assert "-X DELETE" not in script
    assert "rollback_target" in script
    assert "previous_version" in script


def test_runtime_e2e_gates_promotion_on_parity_and_prints_controlled_fields():
    script = _read("infra/scripts/validate-runtime-e2e.sh")

    parity_at = script.index('"$PARITY_VALIDATOR" --offline')
    promotion_at = script.index('"promotion": promotion')

    assert parity_at < promotion_at
    assert "parity_status" in script

    # Controlled output only: the final report carries an allowlist of IDs,
    # statuses, and counts, and no line ever echoes a token or secret.
    report = script[script.index("json.dumps(") : script.rindex("indent=2")]
    printed = set(re.findall(r'"([a-z_]+)":', report))
    assert printed <= {
        "status",
        "promotion",
        "parity_status",
        "specialist_count",
        "ontology_version",
        "hub_count",
        "spoke_count",
        "providers",
    }
    assert not re.search(
        r"^\s*(echo|printf).*(API_TOKEN|auth_header|CLIENT_SECRET|access_token)",
        script,
        flags=re.MULTILINE,
    )


def test_rollout_scripts_have_valid_shell_syntax():
    for script in (
        "infra/scripts/create-foundry-agent.sh",
        "infra/scripts/validate-runtime-e2e.sh",
    ):
        subprocess.run(
            ["bash", "-n", script], cwd=REPO_ROOT, check=True, capture_output=True
        )


# ---------------------------------------------------------------------------
# Promotion boundary: create -> validate -> promote
#
# A candidate version published by *this* apply must not be able to activate
# in the same unvalidated step. The active Container Apps revision may only
# consume a previously validated, persisted provider-ID mapping; without one
# it must fall back to the legacy eight-agent set.
# ---------------------------------------------------------------------------

PROMOTION_GATE_RESOURCE = 'resource "terraform_data" "foundry_specialist_promotion_gate"'


def test_terraform_declares_a_reviewed_validated_promotion_artifact_input():
    variables = _read("infra/terraform/variables.tf")

    assert 'variable "foundry_specialist_promotion_artifact"' in variables
    block = _hcl_block(variables, 'variable "foundry_specialist_promotion_artifact"')
    # Absent by default: a fresh environment must not activate anything the
    # current apply just created.
    assert re.search(r'default\s*=\s*""', block)


def test_promotion_gate_requires_exact_twelve_provider_id_mapping():
    foundry = _read("infra/terraform/foundry.tf")

    assert PROMOTION_GATE_RESOURCE in foundry
    gate = foundry[foundry.index(PROMOTION_GATE_RESOURCE) :]

    # The gate is a real Terraform validation resource, not a comment.
    assert "precondition" in gate
    for local_name in (
        "foundry_promotion_status_ok",
        "foundry_promotion_digest_ok",
        "foundry_promotion_ids_ok",
        "foundry_promotion_ids_complete",
        "foundry_promotion_no_candidate_ids",
    ):
        assert f"  {local_name} = " in foundry
        assert f"local.{local_name}" in gate

    # Exact mapping: the promoted key set must equal the manifest's specialist
    # IDs, and every entry must carry a non-empty provider version ID.
    assert "keys(local.specialists_by_id)" in foundry
    assert "provider_version_id" in foundry
    # The digest ties the validated mapping to the exact reviewed manifest.
    assert "local.specialist_manifest_digest" in foundry


def test_activation_never_uses_a_candidate_synthetic_version():
    foundry = _read("infra/terraform/foundry.tf")

    activation = _local_block(foundry, "foundry_specialist_activation")
    # Synthetic manifest-derived stamps are candidates only; the activated
    # version must be an actual provider version ID.
    assert "foundry_specialist_agent_versions" not in activation
    assert "provider_version_id" in activation
    # ... and a crafted artifact restating a candidate stamp is rejected.
    no_candidate = _local_block(foundry, "foundry_promotion_no_candidate_ids")
    assert "values(local.foundry_specialist_agent_versions)" in no_candidate


def test_activation_falls_back_to_unversioned_legacy_eight_without_artifact():
    foundry = _read("infra/terraform/foundry.tf")

    activation = _local_block(foundry, "foundry_specialist_activation")
    assert "local.foundry_promotion_validated" in activation
    assert "var.foundry_specialists" in activation
    assert "legacy_unversioned" in activation
    assert 'version = ""' in activation


def test_container_app_revision_depends_on_the_promotion_gate():
    container_apps = _read("infra/terraform/container_apps.tf")
    bindings = _read("infra/terraform/deployment_bindings.tf")

    api = container_apps[container_apps.index('resource "azurerm_container_app" "api"') :]
    depends_on = api[api.index("depends_on = [") : api.index("]", api.index("depends_on = ["))]

    assert "terraform_data.foundry_specialist_promotion_gate" in depends_on
    # The activation source is observable on the running revision.
    assert "local.api_snapshot_specialists_match" in container_apps
    assert "AIOPS_SPECIALIST_ACTIVATION_SOURCE" in bindings
    assert "local.foundry_specialist_activation_source" in bindings


def test_foundry_rollout_retriggers_for_promotion_path_and_gate_implementation():
    foundry = _read("infra/terraform/foundry.tf")
    rollout = foundry[
        foundry.index('resource "terraform_data" "foundry_agent"') :
        foundry.index(PROMOTION_GATE_RESOURCE)
    ]
    triggers = rollout[
        rollout.index("triggers_replace = {") :
        rollout.index("\n  }", rollout.index("triggers_replace = {"))
    ]

    assert "promotion_artifact" in triggers
    assert "local.foundry_promotion_artifact_path" in triggers
    assert "rollout_script" in triggers
    assert "create-foundry-agent.sh" in triggers
    assert "parity_validator" in triggers
    assert "validate_specialist_parity.py" in triggers
    assert triggers.count("filesha256(") >= 2


def test_candidate_publication_is_explicitly_staged_and_safe_by_default():
    variables = _read("infra/terraform/variables.tf")
    foundry = _read("infra/terraform/foundry.tf")

    publish = _hcl_block(
        variables, 'variable "enable_foundry_specialist_candidate_publish"'
    )
    verified = _hcl_block(
        variables, 'variable "foundry_version_pinning_runtime_verified"'
    )
    assert re.search(r"default\s*=\s*false", publish)
    assert re.search(r"default\s*=\s*false", verified)

    rollout = foundry[
        foundry.index('resource "terraform_data" "foundry_agent"') :
        foundry.index(PROMOTION_GATE_RESOURCE)
    ]
    assert (
        "var.create_foundry_agent && var.enable_foundry_specialist_candidate_publish"
        in rollout
    )
    assert "var.foundry_version_pinning_runtime_verified" in rollout
    assert "azurerm_container_app.api" in rollout


def test_activation_selector_supports_validated_active_and_rollback_maps():
    variables = _read("infra/terraform/variables.tf")
    foundry = _read("infra/terraform/foundry.tf")

    selector = _hcl_block(
        variables, 'variable "foundry_specialist_activation_target"'
    )
    assert '"preserve"' in selector
    assert '"legacy"' in selector
    assert '"active"' in selector
    assert '"rollback"' in selector
    assert re.search(r'default\s*=\s*"preserve"', selector)

    activation = _local_block(foundry, "foundry_specialist_activation")
    assert "foundry_specialist_activation_target" in activation
    assert "foundry_promoted_agents" in activation
    assert "foundry_rollback_agents" in activation
    assert "provider_version_id" in activation

    for local_name in (
        "foundry_promoted_coordinator",
        "foundry_coordinator_validated",
        "foundry_rollback_ids_ok",
        "foundry_rollback_ids_complete",
        "foundry_rollback_no_candidate_ids",
        "foundry_rollback_coordinator_validated",
        "foundry_rollback_validated",
        "foundry_activation_selection_valid",
        "foundry_coordinator_activation",
    ):
        assert f"  {local_name} = " in foundry


def test_promotion_gate_validates_only_the_mapping_selected_for_activation():
    foundry = _read("infra/terraform/foundry.tf")
    gate = foundry[foundry.index(PROMOTION_GATE_RESOURCE) :]

    active_guard = (
        'lower(var.foundry_specialist_activation_target) != "active" ||'
    )
    rollback_guard = (
        'lower(var.foundry_specialist_activation_target) != "rollback" ||'
    )
    assert gate.count(active_guard) >= 5
    assert rollback_guard in gate
    assert "local.foundry_rollback_status_ok" in gate
    assert "local.foundry_rollback_digest_ok" in gate
    assert "local.foundry_rollback_ids_complete" in gate
    assert "local.foundry_rollback_coordinator_validated" in gate


def test_pinned_activation_emits_the_validated_shared_coordinator_version():
    foundry = _read("infra/terraform/foundry.tf")
    bindings = _read("infra/terraform/deployment_bindings.tf")

    coordinator = _local_block(foundry, "foundry_coordinator_activation")
    assert "foundry_promoted_coordinator" in coordinator
    assert "foundry_rollback_coordinator" in coordinator
    assert "provider_version_id" in coordinator
    assert 'version = ""' in coordinator
    assert "FOUNDRY_AGENT_VERSION = local.foundry_coordinator_activation.version" in bindings
    assert 'local.foundry_coordinator_activation.version == "" ? {}' in bindings


def test_rollback_rotation_uses_an_explicit_stable_epoch():
    variables = _read("infra/terraform/variables.tf")
    foundry = _read("infra/terraform/foundry.tf")

    rotate = _hcl_block(
        variables, 'variable "foundry_specialist_rollback_rotation"'
    )
    assert re.search(r'default\s*=\s*""', rotate)
    assert "FOUNDRY_ROLLBACK_ROTATION" in foundry
    assert "rollback_rotation" in foundry


def test_legacy_migration_does_not_send_synthetic_versions():
    foundry = _read("infra/terraform/foundry.tf")
    bindings = _read("infra/terraform/deployment_bindings.tf")

    activation = _local_block(foundry, "foundry_specialist_activation")
    assert 'version = ""' in activation
    assert "legacy_unversioned" in activation
    assert "foundry_specialist_agent_versions" not in activation

    version_env = bindings[
        bindings.index('"FOUNDRY_${upper(id)}_AGENT_VERSION"') - 180 :
        bindings.index('"FOUNDRY_${upper(id)}_AGENT_VERSION"') + 180
    ]
    assert 'if agent.version != ""' in version_env
    assert "AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED" in bindings


# ---------------------------------------------------------------------------
# Actual immutable provider IDs captured from create/version responses
# ---------------------------------------------------------------------------

CREATE_AGENT_SCRIPT = REPO_ROOT / "infra" / "scripts" / "create-foundry-agent.sh"

_CURL_STUB = """#!/usr/bin/env bash
set -eu
input=$(cat)
if [ -n "${STUB_CURL_INPUT_LOG:-}" ]; then printf '%s\\n' "$input" >>"$STUB_CURL_INPUT_LOG"; fi
if [ -n "${STUB_CURL_ARGS_LOG:-}" ]; then printf '%s\\n' "$@" >>"$STUB_CURL_ARGS_LOG"; fi
for arg in "$@"; do
  case "$arg" in
    *login.microsoftonline.com*)
      printf '%s' '{"access_token": "stub-token"}'
      exit 0
      ;;
  esac
done
printf 'create\\n' >>"$STUB_CREATE_LOG"
n=$(wc -l <"$STUB_CREATE_LOG" | tr -d ' ')
out=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "-o" ]; then out="$arg"; fi
  if [ "$prev" = "-d" ] && [ -n "${STUB_BODY_LOG:-}" ]; then
    printf '%s\\n' "$arg" >>"$STUB_BODY_LOG"
  fi
  prev="$arg"
done
if [ "${STUB_CONFLICT_ON_CREATE:-0}" = "1" ] && [ "$n" = "1" ]; then
  if [ -n "$out" ]; then printf '%s' '{}' >"$out"; fi
  printf '%s' '409'
  exit 0
fi
if [ -n "$out" ]; then
  sed "s/__N__/${n}/g; s/\\"name\\": \\"agent\\"/\\"name\\": \\"${FOUNDRY_AGENT_NAME}\\"/g" "$STUB_RESPONSE_FILE" >"$out"
fi
printf '%s' "${STUB_HTTP_STATUS:-201}"
"""

_AZ_STUB = """#!/usr/bin/env bash
set -eu
case "$1 $2" in
  "account show") printf '%s\\n' "${STUB_AZ_TENANT:-tenant}" ;;
  "account get-access-token") printf '%s\\n' "stub-token" ;;
  *) exit 1 ;;
esac
"""

_VALIDATOR_STUB = """import json, os, sys

mode = sys.argv[1] if len(sys.argv) > 1 else "--offline"
if mode == "--selftest":
    sys.exit(int(os.environ.get("STUB_SELFTEST_EXIT", "0")))
if mode == "--offline":
    sys.exit(int(os.environ.get("STUB_OFFLINE_EXIT", "0")))
log = os.environ.get("STUB_LIVE_LOG")
if log:
    mapping_path = os.environ.get("FOUNDRY_CANDIDATE_MAPPING", "")
    payload = {
        "argv": sys.argv[1:],
        "mapping_path": mapping_path,
        "executive_prompt_sha256": os.environ.get("FOUNDRY_EXPECTED_EXECUTIVE_PROMPT_SHA256", ""),
    }
    if mapping_path and os.path.exists(mapping_path):
        payload["mapping"] = json.load(open(mapping_path, encoding="utf-8"))
    with open(log, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
for variable in ("STUB_MUTATE_CANDIDATE", "STUB_MUTATE_BASELINE"):
    path = os.environ.get(variable)
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(" ")
if os.environ.get("STUB_REMOVE_BASELINE"):
    os.unlink(os.environ["STUB_REMOVE_BASELINE"])
sys.exit(int(os.environ.get("STUB_LIVE_EXIT", "0")))
"""


def _rollout_fixture(tmp_path, *, response: dict, specialists: dict | None = None):
    """Build a stubbed environment for infra/scripts/create-foundry-agent.sh."""

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(_CURL_STUB, encoding="utf-8")
    curl.chmod(0o755)
    az = bin_dir / "az"
    az.write_text(_AZ_STUB, encoding="utf-8")
    az.chmod(0o755)

    response_file = tmp_path / "response.json"
    response_file.write_text(json.dumps(response), encoding="utf-8")

    validator = tmp_path / "stub_validator.py"
    validator.write_text(_VALIDATOR_STUB, encoding="utf-8")

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path),
        "FOUNDRY_PROJECT_ENDPOINT": "https://example.services.ai.azure.com/api/projects/ops",
        "FOUNDRY_AGENT_NAME": "operations-copilot",
        "FOUNDRY_AGENT_MODEL": "gpt-5-4-mini",
        "FOUNDRY_AGENT_PROMPT": "prompt",
        "AZURE_TENANT_ID": "tenant",
        "AZURE_CLIENT_ID": "client",
        "AZURE_CLIENT_SECRET": "secret",
        "STUB_CREATE_LOG": str(tmp_path / "create.log"),
        "STUB_RESPONSE_FILE": str(response_file),
        "STUB_LIVE_LOG": str(tmp_path / "live.json"),
        "FOUNDRY_PARITY_VALIDATOR": str(validator),
        "FOUNDRY_PARITY_PYTHON": sys.executable,
        "FOUNDRY_SPECIALIST_MANIFEST_DIGEST": "digest-abc",
        "FOUNDRY_SPECIALIST_RELEASE": "2026.09",
    }
    (tmp_path / "create.log").write_text("", encoding="utf-8")

    if specialists is not None:
        env["FOUNDRY_SPECIALISTS_JSON"] = json.dumps(specialists)
    return env


def _run_rollout(env, tmp_path):
    return subprocess.run(
        [str(CREATE_AGENT_SCRIPT)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _twelve_specialists():
    manifest = load_specialist_manifest()
    return {
        specialist.id: {
            "name": f"aiops-{specialist.foundry.name}-agent",
            "version": f"2026.09.{specialist.foundry.version}",
            "model": "gpt-5-4-mini",
            "prompt": "role prompt",
            "tools": [],
        }
        for specialist in manifest.specialists
    }


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize(
    "tools",
    [None, [], [{"type": "function", "name": "synthetic_function"}]],
)
def test_foundry_publish_requests_preserve_exact_tool_configuration(
    tmp_path, existing, tools
):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    body_log = tmp_path / "bodies.jsonl"
    env["STUB_BODY_LOG"] = str(body_log)
    if existing:
        env["STUB_CONFLICT_ON_CREATE"] = "1"
    if tools is not None:
        env["FOUNDRY_AGENT_TOOLS_JSON_B64"] = base64.b64encode(
            json.dumps(tools).encode()
        ).decode()

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    bodies = [
        json.loads(line)
        for line in body_log.read_text(encoding="utf-8").splitlines()
    ]
    assert len(bodies) == (2 if existing else 1)
    assert all(body["definition"]["tools"] == (tools or []) for body in bodies)


def test_create_only_executive_records_a_new_immutable_version(tmp_path):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_NAME": "isolated-executive",
            "FOUNDRY_AGENT_SPECIALIST_ID": "executive_summary",
            "FOUNDRY_REQUIRE_NEW_AGENT": "1",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8") == "executive_summary\tisolated-executive\t1\t\n"
    assert (tmp_path / "create.log").read_text(encoding="utf-8").splitlines() == ["create"]


def test_publisher_does_not_pass_credentials_in_curl_arguments(tmp_path):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    inputs = tmp_path / "curl-inputs"
    arguments = tmp_path / "curl-arguments"
    env.update({"STUB_CURL_INPUT_LOG": str(inputs), "STUB_CURL_ARGS_LOG": str(arguments)})

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert inputs.read_text(encoding="utf-8").splitlines() == [
        "secret",
        "Authorization: Bearer stub-token",
    ]
    assert "secret" not in arguments.read_text(encoding="utf-8").replace("client_secret@-", "")
    assert "stub-token" not in arguments.read_text(encoding="utf-8")


def test_create_only_uses_setup_matching_cli_identity_without_client_secret(tmp_path):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    inputs = tmp_path / "curl-inputs"
    env.update(
        {
            "FOUNDRY_REQUIRE_NEW_AGENT": "1",
            "FOUNDRY_AUTH_MODE": "azure_cli",
            "STUB_CURL_INPUT_LOG": str(inputs),
        }
    )
    env.pop("AZURE_CLIENT_ID")
    env.pop("AZURE_CLIENT_SECRET")

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert inputs.read_text(encoding="utf-8").splitlines() == [
        "Authorization: Bearer stub-token"
    ]
    assert (tmp_path / "create.log").read_text(encoding="utf-8").splitlines() == ["create"]


@pytest.mark.parametrize(
    ("require_new", "tenant", "expected_error"),
    [
        ("1", "other-tenant", "tenant does not match"),
        ("0", "tenant", "requires create-only mode"),
    ],
)
def test_cli_auth_refuses_unmatched_tenant_or_catalog_mutation(
    tmp_path, require_new, tenant, expected_error
):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    env.update(
        {
            "FOUNDRY_REQUIRE_NEW_AGENT": require_new,
            "FOUNDRY_AUTH_MODE": "azure_cli",
            "STUB_AZ_TENANT": tenant,
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert expected_error in result.stderr
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


def test_create_only_executive_never_adds_a_version_on_conflict(tmp_path):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_SPECIALIST_ID": "executive_summary",
            "FOUNDRY_REQUIRE_NEW_AGENT": "1",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
            "STUB_CONFLICT_ON_CREATE": "1",
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert "will not add a version" in result.stderr
    assert (tmp_path / "create.log").read_text(encoding="utf-8").splitlines() == ["create"]
    assert not record.exists()


def test_create_only_fails_immediately_on_denied_request(tmp_path):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    env.update({"FOUNDRY_REQUIRE_NEW_AGENT": "1", "STUB_HTTP_STATUS": "403"})

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert "HTTP 403" in result.stderr
    assert (tmp_path / "create.log").read_text(encoding="utf-8").splitlines() == ["create"]


@pytest.mark.parametrize("require_new", ["1", "invalid"])
def test_create_only_rejects_catalogs_and_invalid_flags_before_publication(
    tmp_path, require_new
):
    env = _rollout_fixture(
        tmp_path, response={"name": "agent", "version": "1"}, specialists=_twelve_specialists()
    )
    env["FOUNDRY_REQUIRE_NEW_AGENT"] = require_new

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize(
    "encoded",
    [
        base64.b64encode(
            json.dumps([{"type": "mcp", "server_label": "operations-mcp"}]).encode()
        ).decode(),
        base64.b64encode(b"null").decode(),
        "invalid-base64!",
    ],
)
def test_foundry_rejects_executive_with_tools_before_publication(tmp_path, encoded):
    env = _rollout_fixture(tmp_path, response={"name": "agent", "version": "1"})
    env["FOUNDRY_AGENT_SPECIALIST_ID"] = "executive_summary"
    env["FOUNDRY_AGENT_TOOLS_JSON_B64"] = encoded

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert "executive_summary" in result.stderr
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


def test_foundry_rejects_unsafe_executive_catalog_before_any_publication(tmp_path):
    specialists = _twelve_specialists()
    specialists["executive_summary"]["tools"] = [{"type": "mcp"}]
    env = _rollout_fixture(
        tmp_path, response={"name": "agent", "version": "1"}, specialists=specialists
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert "executive_summary" in result.stderr
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


def test_create_agent_records_version_from_foundry_agent_envelope(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={
            "name": "aiops-network-agent",
            "id": "opaque-agent-id",
            "versions": {
                "latest": {
                    "name": "aiops-network-agent",
                    "id": "opaque-version-object-id",
                    "version": "prov-__N__",
                }
            },
        },
    )
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_NAME": "aiops-network-agent",
            "FOUNDRY_AGENT_SPECIALIST_ID": "network",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").strip().split("\t")[2] == "prov-1"


@pytest.mark.parametrize(
    "response",
    [
        {"name": "aiops-network-agent", "id": "opaque-agent-id"},
        {"name": "different-agent", "version": "1"},
        {
            "name": "aiops-network-agent",
            "id": "/agents/different-agent/versions/1",
        },
        {
            "name": "aiops-network-agent",
            "id": "opaque-agent-id",
            "versions": {"latest": {"name": "different-agent", "version": "1"}},
        },
        {
            "name": "different-agent",
            "id": "opaque-agent-id",
            "versions": {"latest": {"name": "aiops-network-agent", "version": "1"}},
        },
        {
            "name": "aiops-network-agent",
            "id": "opaque-agent-id",
            "versions": {"latest": {"name": "aiops-network-agent", "id": "opaque-id"}},
        },
    ],
)
def test_create_agent_rejects_ambiguous_envelope_or_bare_id(tmp_path, response):
    env = _rollout_fixture(tmp_path, response=response)
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_NAME": "aiops-network-agent",
            "FOUNDRY_AGENT_SPECIALIST_ID": "network",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert "provider version id" in result.stderr.casefold()
    assert not record.exists() or record.read_text(encoding="utf-8").strip() == ""


def test_create_agent_records_the_actual_provider_version_id(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={
            "name": "aiops-network-agent",
            "version": "prov-__N__",
            "id": "/agents/aiops-network-agent/versions/prov-__N__",
        },
    )
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_NAME": "aiops-network-agent",
            "FOUNDRY_AGENT_SPECIALIST_ID": "network",
            "FOUNDRY_AGENT_VERSION": "2026.09.1",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    row = record.read_text(encoding="utf-8").strip().split("\t")
    # id/name/actual provider version id/candidate contract stamp
    assert row[0] == "network"
    assert row[1] == "aiops-network-agent"
    assert row[2] == "prov-1"
    assert row[3] == "2026.09.1"
    # The synthetic manifest stamp is never stored as the provider ID.
    assert row[2] != row[3]


def test_create_agent_normalizes_a_path_shaped_provider_id(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={
            "name": "aiops-network-agent",
            "id": "/agents/aiops-network-agent/versions/prov-__N__",
        },
    )
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_NAME": "aiops-network-agent",
            "FOUNDRY_AGENT_SPECIALIST_ID": "network",
            "FOUNDRY_AGENT_VERSION": "2026.09.1",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").strip().split("\t")[2] == "prov-1"


def test_create_agent_normalizes_a_path_shaped_version_field(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={
            "name": "aiops-network-agent",
            "version": "agents/aiops-network-agent/versions/prov-__N__",
            "id": "/agents/aiops-network-agent/versions/prov-__N__",
        },
    )
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_NAME": "aiops-network-agent",
            "FOUNDRY_AGENT_SPECIALIST_ID": "network",
            "FOUNDRY_AGENT_VERSION": "2026.09.1",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert record.read_text(encoding="utf-8").strip().split("\t")[2] == "prov-1"


@pytest.mark.parametrize(
    "response",
    [
        {"name": "aiops-network-agent"},
        {"name": "aiops-network-agent", "id": "/agents/aiops-network-agent"},
        {"name": "aiops-network-agent", "version": ""},
        {"name": "aiops-network-agent", "version": {"nested": "no"}},
        {"name": "aiops-network-agent", "version": "has space"},
        {"name": "aiops-network-agent", "version": "LATEST"},
        {"name": "aiops-network-agent", "id": "/agents/aiops-network-agent/versions/latest"},
    ],
)
def test_create_agent_fails_closed_without_a_usable_provider_version_id(
    tmp_path, response
):
    env = _rollout_fixture(tmp_path, response=response)
    record = tmp_path / "versions.tsv"
    env.update(
        {
            "FOUNDRY_AGENT_NAME": "aiops-network-agent",
            "FOUNDRY_AGENT_SPECIALIST_ID": "network",
            "FOUNDRY_AGENT_VERSION": "2026.09.1",
            "FOUNDRY_AGENT_VERSION_RECORD": str(record),
        }
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert "provider version id" in result.stderr.casefold()
    assert not record.exists() or record.read_text(encoding="utf-8").strip() == ""


def test_rollout_validates_and_promotes_only_actual_provider_ids(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    promotion = tmp_path / "promotion.json"
    previous = {
        specialist_id: {
            "agent_name": f"aiops-{specialist_id}-agent",
            "provider_version_id": f"old-{specialist_id}",
        }
        for specialist_id in LEGACY_SPECIALIST_IDS
    }
    promotion.write_text(
        json.dumps(
            {
                "status": "validated",
                "promotion": "promoted",
                "manifest_digest": "digest-old",
                "agents": previous,
                "coordinator": {
                    "agent_name": "operations-copilot",
                    "provider_version_id": "old-coordinator",
                },
            }
        ),
        encoding="utf-8",
    )
    env["FOUNDRY_PROMOTION_RECORD"] = str(promotion)

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr

    # The live gate validated the exact captured provider IDs, not "latest".
    live = json.loads((tmp_path / "live.json").read_text(encoding="utf-8"))
    assert live["mapping_path"]
    mapping = live["mapping"]["agents"]
    assert sorted(mapping) == sorted(LOCKED_SPECIALIST_IDS)
    assert all(
        entry["provider_version_id"].startswith("prov-") for entry in mapping.values()
    )
    assert len({entry["provider_version_id"] for entry in mapping.values()}) == 12
    assert live["mapping"]["coordinator"]["provider_version_id"].startswith("prov-")

    record = json.loads(promotion.read_text(encoding="utf-8"))
    assert record["status"] == "validated"
    assert record["promotion"] == "promoted"
    assert record["manifest_digest"] == "digest-abc"
    assert sorted(record["agents"]) == sorted(LOCKED_SPECIALIST_IDS)
    assert record["coordinator"]["agent_name"] == "operations-copilot"
    assert record["coordinator"]["provider_version_id"].startswith("prov-")
    assert all(
        entry["provider_version_id"].startswith("prov-")
        for entry in record["agents"].values()
    )
    # No synthetic release label is ever promoted as a provider ID.
    assert all(
        not entry["provider_version_id"].startswith("2026.")
        for entry in record["agents"].values()
    )
    # The previously promoted mapping is retained as the rollback target.
    assert record["rollback_target"] == previous
    assert record["rollback_coordinator"]["provider_version_id"] == "old-coordinator"
    assert record["rollback_manifest_digest"] == "digest-old"


def _selective_executive_fixture(tmp_path):
    specialists = _twelve_specialists()
    previous_agents = {
        specialist_id: {
            "agent_name": specialist["name"],
            "provider_version_id": f"old-{specialist_id}",
        }
        for specialist_id, specialist in specialists.items()
    }
    specialists["executive_summary"]["name"] = "isolated-executive"
    env = _rollout_fixture(
        tmp_path, response={"name": "agent", "version": "1"}, specialists=specialists
    )
    promotion = tmp_path / "promotion.json"
    baseline = {
        "status": "validated",
        "promotion": "promoted",
        "manifest_digest": "previous-digest",
        "agents": previous_agents,
        "coordinator": {
            "agent_name": "operations-copilot",
            "provider_version_id": "old-coordinator",
        },
    }
    promotion.write_text(json.dumps(baseline), encoding="utf-8")
    candidate = tmp_path / "selective-candidate.json"
    env.update(
        {
            "FOUNDRY_PROMOTION_RECORD": str(promotion),
            "FOUNDRY_CANDIDATE_RECORD": str(candidate),
            "FOUNDRY_SPECIALIST_MANIFEST_DIGEST": hashlib.sha256(
                MANIFEST_PATH.read_bytes()
            ).hexdigest(),
            "FOUNDRY_MODEL_DEPLOYMENT_NAME": "gpt-5-4-mini",
            "FOUNDRY_SELECTIVE_EXECUTIVE_PROVIDER_VERSION": "provider-7",
        }
    )
    return env, baseline, promotion, candidate


@pytest.mark.parametrize("live_exit", ["1", "3"])
def test_selective_executive_hold_preserves_the_existing_promotion(tmp_path, live_exit):
    env, baseline, promotion, candidate = _selective_executive_fixture(tmp_path)
    original = promotion.read_bytes()
    env["STUB_LIVE_EXIT"] = live_exit

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert promotion.read_bytes() == original
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""
    staged = json.loads(candidate.read_text(encoding="utf-8"))
    assert staged["status"] == "candidate"
    assert staged["coordinator"] == baseline["coordinator"]
    assert {
        key: value for key, value in staged["agents"].items()
        if key != "executive_summary"
    } == {
        key: value for key, value in baseline["agents"].items()
        if key != "executive_summary"
    }
    assert staged["agents"]["executive_summary"]["agent_name"] == "isolated-executive"
    assert staged["agents"]["executive_summary"]["provider_version_id"] == "provider-7"
    live = json.loads((tmp_path / "live.json").read_text(encoding="utf-8"))
    assert live["mapping"] == staged
    assert live["executive_prompt_sha256"] == hashlib.sha256(b"role prompt").hexdigest()


def test_selective_executive_promotes_only_after_full_parity(tmp_path):
    env, baseline, promotion, _candidate = _selective_executive_fixture(tmp_path)

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""
    record = json.loads(promotion.read_text(encoding="utf-8"))
    assert record["status"] == "validated"
    assert record["parity"] == {"offline": "pass", "live": "pass"}
    assert record["rollback_target"] == baseline["agents"]
    assert record["rollback_coordinator"] == baseline["coordinator"]
    assert record["rollback_manifest_digest"] == baseline["manifest_digest"]
    assert record["coordinator"] == baseline["coordinator"]
    for specialist_id, entry in baseline["agents"].items():
        if specialist_id != "executive_summary":
            assert record["agents"][specialist_id] == entry
    assert record["agents"]["executive_summary"]["provider_version_id"] == "provider-7"


@pytest.mark.parametrize("live_exit", ["0", "1", "3"])
def test_selective_executive_revalidates_an_already_promoted_candidate(
    tmp_path, live_exit
):
    env, _baseline, promotion, candidate = _selective_executive_fixture(tmp_path)
    first = _run_rollout(env, tmp_path)
    assert first.returncode == 0, first.stderr
    promoted = promotion.read_bytes()
    staged = candidate.read_bytes()
    (tmp_path / "live.json").unlink()
    env["STUB_LIVE_EXIT"] = live_exit

    result = _run_rollout(env, tmp_path)

    assert (result.returncode == 0) == (live_exit == "0"), result.stderr
    assert (tmp_path / "live.json").exists()
    assert promotion.read_bytes() == promoted
    assert candidate.read_bytes() == staged
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


def test_selective_executive_revalidation_rejects_a_changed_prompt(tmp_path):
    env, _baseline, promotion, candidate = _selective_executive_fixture(tmp_path)
    first = _run_rollout(env, tmp_path)
    assert first.returncode == 0, first.stderr
    promoted = promotion.read_bytes()
    staged = candidate.read_bytes()
    specialists = json.loads(env["FOUNDRY_SPECIALISTS_JSON"])
    specialists["executive_summary"]["prompt"] = "different prompt"
    env["FOUNDRY_SPECIALISTS_JSON"] = json.dumps(specialists)

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert promotion.read_bytes() == promoted
    assert candidate.read_bytes() == staged
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("change", ["candidate", "missing_candidate", "rotation"])
def test_selective_executive_revalidation_preserves_promotion_provenance(
    tmp_path, change
):
    env, _baseline, promotion, candidate = _selective_executive_fixture(tmp_path)
    first = _run_rollout(env, tmp_path)
    assert first.returncode == 0, first.stderr
    promoted = promotion.read_bytes()
    if change == "candidate":
        candidate.write_bytes(candidate.read_bytes() + b" ")
    elif change == "missing_candidate":
        candidate.unlink()
    else:
        env["FOUNDRY_ROLLBACK_ROTATION"] = "new-rotation"

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert promotion.read_bytes() == promoted
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("already_promoted", [False, True])
def test_selective_executive_rejects_baseline_removal_during_validation(
    tmp_path, already_promoted
):
    env, _baseline, promotion, _candidate = _selective_executive_fixture(tmp_path)
    if already_promoted:
        first = _run_rollout(env, tmp_path)
        assert first.returncode == 0, first.stderr
    env["STUB_REMOVE_BASELINE"] = str(promotion)

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert not promotion.exists()
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize(
    "invalid",
    ["latest", "shared_name", "wrong_agent", "held_baseline", "missing_agent",
     "wrong_manifest", "same_record", "missing_validator", "existing_candidate"],
)
def test_selective_executive_rejects_unreviewed_inputs_without_publication(
    tmp_path, invalid
):
    env, baseline, promotion, candidate = _selective_executive_fixture(tmp_path)
    specialists = json.loads(env["FOUNDRY_SPECIALISTS_JSON"])
    if invalid == "latest":
        env["FOUNDRY_SELECTIVE_EXECUTIVE_PROVIDER_VERSION"] = "LATEST"
    elif invalid == "shared_name":
        specialists["executive_summary"]["name"] = baseline["agents"]["network"]["agent_name"]
    elif invalid == "wrong_agent":
        baseline["agents"]["network"]["agent_name"] = "other-network"
    elif invalid == "held_baseline":
        baseline["status"] = "held"
    elif invalid == "missing_agent":
        baseline["agents"].pop("network")
    elif invalid == "wrong_manifest":
        env["FOUNDRY_SPECIALIST_MANIFEST_DIGEST"] = "wrong"
    elif invalid == "same_record":
        env["FOUNDRY_CANDIDATE_RECORD"] = str(promotion)
    elif invalid == "missing_validator":
        env["STUB_SELFTEST_EXIT"] = "9"
    elif invalid == "existing_candidate":
        candidate.write_text('{"existing": true}', encoding="utf-8")
    env["FOUNDRY_SPECIALISTS_JSON"] = json.dumps(specialists)
    promotion.write_text(json.dumps(baseline), encoding="utf-8")
    original = promotion.read_bytes()

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert promotion.read_bytes() == original
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""
    if invalid == "existing_candidate":
        assert candidate.read_text(encoding="utf-8") == '{"existing": true}'
    else:
        assert not candidate.exists()


@pytest.mark.parametrize("already_promoted", [False, True])
@pytest.mark.parametrize("changed", ["candidate", "baseline"])
def test_selective_executive_rejects_changes_during_live_validation(
    tmp_path, changed, already_promoted
):
    env, _baseline, promotion, candidate = _selective_executive_fixture(tmp_path)
    if already_promoted:
        first = _run_rollout(env, tmp_path)
        assert first.returncode == 0, first.stderr
    env[f"STUB_MUTATE_{changed.upper()}"] = str(
        candidate if changed == "candidate" else promotion
    )

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert f"{changed} changed during validation" in result.stderr
    assert json.loads(promotion.read_text(encoding="utf-8"))["promotion"] == "promoted"
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


def test_later_publications_do_not_advance_rollback_without_explicit_rotation(
    tmp_path,
):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    promotion = tmp_path / "promotion.json"
    stable_rollback = {
        specialist_id: {
            "agent_name": f"aiops-{specialist_id}-agent",
            "provider_version_id": f"rollback-{specialist_id}",
        }
        for specialist_id in LOCKED_SPECIALIST_IDS
    }
    stable_coordinator = {
        "agent_name": "operations-copilot",
        "provider_version_id": "rollback-coordinator",
    }
    current_active = {
        specialist_id: {
            "agent_name": f"aiops-{specialist_id}-agent",
            "provider_version_id": f"active-{specialist_id}",
        }
        for specialist_id in LOCKED_SPECIALIST_IDS
    }
    current_coordinator = {
        "agent_name": "operations-copilot",
        "provider_version_id": "active-coordinator",
    }
    promotion.write_text(
        json.dumps(
            {
                "status": "validated",
                "promotion": "promoted",
                "manifest_digest": "digest-abc",
                "agents": current_active,
                "coordinator": current_coordinator,
                "rollback_target": stable_rollback,
                "rollback_coordinator": stable_coordinator,
                "rollback_manifest_digest": "digest-abc",
            }
        ),
        encoding="utf-8",
    )
    env["FOUNDRY_PROMOTION_RECORD"] = str(promotion)

    first = _run_rollout(env, tmp_path)
    second = _run_rollout(env, tmp_path)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    record = json.loads(promotion.read_text(encoding="utf-8"))
    assert record["rollback_target"] == stable_rollback
    assert record["rollback_coordinator"] == stable_coordinator


def test_corrupt_promotion_artifact_halts_without_publish_or_overwrite(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    promotion = tmp_path / "promotion.json"
    corrupt = '{"status":"validated","agents":'
    promotion.write_text(corrupt, encoding="utf-8")
    env["FOUNDRY_PROMOTION_RECORD"] = str(promotion)

    result = _run_rollout(env, tmp_path)

    assert result.returncode != 0
    assert "promotion artifact" in result.stderr.casefold()
    assert promotion.read_text(encoding="utf-8") == corrupt
    assert (tmp_path / "create.log").read_text(encoding="utf-8") == ""


def test_promotion_artifact_is_replaced_atomically():
    script = _read("infra/scripts/create-foundry-agent.sh")
    writer = script[script.index("promotion_record_path =") :]

    assert "tempfile.NamedTemporaryFile" in writer
    assert "os.replace(" in writer
    assert "promotion_record_path.write_text" not in writer


def test_new_rotation_epoch_advances_rollback_once(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    promotion = tmp_path / "promotion.json"
    active = {
        specialist_id: {
            "agent_name": f"aiops-{specialist_id}-agent",
            "provider_version_id": f"active-{specialist_id}",
        }
        for specialist_id in LOCKED_SPECIALIST_IDS
    }
    coordinator = {
        "agent_name": "operations-copilot",
        "provider_version_id": "active-coordinator",
    }
    promotion.write_text(
        json.dumps(
            {
                "status": "validated",
                "promotion": "promoted",
                "manifest_digest": "digest-abc",
                "agents": active,
                "coordinator": coordinator,
                "rollback_target": {},
                "rollback_coordinator": {},
                "rollback_manifest_digest": "",
            }
        ),
        encoding="utf-8",
    )
    env.update(
        {
            "FOUNDRY_PROMOTION_RECORD": str(promotion),
            "FOUNDRY_ROLLBACK_ROTATION": "epoch-2",
        }
    )

    first = _run_rollout(env, tmp_path)
    after_first = json.loads(promotion.read_text(encoding="utf-8"))
    second = _run_rollout(env, tmp_path)
    after_second = json.loads(promotion.read_text(encoding="utf-8"))

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert after_first["rollback_target"] == active
    assert after_first["rollback_coordinator"] == coordinator
    assert after_first["rollback_rotation"] == "epoch-2"
    assert after_second["rollback_target"] == active
    assert after_second["rollback_coordinator"] == coordinator


def test_blocked_live_parity_holds_promotion_and_preserves_the_validated_mapping(
    tmp_path,
):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    env["STUB_LIVE_EXIT"] = "3"
    promotion = tmp_path / "promotion.json"
    previous = {
        specialist_id: {
            "agent_name": f"aiops-{specialist_id}-agent",
            "provider_version_id": f"old-{specialist_id}",
        }
        for specialist_id in LEGACY_SPECIALIST_IDS
    }
    promotion.write_text(
        json.dumps(
            {
                "status": "validated",
                "promotion": "promoted",
                "manifest_digest": "digest-old",
                "agents": previous,
                "coordinator": {
                    "agent_name": "operations-copilot",
                    "provider_version_id": "old-coordinator",
                },
            }
        ),
        encoding="utf-8",
    )
    env["FOUNDRY_PROMOTION_RECORD"] = str(promotion)

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    record = json.loads(promotion.read_text(encoding="utf-8"))

    assert record["promotion"] == "held"
    # A held rollout never moves candidates into the activated position and
    # never destroys the mapping the running revision depends on.
    assert record["agents"] == previous
    assert record["manifest_digest"] == "digest-old"
    assert record["candidate"]["promotion"] == "held"
    assert record["candidate"]["reason"] == "live_parity_blocked"
    assert sorted(record["candidate"]["agents"]) == sorted(LOCKED_SPECIALIST_IDS)


def test_failed_live_parity_fails_the_rollout(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    env["STUB_LIVE_EXIT"] = "1"

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 1
    assert "live specialist parity failed" in result.stderr.casefold()


# ---------------------------------------------------------------------------
# Deploy interpreter and validator availability
# ---------------------------------------------------------------------------


def test_parity_interpreter_defaults_to_the_repo_venv_with_an_override():
    script = _read("infra/scripts/create-foundry-agent.sh")

    assert '${repo_root}/.venv/bin/python' in script
    assert "FOUNDRY_PARITY_PYTHON" in script
    # The override must win over the default when supplied.
    default_at = script.index('${repo_root}/.venv/bin/python')
    override_at = script.index('-n "${FOUNDRY_PARITY_PYTHON:-}"')
    assert override_at < default_at


def test_unavailable_validator_holds_promotion_without_claiming_a_mismatch(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    # Interpreter/import failure, not a parity mismatch.
    env["STUB_SELFTEST_EXIT"] = "9"
    candidate = tmp_path / "promotion.json.candidate"
    env["FOUNDRY_CANDIDATE_RECORD"] = str(candidate)

    result = _run_rollout(env, tmp_path)

    assert result.returncode == 0, result.stderr
    stderr = result.stderr.casefold()
    assert "validator_unavailable" in stderr or "validator unavailable" in stderr
    assert "parity failed" not in stderr
    assert "mismatch" not in stderr
    assert "held" in result.stdout.casefold()


def test_unavailable_validator_does_not_republish_versions_on_re_run(tmp_path):
    env = _rollout_fixture(
        tmp_path,
        response={"name": "agent", "version": "prov-__N__"},
        specialists=_twelve_specialists(),
    )
    env["STUB_SELFTEST_EXIT"] = "9"
    env["FOUNDRY_CANDIDATE_RECORD"] = str(tmp_path / "promotion.json.candidate")

    first = _run_rollout(env, tmp_path)
    creates_after_first = len(
        (tmp_path / "create.log").read_text(encoding="utf-8").split()
    )
    second = _run_rollout(env, tmp_path)
    creates_after_second = len(
        (tmp_path / "create.log").read_text(encoding="utf-8").split()
    )

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert creates_after_first == 13
    # No publication churn: the same unvalidated candidate set is not
    # republished while the validator stays unavailable.
    assert creates_after_second == creates_after_first


# ---------------------------------------------------------------------------
# Token audiences, URL safety, and failure classification
# ---------------------------------------------------------------------------


def _live_env(**overrides) -> dict[str, str]:
    env = {
        "FOUNDRY_PROJECT_ENDPOINT": "https://example.services.ai.azure.com/api/projects/ops",
        "AZURE_TENANT_ID": "tenant",
        "AZURE_CLIENT_ID": "client",
        "AZURE_CLIENT_SECRET": "secret",
        "OPERATIONS_MCP_SERVER_URL": "https://apim.example.net/operations-mcp",
        "AZURE_MCP_SERVER_URL": "https://apim.example.net/azure-mcp",
        "FOUNDRY_OPERATIONS_MCP_CONNECTION_ID": OPERATIONS_CONNECTION_ID,
        "FOUNDRY_AZURE_MCP_CONNECTION_ID": AZURE_CONNECTION_ID,
        "MCP_APIM_AUDIENCE": "api://aiops-apim",
        "FOUNDRY_CANDIDATE_MAPPING": "",
    }
    env.update(overrides)
    return env


def _candidate_mapping_file(tmp_path, provider_id="prov-1") -> str:
    manifest = load_specialist_manifest()
    path = tmp_path / "candidate.json"
    path.write_text(
        json.dumps(
            {
                "agents": {
                    specialist.id: {
                        "agent_name": f"aiops-{specialist.foundry.name}-agent",
                        "provider_version_id": provider_id,
                    }
                    for specialist in manifest.specialists
                },
                "coordinator": {
                    "agent_name": "operations-copilot",
                    "provider_version_id": provider_id,
                },
            }
        ),
        encoding="utf-8",
    )
    return str(path)


@pytest.mark.parametrize(
    ("overrides", "expected_kind"),
    [
        (
            {"FOUNDRY_OPERATIONS_MCP_CONNECTION_ID": "ops-mcp"},
            "invalid_expected_connection",
        ),
        (
            {"FOUNDRY_AZURE_MCP_CONNECTION_ID": OPERATIONS_CONNECTION_ID},
            "ambiguous_expected_connections",
        ),
        (
            {"FOUNDRY_AZURE_MCP_CONNECTION_ID": AZURE_CONNECTION_ID.replace(
                "/projects/ops/", "/projects/other/"
            )},
            "ambiguous_expected_connections",
        ),
        (
            {"FOUNDRY_AI_SEARCH_CONNECTION_ID": SEARCH_CONNECTION_ID},
            "invalid_search_configuration",
        ),
        (
            {
                "FOUNDRY_AI_SEARCH_CONNECTION_ID": "ai-search",
                "FOUNDRY_AI_SEARCH_INDEX_NAME": "aiops-knowledge",
            },
            "invalid_expected_connection",
        ),
    ],
)
def test_live_parity_rejects_unverified_connection_configuration_before_auth(
    tmp_path, monkeypatch, overrides, expected_kind
):
    module = _parity_module()
    token_requests = []
    monkeypatch.setattr(
        module, "_access_token", lambda *_args, **_kwargs: token_requests.append(True)
    )
    env = _live_env(
        FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path),
        **overrides,
    )

    report = module.run_live(env=env)

    assert report["status"] == "fail"
    assert expected_kind in {failure["kind"] for failure in report["failures"]}
    assert token_requests == []


def test_live_parity_compares_connection_name_or_full_project_id():
    module = _parity_module()

    assert module._connection_matches(
        OPERATIONS_CONNECTION_ID.upper(), OPERATIONS_CONNECTION_ID, allow_name=True
    )
    assert module._connection_matches("ops-mcp", OPERATIONS_CONNECTION_ID, allow_name=True)
    assert not module._connection_matches(
        OPERATIONS_CONNECTION_ID.replace("/projects/ops/", "/projects/other/"),
        OPERATIONS_CONNECTION_ID,
        allow_name=True,
    )
    assert not module._connection_matches("ai-search", SEARCH_CONNECTION_ID, allow_name=False)


def test_apim_audience_is_required_configuration_for_live_parity():
    module = _parity_module()

    report = module.run_live(env=_live_env(MCP_APIM_AUDIENCE=""))

    assert report["status"] == "blocked"
    assert report["reason"] == "live_parity_not_configured"
    assert "MCP_APIM_AUDIENCE" in report["missing_configuration"]


def test_live_catalog_initializes_a_restarted_bridge(monkeypatch):
    import io
    import urllib.error

    module = _parity_module()
    methods = []

    def fake_post(url, payload, headers):
        methods.append(payload["method"])
        if methods == ["tools/list"]:
            raise urllib.error.HTTPError(
                url, 503, "unavailable", {},
                io.BytesIO(
                    b'{"error":"bridge error: Azure MCP child is not initialized; '
                    b'client must reinitialize"}'
                ),
            )
        if payload["method"] == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"protocolVersion": "2025-06-18"},
            }
        if payload["method"] == "notifications/initialized":
            return None
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {"tools": [{"name": "arm_execute_query"}]},
        }

    monkeypatch.setattr(module, "_post_json", fake_post)

    assert module._live_tool_catalog("https://example.net/mcp", "token") == (
        "arm_execute_query",
    )
    assert methods == [
        "tools/list", "initialize", "notifications/initialized", "tools/list",
    ]


def test_live_catalog_does_not_retry_other_service_errors(monkeypatch):
    import io
    import urllib.error

    module = _parity_module()
    methods = []

    def fake_post(url, payload, headers):
        methods.append(payload["method"])
        raise urllib.error.HTTPError(
            url, 503, "unavailable", {}, io.BytesIO(b'{"error":"queue timeout"}')
        )

    monkeypatch.setattr(module, "_post_json", fake_post)
    with pytest.raises(urllib.error.HTTPError):
        module._live_tool_catalog("https://example.net/mcp", "token")
    assert methods == ["tools/list"]


@pytest.mark.parametrize(
    "response",
    [
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}},
        {"jsonrpc": "2.0", "id": 2, "result": {"tools": []}},
        {"jsonrpc": "2.0", "id": True, "result": {"tools": []}},
        {"jsonrpc": "2.0", "id": 1, "result": {"tools": "invalid"}},
    ],
)
def test_live_catalog_rejects_malformed_responses(monkeypatch, response):
    module = _parity_module()
    monkeypatch.setattr(module, "_post_json", lambda *_args: response)
    with pytest.raises(ValueError):
        module._live_tool_catalog("https://example.net/mcp", "token")


def test_live_catalog_reads_all_pages_and_rejects_cursor_cycles(monkeypatch):
    module = _parity_module()
    cursors = []

    def fake_post(_url, payload, _headers):
        cursor = payload["params"].get("cursor")
        cursors.append(cursor)
        if cursor is None:
            result = {"tools": [{"name": "first"}], "nextCursor": "next"}
        else:
            result = {"tools": [{"name": "second"}]}
        return {"jsonrpc": "2.0", "id": payload["id"], "result": result}

    monkeypatch.setattr(module, "_post_json", fake_post)
    assert module._live_tool_catalog("https://example.net/mcp", "token") == (
        "first", "second",
    )
    assert cursors == [None, "next"]

    def cyclic_post(_url, payload, _headers):
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {"tools": [], "nextCursor": "same"},
        }

    monkeypatch.setattr(module, "_post_json", cyclic_post)
    with pytest.raises(ValueError, match="cursor"):
        module._live_tool_catalog("https://example.net/mcp", "token")


def test_live_catalog_page_limit_does_not_fetch_an_extra_page(monkeypatch):
    module = _parity_module()
    calls = []

    def fake_post(_url, payload, _headers):
        calls.append(payload)
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {"tools": [], "nextCursor": str(len(calls))},
        }

    monkeypatch.setattr(module, "_post_json", fake_post)
    with pytest.raises(ValueError, match="page limit"):
        module._live_tool_catalog("https://example.net/mcp", "token")
    assert len(calls) == 100


def test_post_json_accepts_an_empty_notification_response_only(monkeypatch):
    import io

    module = _parity_module()
    monkeypatch.setattr(
        module.urllib.request, "urlopen", lambda *_args, **_kwargs: io.BytesIO(b"")
    )
    assert module._post_json(
        "https://example.net/mcp",
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {},
    ) is None
    with pytest.raises(json.JSONDecodeError):
        module._post_json(
            "https://example.net/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {},
        )


def test_live_parity_uses_separate_foundry_and_apim_tokens(tmp_path, monkeypatch):
    module = _parity_module()
    scopes: list[str] = []
    authorizations: dict[str, str] = {}

    def fake_token(env, *, scope):
        scopes.append(scope)
        return f"token-for-{scope}"

    def fake_post(url, payload, headers):
        authorizations[url] = headers["Authorization"]
        return {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}

    def fake_get(url, headers):
        authorizations[url] = headers["Authorization"]
        return {"value": []}

    monkeypatch.setattr(module, "_access_token", fake_token)
    monkeypatch.setattr(module, "_post_json", fake_post)
    monkeypatch.setattr(module, "_get_json", fake_get)

    env = _live_env(FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path))
    module.run_live(env=env)

    assert len(scopes) == 2
    assert len(set(scopes)) == 2
    assert "https://ai.azure.com/.default" in scopes
    assert "api://aiops-apim/.default" in scopes

    apim_token = "token-for-api://aiops-apim/.default"
    foundry_token = "token-for-https://ai.azure.com/.default"
    for url, header in authorizations.items():
        expected = apim_token if "apim.example.net" in url else foundry_token
        assert header.endswith(expected), url
    # The Foundry token must never be presented to the APIM MCP endpoints.
    assert not any(
        foundry_token in header
        for url, header in authorizations.items()
        if "apim.example.net" in url
    )


@pytest.mark.parametrize(
    "variable",
    ["OPERATIONS_MCP_SERVER_URL", "AZURE_MCP_SERVER_URL", "FOUNDRY_PROJECT_ENDPOINT"],
)
def test_live_parity_refuses_to_send_credentials_over_plain_http(
    tmp_path, monkeypatch, variable
):
    module = _parity_module()
    called: list[str] = []
    monkeypatch.setattr(
        module,
        "_access_token",
        lambda env, *, scope: called.append(scope) or "token",
    )

    env = _live_env(
        FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path),
        **{variable: "http://insecure.example.net/mcp"},
    )
    report = module.run_live(env=env)

    assert report["status"] == "fail"
    assert module.exit_code(report) == module.EXIT_FAIL
    assert {failure["kind"] for failure in report["failures"]} == {
        "insecure_service_url"
    }
    # No token may be acquired, let alone sent, before the URL is proven safe.
    assert called == []


@pytest.mark.parametrize("status", [401, 403, 500])
def test_live_auth_and_service_failures_are_fail_not_blocked(
    tmp_path, monkeypatch, status
):
    module = _parity_module()
    monkeypatch.setattr(module, "_access_token", lambda env, *, scope: "token")

    def raise_http(url, payload, headers):
        raise module.urllib.error.HTTPError(url, status, "denied", {}, None)

    monkeypatch.setattr(module, "_post_json", raise_http)

    env = _live_env(FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path))
    report = module.run_live(env=env)

    assert report["status"] == "fail"
    assert report["status"] != "blocked"
    assert module.exit_code(report) == module.EXIT_FAIL
    kinds = {failure["kind"] for failure in report["failures"]}
    expected = "live_auth_rejected" if status in (401, 403) else "live_service_error"
    assert kinds == {expected}
    assert all(failure["status"] == status for failure in report["failures"])
    # Controlled fields only -- no token, header, or URL is reported.
    assert all(
        set(failure) <= {"kind", "service", "status", "error_type"}
        for failure in report["failures"]
    )
    reported = " ".join(_flatten(report)).casefold()
    assert "token" not in reported
    assert "authorization" not in reported


# ---------------------------------------------------------------------------
# Pinned provider version validation
# ---------------------------------------------------------------------------


def _live_module_with_versions(monkeypatch, module, entries):
    manifest = load_specialist_manifest()
    operations_tools = sorted(
        {
            tool
            for specialist in manifest.specialists
            for tool in specialist.operations_mcp_tools
        }
    )
    azure_tools = sorted(
        {
            tool
            for specialist in manifest.specialists
            for tool in specialist.azure_mcp_tools
        }
    )
    monkeypatch.setattr(module, "_access_token", lambda env, *, scope: "token")
    monkeypatch.setattr(
        module,
        "_post_json",
        lambda url, payload, headers: {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {
                "tools": [
                    {"name": name}
                    for name in (
                        operations_tools if "operations-mcp" in url else azure_tools
                    )
                ]
            }
        },
    )
    monkeypatch.setattr(module, "_get_json", lambda url, headers: {"value": entries})


@pytest.mark.parametrize("wrapped", [False, True])
def test_live_parity_validates_the_pinned_version_not_the_last_entry(
    tmp_path, monkeypatch, wrapped
):
    module = _parity_module()
    manifest = load_specialist_manifest()
    network = next(s for s in manifest.specialists if s.id == "network")

    pinned_definition = {
        "tools": [
            {
                "type": "mcp",
                "server_label": "operations-mcp",
                "server_url": "https://apim.example.net/operations-mcp",
                "project_connection_id": OPERATIONS_CONNECTION_ID,
                "require_approval": "never",
                "allowed_tools": (
                    {"tool_names": list(network.operations_mcp_tools)}
                    if wrapped else list(network.operations_mcp_tools)
                ),
            },
            {
                "type": "mcp",
                "server_label": "azure-mcp",
                "server_url": "https://apim.example.net/azure-mcp",
                "project_connection_id": AZURE_CONNECTION_ID,
                "require_approval": "never",
                "allowed_tools": (
                    {"tool_names": list(network.azure_mcp_tools)}
                    if wrapped else list(network.azure_mcp_tools)
                ),
            },
        ]
    }
    # entries[-1] is a *newer, unvalidated* version with a widened grant. If
    # the validator looked at the last entry it would fail; pinning must make
    # it look only at prov-1.
    entries = [
        {"version": "prov-1", "definition": pinned_definition},
        {
            "version": "prov-99",
            "definition": {
                "tools": [
                    {
                        "type": "mcp",
                        "server_label": "operations-mcp",
                        "allowed_tools": list(network.operations_mcp_tools)
                        + ["defender_alerts"],
                    }
                ]
            },
        },
    ]
    _live_module_with_versions(monkeypatch, module, entries)

    env = _live_env(
        FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path, "prov-1")
    )
    report = module.run_live(env=env)

    network_failures = [
        failure
        for failure in report["failures"]
        if failure.get("specialist") == "network"
    ]
    assert network_failures == []
    assert all(
        observation["provider_version_id"] == "prov-1"
        for observation in report["observed"]
    )


@pytest.mark.parametrize(
    "allowed_tools",
    [
        None,
        [],
        {},
        {"tool_names": []},
        {"tool_names": None},
        {"tool_names": ["network_topology"], "extra": True},
        ["network_topology", "network_topology"],
        ["network_topology", 3],
        [["unhashable"]],
        "network_topology",
        False,
    ],
)
def test_live_parity_rejects_unrestricted_or_malformed_mcp_filters(allowed_tools):
    module = _parity_module()
    granted, failures = module._agent_allowed_tools(
        {
            "tools": [{
                "type": "mcp",
                "server_label": "operations-mcp",
                "server_url": "https://apim.example.net/operations-mcp",
                "project_connection_id": OPERATIONS_CONNECTION_ID,
                "require_approval": "never",
                "allowed_tools": allowed_tools,
            }]
        },
        specialist_id="network",
        server_urls={
            "operations-mcp": "https://apim.example.net/operations-mcp",
            "azure-mcp": "https://apim.example.net/azure-mcp",
        },
        connections={
            "operations-mcp": OPERATIONS_CONNECTION_ID,
            "azure-mcp": AZURE_CONNECTION_ID,
        },
        search_connection="",
        search_index="",
    )

    assert granted["operations-mcp"] == ()
    assert [failure["kind"] for failure in failures] == ["malformed_mcp_grants"]


def _per_specialist_live_definitions():
    definitions = {}
    for specialist in load_specialist_manifest().specialists:
        tools = []
        for label, names, connection in (
            ("operations-mcp", specialist.operations_mcp_tools, OPERATIONS_CONNECTION_ID),
            ("azure-mcp", specialist.azure_mcp_tools, AZURE_CONNECTION_ID),
        ):
            if names:
                tools.append({
                    "type": "mcp",
                    "server_label": label,
                    "server_url": f"https://apim.example.net/{label}",
                    "project_connection_id": connection,
                    "require_approval": "never",
                    "allowed_tools": {"tool_names": list(names)},
                })
        if specialist.id != "executive_summary":
            tools.append({
                "type": "azure_ai_search",
                "azure_ai_search": {
                    "indexes": [{
                        "project_connection_id": SEARCH_CONNECTION_ID,
                        "index_name": "aiops-knowledge",
                        "query_type": "vector_semantic_hybrid",
                    }]
                },
            })
        definitions[f"aiops-{specialist.foundry.name}-agent"] = {
            "kind": "prompt",
            "tools": tools,
        }
    definitions["operations-copilot"] = {"tools": []}
    return definitions


def _run_live_with_definitions(tmp_path, monkeypatch, definitions, **env_overrides):
    module = _parity_module()
    manifest = load_specialist_manifest()
    catalogs = {
        "operations-mcp": tuple({
            name for specialist in manifest.specialists
            for name in specialist.operations_mcp_tools
        }),
        "azure-mcp": tuple({
            name for specialist in manifest.specialists
            for name in specialist.azure_mcp_tools
        }),
    }
    monkeypatch.setattr(module, "_access_token", lambda env, *, scope: "token")
    monkeypatch.setattr(
        module,
        "_live_tool_catalog",
        lambda url, _token: catalogs[url.rsplit("/", 1)[-1]],
    )
    if env_overrides.get("AZURE_MCP_REQUEST_MEDIATION") == "true":
        monkeypatch.setattr(
            module,
            "_verify_direct_azure_gateway_denial",
            lambda _url, _token: (True, []),
        )
    monkeypatch.setattr(
        module,
        "_foundry_pinned_version",
        lambda _endpoint, name, _version, _api_version, _token: (
            {"definition": definitions[name]}, 1, False
        ),
    )
    return module.run_live(
        env=_live_env(
            FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path, "prov-1"),
            FOUNDRY_AI_SEARCH_CONNECTION_ID=SEARCH_CONNECTION_ID,
            FOUNDRY_AI_SEARCH_INDEX_NAME="aiops-knowledge",
            **env_overrides,
        )
    )


def test_live_parity_holds_exact_grants_until_caller_identity_is_verified(
    tmp_path, monkeypatch
):
    report = _run_live_with_definitions(
        tmp_path, monkeypatch, _per_specialist_live_definitions()
    )

    assert report["status"] == "blocked"
    assert report["reason"] == "specialist_caller_identity_unverified"
    assert report["specialist_caller_identity_verified"] is False
    assert report["failures"] == []


def test_live_parity_checks_mediated_candidates_and_direct_gateway_denial(
    tmp_path, monkeypatch
):
    definitions = _per_specialist_live_definitions()
    for name, definition in definitions.items():
        if name != "operations-copilot":
            definition["tools"] = [
                tool
                for tool in definition["tools"]
                if tool.get("server_label") != "azure-mcp"
            ]

    report = _run_live_with_definitions(
        tmp_path,
        monkeypatch,
        definitions,
        AZURE_MCP_REQUEST_MEDIATION="true",
    )

    assert report["status"] == "blocked"
    assert report["reason"] == "request_mediation_api_path_unverified"
    assert report["direct_azure_gateway_denial_verified"] is True
    assert report["specialist_caller_identity_verified"] is False
    assert report["failures"] == []
    assert all(item["azure_grant_count"] == 0 for item in report["observed"])


def test_direct_gateway_denial_requires_unauthorized_response(monkeypatch):
    module = _parity_module()

    def forbidden(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            "https://apim.example.test/azure-mcp",
            403,
            "Forbidden",
            {},
            None,
        )

    monkeypatch.setattr(module, "_post_json", forbidden)
    verified, failures = module._verify_direct_azure_gateway_denial(
        "https://apim.example.test/azure-mcp",
        "synthetic-token",
    )

    assert verified is True
    assert failures == []


def test_direct_gateway_denial_fails_when_request_is_accepted(monkeypatch):
    module = _parity_module()
    monkeypatch.setattr(module, "_post_json", lambda *_args, **_kwargs: {"result": {}})

    verified, failures = module._verify_direct_azure_gateway_denial(
        "https://apim.example.test/azure-mcp",
        "synthetic-token",
    )

    assert verified is False
    assert [failure["kind"] for failure in failures] == ["direct_gateway_call_allowed"]


@pytest.mark.parametrize("actual_prompt", ["reviewed prompt", "different prompt", None])
def test_live_parity_checks_the_selective_executive_prompt(
    tmp_path, monkeypatch, actual_prompt
):
    definitions = _per_specialist_live_definitions()
    definitions["aiops-executive-summary-agent"]["instructions"] = actual_prompt
    expected = hashlib.sha256(b"reviewed prompt").hexdigest()

    report = _run_live_with_definitions(
        tmp_path, monkeypatch, definitions,
        FOUNDRY_EXPECTED_EXECUTIVE_PROMPT_SHA256=expected,
    )

    failures = {failure["kind"] for failure in report["failures"]}
    if actual_prompt == "reviewed prompt":
        assert report["status"] == "blocked"
        assert report["reason"] == "specialist_caller_identity_unverified"
        assert "executive_prompt_mismatch" not in failures
    else:
        assert report["status"] == "fail"
        assert "executive_prompt_mismatch" in failures
    assert "reviewed prompt" not in json.dumps(report)


@pytest.mark.parametrize(
    ("change", "expected_kind"),
    [
        ("missing_filter", "malformed_mcp_grants"),
        ("empty_filter", "malformed_mcp_grants"),
        ("duplicate_server", "duplicate_mcp_server"),
        ("unknown_server", "unexpected_mcp_server"),
        ("wrong_url", "mcp_server_url_mismatch"),
        ("wrong_connection", "project_connection_mismatch"),
        ("wrong_approval", "mcp_approval_policy_mismatch"),
        ("wrong_search", "azure_ai_search_mismatch"),
        ("missing_search", "missing_azure_ai_search_tool"),
        ("unexpected_tool", "unexpected_agent_tool"),
        ("executive_tool", "unexpected_agent_tool"),
        ("executive_missing_tools", "malformed_agent_tools"),
        ("executive_non_prompt", "malformed_agent_definition"),
        ("coordinator_tool", "coordinator_tool_boundary_violation"),
    ],
)
def test_live_parity_fails_closed_on_unsafe_agent_definitions(
    tmp_path, monkeypatch, change, expected_kind
):
    definitions = _per_specialist_live_definitions()
    tools = definitions["aiops-network-agent"]["tools"]
    if change == "missing_filter":
        tools[0].pop("allowed_tools")
    elif change == "empty_filter":
        tools[0]["allowed_tools"] = {"tool_names": []}
    elif change == "duplicate_server":
        tools.insert(0, {
            "type": "mcp",
            "server_label": "operations-mcp",
            "allowed_tools": ["patch_apply"],
        })
    elif change == "unknown_server":
        tools.append({
            "type": "mcp",
            "server_label": "unreviewed-mcp",
            "allowed_tools": ["patch_apply"],
        })
    elif change == "wrong_url":
        tools[0]["server_url"] = "https://unreviewed.example.net/operations-mcp"
    elif change == "wrong_connection":
        tools[0]["project_connection_id"] = AZURE_CONNECTION_ID
    elif change == "wrong_approval":
        tools[0]["require_approval"] = "always"
    elif change == "wrong_search":
        tools[-1]["azure_ai_search"]["indexes"][0]["index_name"] = "unreviewed"
    elif change == "missing_search":
        tools.pop()
    elif change == "unexpected_tool":
        tools.append({"type": "code_interpreter"})
    elif change == "executive_tool":
        definitions["aiops-executive-summary-agent"]["tools"].append(
            {"type": "azure_ai_search"}
        )
    elif change == "executive_missing_tools":
        del definitions["aiops-executive-summary-agent"]["tools"]
    elif change == "executive_non_prompt":
        definitions["aiops-executive-summary-agent"]["kind"] = "workflow"
    else:
        definitions["operations-copilot"]["tools"].append(
            {"type": "mcp", "server_label": "operations-mcp"}
        )

    report = _run_live_with_definitions(tmp_path, monkeypatch, definitions)

    assert report["status"] == "fail"
    assert expected_kind in {failure["kind"] for failure in report["failures"]}


def test_live_parity_reads_current_foundry_data_envelope(tmp_path, monkeypatch):
    module = _parity_module()
    _live_module_with_versions(monkeypatch, module, [])
    entries = [{"version": "prov-1", "definition": {}}]
    monkeypatch.setattr(
        module, "_get_json",
        lambda _url, _headers: {"data": entries, "has_more": False},
    )

    report = module.run_live(
        env=_live_env(
            FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path, "prov-1")
        )
    )

    assert len(report["observed"]) == len(LOCKED_SPECIALIST_IDS) + 1
    assert not any(
        failure["kind"] == "pinned_version_missing" for failure in report["failures"]
    )


def test_live_parity_reads_exact_pin_when_list_is_partial(tmp_path, monkeypatch):
    module = _parity_module()
    _live_module_with_versions(monkeypatch, module, [])
    exact_requests = []

    def fake_get(url, _headers):
        if "/versions/prov-1?" in url:
            exact_requests.append(url)
            return {"version": "prov-1", "definition": {}}
        return {
            "data": [{"version": "newer", "definition": {}}],
            "has_more": True,
            "last_id": "newer",
        }

    monkeypatch.setattr(module, "_get_json", fake_get)
    report = module.run_live(
        env=_live_env(
            FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path, "prov-1")
        )
    )

    assert len(exact_requests) == len(LOCKED_SPECIALIST_IDS) + 1
    assert len(report["observed"]) == len(LOCKED_SPECIALIST_IDS) + 1
    assert all(row["version_count_is_partial"] for row in report["observed"])


def test_foundry_partial_list_rejects_a_mismatched_exact_version(monkeypatch):
    module = _parity_module()

    def fake_get(url, _headers):
        if "/versions/prov-1?" in url:
            return {"version": "different", "definition": {}}
        return {"data": [], "has_more": True}

    monkeypatch.setattr(module, "_get_json", fake_get)
    with pytest.raises(ValueError, match="different provider version"):
        module._foundry_pinned_version(
            "https://example.net/project", "agent", "prov-1", "v1", "token"
        )


def test_foundry_rejects_invalid_candidate_path_without_network(monkeypatch):
    module = _parity_module()
    monkeypatch.setattr(
        module, "_get_json",
        lambda *_args: pytest.fail("invalid candidate must not reach Foundry"),
    )
    with pytest.raises(ValueError, match="invalid identifier"):
        module._foundry_pinned_version(
            "https://example.net/project", "../agent", "prov-1", "v1", "token"
        )


def test_live_parity_fails_when_the_pinned_version_is_absent(tmp_path, monkeypatch):
    module = _parity_module()
    _live_module_with_versions(
        monkeypatch, module, [{"version": "some-other-id", "definition": {}}]
    )

    env = _live_env(
        FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path, "prov-1")
    )
    report = module.run_live(env=env)

    assert report["status"] == "fail"
    kinds = {failure["kind"] for failure in report["failures"]}
    assert "pinned_version_missing" in kinds
    missing = next(
        failure for failure in report["failures"] if failure["kind"] == "pinned_version_missing"
    )
    assert missing["provider_version_id"] == "prov-1"


def test_live_parity_requires_the_pinned_shared_coordinator(tmp_path, monkeypatch):
    module = _parity_module()
    manifest = load_specialist_manifest()
    entries = [
        {
            "version": "prov-1",
            "definition": {
                "tools": [
                    {
                        "type": "mcp",
                        "server_label": "operations-mcp",
                        "allowed_tools": list(manifest.specialists[0].operations_mcp_tools),
                    },
                    {
                        "type": "mcp",
                        "server_label": "azure-mcp",
                        "allowed_tools": list(manifest.specialists[0].azure_mcp_tools),
                    },
                ]
            },
        }
    ]

    def fake_get(url, headers):
        if "/agents/operations-copilot/" in url:
            return {"value": []}
        return {"value": entries}

    monkeypatch.setattr(module, "_access_token", lambda env, *, scope: "token")
    monkeypatch.setattr(module, "_live_tool_catalog", lambda url, token: ())
    monkeypatch.setattr(module, "_get_json", fake_get)

    report = module.run_live(
        env=_live_env(
            FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path, "prov-1")
        )
    )

    assert any(
        failure.get("specialist") == "operations_copilot"
        and failure["kind"] == "pinned_version_missing"
        for failure in report["failures"]
    )


def test_live_provider_version_normalization_matches_rollout_capture():
    module = _parity_module()

    assert (
        module._entry_provider_version_id(
            {
                "version": "agents/network/versions/provider-42",
                "id": "/agents/network/versions/provider-42",
            }
        )
        == "provider-42"
    )
    assert (
        module._entry_provider_version_id(
            {
                "version": "has space",
                "id": "/agents/network/versions/provider-42",
            }
        )
        == "provider-42"
    )
    assert module._entry_provider_version_id({"id": "/agents/network"}) == ""
    assert module._entry_provider_version_id({"id": "opaque-version-object-id"}) == ""
    assert module._entry_provider_version_id({"version": "latest"}) == ""
    assert module._entry_provider_version_id(
        {"name": "other", "version": "provider-42"}, agent_name="network"
    ) == ""
    assert module._entry_provider_version_id(
        {"id": "/agents/other/versions/provider-42"}, agent_name="network"
    ) == ""


def test_live_pinning_rejects_another_agents_version(monkeypatch):
    module = _parity_module()
    monkeypatch.setattr(
        module,
        "_get_json",
        lambda _url, _headers: {
            "data": [{"name": "other", "version": "1", "definition": {}}],
            "has_more": False,
        },
    )

    pinned, _, _ = module._foundry_pinned_version(
        "https://example.test", "network", "1", "v1", "token"
    )

    assert pinned is None


@pytest.mark.parametrize("mutable_entry", ["specialist", "coordinator"])
def test_live_candidate_rejects_latest_version_alias(tmp_path, mutable_entry):
    module = _parity_module()
    candidate = {
        "agents": {"network": {"agent_name": "network", "provider_version_id": "1"}},
        "coordinator": {"agent_name": "coordinator", "provider_version_id": "1"},
    }
    entry = (
        candidate["agents"]["network"]
        if mutable_entry == "specialist"
        else candidate["coordinator"]
    )
    entry["provider_version_id"] = "LaTeSt"
    path = tmp_path / "candidate.json"
    path.write_text(json.dumps(candidate), encoding="utf-8")

    with pytest.raises(ValueError, match="provider version id"):
        module._candidate_mapping(str(path))


def test_live_parity_fails_when_a_specialist_is_absent_from_the_mapping(
    tmp_path, monkeypatch
):
    module = _parity_module()
    _live_module_with_versions(monkeypatch, module, [])

    path = tmp_path / "partial.json"
    path.write_text(
        json.dumps(
            {
                "agents": {
                    "network": {
                        "agent_name": "aiops-network-agent",
                        "provider_version_id": "prov-1",
                    }
                },
                "coordinator": {
                    "agent_name": "operations-copilot",
                    "provider_version_id": "prov-1",
                },
            }
        ),
        encoding="utf-8",
    )

    report = module.run_live(env=_live_env(FOUNDRY_CANDIDATE_MAPPING=str(path)))

    assert report["status"] == "fail"
    unpinned = {
        failure["specialist"]
        for failure in report["failures"]
        if failure["kind"] == "pinned_version_absent"
    }
    assert unpinned == set(LOCKED_SPECIALIST_IDS) - {"network"}


# ---------------------------------------------------------------------------
# Model contract
# ---------------------------------------------------------------------------


def test_offline_parity_validates_and_reports_the_model_contract():
    module = _parity_module()
    report = module.run_offline()
    manifest = load_specialist_manifest()

    names = [check["name"] for check in report["checks"]]
    assert "model_contract" in names
    check = next(check for check in report["checks"] if check["name"] == "model_contract")
    assert check["status"] == "pass"

    contract = report["model_contract"]
    assert contract["contract_model"] == manifest.specialists[0].foundry.model
    assert contract["deployment_model_source"] == "var.foundry_model_name"
    # The divergence is an acknowledged, reported distinction -- not dead data
    # described as checked.
    assert contract["divergence"] == "acknowledged_deployment_name_distinct_from_contract_model"


def test_terraform_carries_both_the_deployment_and_contract_model():
    foundry = _read("infra/terraform/foundry.tf")

    assert re.search(
        r"^\s*model\s*=\s*var\.foundry_model_name\s*$", foundry, re.MULTILINE
    )
    assert re.search(
        r"^\s*contract_model\s*=\s*specialist\.foundry\.model\s*$",
        foundry,
        re.MULTILINE,
    )


def test_live_parity_verifies_the_deployed_model_deployment_name(tmp_path, monkeypatch):
    module = _parity_module()
    _live_module_with_versions(
        monkeypatch,
        module,
        [{"version": "prov-1", "definition": {"model": "wrong-deployment", "tools": []}}],
    )

    env = _live_env(
        FOUNDRY_CANDIDATE_MAPPING=_candidate_mapping_file(tmp_path, "prov-1"),
        FOUNDRY_MODEL_DEPLOYMENT_NAME="gpt-5-4-mini",
    )
    report = module.run_live(env=env)

    assert report["status"] == "fail"
    mismatch = [
        failure
        for failure in report["failures"]
        if failure["kind"] == "deployed_model_mismatch"
    ]
    assert mismatch
    assert report["deployment_model_verified"] is True
