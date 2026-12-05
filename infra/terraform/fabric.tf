# ---------------------------------------------------------------------------
# Microsoft Fabric
#
# Gated behind var.enable_fabric (default false) because a Fabric capacity
# bills from creation regardless of use. Everything else in this configuration
# deploys and runs without it.
#
# Fabric spans two providers: the capacity is an Azure resource (azurerm),
# while workspaces and lakehouses live in the Fabric control plane (fabric).
# ---------------------------------------------------------------------------

locals {
  fabric_workspace_name = coalesce(var.fabric_workspace_name, "${local.base}-ops")

  # Preserve explicitly configured user UPNs and always include the deploying
  # principal so Terraform can manage the Fabric workspace resources.
  fabric_admins = distinct(concat(var.fabric_capacity_admins, [local.deployer_object_id]))
}

resource "azurerm_fabric_capacity" "main" {
  count = var.enable_fabric ? 1 : 0

  # Capacity names are alphanumeric-only and lowercase.
  name                = substr(replace("${var.name_prefix}${var.environment}cap${local.suffix}", "-", ""), 0, 63)
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location

  administration_members = local.fabric_admins

  lifecycle {
    # Preserve pre-existing admins; this resource does not manage Fabric's
    # separate capacity Contributor permission list.
    ignore_changes = [administration_members]
  }

  sku {
    name = var.fabric_capacity_sku
    tier = "Fabric"
  }

  tags = local.tags
}

resource "azurerm_role_assignment" "fabric_capacity_reader_apps" {
  count = var.enable_fabric && (var.enable_role_assignments || var.enable_fabric_capacity_health_reader) ? 1 : 0

  scope                            = azurerm_fabric_capacity.main[0].id
  role_definition_name             = "Reader"
  principal_id                     = azurerm_user_assigned_identity.apps.principal_id
  skip_service_principal_aad_check = true
}

data "fabric_capacity" "main" {
  count        = var.enable_fabric ? 1 : 0
  display_name = azurerm_fabric_capacity.main[0].name

  depends_on = [azurerm_fabric_capacity.main]
}

# ---------------------------------------------------------------------------
# Workspace and lakehouse
#
# Requires the tenant setting "Service principals can use Fabric APIs" to be
# enabled for the deploying principal. If it is not, these resources fail with
# a PrincipalTypeNotSupported error and the capacity above must be assigned to
# a workspace by hand.
# ---------------------------------------------------------------------------

resource "fabric_workspace" "ops" {
  count = var.enable_fabric ? 1 : 0

  display_name = local.fabric_workspace_name
  description  = "Operational context graph for the AIOps workbench."
  capacity_id  = data.fabric_capacity.main[0].id
}

resource "fabric_lakehouse" "context_graph" {
  count = var.enable_fabric ? 1 : 0

  display_name = var.fabric_lakehouse_name
  description  = "Landing and curated zones for topology, incident, change, and vulnerability datasets."
  workspace_id = fabric_workspace.ops[0].id

  # Schema support is set at creation and cannot be changed afterwards. It is
  # left disabled: the AIOps sync client's table-listing/registration calls
  # (LakehouseManager.list_tables) use the flat `/tables` endpoint, which
  # Fabric rejects with UnsupportedOperationForSchemasEnabledLakehouse when
  # schemas are enabled. Curated datasets are organised by table name prefix
  # instead (bronze_/silver_/ontology_).
}

# Production state tracks this Data Agent as gold_grounding; it is the same
# Fabric item, so hand the state entry to its current address (no recreate).
moved {
  from = fabric_data_agent.gold_grounding
  to   = fabric_data_agent.ai_ops
}

resource "fabric_data_agent" "ai_ops" {
  count = var.enable_fabric ? 1 : 0

  display_name              = "AI Ops Data Agent"
  description               = "Read-only Gold and deterministic ontology evidence for Operations Copilot. Advisory only; unified inventory remains the resource-identity authority."
  workspace_id              = fabric_workspace.ops[0].id
  definition_update_enabled = false

  # Definition and publication are managed by configure-gold-grounding-agent.py
  # so Terraform and the Fabric definition API never compete for ownership.

  lifecycle {
    prevent_destroy = true
  }
}

# main deliberately no longer manages the old pilot semantic model. Production
# state still tracks it, so forget it without destroying the Fabric item.
removed {
  from = fabric_semantic_model.aiops

  lifecycle {
    destroy = false
  }
}

# The production API/web identity retains its existing Contributor role until
# Plan 13-10 migrates legacy writes. Plan 13-07 proves separation only in its
# dedicated non-production state and RBAC-validation workspaces.
resource "fabric_workspace_role_assignment" "apps" {
  count = var.enable_fabric ? 1 : 0

  workspace_id = fabric_workspace.ops[0].id
  role         = "Contributor"

  principal = {
    id   = azurerm_user_assigned_identity.apps.principal_id
    type = "ServicePrincipal"
  }
}

# Capacity administration does not grant workspace access. Keep the Terraform
# deployer an Admin so it can manage workspace items and their role assignments.
resource "fabric_workspace_role_assignment" "terraform_deployer" {
  count = var.enable_fabric ? 1 : 0

  workspace_id = fabric_workspace.ops[0].id
  role         = "Admin"

  principal = {
    id   = local.deployer_object_id
    type = "ServicePrincipal"
  }
}
