# Runtime targets are derived from the same Terraform inputs and resources as
# setup. The template contains behavior, not identifiers for one deployment.
locals {
  deployment_home         = var.enable_fabric ? "abfss://${fabric_workspace.ops[0].id}@onelake.dfs.fabric.microsoft.com/${fabric_lakehouse.context_graph[0].id}/Files/aiops" : "/tmp/aiops"
  api_fabric_iq_supported = !var.enable_fabric_iq || var.enable_fabric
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
  api_user_assigned_identity_ids = concat(
    [azurerm_user_assigned_identity.apps.id],
    local.api_data_agent_obo_identity_attached ? [azurerm_user_assigned_identity.data_agent_obo[0].id] : [],
    var.enable_azure_mcp_request_mediation && var.enable_apim ? [azurerm_user_assigned_identity.azure_mcp_api[0].id] : [],
    var.inventory_publication_job_name != "" ? [azurerm_user_assigned_identity.inventory_job_trigger[0].id] : [],
  )

  fabric_deployment_template = yamldecode(file("${path.module}/../../fabric.config.deploy.yaml")).fabric
  fabric_deployment_common = merge(local.fabric_deployment_template, {
    require_runtime_bindings = false
    workspace_id             = var.enable_fabric ? fabric_workspace.ops[0].id : ""
    workspace_name           = local.fabric_workspace_name
    lakehouse_id             = var.enable_fabric ? fabric_lakehouse.context_graph[0].id : ""
    lakehouse_name           = var.fabric_lakehouse_name
    source_data_root         = local.deployment_home
    ontology = merge(local.fabric_deployment_template.ontology, {
      ontology_name = var.fabric_ontology_name
    })
    capacity = {
      subscription_id = var.subscription_id
      resource_group  = azurerm_resource_group.main.name
      capacity_name   = var.enable_fabric ? azurerm_fabric_capacity.main[0].name : ""
    }
    sql_endpoint = {
      server   = try(fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.connection_string, null)
      database = try(fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.id, null)
      schema   = local.fabric_deployment_template.sql_endpoint.schema
    }
  })

  api_fabric_config = var.enable_fabric ? jsonencode({
    fabric = merge(local.fabric_deployment_common, {
      auth = {
        mode                       = "managed_identity"
        tenant_id                  = var.tenant_id
        managed_identity_client_id = azurerm_user_assigned_identity.apps.client_id
      }
    })
  }) : ""

  publisher_fabric_config = var.enable_fabric ? jsonencode({
    fabric = merge(local.fabric_deployment_common, {
      source_data_root = var.ontology_ingestion_source_home != "" ? var.ontology_ingestion_source_home : "${local.deployment_home}/inventory-source"
      auth = {
        mode                       = "managed_identity"
        tenant_id                  = var.tenant_id
        managed_identity_client_id = azurerm_user_assigned_identity.ontology_publisher.client_id
      }
    })
  }) : ""

  api_deployment_binding_values = merge(
    {
      AIOPS_DEPLOYMENT_TENANT_ID                = var.tenant_id
      AIOPS_DEPLOYMENT_SUBSCRIPTION_ID          = var.subscription_id
      AIOPS_ENTRA_TENANT_ID                     = var.tenant_id
      AZURE_CLIENT_ID                           = azurerm_user_assigned_identity.apps.client_id
      AIOPS_HOME                                = local.deployment_home
      AIOPS_CONNECTION_HOME                     = local.ontology_connection_home
      AIOPS_ONTOLOGY_COMMAND_HOME               = local.ontology_command_home
      AIOPS_ONTOLOGY_STATE_HOME                 = local.ontology_state_home
      AIOPS_ONTOLOGY_PUBLICATION_HOME           = local.ontology_publication_home
      AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME = local.ontology_validation_connection_home
      AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME    = local.ontology_fixture_home
      FABRIC_ONTOLOGY_NAME                      = var.fabric_ontology_name
      AIOPS_ENABLE_FABRIC                       = tostring(var.enable_fabric)
      AIOPS_ENABLE_FABRIC_IQ                    = tostring(var.enable_fabric_iq)
      AIOPS_FABRIC_CONFIG                       = var.enable_fabric ? "/app/fabric.config.yaml" : ""
      AIOPS_API_CORS_ORIGINS                    = local.web_base_url
      FOUNDRY_PROJECT_ENDPOINT                  = local.foundry_project_endpoint
      AIOPS_AZURE_MCP_URL = (
        var.enable_azure_mcp_request_mediation && var.enable_apim
        ? local.foundry_azure_mcp_server_url
        : ""
      )
      AIOPS_AZURE_MCP_AUDIENCE = (
        var.enable_azure_mcp_request_mediation && var.enable_apim
        ? local.apim_audience
        : ""
      )
      AIOPS_AZURE_MCP_API_CLIENT_ID = (
        var.enable_azure_mcp_request_mediation && var.enable_apim
        ? azurerm_user_assigned_identity.azure_mcp_api[0].client_id
        : ""
      )
    },
    var.enable_fabric ? {
      AIOPS_FABRIC_CONFIG_JSON        = local.api_fabric_config
      FABRIC_WORKSPACE_ID             = fabric_workspace.ops[0].id
      FABRIC_LAKEHOUSE_ID             = fabric_lakehouse.context_graph[0].id
      FABRIC_GOLD_GROUNDING_AGENT_ID  = fabric_data_agent.gold_grounding[0].id
      FABRIC_GOLD_GROUNDING_TOOL_NAME = "DataAgent_AI_Ops_Data_Agent"
    } : {},
    var.inventory_publication_job_name != "" ? {
      AIOPS_INVENTORY_PUBLICATION_JOB_ID     = "/subscriptions/${var.subscription_id}/resourceGroups/${azurerm_resource_group.main.name}/providers/Microsoft.App/jobs/${var.inventory_publication_job_name}"
      AIOPS_INVENTORY_JOB_IDENTITY_CLIENT_ID = azurerm_user_assigned_identity.inventory_job_trigger[0].client_id
    } : {},
    local.api_data_agent_obo_identity_attached ? merge(
      {
        AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID = azurerm_user_assigned_identity.data_agent_obo[0].client_id
        AIOPS_ENTRA_REQUIRED_USER_SCOPE         = var.entra_api_user_scope
      },
      local.api_data_agent_obo_dedicated_requested ? {
        AIOPS_DATA_AGENT_OBO_AUDIENCE           = var.entra_data_agent_obo_audience
        AIOPS_DATA_AGENT_OBO_SCOPE              = var.entra_data_agent_obo_user_scope
        AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS = jsonencode([local.api_data_agent_obo_web_id])
      } : {},
    ) : {},
    var.enable_fabric_data_agent_delegation_check ? {
      AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK = "true"
    } : {},
  )
  api_missing_deployment_binding_names = [
    for name in keys(local.api_deployment_binding_values) : name
    if !contains(local.api_live_environment_names, name)
  ]
  api_snapshot_bindings_match = alltrue([
    for index, name in local.api_live_environment_names :
    name == "AIOPS_FABRIC_CONFIG"
    ? try(var.enable_fabric ? trimspace(var.api_live_environment[index].value) != "" : trimspace(var.api_live_environment[index].value) == "", false)
    : name == "AIOPS_FABRIC_CONFIG_JSON"
    ? (var.enable_fabric ? true : try(trimspace(var.api_live_environment[index].value) == "", false))
    : name == "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID"
    ? (
      try(var.api_live_environment[index].secret_name == null || var.api_live_environment[index].secret_name == "", false) &&
      try(
        local.api_data_agent_obo_identity_attached
        ? lower(trimspace(var.api_live_environment[index].value)) == lower(trimspace(local.api_deployment_binding_values[name]))
        : trimspace(var.api_live_environment[index].value) == "",
        false,
      )
    )
    : name == "AIOPS_ENTRA_REQUIRED_USER_SCOPE"
    ? (
      try(var.api_live_environment[index].secret_name == null || var.api_live_environment[index].secret_name == "", false) &&
      try(
        var.api_live_environment[index].value == ""
        ? !local.api_data_agent_obo_identity_attached
        : local.api_user_scope_valid && var.api_live_environment[index].value == var.entra_api_user_scope,
        false,
      )
    )
    : name == "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK"
    ? (
      try(var.api_live_environment[index].secret_name == null || var.api_live_environment[index].secret_name == "", false) &&
      try(
        var.enable_fabric_data_agent_delegation_check
        ? lower(trimspace(var.api_live_environment[index].value)) == "true"
        : contains(["", "0", "false", "no", "off"], lower(trimspace(var.api_live_environment[index].value))),
        false,
      )
    )
    : contains([
      "AIOPS_DATA_AGENT_OBO_AUDIENCE",
      "AIOPS_DATA_AGENT_OBO_SCOPE",
      "AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS",
    ], name)
    ? (
      try(var.api_live_environment[index].secret_name == null || var.api_live_environment[index].secret_name == "", false) &&
      try(
        local.api_data_agent_obo_identity_attached && local.api_data_agent_obo_dedicated_requested
        ? var.api_live_environment[index].value == local.api_deployment_binding_values[name]
        : var.api_live_environment[index].value == "",
        false,
      )
    )
    : !var.enable_fabric && contains([
      "FABRIC_WORKSPACE_ID",
      "FABRIC_LAKEHOUSE_ID",
      "FABRIC_GOLD_GROUNDING_AGENT_ID",
      "FABRIC_GOLD_GROUNDING_TOOL_NAME",
    ], name)
    ? try(trimspace(var.api_live_environment[index].value) == "", false)
    : !contains(keys(local.api_deployment_binding_values), name)
    ? true
    : try(
      endswith(name, "_HOME") || contains(["FABRIC_ONTOLOGY_NAME", "FOUNDRY_PROJECT_ENDPOINT"], name)
      ? trimsuffix(trimspace(var.api_live_environment[index].value), "/") == trimsuffix(trimspace(local.api_deployment_binding_values[name]), "/")
      : lower(trimspace(var.api_live_environment[index].value)) == lower(trimspace(local.api_deployment_binding_values[name])),
      false,
    )
  ])
  api_snapshot_capabilities_match = !anytrue([
    for name in ["AIOPS_ONTOLOGY_DISPATCH_HOME", "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID"] :
    contains(local.api_live_environment_names, name)
  ])
  api_rollout_environment = {
    AIOPS_COPILOT_ROLLOUT_MODE      = var.copilot_rollout_mode
    AIOPS_COPILOT_CANARY_PERCENTAGE = tostring(local.copilot_canary_percentage)
    AIOPS_COPILOT_ROLLBACK_MODE     = local.copilot_rollback_mode
  }
  api_rollout_defaults = {
    AIOPS_COPILOT_ROLLOUT_MODE      = "compatibility"
    AIOPS_COPILOT_CANARY_PERCENTAGE = "0"
    AIOPS_COPILOT_ROLLBACK_MODE     = "compatibility"
  }
  api_snapshot_setup_matches = length(local.api_live_environment_names) == 0 ? true : alltrue([
    try(
      lower(trimspace(var.api_live_environment[index(local.api_live_environment_names, "AIOPS_API_AUTH")].value)) == (var.enable_apim ? "gateway" : "entra"),
      false,
    ),
    !contains(local.api_live_environment_names, "AIOPS_GATEWAY_ASSERTION"),
    try(
      trimspace(var.api_live_environment[index(local.api_live_environment_names, "AIOPS_ENTRA_AUDIENCE")].value) == trimspace(var.entra_api_audience),
      false,
    ),
    try(
      jsonencode(jsondecode(var.api_live_environment[index(local.api_live_environment_names, "AIOPS_API_GATEWAY_GRANTS")].value)) == jsonencode(jsondecode(local.ontology_effective_entra_grants_json)),
      false,
    ),
    contains(local.api_live_environment_names, "AIOPS_AGENT_ORCHESTRATION_MODE") ? try(
      lower(trimspace(var.api_live_environment[index(local.api_live_environment_names, "AIOPS_AGENT_ORCHESTRATION_MODE")].value)) == lower(var.agent_orchestration_mode),
      false,
    ) : lower(var.agent_orchestration_mode) == "maf",
    !contains(local.api_live_environment_names, "FOUNDRY_PROJECT_ENDPOINT") || try(
      trimsuffix(var.api_live_environment[index(local.api_live_environment_names, "FOUNDRY_PROJECT_ENDPOINT")].value, "/") == trimsuffix(local.foundry_project_endpoint, "/"),
      false,
    ),
    !contains(local.api_live_environment_names, "AIOPS_API_CORS_ORIGINS") || try(
      var.api_live_environment[index(local.api_live_environment_names, "AIOPS_API_CORS_ORIGINS")].value == local.web_base_url,
      false,
    ),
    alltrue([
      for name, value in local.api_rollout_environment :
      contains(local.api_live_environment_names, name) ? try(
        var.api_live_environment[index(local.api_live_environment_names, name)].value == value,
        false,
      ) : local.api_rollout_defaults[name] == value
    ]),
  ])
  api_snapshot_fabric = contains(local.api_live_environment_names, "AIOPS_FABRIC_CONFIG_JSON") ? try(
    jsondecode(var.api_live_environment[index(local.api_live_environment_names, "AIOPS_FABRIC_CONFIG_JSON")].value).fabric,
    null,
  ) : null
  api_snapshot_fabric_matches = !var.enable_fabric || !contains(local.api_live_environment_names, "AIOPS_FABRIC_CONFIG_JSON") ? true : alltrue([
    try(local.api_snapshot_fabric.auth.mode == "managed_identity", false),
    try(lower(local.api_snapshot_fabric.auth.tenant_id) == lower(var.tenant_id), false),
    try(lower(local.api_snapshot_fabric.auth.managed_identity_client_id) == lower(azurerm_user_assigned_identity.apps.client_id), false),
    try(lower(local.api_snapshot_fabric.workspace_id) == lower(fabric_workspace.ops[0].id), false),
    try(lower(local.api_snapshot_fabric.lakehouse_id) == lower(fabric_lakehouse.context_graph[0].id), false),
    try(trimsuffix(local.api_snapshot_fabric.source_data_root, "/") == trimsuffix(local.deployment_home, "/"), false),
    try(local.api_snapshot_fabric.ontology.ontology_name == var.fabric_ontology_name, false),
    try(lower(local.api_snapshot_fabric.capacity.subscription_id) == lower(var.subscription_id), false),
    try(lower(local.api_snapshot_fabric.capacity.resource_group) == lower(azurerm_resource_group.main.name), false),
    try(lower(local.api_snapshot_fabric.capacity.capacity_name) == lower(azurerm_fabric_capacity.main[0].name), false),
    try(trimspace(local.api_snapshot_fabric.sql_endpoint.server), "") == "" || try(
      lower(local.api_snapshot_fabric.sql_endpoint.server) == lower(fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.connection_string),
      false,
    ),
    try(trimspace(local.api_snapshot_fabric.sql_endpoint.database), "") == "" || try(
      lower(local.api_snapshot_fabric.sql_endpoint.database) == lower(fabric_lakehouse.context_graph[0].properties.sql_endpoint_properties.id),
      false,
    ),
  ])

  api_specialist_environment = merge(
    {
      FOUNDRY_AGENT_NAME                     = local.foundry_coordinator_activation.name
      FOUNDRY_SPECIALISTS_JSON               = jsonencode(local.foundry_specialist_activation)
      FOUNDRY_SPECIALISTS_LEGACY_JSON        = jsonencode(var.foundry_specialists)
      AIOPS_SPECIALIST_ACTIVATION_SOURCE     = local.foundry_specialist_activation_source
      AIOPS_FOUNDRY_VERSION_PINNING_REQUIRED = tostring(local.foundry_version_pinning_required)
      AIOPS_SPECIALIST_MANIFEST_PATH         = "operations/specialists.v1.json"
      AIOPS_SPECIALIST_MANIFEST_DIGEST       = local.specialist_manifest_digest
    },
    {
      for id, agent in local.foundry_specialist_activation :
      "FOUNDRY_${upper(id)}_AGENT_NAME" => agent.name
    },
    {
      for id, agent in local.foundry_specialist_activation :
      "FOUNDRY_${upper(id)}_AGENT_VERSION" => agent.version if agent.version != ""
    },
    local.foundry_coordinator_activation.version == "" ? {} : {
      FOUNDRY_AGENT_VERSION = local.foundry_coordinator_activation.version
    },
  )
  # Existing API snapshots are authoritative in preserve mode. Compare the
  # generated specialist projection only when an activation is explicitly selected.
  api_snapshot_specialists_match = (
    length(local.api_live_environment_names) == 0 ||
    lower(var.foundry_specialist_activation_target) == "preserve"
    ) ? true : (
    alltrue([
      for name, value in local.api_specialist_environment :
      try(
        endswith(name, "_JSON")
        ? jsonencode(jsondecode(var.api_live_environment[index(local.api_live_environment_names, name)].value)) == jsonencode(jsondecode(value))
        : var.api_live_environment[index(local.api_live_environment_names, name)].value == value,
        false,
      )
      ]) && alltrue([
      for id, agent in local.foundry_specialist_activation :
      agent.version != "" || !contains(local.api_live_environment_names, "FOUNDRY_${upper(id)}_AGENT_VERSION")
      ]) && (
      local.foundry_coordinator_activation.version != "" ||
      !contains(local.api_live_environment_names, "FOUNDRY_AGENT_VERSION")
    )
  )

  # Used only for an explicitly authorized new API; existing snapshots retain
  # their ordered values and secret references unchanged.
  api_bootstrap_environment = merge({
    AIOPS_API_AUTH                         = var.enable_apim ? "gateway" : "entra"
    AIOPS_ENTRA_AUDIENCE                   = var.entra_api_audience
    AIOPS_API_GATEWAY_GRANTS               = local.ontology_effective_entra_grants_json
    AIOPS_RUNTIME_MODE                     = "production"
    AIOPS_LOCAL_SEED                       = "0"
    AIOPS_ARG_CONFIG                       = "/app/config.yaml"
    AIOPS_DEFENDER_CONFIGURATION_EXECUTION = var.enable_defender_configuration_execution ? "azure" : "disabled"
    AIOPS_EXPOSURE_ROLLOUT_AUTHORIZED      = tostring(var.exposure_rollout_authorized)
    AIOPS_EXPOSURE_WRITE_STAGE             = lower(var.exposure_write_stage)
    AIOPS_EXPOSURE_READ_STAGE              = lower(var.exposure_read_stage)
    AIOPS_EXPOSURE_WEB_STAGE               = lower(var.exposure_web_stage)
    AIOPS_EXPOSURE_HANDOFF_STAGE           = lower(var.exposure_handoff_stage)
    AIOPS_EXPOSURE_WRITE_GENERATION_ID     = var.exposure_write_generation_id
    AIOPS_EXPOSURE_READ_GENERATION_ID      = var.exposure_read_generation_id
    AIOPS_EXPOSURE_ROLLBACK_GENERATION_ID  = var.exposure_rollback_generation_id
    EXPOSURE_CURSOR_ACTIVE_KID             = var.exposure_cursor_active_kid
    EXPOSURE_CURSOR_PREVIOUS_KID           = var.exposure_cursor_previous_kid
    AIOPS_CONNECTION_KEY_VAULT             = azurerm_key_vault.main.name
    AIOPS_AKV_BOOTSTRAP_ENABLED            = tostring(try(length(keys(jsondecode(var.akv_bootstrap_secrets_json))) > 0, false))
    AIOPS_AKV_BOOTSTRAP_SECRETS            = var.akv_bootstrap_secrets_json
    AIOPS_PROVIDER_REFRESH_SECONDS         = "30"
    AIOPS_PROVIDER_STALE_HOURS             = "24"
    AIOPS_AGENT_ORCHESTRATION_MODE         = lower(var.agent_orchestration_mode)
    APPLICATIONINSIGHTS_CONNECTION_STRING  = azurerm_application_insights.main.connection_string
  }, local.api_specialist_environment, local.api_rollout_environment)
  api_bootstrap_environment_names = length(local.api_live_environment_names) == 0 ? nonsensitive(sort(keys(local.api_bootstrap_environment))) : []
  api_bootstrap_secret_references = length(local.api_live_environment_names) == 0 ? merge(
    nonsensitive(var.nvd_api_key != "") ? { NVD_API_KEY = "nvd-api-key" } : {},
    nonsensitive(var.refresh_trigger_secret != "") ? { AIOPS_REFRESH_TRIGGER_SECRET = "refresh-trigger-secret" } : {},
    var.exposure_cursor_active_kid != "" ? { EXPOSURE_CURSOR_ACTIVE_KEY = "cursor-active" } : {},
    var.exposure_cursor_previous_kid != "" ? { EXPOSURE_CURSOR_PREVIOUS_KEY = "cursor-previous" } : {},
  ) : {}
  api_bootstrap_secret_mapping_matches = length(local.api_live_environment_names) > 0 ? true : try(
    alltrue([
      for source in values(jsondecode(var.akv_bootstrap_secrets_json)) :
      contains(keys(local.api_bootstrap_secret_references), source)
    ]),
    false,
  )
}
