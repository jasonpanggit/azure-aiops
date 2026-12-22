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
  fabric_workspace_name           = coalesce(var.fabric_workspace_name, "${local.base}-ops")
  aiops_semantic_model_definition = "${path.module}/fabric/semantic_models/aiops_semantic_model"

  # Service principals must be identified by object ID here; an application ID
  # is accepted by the API but grants nothing.
  fabric_admins = distinct(concat([local.deployer_object_id], var.fabric_capacity_admins))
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
  count = var.enable_fabric ? 1 : 0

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
# Workspace creation also requires the tenant setting "Service principals can
# create workspaces, connections, and deployment pipelines" to include the
# deploying principal's security group, plus Contributor or Admin access to the
# target capacity. The separate "Service principals can use Fabric APIs"
# setting is required for the remaining Fabric API operations.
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

# Adopt the live read-only Gold-grounding item into Terraform. The provider
# currently does not hydrate Data Agent definition parts on import, so the
# this resource owns item identity and metadata only. The setup-bound Gold
# deployment helper preserves existing definitions unless replacement or
# publication is explicitly requested after review.
resource "fabric_data_agent" "gold_grounding" {
  count = var.enable_fabric ? 1 : 0

  display_name = "AI Ops Data Agent"
  description  = "Read-only Gold-grounding Data Agent for the AIOps operational context graph."
  workspace_id = fabric_workspace.ops[0].id

  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      definition,
      format,
    ]
  }
}

# Adopted from the manually bootstrapped Direct Lake item. Definition updates
# remain disabled until the governed semantic-evolution workflow has reviewed
# relationships, measures, and table visibility.
resource "fabric_semantic_model" "aiops" {
  count = var.enable_fabric && var.enable_fabric_semantic_model ? 1 : 0

  display_name = "aiops_semantic_model"
  workspace_id = fabric_workspace.ops[0].id
  format       = "TMDL"

  definition = {
    for definition_path in fileset(local.aiops_semantic_model_definition, "**") :
    definition_path => {
      source          = "${local.aiops_semantic_model_definition}/${definition_path}"
      processing_mode = definition_path == "definition/expressions.tmdl" ? "GoTemplate" : "None"
      tokens = definition_path == "definition/expressions.tmdl" ? {
        WorkspaceId = fabric_workspace.ops[0].id
        LakehouseId = fabric_lakehouse.context_graph[0].id
      } : null
    }
  }

  lifecycle {
    prevent_destroy = true
    # Provider imports do not hydrate definition or format into state. Keep the
    # adopted item read-only until governed semantic evolution is activated;
    # removing these ignores is the explicit definition-management cutover.
    ignore_changes = [
      definition,
      format,
    ]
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
