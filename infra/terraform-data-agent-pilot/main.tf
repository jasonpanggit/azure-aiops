locals {
  apps_enabled = var.phase != "identity"
  app          = var.app_config
  web_origin   = local.apps_enabled ? try("https://${local.app.web_name}.${local.app.environment_default_domain}", "") : ""

  app_inputs_valid = !local.apps_enabled ? true : try(
    local.app.api_name != local.app.web_name &&
    alltrue([for name in [local.app.api_name, local.app.web_name] :
      can(regex("^[a-z][a-z0-9-]{0,30}[a-z0-9]$", name)) && !strcontains(name, "--")
    ]) &&
    can(regex("(?i)^/subscriptions/[0-9a-f-]{36}/resourceGroups/[^/]+/providers/Microsoft.App/managedEnvironments/[^/]+$", local.app.container_app_environment_id)) &&
    can(regex("(?i)^/subscriptions/[0-9a-f-]{36}/resourceGroups/[^/]+/providers/Microsoft.ManagedIdentity/userAssignedIdentities/[^/]+$", local.app.obo_identity_resource_id)) &&
    can(regex("^[a-z0-9][a-z0-9.-]*[a-z0-9]$", local.app.environment_default_domain)) &&
    can(regex("^[a-z0-9][a-z0-9.-]*[a-z0-9]$", local.app.registry_server)) &&
    strcontains(local.app.registry_server, ".") &&
    alltrue([for image in [local.app.api_image, local.app.web_image] :
      startswith(image, "${local.app.registry_server}/") &&
      can(regex("^[^[:space:]@]+@sha256:[0-9a-f]{64}$", image))
    ]) &&
    alltrue([for id in [local.app.tenant_id, local.app.obo_identity_client_id, local.app.allowed_spa_client_id, local.app.fabric_workspace_id, local.app.fabric_data_agent_id] :
      can(regex("(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", id)) &&
      id != "00000000-0000-0000-0000-000000000000"
    ]) &&
    alltrue([for value in [local.app.api_audience, local.app.api_required_user_scope, local.app.obo_audience, local.app.obo_scope] :
      length(trimspace(value)) > 0 && value == trimspace(value)
    ]) &&
    alltrue([for value in [local.app.submit_not_after_utc, local.app.poll_not_after_utc, local.app.not_after_utc] :
      can(regex("^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d{1,6})?(Z|\\+00:00)$", value)) &&
      can(formatdate("", value))
    ]) &&
    timecmp(timeadd(local.app.submit_not_after_utc, "9m"), local.app.poll_not_after_utc) == 0 &&
    timecmp(timeadd(local.app.poll_not_after_utc, "16m"), local.app.not_after_utc) == 0 &&
    local.app.api_port == 8080 &&
    local.app.web_port == 3000 &&
    alltrue([for path in [local.app.web_liveness_path, local.app.web_readiness_path] :
      can(regex("^/[^?#[:space:]]*$", path))
    ]),
    false
  )

  sensitive_inputs_valid = !local.apps_enabled ? true : try(
    length(keys(jsondecode(var.pilot_claims_policy_json))) == 2 &&
    alltrue([for key in ["oid", "tid"] : contains(keys(jsondecode(var.pilot_claims_policy_json)), key)]) &&
    alltrue([for id in [jsondecode(var.pilot_claims_policy_json).oid, jsondecode(var.pilot_claims_policy_json).tid] :
      can(regex("(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", id)) &&
      id != "00000000-0000-0000-0000-000000000000"
    ]) &&
    lower(jsondecode(var.pilot_claims_policy_json).tid) == lower(local.app.tenant_id) &&
    length(keys(jsondecode(var.pilot_grants_json))) == 1 &&
    alltrue([for subject in keys(jsondecode(var.pilot_grants_json)) :
      length(regexall(".", subject)) <= 320 &&
      can(regex("^[^@[:space:][:cntrl:]\\p{Z}\\x{0085}]+@[^@[:space:][:cntrl:]\\p{Z}\\x{0085}]+$", subject))
    ]) &&
    alltrue([for grants in values(jsondecode(var.pilot_grants_json)) :
      length(grants) == 1 &&
      alltrue([for key in keys(grants[0]) : contains(["role", "scope", "mcp_specialist_id"], key)]) &&
      contains(["reader", "operator", "approver", "admin"], lower(grants[0].role)) &&
      (!contains(keys(grants[0]), "scope") || try(jsonencode(grants[0].scope), "") == "{}") &&
      try(grants[0].mcp_specialist_id, "") == ""
    ]) &&
    length(distinct([for grants in values(jsondecode(var.pilot_grants_json)) : jsonencode(grants)])) == 1,
    false
  )
}

resource "azurerm_user_assigned_identity" "pull" {
  name                = var.pull_identity_name
  resource_group_name = var.resource_group_name
  location            = var.location
  tags                = var.tags

  lifecycle {
    precondition {
      condition     = !local.apps_enabled || (var.identity_propagation_verified && var.pilot_contract_and_inputs_verified)
      error_message = "Before app planning, complete the identity propagation wait and verify the pilot contracts and protected inputs."
    }
  }
}

