"""Production tfvars keys must be declared, or applying would silently drop them."""

from __future__ import annotations

from pathlib import Path

TERRAFORM = Path(__file__).resolve().parents[1] / "infra" / "terraform"
PRODUCTION_INPUTS = (
    "api_revision_suffix",
    "apim_workload_identity_import_id",
    "enable_apim_workload_identity",
    "azure_mcp_image_digest",
    "mcp_server_image_digest",
    "azure_mcp_operation_catalog_enabled",
    "enable_azure_mcp_request_mediation",
    "container_app_additional_workload_profiles",
    "foundry_azure_mcp_connection_audience",
    "ontology_evidence_api_scope",
    "ontology_evidence_api_url",
    "ontology_job_image_digests",
    "ontology_job_resources",
)


def _source() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in TERRAFORM.glob("*.tf"))


def test_production_inputs_are_declared_and_consumed() -> None:
    source = _source()
    for name in PRODUCTION_INPUTS:
        assert f'variable "{name}"' in source, name
        if name != "enable_apim_workload_identity":
            assert f"var.{name}" in source.replace(f'variable "{name}"', ""), name


def test_api_revision_accepts_suffix_or_full_name_but_not_both() -> None:
    source = (TERRAFORM / "container_apps.tf").read_text(encoding="utf-8")
    assert "local.api_traffic_revision_suffix" in source
    assert 'var.api_revision_suffix == "" || var.api_traffic_revision == ""' in source


def test_azure_mcp_catalog_fails_loudly_without_manifest_tools() -> None:
    source = (TERRAFORM / "azure_mcp_server.tf").read_text(encoding="utf-8")
    assert "try(specialist.azure_mcp_tools, [])" in source
    assert "!var.azure_mcp_operation_catalog_enabled || local.azure_mcp_operation_tools_valid" in source


def test_api_gets_the_data_agent_target_and_capacity_keeps_existing_admins() -> None:
    apps = (TERRAFORM / "container_apps.tf").read_text(encoding="utf-8")
    assert 'name  = "FABRIC_GOLD_GROUNDING_AGENT_ID"' in apps
    assert "fabric_data_agent.ai_ops[0].id" in apps
    fabric = (TERRAFORM / "fabric.tf").read_text(encoding="utf-8")
    capacity = fabric.split('resource "azurerm_fabric_capacity" "main"', 1)[1].split("\n}", 1)[0]
    assert "ignore_changes = [administration_members]" in capacity
