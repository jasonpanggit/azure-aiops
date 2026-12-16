variable "enable_inventory_publication_job" {
  description = "Create the dedicated registered-connection inventory acquisition and Fabric publication job."
  type        = bool
  default     = false
}

variable "inventory_publication_schedule" {
  description = "UTC cron for inventory publication; empty keeps the job manual until initial publication is verified."
  type        = string
  default     = ""
}

variable "inventory_publication_image_digest" {
  description = "Immutable API image digest for this producer only. Required whenever the job is enabled: the API requires the publisher gate's attestation, so the job must never run an image that predates or lacks the enforcing gate, and it never falls back to the discovery image."
  type        = string
  default     = ""
  nullable    = false

  validation {
    condition     = var.inventory_publication_image_digest == "" || can(regex("^sha256:[0-9a-f]{64}$", var.inventory_publication_image_digest))
    error_message = "inventory_publication_image_digest must be empty or a sha256 digest."
  }

  validation {
    condition     = !var.enable_inventory_publication_job || var.inventory_publication_image_digest != ""
    error_message = "inventory_publication_image_digest is required when enable_inventory_publication_job is true; the inventory job does not fall back to the discovery image."
  }
}

variable "inventory_publication_cpu" {
  description = "vCPU for the inventory publication replica; must be a Container Apps consumption pairing with inventory_publication_memory."
  type        = number
  default     = 2
  nullable    = false

  validation {
    condition     = contains([0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 2.75, 3, 3.25, 3.5, 3.75, 4], var.inventory_publication_cpu)
    error_message = "inventory_publication_cpu must be a supported Container Apps consumption vCPU value."
  }
}

variable "inventory_publication_memory" {
  description = "Memory for the inventory publication replica, for example 4Gi or 8Gi."
  type        = string
  default     = "4Gi"
  nullable    = false

  validation {
    condition     = can(regex("^[0-9]+(\\.[0-9]+)?Gi$", var.inventory_publication_memory))
    error_message = "inventory_publication_memory must look like 4Gi or 8Gi."
  }
}

variable "inventory_publication_gate_mode" {
  description = "Pre-promotion candidate gate mode for the inventory publication job. Only enforce is accepted: the API serves a generation only with the gate's attestation, so record or off would promote generations the API then refuses."
  type        = string
  default     = "enforce"
  nullable    = false

  validation {
    condition     = var.inventory_publication_gate_mode == "enforce"
    error_message = "inventory_publication_gate_mode must be enforce; record and off promote generations the attesting API refuses to serve."
  }
}

variable "inventory_publication_exposure_history_mode" {
  description = "Exposure observation history path for the inventory publication job's domain refresh: slim (single streaming pass, bounded memory, default), legacy (previous whole-history path) or shadow (runs both, fails on any difference, publishes legacy). See docs/EXPOSURE_HISTORY_MODES.md."
  type        = string
  default     = "slim"
  nullable    = false

  validation {
    condition     = contains(["legacy", "slim", "shadow"], var.inventory_publication_exposure_history_mode)
    error_message = "inventory_publication_exposure_history_mode must be legacy, slim or shadow."
  }
}

variable "inventory_publication_exposure_observation_dedupe" {
  description = "Write-time dedupe of unchanged Exposure observations in the inventory publication job: on (default; the owner accepted D1/D2/D4 on 2026-12-15; drops redundant observations, so observation_count counts recorded changes and last_observed_at is the last change), shadow (computes and logs what would be dropped, publishes everything) or off (previous behaviour). See docs/EXPOSURE_HISTORY_MODES.md."
  type        = string
  default     = "on"
  nullable    = false

  validation {
    condition     = contains(["off", "shadow", "on"], var.inventory_publication_exposure_observation_dedupe)
    error_message = "inventory_publication_exposure_observation_dedupe must be off, shadow or on."
  }
}

