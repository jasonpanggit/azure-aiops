# Guards for the imported API environment snapshot (api_live_environment).
#
# Names this configuration manages always take Terraform's value, so a stale
# value for them simply shows up as a reviewable plan diff. The danger is the
# opposite direction: snapshot entries this configuration does not manage are
# preserved verbatim, so a snapshot taken from another deployment would carry
# that deployment's targets into this one. These checks reject such a snapshot
# before apply.
locals {
  # Deployment-bound settings derived from the same inputs and resources as the
  # API's explicit environment. Validation roots are snapshot-only: the API
  # configuration does not set them, so they are the settings that need a guard.
  api_deployment_binding_values = {
    AIOPS_DEPLOYMENT_TENANT_ID                = var.tenant_id
    AIOPS_DEPLOYMENT_SUBSCRIPTION_ID          = var.subscription_id
    AIOPS_ENTRA_TENANT_ID                     = var.tenant_id
    AZURE_CLIENT_ID                           = azurerm_user_assigned_identity.apps.client_id
    AIOPS_HOME                                = local.onelake_aiops_home
    AIOPS_CONNECTION_HOME                     = local.ontology_connection_home
    AIOPS_ONTOLOGY_COMMAND_HOME               = local.ontology_command_home
    AIOPS_ONTOLOGY_STATE_HOME                 = local.ontology_state_home
    AIOPS_ONTOLOGY_PUBLICATION_HOME           = local.ontology_publication_home
    AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME = local.ontology_validation_connection_home
    AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME    = local.ontology_fixture_home
    FABRIC_ONTOLOGY_NAME                      = var.fabric_ontology_name
    FABRIC_WORKSPACE_ID                       = var.enable_fabric ? fabric_workspace.ops[0].id : ""
    FABRIC_LAKEHOUSE_ID                       = var.enable_fabric ? fabric_lakehouse.context_graph[0].id : ""
    FOUNDRY_PROJECT_ENDPOINT                  = local.foundry_project_endpoint
  }

  # Roots, the ontology name, and the endpoint are paths or identifiers and are
  # compared exactly (trailing slash aside); identifiers are case-insensitive.
  api_snapshot_exact_binding_names = [
    "FABRIC_ONTOLOGY_NAME",
    "FOUNDRY_PROJECT_ENDPOINT",
  ]

  api_snapshot_bindings_match = nonsensitive(alltrue([
    for item in var.api_live_environment :
    !contains(keys(local.api_deployment_binding_values), item.name) ? true : try(
      item.secret_name == null && (
        endswith(item.name, "_HOME") || contains(local.api_snapshot_exact_binding_names, item.name)
        ? trimsuffix(trimspace(item.value), "/") == trimsuffix(trimspace(local.api_deployment_binding_values[item.name]), "/")
        : lower(trimspace(item.value)) == lower(trimspace(local.api_deployment_binding_values[item.name]))
      ),
      false,
    )
  ]))

  # The API receives no dispatch or publisher credentials. A snapshot carrying
  # either would silently grant that capability to the API.
  api_snapshot_forbidden_names = [
    "AIOPS_ONTOLOGY_DISPATCH_HOME",
    "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID",
  ]

  api_snapshot_capabilities_match = !anytrue([
    for name in local.api_snapshot_forbidden_names :
    contains(local.api_live_environment_names, name)
  ])
}
