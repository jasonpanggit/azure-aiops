# ---------------------------------------------------------------------------
# Container Apps: the API and the web workbench.
# ---------------------------------------------------------------------------

locals {
  registry_server = azurerm_container_registry.main.login_server
  api_live_environment_names = nonsensitive([
    for item in var.api_live_environment : item.name
  ])
  api_workload_auth_values = var.enable_apim ? {
    AIOPS_WORKLOAD_AUTH_MODE         = "managed_identity"
    AIOPS_WORKLOAD_TENANT_ID         = var.tenant_id
    AIOPS_WORKLOAD_AUDIENCE          = var.entra_api_audience
    AIOPS_WORKLOAD_ALLOWED_CLIENT_ID = azurerm_user_assigned_identity.mcp_server.client_id
    AIOPS_WORKLOAD_ALLOWED_OBJECT_ID = azurerm_user_assigned_identity.mcp_server.principal_id
  } : {}
  api_live_environment_entries = [
    for item in var.api_live_environment : item
    if var.enable_apim || item.name != "AIOPS_WORKLOAD_AUTH_MODE"
  ]
  api_missing_workload_auth_values = {
    for name, value in local.api_workload_auth_values : name => value
    if !contains(local.api_live_environment_names, name)
  }

  api_image = var.api_image_digest != "" ? "${local.registry_server}/${var.api_image_repository}@${var.api_image_digest}" : "${local.registry_server}/${var.api_image_repository}:${var.image_tag}"
  web_image = var.web_image_digest != "" ? "${local.registry_server}/${var.web_image_repository}@${var.web_image_digest}" : "${local.registry_server}/${var.web_image_repository}:${var.image_tag}"

  # Placeholder used before the real images exist in the registry. Container
  # Apps requires an image at creation time, and a first apply necessarily
  # precedes the first push.
  placeholder_image = "mcr.microsoft.com/k8se/quickstart:latest"

  # Container app FQDNs are `<app name>.<environment default domain>`. Deriving
  # them from the environment rather than from the app resources is what lets
  # each app know the other's URL: referencing the peer's computed fqdn would
  # make the two apps mutually dependent and fail with a cycle.
  api_fqdn = "${local.base}-api.${azurerm_container_app_environment.main.default_domain}"
  web_fqdn = "${local.base}-web.${azurerm_container_app_environment.main.default_domain}"

  api_base_url = "https://${local.api_fqdn}"
  web_base_url = "https://${local.web_fqdn}"

  # Staged rollout of the canonical OrchestrationService (Plan 11-12 Task 2).
  #
  #   compatibility -> serve legacy projections, record canonical decisions
  #   shadow        -> compare canonical vs fallback without double-running
  #                    external tools/models or exposing any mutation
  #   canary        -> canonical default for a bounded traffic share, with an
  #                    automatic hold on any predetermined threshold failure
  #   default       -> canonical default for all traffic
  #
  # Canary traffic is bounded only in canary mode; every other mode is 0% or
  # 100% and never a partial split. Rollback restores the prior revision/mode
  # without rewriting threads or ledgers, so the fallback mode is retained
  # alongside the active mode.
  copilot_canary_percentage = (
    var.copilot_rollout_mode == "canary" ? var.copilot_canary_percentage :
    var.copilot_rollout_mode == "default" ? 100 : 0
  )
  # Deterministic rollback target: the governed page-anchored fallback that
  # remains selectable throughout Phase 11. Never a big-bang cutover.
  copilot_rollback_mode = "compatibility"
}

variable "copilot_rollout_mode" {
  description = "Staged rollout mode for the canonical Operations Copilot orchestrator: compatibility, shadow, canary, or default. Introduces the canonical service without a big-bang break and is reversible to the prior mode/revision."
  type        = string
  default     = "compatibility"

  validation {
    condition     = contains(["compatibility", "shadow", "canary", "default"], var.copilot_rollout_mode)
    error_message = "copilot_rollout_mode must be one of compatibility, shadow, canary, default."
  }
}

