# ---------------------------------------------------------------------------
# Identity and subscription
#
# All four are supplied by the deploy script from web/.env.local (the service
# principal used for local development), so they are never written to a file
# that could be committed.
# ---------------------------------------------------------------------------

variable "subscription_id" {
  description = "Azure subscription the workbench is deployed into."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-fA-F-]{36}$", var.subscription_id))
    error_message = "subscription_id must be a GUID."
  }
}

variable "tenant_id" {
  description = "Entra tenant of the deploying service principal."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-fA-F-]{36}$", var.tenant_id))
    error_message = "tenant_id must be a GUID."
  }
}

variable "client_id" {
  description = "Application (client) ID of the deploying service principal."
  type        = string
}

variable "client_secret" {
  description = "Client secret of the deploying service principal."
  type        = string
  sensitive   = true
}

variable "deployer_object_id" {
  description = <<-EOT
    Object ID (not application ID) of the deploying service principal.

    Used for Fabric capacity administration and Key Vault data-plane access.
    Fabric capacity admin members must be object IDs for service principals,
    and the application ID is silently accepted but does not grant access.
  EOT
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Naming and placement
# ---------------------------------------------------------------------------

variable "name_prefix" {
  description = "Prefix for all resource names. Keep short: several Azure resource types cap at 24 characters."
  type        = string
  default     = "aiops"

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{2,11}$", var.name_prefix))
    error_message = "name_prefix must be 3-12 lowercase alphanumeric characters starting with a letter."
  }
}

variable "environment" {
  description = "Environment discriminator, included in resource names and tags."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[a-z0-9]{2,8}$", var.environment))
    error_message = "environment must be 2-8 lowercase alphanumeric characters."
  }
}

variable "location" {
  description = "Azure region for all resources."
  type        = string
  default     = "australiaeast"
}

variable "resource_group_name" {
  description = "Resource group name. Defaults to <name_prefix>-<environment>-rg when empty."
  type        = string
  default     = ""
}

variable "tags" {
  description = "Tags applied to every resource."
  type        = map(string)
  default     = {}
}

# ---------------------------------------------------------------------------
# Container images
# ---------------------------------------------------------------------------

variable "image_tag" {
  description = <<-EOT
    Tag of the API and web images in the registry.

    Deliberately not defaulted to `latest`: a mutable tag makes the deployed
    revision unidentifiable and defeats Container Apps' revision model.
  EOT
  type        = string
  default     = "v1"
}

variable "api_image_digest" {
  description = "Optional immutable sha256 digest for the API image and API-based workers. When set, it takes precedence over image_tag."
  type        = string
  default     = ""

  validation {
    condition     = var.api_image_digest == "" || can(regex("^sha256:[0-9a-f]{64}$", var.api_image_digest))
    error_message = "api_image_digest must be empty or an exact lowercase sha256 digest."
  }
}

variable "api_revision_suffix" {
  description = "Optional existing API revision suffix to keep receiving traffic; leave empty to route to the latest revision."
  type        = string
  default     = ""
}

variable "mcp_server_image_digest" {
  description = "Optional immutable sha256 digest for the Operations MCP relay image."
  type        = string
  default     = ""

  validation {
    condition     = var.mcp_server_image_digest == "" || can(regex("^sha256:[0-9a-f]{64}$", var.mcp_server_image_digest))
    error_message = "mcp_server_image_digest must be empty or an exact lowercase sha256 digest."
  }
}

variable "azure_mcp_image_digest" {
  description = "Optional immutable sha256 digest for the Azure MCP bridge image."
  type        = string
  default     = ""

  validation {
    condition     = var.azure_mcp_image_digest == "" || can(regex("^sha256:[0-9a-f]{64}$", var.azure_mcp_image_digest))
    error_message = "azure_mcp_image_digest must be empty or an exact lowercase sha256 digest."
  }
}

variable "azure_mcp_operation_catalog_enabled" {
  description = "Opt in to the manifest-derived Azure MCP operation catalog instead of namespace tools."
  type        = bool
  default     = false
}

variable "api_live_environment" {
  description = "Sensitive, ordered snapshot of the existing API container environment. Refresh with infra/scripts/import_api_live_environment.py before planning changes to the existing API."
  type = list(object({
    name        = string
    value       = optional(string)
    secret_name = optional(string)
  }))
  sensitive = true
  nullable  = false

  validation {
    condition = (
      length(toset([for item in var.api_live_environment : item.name])) == length(var.api_live_environment)
      && alltrue([
        for item in var.api_live_environment :
        item.name != ""
        && ((item.value != null) != (item.secret_name != null))
        && (item.secret_name == null || item.secret_name != "")
      ])
    )
    error_message = "api_live_environment must have unique names and each entry must contain exactly one value or secret_name."
  }
}

variable "allow_empty_api_environment" {
  description = "Explicitly authorize generated bootstrap settings for a new API. Existing APIs must use an imported live environment."
  type        = bool
  default     = false
}

variable "web_image_digest" {
  description = "Optional immutable sha256 digest for the web image. When set, it takes precedence over image_tag."
  type        = string
  default     = ""

  validation {
    condition     = var.web_image_digest == "" || can(regex("^sha256:[0-9a-f]{64}$", var.web_image_digest))
    error_message = "web_image_digest must be empty or an exact lowercase sha256 digest."
  }
}

variable "ontology_discovery_image_tag" {
  description = "Optional immutable API image tag used only by the Phase 13 ontology coordinator and RBAC-validation Jobs. Empty inherits image_tag."
  type        = string
  default     = ""

  validation {
    condition = (
      var.ontology_discovery_image_tag == "" ||
      can(regex("^[0-9A-Za-z_][0-9A-Za-z_.-]{0,127}$", var.ontology_discovery_image_tag))
    )
    error_message = "ontology_discovery_image_tag must be empty or a valid 1-128 character OCI/Docker tag."
  }
}

