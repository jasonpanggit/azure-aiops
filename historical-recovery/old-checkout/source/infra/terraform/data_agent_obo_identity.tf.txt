resource "azurerm_user_assigned_identity" "data_agent_obo" {
  count = var.enable_fabric_data_agent_obo_identity ? 1 : 0

  name                = "${local.base}-data-agent-obo-id"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  tags                = local.tags

  lifecycle {
    precondition {
      condition     = local.api_data_agent_obo_supported
      error_message = "The Data Agent OBO credential identity requires Fabric and valid setup-selected API audience and scope bindings."
    }
    precondition {
      condition     = local.api_data_agent_obo_distinct_deployer
      error_message = "The Data Agent OBO API application must be distinct from the deployment service principal."
    }
  }
}