variable "copilot_canary_percentage" {
  description = "Bounded share of traffic the canonical orchestrator serves as default while copilot_rollout_mode is 'canary'. Ignored in other modes."
  type        = number
  default     = 10

  validation {
    condition     = var.copilot_canary_percentage >= 0 && var.copilot_canary_percentage <= 100
    error_message = "copilot_canary_percentage must be between 0 and 100."
  }
}

resource "azurerm_container_app_environment" "main" {
  name                = "${local.base}-cae"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location

  # Not computed in the 5.x provider: it must be set explicitly before
  # log_analytics_workspace_id is accepted.
  logs_destination           = "log-analytics"
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id
  infrastructure_subnet_id   = azurerm_subnet.container_apps.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
    minimum_count         = 0
    maximum_count         = 0
  }

  dynamic "workload_profile" {
    for_each = var.container_app_additional_workload_profiles
    content {
      name                  = workload_profile.key
      workload_profile_type = workload_profile.value.workload_profile_type
      minimum_count         = workload_profile.value.minimum_count
      maximum_count         = workload_profile.value.maximum_count
    }
  }

  tags = local.tags
}

# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

resource "azurerm_container_app" "api" {
  lifecycle {
    # Container App secret values are not readable back from ARM. Preserve
    # the live set (including legacy secret entries) instead of deleting
    # secrets Terraform cannot reconstruct from configuration.
    ignore_changes = [secret]

    precondition {
      condition = local.ontology_curator_isolated_mcp ? !contains(
        [for subject in keys(jsondecode(var.entra_grants_json)) : lower(subject)],
        lower(var.ontology_curator_mcp_identity.principal_id)
      ) : true
      error_message = "Isolated curator identity must not overwrite an existing subject grant."
    }
    precondition {
      condition = local.ontology_maintenance_enabled ? !contains(
        [for subject in keys(jsondecode(var.entra_grants_json)) : lower(subject)],
        local.ontology_maintenance_subject
      ) : true
      error_message = "Explicit maintenance identity must not overwrite an existing base subject grant."
    }
    precondition {
      condition     = length(local.api_live_environment_names) > 0 || var.allow_empty_api_environment
      error_message = "An empty API environment requires explicit new-deployment bootstrap authorization; import the live environment for an existing API."
    }
    precondition {
      condition     = !var.enable_azure_mcp_request_mediation || var.enable_apim
      error_message = "Azure MCP request mediation requires the APIM Azure MCP route."
    }
    precondition {
      condition = !var.enable_apim || (
        can(regex("^(api://)?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", var.entra_api_audience)) &&
        lower(trimprefix(var.entra_api_audience, "api://")) != "00000000-0000-0000-0000-000000000000" &&
        can(regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", var.tenant_id)) &&
        lower(var.tenant_id) != "00000000-0000-0000-0000-000000000000"
      )
      error_message = "Gateway managed identity requires a nonzero tenant UUID and the existing API application UUID, optionally prefixed by api://, as entra_api_audience."
    }
    precondition {
      condition     = local.api_fabric_iq_supported
      error_message = "Fabric IQ requires the deployment's Fabric workspace and Lakehouse."
    }
    precondition {
      condition     = local.api_data_agent_obo_supported
      error_message = "The Data Agent OBO credential identity requires Fabric and valid setup-selected API audience and scope bindings."
    }
    precondition {
      condition     = local.api_data_agent_obo_distinct_deployer
      error_message = "The Data Agent OBO API application must be distinct from the deployment service principal."
    }
    precondition {
      condition     = local.api_data_agent_obo_attachment_supported
      error_message = "The Data Agent OBO identity must be provisioned before it can be attached to the API."
    }
    precondition {
      condition     = local.api_data_agent_delegation_check_supported
      error_message = "The Data Agent delegation check requires an attached, valid, dedicated OBO identity and audience."
    }
    precondition {
      condition     = local.api_snapshot_bindings_match && local.api_snapshot_fabric_matches && local.api_snapshot_capabilities_match
      error_message = "The imported API deployment bindings or capabilities do not match this tenant, subscription, identity, roots, or Fabric target. Review and import the correct API environment."
    }
    precondition {
      condition     = local.api_snapshot_setup_matches
      error_message = "The imported API authentication, endpoint, or orchestration settings do not match this setup. Reconcile them deliberately before applying."
    }
    precondition {
      condition     = local.api_snapshot_specialists_match
      error_message = "The imported API specialist settings do not match the selected promotion and version pins. Reconcile the snapshot and approved activation before applying."
    }
    precondition {
      condition     = local.api_bootstrap_secret_mapping_matches
      error_message = "Fresh API Key Vault bootstrap mappings must reference secret-backed environment entries configured for this deployment."
    }
  }
  name                         = "${local.base}-api"
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = var.api_revision_mode

  identity {
    type         = "UserAssigned"
    identity_ids = local.api_user_assigned_identity_ids
  }

  workload_profile_name = var.api_workload_profile_name

  registry {
    server = local.registry_server
    # Must be a user-assigned identity that is also on the app's identity
    # block; a system-assigned identity cannot be referenced here.
    identity = azurerm_user_assigned_identity.apps.id
  }

  dynamic "secret" {
    for_each = var.nvd_api_key != "" ? [var.nvd_api_key] : []
    content {
      name  = "nvd-api-key"
      value = secret.value
    }
  }

  dynamic "secret" {
    for_each = var.refresh_trigger_secret != "" ? [var.refresh_trigger_secret] : []
    content {
      name  = "refresh-trigger-secret"
      value = secret.value
    }
  }

  # Versionless references let Key Vault rotation publish a new active or
  # previous version without placing key material in Terraform configuration
  # or state. The existing user-assigned app identity resolves both values.
  secret {
    name                = "cursor-active"
    identity            = azurerm_user_assigned_identity.apps.id
    key_vault_secret_id = "${azurerm_key_vault.main.vault_uri}secrets/exposure-cursor-active"
  }

  secret {
    name                = "cursor-previous"
    identity            = azurerm_user_assigned_identity.apps.id
    key_vault_secret_id = "${azurerm_key_vault.main.vault_uri}secrets/exposure-cursor-previous"
  }

  ingress {
    external_enabled = var.api_external_ingress
    target_port      = 8080
    transport        = "auto"

    traffic_weight {
      latest_revision = var.api_revision_suffix == ""
      revision_suffix = var.api_revision_suffix == "" ? null : var.api_revision_suffix
      percentage      = 100
    }
  }

  template {
    min_replicas = var.api_min_replicas
    max_replicas = var.api_max_replicas

    container {
      name   = "api"
      image  = var.deploy_images ? local.api_image : local.placeholder_image
      cpu    = var.api_cpu
      memory = var.api_container_memory

      dynamic "env" {
        for_each = local.api_live_environment_entries
        content {
          name        = env.value.name
          value       = lookup(local.api_workload_auth_values, env.value.name, env.value.value)
          secret_name = env.value.secret_name
        }
      }

      dynamic "env" {
        for_each = local.api_missing_deployment_binding_names
        content {
          name  = env.value
          value = local.api_deployment_binding_values[env.value]
        }
      }

      dynamic "env" {
        for_each = local.api_missing_workload_auth_values
        content {
          name  = env.value
          value = env.value
        }
      }

      dynamic "env" {
        for_each = local.api_bootstrap_environment_names
        content {
          name  = env.value
          value = local.api_bootstrap_environment[env.value]
        }
      }

      dynamic "env" {
        for_each = local.api_bootstrap_secret_references
        content {
          name        = env.key
          secret_name = env.value
        }
      }

      liveness_probe {
        transport               = "HTTP"
        port                    = 8080
        path                    = "/health"
        initial_delay           = 60
        interval_seconds        = 30
        timeout                 = 10
        failure_count_threshold = 30
      }

      readiness_probe {
        transport               = "HTTP"
        port                    = 8080
        path                    = "/ready"
        timeout                 = 10
        failure_count_threshold = 6
      }
    }
  }

  tags = local.tags

  depends_on = [
    azurerm_role_assignment.acr_pull,
    azurerm_role_assignment.kv_apps,
    # The active revision may only come up behind a satisfied parity gate:
    # its specialist activation mapping is either a previously validated,
    # promoted provider-ID mapping or the legacy eight-agent rollback set.
    terraform_data.foundry_specialist_promotion_gate,
  ]
}

# ---------------------------------------------------------------------------
# Durable Exposure enrichment
#
# This job uses the exact API image and managed identity selected above, but
# replaces the web process with the bounded worker CLI. A schedule-triggered
# Container Apps Job remains manually startable through Azure for recovery;
# no request path or always-running API replica schedules provider work.
# ---------------------------------------------------------------------------

resource "azurerm_container_app_job" "exposure_enrichment" {
  name                         = "${local.base}-exposure-enrichment"
  resource_group_name          = azurerm_resource_group.main.name
  location                     = azurerm_resource_group.main.location
  container_app_environment_id = azurerm_container_app_environment.main.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 900
  replica_retry_limit          = 2

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.apps.id]
  }

  registry {
    server   = local.registry_server
    identity = azurerm_user_assigned_identity.apps.id
  }

  dynamic "secret" {
    for_each = var.nvd_api_key != "" ? [var.nvd_api_key] : []
    content {
      name  = "nvd-api-key"
      value = secret.value
    }
  }

  schedule_trigger_config {
    cron_expression          = var.exposure_enrichment_schedule
    parallelism              = 1
    replica_completion_count = 1
  }

  template {
    container {
      name   = "exposure-enrichment"
      image  = var.deploy_images ? local.api_image : local.placeholder_image
      cpu    = var.api_cpu
      memory = var.api_memory
      command = [
        "python",
      ]
      args = [
        "/app/scripts/refresh_exposure_enrichment.py",
        "--all-due",
        "--max-items",
        tostring(var.exposure_enrichment_max_items),
      ]

      env {
        name  = "AIOPS_HOME"
        value = var.enable_fabric ? "abfss://${fabric_workspace.ops[0].id}@onelake.dfs.fabric.microsoft.com/${fabric_lakehouse.context_graph[0].id}/Files/aiops" : "/tmp/aiops"
      }

      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.apps.client_id
      }

      env {
        name  = "APPLICATIONINSIGHTS_CONNECTION_STRING"
        value = azurerm_application_insights.main.connection_string
      }

      dynamic "env" {
        for_each = var.nvd_api_key != "" ? [1] : []
        content {
          name        = "NVD_API_KEY"
          secret_name = "nvd-api-key"
        }
      }
    }
  }

  tags = local.tags

  depends_on = [
    azurerm_role_assignment.acr_pull,
    fabric_workspace_role_assignment.apps,
  ]
}

