variable "enable_domain_refresh_job" {
  description = "Create the independent scheduled broad-domain refresh Job after the inventory product is ready."
  type        = bool
  default     = false
}

variable "domain_refresh_image_digest" {
  description = "Immutable reviewed API image digest containing fabric.domain_refresh."
  type        = string
  default     = ""

  validation {
    condition     = var.domain_refresh_image_digest == "" || can(regex("^sha256:[0-9a-f]{64}$", var.domain_refresh_image_digest))
    error_message = "domain_refresh_image_digest must be a lowercase sha256 image digest."
  }
}

variable "domain_refresh_schedule" {
  description = "Five-field UTC cron expression for the independent domain refresh."
  type        = string
  default     = "0 16 * * *"

  validation {
    condition     = length(split(" ", trimspace(var.domain_refresh_schedule))) == 5
    error_message = "domain_refresh_schedule must be a five-field UTC cron expression."
  }
}

variable "domain_refresh_graph_workspace_id" {
  description = "Setup-selected workspace ID containing the graph to refresh."
  type        = string
  default     = ""
}

variable "domain_refresh_graph_model_id" {
  description = "Setup-selected graph model ID to refresh after domain publication."
  type        = string
  default     = ""
}

variable "domain_refresh_bootstrap_source_generation" {
  description = "Optional verified combined generation used only to bootstrap an empty domain history."
  type        = string
  default     = ""

  validation {
    condition     = var.domain_refresh_bootstrap_source_generation == "" || can(regex("^[A-Za-z0-9_-]+$", var.domain_refresh_bootstrap_source_generation))
    error_message = "domain_refresh_bootstrap_source_generation must be one safe generation ID."
  }
}

resource "azurerm_container_app_job" "domain_refresh" {
  count                        = var.enable_domain_refresh_job ? 1 : 0
  name                         = "${local.base}-domain-refresh"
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

  registry {
    server   = local.registry_server
    identity = azurerm_user_assigned_identity.ontology_publisher.id
  }

  schedule_trigger_config {
    cron_expression          = var.domain_refresh_schedule
    parallelism              = 1
    replica_completion_count = 1
  }

  template {
    container {
      name    = "domain-refresh"
      image   = "${local.registry_server}/${var.api_image_repository}@${var.domain_refresh_image_digest}"
      cpu     = local.ontology_job_cpu
      memory  = local.ontology_job_memory
      command = ["python", "-m", "fabric.domain_refresh"]

      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.ontology_publisher.client_id
      }
      env {
        name  = "AIOPS_DEPLOYMENT_TENANT_ID"
        value = var.tenant_id
      }
      env {
        name  = "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID"
        value = var.subscription_id
      }
      env {
        name  = "AIOPS_HOME"
        value = local.onelake_aiops_home
      }
      env {
        name  = "AIOPS_CONNECTOR_OUTPUT_DIR"
        value = local.onelake_aiops_home
      }
      env {
        name  = "AIOPS_CONNECTION_HOME"
        value = local.ontology_connection_home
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
        value = jsonencode({ fabric = local.fabric_publisher_runtime_config })
      }
      env {
        name  = "AIOPS_IDENTITY_SOURCE"
        value = "inventory"
      }
      env {
        name  = "AIOPS_DOMAIN_BOOTSTRAP_SOURCE_GENERATION"
        value = var.domain_refresh_bootstrap_source_generation
      }
      env {
        name  = "AIOPS_GRAPH_REFRESH_WORKSPACE_ID"
        value = var.domain_refresh_graph_workspace_id
      }
      env {
        name  = "AIOPS_GRAPH_REFRESH_GRAPH_MODEL_ID"
        value = var.domain_refresh_graph_model_id
      }
    }
  }

  tags = local.tags

  lifecycle {
    precondition {
      condition = var.enable_fabric && var.domain_refresh_image_digest != "" && alltrue([
        for id in [var.domain_refresh_graph_workspace_id, var.domain_refresh_graph_model_id] :
        can(regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", id)) && id != "00000000-0000-0000-0000-000000000000"
      ])
      error_message = "The domain refresh Job requires Fabric, a reviewed image digest, and the setup-selected graph workspace and model IDs."
    }
  }

  depends_on = [
    azurerm_role_assignment.ontology_publisher_acr_pull,
    fabric_workspace_role_assignment.ontology_publisher_ops,
  ]
}