variable "inventory_publication_native_registry_mapping" {
  description = "Publish the qualified native registry pair table without enabling legacy Ontology definition writes."
  type        = bool
  default     = false
  nullable    = false
}

variable "inventory_publication_domain_bootstrap_source_generation" {
  description = "Optional verified combined generation used once to bootstrap an empty broad-domain history."
  type        = string
  default     = ""
  nullable    = false

  validation {
    condition     = var.inventory_publication_domain_bootstrap_source_generation == "" || can(regex("^[A-Za-z0-9_-]+$", var.inventory_publication_domain_bootstrap_source_generation))
    error_message = "inventory_publication_domain_bootstrap_source_generation must be one safe generation ID."
  }
}

variable "inventory_publication_graph_refresh_target" {
  description = "Optional reviewed workspace and GraphModel UUIDs for the bounded post-publication refresh chain; null disables it."
  type = object({
    workspace_id   = string
    graph_model_id = string
  })
  default = null

  validation {
    condition = var.inventory_publication_graph_refresh_target == null ? true : alltrue([
      for id in [var.inventory_publication_graph_refresh_target.workspace_id, var.inventory_publication_graph_refresh_target.graph_model_id] :
      can(regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", id))
    ])
    error_message = "inventory_publication_graph_refresh_target requires both workspace_id and graph_model_id UUIDs."
  }
}

locals {
  inventory_publication_image = "${local.registry_server}/${var.api_image_repository}@${var.inventory_publication_image_digest}"
  inventory_publication_runtime_config = var.enable_fabric ? merge(local.fabric_publisher_runtime_config, {
    table_schema = var.inventory_publication_native_registry_mapping ? "" : local.fabric_publisher_runtime_config.table_schema
    ontology = merge(local.fabric_publisher_runtime_config.ontology, {
      enabled                 = var.inventory_publication_native_registry_mapping ? false : local.fabric_publisher_runtime_config.ontology.enabled
      ontology_id             = var.inventory_publication_native_registry_mapping ? "" : local.fabric_publisher_runtime_config.ontology.ontology_id
      native_registry_mapping = var.inventory_publication_native_registry_mapping
    })
  }) : null
  inventory_publication_product_env = merge(
    { AIOPS_IDENTITY_SOURCE = "inventory" },
    { AIOPS_INVENTORY_PUBLISHER_GATE_MODE = var.inventory_publication_gate_mode },
    { FABRIC_EXPOSURE_HISTORY_MODE = var.inventory_publication_exposure_history_mode },
    { FABRIC_EXPOSURE_OBSERVATION_DEDUPE = var.inventory_publication_exposure_observation_dedupe },
    var.inventory_publication_domain_bootstrap_source_generation != "" ? {
      AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION = var.inventory_publication_domain_bootstrap_source_generation
    } : {},
  )
  inventory_publication_graph_refresh_env = var.inventory_publication_graph_refresh_target == null ? {} : {
    AIOPS_GRAPH_REFRESH_WORKSPACE_ID   = var.inventory_publication_graph_refresh_target.workspace_id
    AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID = var.inventory_publication_graph_refresh_target.graph_model_id
  }
}

locals {
  inventory_job_dispatch_enabled = var.enable_fabric && var.enable_inventory_publication_job
}

# The API starts the Job under its own identity. Starting a Job is not granted
# to the shared apps identity attached to the web and enrichment workloads.
resource "azurerm_user_assigned_identity" "inventory_job_trigger" {
  count               = local.inventory_job_dispatch_enabled ? 1 : 0
  name                = "${local.base}-inventory-trigger-id"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  tags                = local.tags
}

resource "azurerm_role_definition" "inventory_job_trigger" {
  count = local.inventory_job_dispatch_enabled ? 1 : 0

  name        = "${local.base}-inventory-job-trigger"
  scope       = "/subscriptions/${var.subscription_id}"
  description = "Start and inspect the inventory publication Job."
  permissions {
    actions = [
      "Microsoft.App/jobs/read",
      "Microsoft.App/jobs/start/action",
      "Microsoft.App/jobs/executions/read",
      "Microsoft.App/jobs/execution/read",
    ]
  }
  assignable_scopes = ["/subscriptions/${var.subscription_id}"]
}

resource "azurerm_role_assignment" "inventory_job_trigger" {
  count                            = local.inventory_job_dispatch_enabled ? 1 : 0
  scope                            = azurerm_container_app_job.inventory_publication[0].id
  role_definition_id               = azurerm_role_definition.inventory_job_trigger[0].role_definition_resource_id
  principal_id                     = azurerm_user_assigned_identity.inventory_job_trigger[0].principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_role_assignment" "inventory_publisher_key_vault" {
  count = var.enable_fabric && var.enable_inventory_publication_job ? 1 : 0

  scope                            = azurerm_key_vault.main.id
  role_definition_name             = "Key Vault Secrets User"
  principal_id                     = azurerm_user_assigned_identity.ontology_publisher.principal_id
  skip_service_principal_aad_check = true
}

resource "azurerm_container_app_job" "inventory_publication" {
  count = var.enable_fabric && var.enable_inventory_publication_job ? 1 : 0

  name                         = "${local.base}-inventory-publication"
  resource_group_name          = azurerm_resource_group.main.name
  location                     = azurerm_resource_group.main.location
  container_app_environment_id = azurerm_container_app_environment.main.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 3600
  replica_retry_limit          = 0

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.ontology_publisher.id]
  }

  dynamic "secret" {
    for_each = var.enable_role_assignments ? [] : [1]
    content {
      name  = "acr-password"
      value = azurerm_container_registry.main.admin_password
    }
  }

  registry {
    server               = local.registry_server
    identity             = var.enable_role_assignments ? azurerm_user_assigned_identity.ontology_publisher.id : null
    username             = var.enable_role_assignments ? null : azurerm_container_registry.main.admin_username
    password_secret_name = var.enable_role_assignments ? null : "acr-password"
  }

  dynamic "manual_trigger_config" {
    for_each = var.inventory_publication_schedule == "" ? [1] : []
    content {
      parallelism              = 1
      replica_completion_count = 1
    }
  }

  dynamic "schedule_trigger_config" {
    for_each = var.inventory_publication_schedule != "" ? [1] : []
    content {
      cron_expression          = var.inventory_publication_schedule
      parallelism              = 1
      replica_completion_count = 1
    }
  }

  template {
    container {
      name    = "inventory-publication"
      image   = local.inventory_publication_image
      cpu     = var.inventory_publication_cpu
      memory  = var.inventory_publication_memory
      command = ["python", "-m", "intelligence.inventory.publication_cli"]

      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.ontology_publisher.client_id
      }
      env {
        name  = "AIOPS_HOME"
        value = local.onelake_aiops_home
      }
      env {
        name  = "AIOPS_CONNECTION_HOME"
        value = local.ontology_connection_home
      }
      env {
        name  = "AIOPS_CONNECTOR_OUTPUT_DIR"
        value = local.onelake_aiops_home
      }
      env {
        name  = "AIOPS_CONFIG_PATH"
        value = "/app/config.yaml"
      }
      env {
        name  = "AIOPS_FABRIC_CONFIG"
        value = "/app/fabric.config.yaml"
      }
      env {
        name  = "AIOPS_FABRIC_CONFIG_JSON"
        value = jsonencode({ fabric = local.inventory_publication_runtime_config })
      }
      env {
        name  = "AIOPS_IDENTITY_CLASS"
        value = "publisher"
      }
      dynamic "env" {
        for_each = local.inventory_publication_product_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.inventory_publication_graph_refresh_env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  depends_on = [
    azurerm_role_assignment.inventory_publisher_key_vault,
    fabric_workspace_role_assignment.ontology_publisher_tables,
  ]
  tags = local.tags
}
