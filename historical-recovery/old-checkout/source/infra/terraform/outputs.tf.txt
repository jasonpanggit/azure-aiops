output "resource_group_name" {
  description = "Resource group holding every resource in this deployment."
  value       = azurerm_resource_group.main.name
}

output "monitoring_workspace_binding" {
  description = "Setup-bound tenant, subscription, Log Analytics workspace, and location."
  value = {
    tenant_id             = var.tenant_id
    subscription_id       = var.subscription_id
    workspace_resource_id = azurerm_log_analytics_workspace.main.id
    location              = azurerm_log_analytics_workspace.main.location
  }
}

output "web_url" {
  description = "Operations Workbench URL."
  value       = "https://${azurerm_container_app.web.ingress[0].fqdn}"
}

output "api_url" {
  description = "Operations API base URL."
  value       = "https://${azurerm_container_app.api.ingress[0].fqdn}"
}

output "api_container_app_name" {
  description = "Container App whose environment must be imported before updating an existing API."
  value       = azurerm_container_app.api.name
}

output "container_registry" {
  description = "Registry login server, used by infra/scripts/build-and-push.sh."
  value       = azurerm_container_registry.main.login_server
}

output "api_image" {
  description = "Fully qualified API image reference expected by the API container app."
  value       = local.api_image
}

output "web_image" {
  description = "Fully qualified web image reference expected by the web container app."
  value       = local.web_image
}

output "foundry_project_endpoint" {
  description = "Foundry project data-plane endpoint (FOUNDRY_PROJECT_ENDPOINT)."
  value       = local.foundry_project_endpoint
}

output "foundry_agent_name" {
  description = "Prompt agent backing the Operations Copilot (FOUNDRY_AGENT_NAME)."
  value       = var.foundry_agent_name
}

output "foundry_model_deployment" {
  description = "Model deployment the prompt agent runs on."
  value       = azurerm_cognitive_deployment.chat.name
}

output "key_vault_name" {
  description = "Key Vault holding the API bearer token."
  value       = azurerm_key_vault.main.name
}

output "entra_web_client_id" {
  description = "Entra SPA application client ID compiled into the web image."
  value       = var.entra_web_client_id
}

output "apim_gateway_url" {
  description = "Non-secret APIM MCP gateway URL, or null when APIM is disabled."
  value       = local.foundry_mcp_server_url
}

output "apim_azure_mcp_gateway_url" {
  description = "Non-secret APIM gateway URL for the standalone Azure MCP server (azure-mcp path), or null when APIM is disabled."
  value       = var.enable_apim ? "${azurerm_api_management.main[0].gateway_url}/azure-mcp" : null
}

output "apim_resource_id" {
  description = "APIM resource identifier; no credentials or policy values are exposed."
  value       = var.enable_apim ? azurerm_api_management.main[0].id : null
}

output "apim_name" {
  description = "APIM service name, or null when APIM is disabled."
  value       = var.enable_apim ? azurerm_api_management.main[0].name : null
}

output "foundry_project_principal_id" {
  description = <<-EOT
    Object ID of the Foundry project's system-assigned identity. Add this as a
    key in entra_grants_json (AIOPS_ENTRA_GRANTS_JSON) with the grants
    specialist agents should be able to exercise over MCP, e.g.
    {"<this value>": [{"role": "reader"}]}, then re-apply -- Foundry's MCP
    connection authenticates as this identity when calling APIM.
  EOT
  value       = azurerm_cognitive_account_project.ops.identity[0].principal_id
}

output "apim_api_name" {
  description = "APIM MCP API name, or null when APIM is disabled."
  value       = try(azurerm_api_management_api.mcp[0].name, null)
}


output "fabric_workspace_id" {
  description = "Fabric workspace ID, or null when Fabric is disabled."
  value       = var.enable_fabric ? fabric_workspace.ops[0].id : null
}

output "fabric_lakehouse_id" {
  description = "Fabric lakehouse ID, or null when Fabric is disabled."
  value       = var.enable_fabric ? fabric_lakehouse.context_graph[0].id : null
}

output "fabric_gold_grounding_agent_id" {
  description = "Fabric Data Agent item ID; definition and publication are managed separately."
  value       = var.enable_fabric ? fabric_data_agent.gold_grounding[0].id : null
}

output "fabric_data_agent_obo_credential_identity" {
  description = "API-only confidential-client identity for future delegated Data Agent OBO, or null when not provisioned. This does not confer Fabric access."
  value = var.enable_fabric_data_agent_obo_identity ? {
    resource_id = azurerm_user_assigned_identity.data_agent_obo[0].id
    client_id   = azurerm_user_assigned_identity.data_agent_obo[0].client_id
    object_id   = azurerm_user_assigned_identity.data_agent_obo[0].principal_id
    tenant_id   = var.tenant_id
  } : null
}

output "fabric_capacity_name" {
  description = "Fabric capacity for this deployment, or null when Fabric is disabled."
  value       = var.enable_fabric ? azurerm_fabric_capacity.main[0].name : null
}

output "fabric_lakehouse_sql_endpoint" {
  description = "Lakehouse SQL endpoint metadata, when available; this is not a readiness check."
  value = var.enable_fabric ? {
    server   = try(fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.connection_string, null)
    database = try(fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.id, null)
  } : null
}

output "fabric_ontology_name" {
  description = "Ontology name used by the deployed runtime and setup tooling."
  value       = var.enable_fabric ? var.fabric_ontology_name : null
}

output "ontology_evidence_role_contract" {
  description = "Exact five-item contract consumed by the external OneLake ManagedIdentity Read reconciler."
  value = var.enable_fabric && var.ontology_discovery_environment == "validation" ? {
    principal_object_id   = azurerm_user_assigned_identity.azure_mcp.principal_id
    principal_resource_id = azurerm_user_assigned_identity.azure_mcp.id
    tenant_id             = var.tenant_id
    targets = {
      ontology_discovery_state = {
        workspace_id = fabric_workspace.ontology_discovery_state[0].id
        item_id      = fabric_lakehouse.ontology_discovery_state[0].id
      }

      ontology_command = {
        workspace_id = fabric_workspace.ontology_command[0].id
        item_id      = fabric_lakehouse.ontology_command[0].id
      }

      ontology_dispatch = {
        workspace_id = fabric_workspace.ontology_dispatch[0].id
        item_id      = fabric_lakehouse.ontology_dispatch[0].id
      }
      ontology_publication = {
        workspace_id = fabric_workspace.ontology_publication[0].id
        item_id      = fabric_lakehouse.ontology_publication[0].id
      }
      ontology_rbac_validation = {
        workspace_id = fabric_workspace.ontology_rbac_validation[0].id
        item_id      = fabric_lakehouse.ontology_rbac_validation[0].id
      }
    }
  } : null
}

output "ontology_coordinator_dispatch_role_contract" {
  description = "Exact coordinator dispatch-directory ReadWrite contract for the external OneLake role reconciler."
  value = var.enable_fabric ? {
    principal_object_id   = azurerm_user_assigned_identity.ontology_coordinator.principal_id
    principal_resource_id = azurerm_user_assigned_identity.ontology_coordinator.id
    tenant_id             = var.tenant_id
    workspace_id          = fabric_workspace.ontology_dispatch[0].id
    item_id               = fabric_lakehouse.ontology_dispatch[0].id
  } : null
}
