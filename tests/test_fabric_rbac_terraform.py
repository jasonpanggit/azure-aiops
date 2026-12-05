"""Source contracts for adopting existing Fabric workspace grants into Terraform."""

from pathlib import Path

INFRA = Path(__file__).resolve().parents[1] / "infra" / "terraform"
RBAC = (INFRA / "fabric_rbac.tf").read_text(encoding="utf-8")
FABRIC = (INFRA / "fabric.tf").read_text(encoding="utf-8")


def _resource(name: str) -> str:
    return RBAC.split(f'resource "fabric_workspace_role_assignment" "{name}" {{', 1)[1].split(
        "\n}", 1
    )[0]


def test_ops_deployer_grant_has_a_single_owner_and_keeps_its_state():
    assert 'resource "fabric_workspace_role_assignment" "terraform_deployer"' in FABRIC
    assert "for_each = local.fabric_workspace_ids_without_ops" in _resource("deployer_admin")
    assert 'from = fabric_workspace_role_assignment.deployer_admin["ops"]' in RBAC
    assert "to   = fabric_workspace_role_assignment.terraform_deployer[0]" in RBAC


def test_owner_and_deployer_keep_their_existing_admin_role():
    assert 'role         = "Admin"' in _resource("workspace_owner_admin")
    assert 'role         = "Admin"' in _resource("deployer_admin")
    assert "var.fabric_workspace_owner_object_id" in _resource("workspace_owner_admin")


def test_azure_mcp_is_read_only_and_never_in_the_shared_ops_workspace():
    block = _resource("azure_mcp_viewer")
    assert 'role         = "Viewer"' in block
    assert "local.fabric_workspace_ids_without_ops" in block


def test_production_data_agent_state_moves_to_the_current_address():
    assert "from = fabric_data_agent.gold_grounding" in FABRIC
    assert "to   = fabric_data_agent.ai_ops" in FABRIC
    assert 'resource "fabric_data_agent" "gold_grounding"' not in FABRIC


def test_retired_semantic_model_is_forgotten_not_destroyed():
    block = FABRIC.split("removed {", 1)[1].split("\n}\n", 1)[0]
    assert "from = fabric_semantic_model.aiops" in block
    assert "destroy = false" in block
    assert 'resource "fabric_semantic_model"' not in FABRIC