variable "ontology_discovery_image_digest" {
  description = "Optional immutable aiops-api digest used only by Phase 13 Jobs; leaves the shared API/web/MCP images unchanged."
  type        = string
  default     = ""

  validation {
    condition = (
      var.ontology_discovery_image_digest == ""
      || can(regex("^sha256:[0-9a-f]{64}$", var.ontology_discovery_image_digest))
    )
    error_message = "ontology_discovery_image_digest must be empty or an immutable sha256 digest."
  }
}

variable "ontology_source_credential_secret_names" {
  type        = set(string)
  default     = []
  nullable    = false
  description = "Explicit existing source credential secrets in the managed vault that the ontology coordinator may read. Grants are secret-scoped; empty by default."

  validation {
    condition = alltrue([
      for name in var.ontology_source_credential_secret_names :
      can(regex("^[0-9A-Za-z-]{1,127}$", name))
    ])
    error_message = "Source credential secret names must be 1-127 alphanumeric or hyphen characters, without paths or versions."
  }
}

variable "ontology_ingestion_source_home" {
  description = "Optional shared OneLake Files root for coordinator ingestion and publisher source reads. Empty leaves existing Job environment unchanged."
  type        = string
  default     = ""
  nullable    = false

  validation {
    condition = var.ontology_ingestion_source_home == "" || (
      can(regex("^abfss://[^/@:?#%]+@onelake\\.dfs\\.fabric\\.microsoft\\.com/[^/?#%]+/Files/[^?#%]+$", var.ontology_ingestion_source_home))
      && !can(regex("(^|/)\\.{1,2}(/|$)", var.ontology_ingestion_source_home))
      && !can(regex("//", trimprefix(var.ontology_ingestion_source_home, "abfss://")))
    )
    error_message = "ontology_ingestion_source_home must be empty or an explicit OneLake Files URI without encoded, relative, or empty path segments."
  }
}

variable "ontology_discovery_environment" {
  description = "Exact ontology coordinator data classification. Validation selects only the isolated validation connection registry and fixture Jobs; it does not rename the shared deployment."
  type        = string
  default     = "production"

  validation {
    condition     = contains(["production", "validation"], var.ontology_discovery_environment)
    error_message = "ontology_discovery_environment must be exactly production or validation."
  }
}

variable "ontology_job_image_digests" {
  description = "Per-Job immutable image pins for independently qualified ontology releases; omitted Jobs inherit ontology_discovery_image_digest."
  type        = map(string)
  default     = {}

  validation {
    condition = alltrue([
      for name, digest in var.ontology_job_image_digests :
      contains(["coordinator", "publisher", "rbac_validator", "evidence", "prepare", "cleanup"], name)
      && can(regex("^sha256:[0-9a-f]{64}$", digest))
    ])
    error_message = "Ontology image pins must name a supported Job and contain an exact lowercase sha256 digest."
  }
}

variable "ontology_job_resources" {
  description = "Optional ontology Job sizing independent of API replica sizing. Null preserves the existing API-sizing fallback."
  type = object({
    cpu    = number
    memory = string
  })
  default = null

  validation {
    condition = var.ontology_job_resources == null ? true : (
      var.ontology_job_resources.cpu > 0
      && can(regex("^[0-9]+(\\.[0-9]+)?Gi$", var.ontology_job_resources.memory))
    )
    error_message = "Ontology Job CPU must be positive and memory must be expressed in Gi."
  }
}

variable "ontology_evidence_api_url" {
  description = "Optional fixed HTTPS API endpoint for the evidence reader, including an independently qualified revision endpoint."
  type        = string
  default     = ""

  validation {
    condition     = var.ontology_evidence_api_url == "" || can(regex("^https://[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?(:[0-9]{1,5})?/?$", var.ontology_evidence_api_url))
    error_message = "The evidence API endpoint must be empty or an HTTPS origin."
  }
}

variable "ontology_evidence_api_scope" {
  description = "Optional independently qualified application scope for the evidence reader; empty inherits the shared API audience."
  type        = string
  default     = ""

  validation {
    condition     = var.ontology_evidence_api_scope == "" || can(regex("^api://[^/[:space:]]+/\\.default$", var.ontology_evidence_api_scope))
    error_message = "The evidence API scope must be empty or an api:// application .default scope."
  }
}

variable "container_app_additional_workload_profiles" {
  description = "Additional managed environment profiles retained alongside Consumption; does not change any application's selected profile."
  type = map(object({
    workload_profile_type = string
    minimum_count         = number
    maximum_count         = number
  }))
  default = {}

  validation {
    condition = alltrue([
      for name, profile in var.container_app_additional_workload_profiles :
      name != "Consumption"
      && profile.workload_profile_type != "Consumption"
      && profile.minimum_count >= 0
      && profile.maximum_count >= profile.minimum_count
      && profile.minimum_count == floor(profile.minimum_count)
      && profile.maximum_count == floor(profile.maximum_count)
    ])
    error_message = "Additional profiles must be dedicated profiles with nonnegative integral minimum and maximum counts."
  }
}

variable "api_image_repository" {
  description = "Repository name for the Operations API image."
  type        = string
  default     = "aiops-api"
}

variable "web_image_repository" {
  description = "Repository name for the Operations Workbench image."
  type        = string
  default     = "aiops-web"
}

variable "deploy_images" {
  description = <<-EOT
    Whether the container images already exist in the registry.

    On a first apply the registry is created empty, so the container apps
    cannot pull anything. Leave this false to provision the platform, push the
    images with infra/scripts/build-and-push.sh, then apply again with it true.
  EOT
  type        = bool
  default     = false
}

