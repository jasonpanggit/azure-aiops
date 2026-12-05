locals {
  fabric_workspace_ids = var.enable_fabric ? {
    ops                  = fabric_workspace.ops[0].id
    ontology_command     = fabric_workspace.ontology_command[0].id
    ontology_dispatch    = fabric_workspace.ontology_dispatch[0].id
    ontology_publication = fabric_workspace.ontology_publication[0].id
    ontology_state       = fabric_workspace.ontology_discovery_state[0].id
  } : {}

  fabric_workspace_ids_without_ops = {
    for name, workspace_id in local.fabric_workspace_ids :
    name => workspace_id if name != "ops"
  }
}

# Preserve the currently configured workspace owner and deployment identity
# grants in Terraform without changing their live Fabric roles.
resource "fabric_workspace_role_assignment" "workspace_owner_admin" {
  for_each = local.fabric_workspace_ids

  workspace_id = each.value
  role         = "Admin"

  principal = {
    id   = var.fabric_workspace_owner_object_id
    type = "User"
  }
}

# The operations workspace's deployer grant is terraform_deployer (fabric.tf);
# this covers the ontology workspaces. A moved block hands an existing state
# entry to terraform_deployer without revoking or recreating the grant.
moved {
  from = fabric_workspace_role_assignment.deployer_admin["ops"]
  to   = fabric_workspace_role_assignment.terraform_deployer[0]
}

resource "fabric_workspace_role_assignment" "deployer_admin" {
  for_each = local.fabric_workspace_ids_without_ops

  workspace_id = each.value
  role         = "Admin"

  principal = {
    id   = local.deployer_object_id
    type = "ServicePrincipal"
  }
}

# The Azure MCP identity is a read-only workspace member outside the shared
# operations workspace, matching the existing Fabric configuration.
resource "fabric_workspace_role_assignment" "azure_mcp_viewer" {
  for_each = local.fabric_workspace_ids_without_ops

  workspace_id = each.value
  role         = "Viewer"

  principal = {
    id   = azurerm_user_assigned_identity.azure_mcp.principal_id
    type = "ServicePrincipal"
  }
}

# These pre-existing operations-workspace grants are intentionally retained
# alongside the application identity's Contributor assignment.
resource "fabric_workspace_role_assignment" "ontology_coordinator_ops" {
  count = var.enable_fabric ? 1 : 0

  workspace_id = fabric_workspace.ops[0].id
  role         = "Contributor"

  principal = {
    id   = azurerm_user_assigned_identity.ontology_coordinator.principal_id
    type = "ServicePrincipal"
  }
}

resource "fabric_workspace_role_assignment" "ontology_publisher_ops" {
  count = var.enable_fabric ? 1 : 0

  workspace_id = fabric_workspace.ops[0].id
  role         = "Contributor"

  principal = {
    id   = azurerm_user_assigned_identity.ontology_publisher.principal_id
    type = "ServicePrincipal"
  }
}