resource "azurerm_role_assignment" "pull" {
  scope                            = var.registry_resource_id
  role_definition_name             = "AcrPull"
  principal_id                     = azurerm_user_assigned_identity.pull.principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_container_app" "api" {
  count                        = local.apps_enabled ? 1 : 0
  name                         = try(local.app.api_name, "")
  resource_group_name          = var.resource_group_name
  container_app_environment_id = try(local.app.container_app_environment_id, "")
  revision_mode                = "Single"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.pull.id, try(local.app.obo_identity_resource_id, "")]
  }

  registry {
    server   = try(local.app.registry_server, "")
    identity = azurerm_user_assigned_identity.pull.id
  }

  secret {
    name  = "pilot-grants"
    value = var.pilot_grants_json
  }

  secret {
    name  = "pilot-claims-policy"
    value = var.pilot_claims_policy_json
  }

  template {
    min_replicas = 1
    max_replicas = 1

    container {
      name   = "api"
      image  = try(local.app.api_image, "")
      cpu    = 0.5
      memory = "1Gi"

      env {
        name  = "AIOPS_API_AUTH"
        value = "entra"
      }
      env {
        name  = "AIOPS_ENTRA_TENANT_ID"
        value = try(local.app.tenant_id, "")
      }
      env {
        name  = "AIOPS_ENTRA_AUDIENCE"
        value = try(local.app.api_audience, "")
      }
      env {
        name  = "AIOPS_ENTRA_REQUIRED_USER_SCOPE"
        value = try(local.app.api_required_user_scope, "")
      }
      env {
        name  = "AIOPS_API_CORS_ORIGINS"
        value = local.web_origin
      }
      env {
        name        = "AIOPS_API_GATEWAY_GRANTS"
        secret_name = "pilot-grants"
      }
      env {
        name        = "AIOPS_DATA_AGENT_PILOT_CLAIMS_POLICY"
        secret_name = "pilot-claims-policy"
      }
      env {
        name  = "AIOPS_DATA_AGENT_PILOT_SUBMIT_NOT_AFTER_UTC"
        value = try(local.app.submit_not_after_utc, "")
      }
      env {
        name  = "AIOPS_DATA_AGENT_PILOT_POLL_NOT_AFTER_UTC"
        value = try(local.app.poll_not_after_utc, "")
      }
      env {
        name  = "AIOPS_DATA_AGENT_PILOT_NOT_AFTER_UTC"
        value = try(local.app.not_after_utc, "")
      }
      env {
        name  = "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID"
        value = try(local.app.obo_identity_client_id, "")
      }
      env {
        name  = "AIOPS_DATA_AGENT_OBO_AUDIENCE"
        value = try(local.app.obo_audience, "")
      }
      env {
        name  = "AIOPS_DATA_AGENT_OBO_SCOPE"
        value = try(local.app.obo_scope, "")
      }
      env {
        name  = "AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS"
        value = jsonencode([try(local.app.allowed_spa_client_id, "")])
      }
      env {
        name  = "FABRIC_WORKSPACE_ID"
        value = try(local.app.fabric_workspace_id, "")
      }
      env {
        name  = "FABRIC_GOLD_GROUNDING_AGENT_ID"
        value = try(local.app.fabric_data_agent_id, "")
      }
      env {
        name  = "FABRIC_GOLD_GROUNDING_TOOL_NAME"
        value = "DataAgent_AI_Ops_Data_Agent"
      }

      liveness_probe {
        transport = "HTTP"
        port      = try(local.app.api_port, 0)
        path      = "/health"
      }
      readiness_probe {
        transport = "HTTP"
        port      = try(local.app.api_port, 0)
        path      = "/ready"
      }
    }
  }

  lifecycle {
    precondition {
      condition     = local.app_inputs_valid
      error_message = "Private app settings must include valid distinct names, resource IDs, exact registry digests, endpoints, and setup IDs."
    }
    precondition {
      condition     = local.sensitive_inputs_valid
      error_message = "The protected policy and single-user unrestricted read grant map are missing or invalid."
    }
    precondition {
      condition     = lower(try(local.app.obo_identity_resource_id, "")) != lower(azurerm_user_assigned_identity.pull.id)
      error_message = "The OBO identity must be distinct from the new pull identity."
    }
  }

  depends_on = [azurerm_role_assignment.pull]
}

resource "azurerm_container_app" "web" {
  count                        = local.apps_enabled ? 1 : 0
  name                         = try(local.app.web_name, "")
  resource_group_name          = var.resource_group_name
  container_app_environment_id = try(local.app.container_app_environment_id, "")
  revision_mode                = "Single"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.pull.id]
  }

  registry {
    server   = try(local.app.registry_server, "")
    identity = azurerm_user_assigned_identity.pull.id
  }

  template {
    min_replicas = 1
    max_replicas = 1

    container {
      name   = "web"
      image  = try(local.app.web_image, "")
      cpu    = 0.5
      memory = "1Gi"

      liveness_probe {
        transport = "HTTP"
        port      = try(local.app.web_port, 0)
        path      = try(local.app.web_liveness_path, "")
      }
      readiness_probe {
        transport = "HTTP"
        port      = try(local.app.web_port, 0)
        path      = try(local.app.web_readiness_path, "")
      }
    }
  }

  lifecycle {
    precondition {
      condition     = local.app_inputs_valid
      error_message = "Private app settings must include valid distinct names, resource IDs, exact registry digests, endpoints, and setup IDs."
    }
  }

  depends_on = [azurerm_role_assignment.pull]
}
