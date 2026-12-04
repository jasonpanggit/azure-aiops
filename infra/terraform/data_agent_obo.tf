# Opt-in, user-delegated Fabric Data Agent access (OBO). Everything here is
# default-off: provisioning the confidential-client identity, attaching it to
# the API and enabling the diagnostic are three separate decisions.
locals {
  api_user_scope_audiences = distinct([
    var.entra_api_audience,
    "api://${trimprefix(var.entra_api_audience, "api://")}",
  ])
  api_user_scope_names = [
    for audience in local.api_user_scope_audiences :
    trimprefix(var.entra_api_user_scope, "${audience}/")
    if startswith(var.entra_api_user_scope, "${audience}/")
  ]
  api_user_scope_name = try(local.api_user_scope_names[0], "")
  api_user_scope_valid = (
    trimspace(var.entra_api_audience) != "" &&
    can(regex("^[\\x21\\x23-\\x5B\\x5D-\\x7E]{1,120}$", local.api_user_scope_name)) &&
    !startswith(local.api_user_scope_name, ".")
  )
  api_data_agent_obo_dedicated_requested = (
    var.entra_data_agent_obo_audience != "" || var.entra_data_agent_obo_user_scope != ""
  )
  api_data_agent_obo_primary_id   = trimprefix(lower(trimspace(var.entra_api_audience)), "api://")
  api_data_agent_obo_dedicated_id = trimprefix(var.entra_data_agent_obo_audience, "api://")
  api_data_agent_obo_web_id       = lower(trimspace(var.entra_web_client_id))
  api_data_agent_obo_dedicated_scope_names = [
    for audience in distinct([
      var.entra_data_agent_obo_audience,
      "api://${local.api_data_agent_obo_dedicated_id}",
    ]) : trimprefix(var.entra_data_agent_obo_user_scope, "${audience}/")
    if startswith(var.entra_data_agent_obo_user_scope, "${audience}/")
  ]
  api_data_agent_obo_dedicated_scope_name = try(local.api_data_agent_obo_dedicated_scope_names[0], "")
  api_data_agent_obo_uuid_pattern         = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
  api_data_agent_obo_zero_uuid            = "00000000-0000-0000-0000-000000000000"
  api_data_agent_obo_dedicated_valid = (
    contains([local.api_data_agent_obo_dedicated_id, "api://${local.api_data_agent_obo_dedicated_id}"], var.entra_data_agent_obo_audience) &&
    can(regex(local.api_data_agent_obo_uuid_pattern, local.api_data_agent_obo_dedicated_id)) &&
    local.api_data_agent_obo_dedicated_id != local.api_data_agent_obo_zero_uuid &&
    can(regex(local.api_data_agent_obo_uuid_pattern, local.api_data_agent_obo_primary_id)) &&
    local.api_data_agent_obo_primary_id != local.api_data_agent_obo_zero_uuid &&
    can(regex(local.api_data_agent_obo_uuid_pattern, local.api_data_agent_obo_web_id)) &&
    local.api_data_agent_obo_web_id != local.api_data_agent_obo_zero_uuid &&
    local.api_data_agent_obo_dedicated_id != local.api_data_agent_obo_primary_id &&
    local.api_data_agent_obo_dedicated_id != local.api_data_agent_obo_web_id &&
    can(regex("^[\\x21\\x23-\\x5B\\x5D-\\x7E]{1,120}$", local.api_data_agent_obo_dedicated_scope_name)) &&
    !startswith(local.api_data_agent_obo_dedicated_scope_name, ".")
  )
  api_data_agent_obo_supported = !var.enable_fabric_data_agent_obo_identity || (
    var.enable_fabric && local.api_user_scope_valid && (
      !local.api_data_agent_obo_dedicated_requested || local.api_data_agent_obo_dedicated_valid
    )
  )
  api_data_agent_obo_application_id = (
    local.api_data_agent_obo_dedicated_requested
    ? local.api_data_agent_obo_dedicated_id
    : local.api_data_agent_obo_primary_id
  )
  api_data_agent_obo_deployer_id = lower(trimspace(var.client_id))
  api_data_agent_obo_distinct_deployer = !var.enable_fabric_data_agent_obo_identity || (
    local.api_data_agent_obo_application_id != "" &&
    local.api_data_agent_obo_deployer_id != "" &&
    local.api_data_agent_obo_application_id != local.api_data_agent_obo_deployer_id
  )
  api_data_agent_obo_attachment_supported = (
    !var.enable_fabric_data_agent_obo_identity_attachment || var.enable_fabric_data_agent_obo_identity
  )
  api_data_agent_obo_identity_attached = (
    var.enable_fabric_data_agent_obo_identity && var.enable_fabric_data_agent_obo_identity_attachment
  )
  api_data_agent_delegation_check_supported = !var.enable_fabric_data_agent_delegation_check || (
    local.api_data_agent_obo_identity_attached &&
    local.api_data_agent_obo_supported &&
    local.api_data_agent_obo_distinct_deployer &&
    local.api_data_agent_obo_dedicated_requested &&
    local.api_data_agent_obo_dedicated_valid
  )
}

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