# ---------------------------------------------------------------------------
# Container app sizing
# ---------------------------------------------------------------------------

variable "api_cpu" {
  description = "vCPU allocated to the API container."
  type        = number
  default     = 4.0
}

variable "api_container_memory" {
  description = "Memory allocated to the API container. Kept separate from api_memory because background Jobs have their own sizing and the existing API uses 16Gi."
  type        = string
  default     = "16Gi"
}

variable "api_revision_mode" {
  description = "Revision mode for the existing API Container App."
  type        = string
  default     = "Multiple"

  validation {
    condition     = contains(["Single", "Multiple"], var.api_revision_mode)
    error_message = "api_revision_mode must be Single or Multiple."
  }
}

variable "api_workload_profile_name" {
  description = "Container Apps workload profile assigned to the existing API."
  type        = string
  default     = "api-d4"
}

variable "api_memory" {
  description = <<-EOT
    Memory allocated to API-based worker Jobs. The always-running API app has
    separate sizing because its live allocation and runtime profile differ
    from the Jobs.
  EOT
  type        = string
  default     = "8Gi"
}

variable "api_min_replicas" {
  description = "Minimum API replicas. Keep at 1 or higher: the API caches an in-memory knowledge snapshot that is expensive to rebuild on a cold start."
  type        = number
  default     = 1
}

variable "api_max_replicas" {
  description = "Maximum API replicas. Keep at 1 while connection sync jobs run in-process so autoscaling cannot orphan a live sync on another replica."
  type        = number
  default     = 1
}

variable "enable_defender_configuration_execution" {
  description = "Opt in to approval-gated direct Microsoft Defender for Cloud configuration actions and their narrow pricing-resource RBAC grant."
  type        = bool
  default     = false
}

variable "web_cpu" {
  description = "vCPU allocated to the web container."
  type        = number
  default     = 0.5
}

variable "web_memory" {
  description = "Memory allocated to the web container."
  type        = string
  default     = "1Gi"
}

variable "web_min_replicas" {
  description = "Minimum web replicas."
  type        = number
  default     = 1
}

variable "web_max_replicas" {
  description = "Maximum web replicas."
  type        = number
  default     = 3
}

# ---------------------------------------------------------------------------
# API authentication
# ---------------------------------------------------------------------------

variable "entra_web_client_id" {
  description = <<-EOT
    Entra SPA application identifier used by the web workbench.

    Entra SPA application client ID compiled into the production web image.
  EOT
  type        = string
}

variable "entra_api_audience" {
  description = "Expected aud claim for Operations API access tokens."
  type        = string
}

variable "entra_api_user_scope" {
  description = "Setup-selected delegated Operations API scope URI. Required for the opt-in Data Agent OBO credential identity."
  type        = string
  default     = ""
}

variable "entra_data_agent_obo_audience" {
  description = "Optional separate Data Agent OBO API audience, supplied with entra_data_agent_obo_user_scope. Does not create or grant access to the application."
  type        = string
  default     = ""
}

variable "entra_data_agent_obo_user_scope" {
  description = "Delegated scope URI exposed by the optional separate Data Agent OBO API audience."
  type        = string
  default     = ""
}