# ---------------------------------------------------------------------------
# Web workbench
# ---------------------------------------------------------------------------

resource "azurerm_container_app" "web" {
  name                         = "${local.base}-web"
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azurerm_container_app_environment.main.id
  revision_mode                = "Single"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.apps.id]
  }

  workload_profile_name = "Consumption"

  registry {
    server   = local.registry_server
    identity = azurerm_user_assigned_identity.apps.id
  }

  ingress {
    external_enabled = true
    target_port      = 3000
    transport        = "auto"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.web_min_replicas
    max_replicas = var.web_max_replicas

    container {
      name   = "web"
      image  = var.deploy_images ? local.web_image : local.placeholder_image
      cpu    = var.web_cpu
      memory = var.web_memory

      # Served to the browser at runtime by /api/config, so one image works in
      # every environment rather than being baked at build time.
      env {
        name  = "AIOPS_API_BASE_URL"
        value = local.api_base_url
      }

      env {
        name  = "NODE_ENV"
        value = "production"
      }

      liveness_probe {
        transport     = "HTTP"
        port          = 3000
        path          = "/api/config"
        initial_delay = 10
      }

      readiness_probe {
        transport = "HTTP"
        port      = 3000
        path      = "/api/config"
      }
    }
  }

  tags = local.tags

  depends_on = [azurerm_role_assignment.acr_pull]
}