variable "ontology_curator_mcp_identity" {
  description = "Reviewed curator default-instance principal and immutable source definition for its isolated MCP candidate. Null preserves legacy deployment behavior."
  type = object({
    principal_id      = string
    source_version    = string
    definition_sha256 = string
  })
  default = null

  validation {
    condition = var.ontology_curator_mcp_identity == null ? true : (
      can(regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", var.ontology_curator_mcp_identity.principal_id)) &&
      lower(var.ontology_curator_mcp_identity.principal_id) != "00000000-0000-0000-0000-000000000000" &&
      can(regex("^[A-Za-z0-9][A-Za-z0-9._:-]*$", var.ontology_curator_mcp_identity.source_version)) &&
      lower(var.ontology_curator_mcp_identity.source_version) != "latest" &&
      can(regex("^[0-9a-f]{64}$", var.ontology_curator_mcp_identity.definition_sha256))
    )
    error_message = "Curator MCP identity requires an exact principal UUID, immutable provider version and reviewed SHA256 definition digest."
  }
}

variable "ontology_maintenance_principal_id" {
  description = "Explicit maintenance service-principal object ID. Empty disables maintenance grants; Entra reader and ontology_maintainer assignments are independently required."
  type        = string
  default     = ""

  validation {
    condition     = var.ontology_maintenance_principal_id == "" || can(regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", var.ontology_maintenance_principal_id))
    error_message = "Maintenance principal must be an exact service-principal object UUID or empty."
  }
}

variable "entra_grants_json" {
  description = "JSON subject-to-AIOps-grants map; Entra app roles must assert each configured role."
  type        = string
  sensitive   = true

  validation {
    condition     = can(jsondecode(var.entra_grants_json))
    error_message = "entra_grants_json must be valid JSON."
  }
}

variable "akv_bootstrap_secrets_json" {
  description = "JSON map of Key Vault secret names to secret-backed environment variable names."
  type        = string
  default     = "{}"

  validation {
    condition     = can(jsondecode(var.akv_bootstrap_secrets_json))
    error_message = "akv_bootstrap_secrets_json must be valid JSON."
  }
}

variable "nvd_api_key" {
  description = <<-EOT
    NVD API key used to enrich CVE detail (description, CVSS) from the
    National Vulnerability Database. Without it, NVD's anonymous rate limit
    (5 requests/30s) throttles CVE detail lookups, causing them to fail with
    "CVE not found" in the UI. Leave empty to disable enrichment.
  EOT
  type        = string
  default     = ""
  sensitive   = true
}

variable "exposure_enrichment_schedule" {
  description = "Five-field UTC cron schedule for the durable Exposure enrichment Container Apps Job."
  type        = string
  default     = "0 */6 * * *"

  validation {
    condition     = length(split(" ", trimspace(var.exposure_enrichment_schedule))) == 5
    error_message = "exposure_enrichment_schedule must be a five-field cron expression."
  }
}

variable "exposure_enrichment_max_items" {
  description = "Maximum durable enrichment items attempted by one scheduled job execution."
  type        = number
  default     = 100

  validation {
    condition = (
      var.exposure_enrichment_max_items >= 1
      && var.exposure_enrichment_max_items <= 1000
      && floor(var.exposure_enrichment_max_items) == var.exposure_enrichment_max_items
    )
    error_message = "exposure_enrichment_max_items must be an integer from 1 through 1000."
  }
}

variable "inventory_publication_job_name" {
  description = "Name of the separately managed inventory publication Job in the deployment resource group. Leave empty to disable API Job dispatch."
  type        = string
  default     = ""

  validation {
    condition = var.inventory_publication_job_name == "" || (
      can(regex("^[a-z][a-z0-9-]{0,30}[a-z0-9]$", var.inventory_publication_job_name)) &&
      !strcontains(var.inventory_publication_job_name, "--")
    )
    error_message = "inventory_publication_job_name must be a valid Container Apps Job name."
  }
}

variable "refresh_trigger_secret" {
  description = <<-EOT
    Shared secret checked against the x-aiops-trigger-secret header on
    POST /api/v1/inventory/refresh. This endpoint is called by the Fabric
    Data Pipeline's Web activity on a schedule to start the configured
    inventory publication Job. Leave empty to disable the endpoint.
  EOT
  type        = string
  default     = ""
  sensitive   = true
}

variable "api_external_ingress" {
  description = <<-EOT
    Whether the API accepts traffic from outside the Container Apps environment.

    Required because the Entra-authenticated browser calls the API directly.
  EOT
  type        = bool
  default     = true
}

# ---------------------------------------------------------------------------
# Azure API Management MCP gateway
# ---------------------------------------------------------------------------

variable "enable_apim" {
  description = "Whether to provision the approved Operations MCP APIM facade."
  type        = bool
  default     = false
}

variable "enable_azure_mcp_request_mediation" {
  description = "Restrict the Azure MCP APIM route to a dedicated identity attached only to the API, which performs request-bound mediation."
  type        = bool
  default     = false
}

variable "gateway_workload_auth_mode" {
  description = "Gateway workload authentication mode. Only managed_identity is supported."
  type        = string
  default     = "managed_identity"

  validation {
    condition     = var.gateway_workload_auth_mode == "managed_identity"
    error_message = "gateway_workload_auth_mode must be managed_identity."
  }
}

variable "enable_apim_workload_identity" {
  description = "Deprecated compatibility input; APIM always uses a workload identity when enabled."
  type        = bool
  default     = false
}

variable "apim_workload_identity_import_id" {
  description = "Optional resource ID of the existing APIM workload identity to import into Terraform state."
  type        = string
  default     = ""

  validation {
    condition     = var.apim_workload_identity_import_id == "" || var.enable_apim
    error_message = "Importing an APIM workload identity requires APIM and its workload identity to be enabled."
  }
}

variable "apim_name" {
  description = "Existing or approved APIM service name. Empty derives one from the deployment name."
  type        = string
  default     = ""
}

variable "apim_sku" {
  description = "APIM SKU; must be confirmed for MCP support before apply."
  type        = string
  default     = "Developer"
  validation {
    condition     = contains(["Basic", "Basic_v2", "Developer", "Standard", "Standard_v2", "Premium", "Premium_v2"], var.apim_sku)
    error_message = "apim_sku must be an APIM tier that supports the approved MCP gateway."
  }
}

variable "apim_virtual_network_type" {
  description = "APIM network mode. Internal requires an approved private backend/DNS design."
  type        = string
  default     = "None"
  validation {
    condition     = contains(["None", "External", "Internal"], var.apim_virtual_network_type)
    error_message = "apim_virtual_network_type must be None, External, or Internal."
  }
}

variable "apim_publisher_name" {
  description = "APIM publisher display name."
  type        = string
  default     = "Azure AI Operations"
}

variable "apim_publisher_email" {
  description = "APIM publisher contact email; use an approved operational address."
  type        = string
  default     = ""
}

variable "apim_audience" {
  description = "Optional Entra audience accepted by the APIM MCP policy; defaults to the API audience and never uses a client-declared audience."
  type        = string
  default     = ""
}

variable "foundry_azure_mcp_connection_audience" {
  description = "Optional token audience requested by the Foundry Azure MCP connection; empty inherits the APIM policy audience."
  type        = string
  default     = ""
}

variable "apim_revision" {
  description = "MCP API revision kept for reversible gateway rollout."
  type        = string
  default     = "1"
}

variable "apim_subscription_limit" {
  description = "Maximum approved product subscriptions; subscription keys are consumer controls, not grants."
  type        = number
  default     = 10
}

# ---------------------------------------------------------------------------
# Azure AI Foundry
# ---------------------------------------------------------------------------

variable "foundry_model_name" {
  description = "Model backing the Operations Copilot prompt agent."
  type        = string
  default     = "gpt-5.4-mini"
}

variable "foundry_model_version" {
  description = "Model version. Verify availability with: az cognitiveservices model list -l <location>."
  type        = string
  default     = "2026-03-17"
}

variable "foundry_model_sku" {
  description = "Deployment SKU for the model."
  type        = string
  default     = "GlobalStandard"
}

variable "foundry_model_capacity" {
  description = "Deployment capacity in thousands of tokens per minute. The provider default of 1 (1K TPM) is too low for interactive use."
  type        = number
  default     = 50
}

variable "foundry_agent_name" {
  description = "Name of the Foundry prompt agent that narrates Copilot answers."
  type        = string
  default     = "operations-copilot"
}

variable "foundry_agent_name_prefix" {
  description = <<-EOT
    Prefix applied to every manifest-derived Foundry specialist agent name.

    Deployed agent names are projected from the committed specialist manifest
    (src/operations/specialists.v1.json) as
    "<prefix><manifest foundry.name><suffix>". The defaults reproduce the
    eight already-deployed names exactly (manifest `network` ->
    `aiops-network-agent`), so adopting the manifest adds the four new
    specialists instead of orphaning the existing eight.
  EOT
  type        = string
  default     = "aiops-"
}

variable "foundry_agent_name_suffix" {
  description = "Suffix applied to every manifest-derived Foundry specialist agent name."
  type        = string
  default     = "-agent"
}

variable "foundry_executive_agent_name_override" {
  description = "Optional selected name for the tool-free executive. It must not be an existing specialist, coordinator, or curator name."
  type        = string
  default     = ""

  validation {
    condition     = var.foundry_executive_agent_name_override == "" || can(regex("^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$", var.foundry_executive_agent_name_override))
    error_message = "foundry_executive_agent_name_override must be empty or a 1-63 character agent name containing only letters, digits, hyphens, and underscores."
  }
}

variable "foundry_selective_executive_agent_name" {
  description = "Optional isolated executive name to validate without changing the currently selected executive."
  type        = string
  default     = ""

  validation {
    condition     = var.foundry_selective_executive_agent_name == "" || can(regex("^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$", var.foundry_selective_executive_agent_name))
    error_message = "foundry_selective_executive_agent_name must be empty or a 1-63 character agent name containing only letters, digits, hyphens, and underscores."
  }
}

variable "foundry_specialist_release" {
  description = <<-EOT
    Immutable release stamp for the manifest-derived specialist version set.

    The deployed version of each specialist is
    "<release>.<manifest foundry.version>". Foundry agent versions are
    additive and immutable, so a contract change must publish a new version
    string rather than redefine a published one. Pin this back to a prior
    release (e.g. "2026.08") to re-select the previously published version
    set for rollback without editing the manifest.
  EOT
  type        = string
  default     = "2026.09"

  validation {
    condition     = can(regex("^[0-9A-Za-z][0-9A-Za-z.-]*$", var.foundry_specialist_release))
    error_message = "foundry_specialist_release must be an alphanumeric/dot/hyphen release stamp."
  }
}

variable "foundry_specialists" {
  description = <<-EOT
    DEPRECATED compatibility input: the pre-manifest eight named/versioned
    Foundry prompt specialists.

    The committed specialist manifest is now the primary source for agent
    names, versions, prompts, and grants (see local.foundry_specialist_deployment
    in foundry.tf). This variable is retained for one migration window so
    existing tfvars keep planning and so the previously deployed name/version
    pairs stay visible to the running app (FOUNDRY_SPECIALISTS_LEGACY_JSON)
    as a rollback target. It no longer drives the deployed agent definitions.
  EOT
  type = map(object({
    name    = string
    version = string
  }))
  default = {
    network           = { name = "aiops-network-agent", version = "2026.08.1" }
    vulnerability     = { name = "aiops-vulnerability-agent", version = "2026.08.1" }
    patch             = { name = "aiops-patch-agent", version = "2026.08.1" }
    incident          = { name = "aiops-incident-agent", version = "2026.08.1" }
    change            = { name = "aiops-change-agent", version = "2026.08.1" }
    governance        = { name = "aiops-governance-agent", version = "2026.08.1" }
    remediation       = { name = "aiops-remediation-agent", version = "2026.08.1" }
    executive_summary = { name = "aiops-executive-summary-agent", version = "2026.08.1" }
  }
}

variable "foundry_specialist_promotion_artifact" {
  description = <<-EOT
    Path to the reviewed, persisted validated-promotion artifact that decides
    which specialist versions the running revision activates.

    Terraform cannot consume apply-time local-exec output during the same
    plan, so promotion is a two-stage boundary:

      Stage 1 (apply N)   create-foundry-agent.sh publishes new immutable
                          agent versions, captures the ACTUAL immutable
                          provider version ID returned for each one, runs the
                          live parity gate against those exact IDs, and -- only
                          if the gate passes -- writes this artifact with
                          status "validated", the manifest digest it was
                          validated against, and the previously promoted
                          mapping as `rollback_target`.
      Stage 2 (apply N+1) Terraform reads this artifact at PLAN time and, if
                          terraform_data.foundry_specialist_promotion_gate's
                          preconditions hold, activates exactly that mapping on
                          the Container Apps revision.

    Because the artifact is read at plan time, a candidate version created by
    the current apply can never activate in that same unvalidated step.

    Leave empty (the default) to keep the deterministic legacy eight-agent
    migration mapping active without sending synthetic release labels as
    provider IDs. Select active or rollback explicitly only after supplying a
    matching validated artifact. The file is a deployment input, not
    repository state -- keep it outside the build context and reviewed
    alongside the manifest it pins.
  EOT
  type        = string
  default     = ""
}

variable "foundry_specialist_activation_target" {
  description = "Specialist activation selection: preserve the imported API settings, or explicitly select legacy, active, or rollback."
  type        = string
  default     = "preserve"

  validation {
    condition     = contains(["preserve", "legacy", "active", "rollback"], lower(var.foundry_specialist_activation_target))
    error_message = "foundry_specialist_activation_target must be preserve, legacy, active, or rollback."
  }
}

variable "enable_foundry_specialist_candidate_publish" {
  description = "Explicit stage-B switch for additive specialist candidate publication after the version-pinning runtime is verified."
  type        = bool
  default     = false
}

variable "foundry_version_pinning_runtime_verified" {
  description = "Reviewed assertion that the deployed API runtime pins outbound Foundry requests to configured provider version IDs."
  type        = bool
  default     = false
}

variable "foundry_selective_executive_provider_version" {
  description = "Optional immutable provider version of an already-created isolated executive. Revalidate it with the existing promotion record without publishing other agents."
  type        = string
  default     = ""

  validation {
    condition = var.foundry_selective_executive_provider_version == "" || (
      can(regex("^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$", var.foundry_selective_executive_provider_version)) &&
      lower(var.foundry_selective_executive_provider_version) != "latest"
    )
    error_message = "The selective executive version must be an immutable provider version, not latest."
  }
}

variable "foundry_specialist_rollback_rotation" {
  description = "Optional operator-chosen rotation epoch. A new non-empty value advances the immutable rollback target once during the next successful promotion; reusing the value leaves it stable."
  type        = string
  default     = ""
}

variable "foundry_model_deployment_name_override" {
  description = <<-EOT
    Optional explicit Azure model deployment name handed to the live parity
    gate so it can verify the deployed agents actually point at the model
    DEPLOYMENT (var.foundry_model_name), which is deliberately distinct from
    the manifest's declared contract model (`foundry.model`). Empty means the
    chat deployment's own name is used.
  EOT
  type        = string
  default     = ""
}

variable "agent_orchestration_mode" {
  description = "Operations Copilot orchestration mode. Defaults to 'maf' for Microsoft Agent Framework question-first delegation; set to 'deterministic' for the legacy page-anchored rollback path or 'canonical' to route every surface through the governed OrchestrationService."
  type        = string
  default     = "maf"

  validation {
    condition     = contains(["maf", "deterministic", "canonical"], lower(var.agent_orchestration_mode))
    error_message = "agent_orchestration_mode must be 'maf', 'deterministic', or 'canonical'."
  }
}

variable "enable_fabric_iq" {
  description = "Enable optional governed Fabric IQ enrichment. Identity remains owned by InventoryReadPort."
  type        = bool
  default     = false
}

variable "enable_fabric_data_agent_obo_identity" {
  description = "Provision a confidential-client identity for future delegated Data Agent OBO. The OBO application must be distinct from the deployment service principal. Provisioning does not attach the identity, grant access, configure federation or consent, or enable enrichment."
  type        = bool
  default     = false
}

variable "enable_fabric_data_agent_obo_identity_attachment" {
  description = "Attach the provisioned Data Agent OBO identity to the API after reviewing every active revision and rollback path. Does not grant Fabric access or enable the diagnostic or enrichment."
  type        = bool
  default     = false
}

variable "enable_fabric_data_agent_delegation_check" {
  description = "Enable the dedicated-user OBO token-exchange diagnostic. Requires the dedicated OBO identity to be attached and its audience configured; does not enable Data Agent queries or enrichment."
  type        = bool
  default     = false
}

variable "create_foundry_agent" {
  description = <<-EOT
    Whether to create the prompt agent after apply.

    Foundry prompt agents have no ARM resource type, so they are created
    through the data-plane REST API by a local-exec provisioner. This requires
    the Azure CLI on the machine running Terraform.
  EOT
  type        = bool
  default     = true
}

variable "enable_ontology_curator_agent" {
  description = <<-EOT
    Independently publish the Phase 13 ontology curator prompt agent.

    This switch is intentionally separate from
    enable_foundry_specialist_candidate_publish: enabling the ontology curator
    must not publish or promote the complete interactive specialist portfolio.
  EOT
  type        = bool
  default     = false
}

variable "ontology_curator_provider_version" {
  description = "Reviewed immutable Foundry provider version ID for coordinator invocation, not the logical release stamp. Read the exact version and verify its prompt/model/tools before setting."
  type        = string
  default     = ""

  validation {
    condition = var.ontology_curator_provider_version == "" || (
      can(regex("^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$", var.ontology_curator_provider_version)) &&
      lower(var.ontology_curator_provider_version) != "latest"
    )
    error_message = "ontology_curator_provider_version must be an exact provider version ID, never latest."
  }
}

variable "enable_foundry_knowledge_search" {
  description = <<-EOT
    Whether to provision an Azure AI Search service and wire it into the
    tool-using Foundry specialists (azure_ai_search tool type). The executive
    summary remains an aggregation-only agent without tools.

    This is a new billed resource (default SKU below supports semantic
    ranking), distinct from the MCP tool-callers: it is a general-purpose,
    citable document corpus (not limited to any one framework) that
    specialists query directly for grounding, independent of operations-mcp
    and azure-mcp.
  EOT
  type        = bool
  default     = false
}

variable "foundry_knowledge_search_sku" {
  description = "SKU for the Azure AI Search service backing the Foundry knowledge base. 'standard' is the minimum tier that supports semantic ranking (used by the default vector_semantic_hybrid query type)."
  type        = string
  default     = "standard"
}

variable "foundry_knowledge_index_name" {
  description = "Name of the Azure AI Search index specialists query for grounded knowledge."
  type        = string
  default     = "aiops-knowledge"
}

variable "foundry_embedding_model_name" {
  description = "Embedding model deployment used to vectorize knowledge documents at index time and queries at retrieval time."
  type        = string
  default     = "text-embedding-3-small"
}

variable "foundry_embedding_model_capacity" {
  description = "Embedding model deployment capacity in thousands of tokens per minute."
  type        = number
  default     = 30
}

# ---------------------------------------------------------------------------
# Microsoft Fabric
# ---------------------------------------------------------------------------

variable "enable_fabric" {
  description = <<-EOT
    Whether to provision Microsoft Fabric (capacity, workspace, lakehouse).

    Defaults to false because a Fabric capacity bills continuously from the
    moment it is created, independent of use. The rest of the platform deploys
    and runs without it.
  EOT
  type        = bool
  default     = false
}

variable "enable_fabric_semantic_model" {
  description = "Manage the adopted Direct Lake model. Set false for a fresh install until real tables and the manually rebound model have been bootstrapped, then import before enabling."
  type        = bool
  default     = true
}

variable "fabric_capacity_sku" {
  description = "Fabric capacity SKU. F2 is the smallest that supports a real workspace."
  type        = string
  default     = "F2"

  validation {
    condition     = can(regex("^F(2|4|8|16|32|64|128|256|512|1024|2048)$", var.fabric_capacity_sku))
    error_message = "fabric_capacity_sku must be an F-series SKU, e.g. F2 or F64."
  }
}

variable "fabric_capacity_admins" {
  description = <<-EOT
    Additional capacity administrators: user principal names for users, object
    IDs for service principals. The deploying principal is always included.
  EOT
  type        = list(string)
  default     = []
}

variable "fabric_workspace_name" {
  description = "Fabric workspace display name. Defaults to <name_prefix>-<environment>-ops when empty."
  type        = string
  default     = ""
}

variable "fabric_workspace_owner_object_id" {
  description = "Entra object ID of the Fabric workspace owner user whose existing Admin assignments are managed."
  type        = string
  default     = ""

  validation {
    condition = !var.enable_fabric || (
      can(regex(
        "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
        var.fabric_workspace_owner_object_id,
      )) && var.fabric_workspace_owner_object_id != "00000000-0000-0000-0000-000000000000"
    )
    error_message = "fabric_workspace_owner_object_id must be a nonzero GUID when enable_fabric is true."
  }
}

variable "fabric_workspace_provisioning_group_object_id" {
  description = "Entra object ID of the security group allowed to provision the isolated Fabric RBAC validation workspace."
  type        = string
  default     = ""

  validation {
    condition = !var.enable_fabric || (
      can(regex(
        "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
        var.fabric_workspace_provisioning_group_object_id,
      )) && var.fabric_workspace_provisioning_group_object_id != "00000000-0000-0000-0000-000000000000"
    )
    error_message = "fabric_workspace_provisioning_group_object_id must be a nonzero GUID when enable_fabric is true."
  }
}

variable "fabric_lakehouse_name" {
  description = "Lakehouse holding the operational context graph datasets."
  type        = string
  default     = "operational_context_graph_v2"
}

variable "fabric_ontology_name" {
  description = "Fabric ontology item backing the operational context graph."
  type        = string
  default     = "Operational_Context_Ontology_v2"
}

variable "alert_email_addresses" {
  description = <<-EOT
    Email addresses notified by Azure Monitor when platform observability
    alert rules fire (API/UI availability, provider health, discovery
    freshness). Empty by default so this is opt-in per environment; the pilot
    deployment must set at least one address before go-live.
  EOT
  type        = list(string)
  default     = []
}

variable "existing_alert_action_group_id" {
  description = "Optional existing Azure Monitor action-group resource ID. When set, alerts reuse it and Terraform does not create an email-backed action group."
  type        = string
  default     = ""

  validation {
    condition = (
      var.existing_alert_action_group_id == "" ||
      can(regex(
        "(?i)^/subscriptions/[0-9a-f-]{36}/resourcegroups/[^/]+/providers/microsoft\\.insights/actiongroups/[^/]+$",
        var.existing_alert_action_group_id,
      ))
    )
    error_message = "existing_alert_action_group_id must be empty or a complete Microsoft.Insights/actionGroups resource ID."
  }
}

variable "alert_provider_stale_threshold_hours" {
  description = "Hours a required provider may stay stale before the freshness alert fires."
  type        = number
  default     = 6
}

variable "exposure_ingestion_cadence_minutes" {
  description = "Configured duration of one Exposure ingestion cycle; every Exposure alert window uses exactly this duration."
  type        = number
  default     = 30

  validation {
    condition = contains(
      [5, 10, 15, 30],
      var.exposure_ingestion_cadence_minutes,
    )
    error_message = "exposure_ingestion_cadence_minutes must be one of 5, 10, 15, or 30."
  }
}

variable "exposure_alert_evaluation_minutes" {
  description = "Azure Monitor evaluation frequency for Exposure alerts; must not exceed the ingestion cadence."
  type        = number
  default     = 5

  validation {
    condition = contains(
      [5, 10, 15, 30],
      var.exposure_alert_evaluation_minutes,
    )
    error_message = "exposure_alert_evaluation_minutes must be one of 5, 10, 15, or 30."
  }

  validation {
    condition = (
      var.exposure_alert_evaluation_minutes <=
      var.exposure_ingestion_cadence_minutes
    )
    error_message = "Exposure alerts must evaluate at least as fast as the configured ingestion cadence."
  }
}

variable "exposure_alert_min_effective_rows" {
  description = "Minimum effective Exposure rows expected after a non-empty ingestion cycle."
  type        = number
  default     = 1

  validation {
    condition     = var.exposure_alert_min_effective_rows >= 0
    error_message = "exposure_alert_min_effective_rows must be non-negative."
  }
}

variable "exposure_alert_max_drop_ratio" {
  description = "Maximum allowed effective-row drop from last known good before alerting."
  type        = number
  default     = 0.2

  validation {
    condition     = var.exposure_alert_max_drop_ratio >= 0 && var.exposure_alert_max_drop_ratio <= 1
    error_message = "exposure_alert_max_drop_ratio must be between zero and one."
  }
}

variable "exposure_alert_source_max_age_seconds" {
  description = "Maximum allowed age of effective Exposure source-family data."
  type        = number
  default     = 21600

  validation {
    condition     = var.exposure_alert_source_max_age_seconds > 0
    error_message = "exposure_alert_source_max_age_seconds must be positive."
  }
}

variable "exposure_alert_min_enrichment_quality" {
  description = "Minimum successful durable-enrichment ratio for one Exposure cycle."
  type        = number
  default     = 0.9

  validation {
    condition     = var.exposure_alert_min_enrichment_quality >= 0 && var.exposure_alert_min_enrichment_quality <= 1
    error_message = "exposure_alert_min_enrichment_quality must be between zero and one."
  }
}

variable "exposure_alert_min_represented_ratio" {
  description = "Minimum represented-to-total Exposure coverage ratio."
  type        = number
  default     = 0.95

  validation {
    condition     = var.exposure_alert_min_represented_ratio >= 0 && var.exposure_alert_min_represented_ratio <= 1
    error_message = "exposure_alert_min_represented_ratio must be between zero and one."
  }
}

variable "exposure_alert_max_reconciliation_mismatches" {
  description = "Maximum unexpected old/new semantic mismatches allowed in one cycle."
  type        = number
  default     = 0

  validation {
    condition     = var.exposure_alert_max_reconciliation_mismatches >= 0
    error_message = "exposure_alert_max_reconciliation_mismatches must be non-negative."
  }
}

variable "exposure_alert_max_reconciliation_ratio" {
  description = "Maximum unexpected old/new semantic drift ratio allowed in one cycle."
  type        = number
  default     = 0

  validation {
    condition     = var.exposure_alert_max_reconciliation_ratio >= 0 && var.exposure_alert_max_reconciliation_ratio <= 1
    error_message = "exposure_alert_max_reconciliation_ratio must be between zero and one."
  }
}

variable "exposure_alert_query_p95_ms" {
  description = "Maximum scoped Exposure query p95 latency in milliseconds."
  type        = number
  default     = 1000

  validation {
    condition     = var.exposure_alert_query_p95_ms > 0
    error_message = "exposure_alert_query_p95_ms must be positive."
  }
}

variable "exposure_alert_max_query_errors" {
  description = "Maximum Exposure query errors allowed in one ingestion-cycle window."
  type        = number
  default     = 0

  validation {
    condition     = var.exposure_alert_max_query_errors >= 0
    error_message = "exposure_alert_max_query_errors must be non-negative."
  }
}

variable "exposure_rollout_authorized" {
  description = "Explicit deployment authorization for any non-off Exposure rollout stage."
  type        = bool
  default     = false
}

variable "exposure_write_stage" {
  description = "Exposure v2 projection writer stage: off, shadow, canary, or on."
  type        = string
  default     = "off"

  validation {
    condition     = contains(["off", "shadow", "canary", "on"], lower(var.exposure_write_stage))
    error_message = "exposure_write_stage must be off, shadow, canary, or on."
  }
}

variable "exposure_read_stage" {
  description = "Exposure v2 API reader stage: off, shadow, canary, or on."
  type        = string
  default     = "off"

  validation {
    condition     = contains(["off", "shadow", "canary", "on"], lower(var.exposure_read_stage))
    error_message = "exposure_read_stage must be off, shadow, canary, or on."
  }
}

variable "exposure_web_stage" {
  description = "Exposure v2 web surface stage: off, shadow, canary, or on."
  type        = string
  default     = "off"

  validation {
    condition     = contains(["off", "shadow", "canary", "on"], lower(var.exposure_web_stage))
    error_message = "exposure_web_stage must be off, shadow, canary, or on."
  }
}

variable "exposure_handoff_stage" {
  description = "Exposure governed handoff stage: off, shadow, canary, or on."
  type        = string
  default     = "off"

  validation {
    condition     = contains(["off", "shadow", "canary", "on"], lower(var.exposure_handoff_stage))
    error_message = "exposure_handoff_stage must be off, shadow, canary, or on."
  }
}

variable "exposure_write_generation_id" {
  description = "Candidate generation receiving additive Exposure v2 writes."
  type        = string
  default     = ""
}

variable "exposure_read_generation_id" {
  description = "Candidate generation selected by the Exposure v2 reader."
  type        = string
  default     = ""
}

variable "exposure_rollback_generation_id" {
  description = "Retained prior generation selected by non-destructive rollback."
  type        = string
  default     = ""
}

variable "exposure_cursor_active_kid" {
  description = "Non-secret identifier for the active Exposure cursor signing-key version."
  type        = string
  default     = ""

  validation {
    condition = (
      var.exposure_cursor_active_kid == "" ||
      can(regex("^[0-9A-Za-z][0-9A-Za-z._-]{2,127}$", var.exposure_cursor_active_kid))
    )
    error_message = "exposure_cursor_active_kid must be empty or a 3-128 character non-secret identifier."
  }
}

variable "exposure_cursor_previous_kid" {
  description = "Non-secret identifier for the previous Exposure cursor signing-key version retained during overlap."
  type        = string
  default     = ""

  validation {
    condition = (
      var.exposure_cursor_previous_kid == "" ||
      can(regex("^[0-9A-Za-z][0-9A-Za-z._-]{2,127}$", var.exposure_cursor_previous_kid))
    )
    error_message = "exposure_cursor_previous_kid must be empty or a 3-128 character non-secret identifier."
  }
}

check "exposure_cursor_kids_distinct" {
  assert {
    condition = (
      var.exposure_cursor_active_kid == "" ||
      var.exposure_cursor_previous_kid == "" ||
      var.exposure_cursor_active_kid != var.exposure_cursor_previous_kid
    )
    error_message = "Active and previous Exposure cursor kid values must be distinct."
  }
}

variable "onboarded_subscriptions" {
  description = "List of Azure subscription IDs that have onboarded SPN credentials in AKV"
  type        = list(string)
  default     = []
}
