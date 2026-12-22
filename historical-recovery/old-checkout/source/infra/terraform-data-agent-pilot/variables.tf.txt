# Attestations are not evidence: review a newly generated private plan at every
# phase. Identity permits only the new UAMI/assignment; private permits the two
# new apps after the bounded propagation wait. Terraform does not enable ingress.
variable "phase" {
  description = "identity or private; reject any plan outside the phase-specific sanitized allowlist."
  type        = string
  default     = "identity"

  validation {
    condition     = contains(["identity", "private"], var.phase)
    error_message = "phase must be identity or private."
  }
}

variable "identity_propagation_verified" {
  description = "Operator attestation that the identity-only apply and bounded assignment propagation wait completed."
  type        = bool
  default     = false
}

variable "pilot_contract_and_inputs_verified" {
  description = "Operator attestation for WP0/WP1/WP2/WP3, protected state, the approved single-user grants, and exact image/build configuration."
  type        = bool
  default     = false
}

variable "resource_group_name" {
  description = "Existing resource group for the new pilot resources."
  type        = string

  validation {
    condition     = length(trimspace(var.resource_group_name)) > 0
    error_message = "resource_group_name is required."
  }
}

variable "location" {
  description = "Azure location of the new pull identity."
  type        = string

  validation {
    condition     = length(trimspace(var.location)) > 0
    error_message = "location is required."
  }
}

variable "pull_identity_name" {
  description = "Unique name for the new pull-only user-assigned managed identity."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9_-]{1,126}[A-Za-z0-9_]$", var.pull_identity_name))
    error_message = "pull_identity_name must be a valid user-assigned identity name."
  }
}

variable "registry_resource_id" {
  description = "Full resource ID of the existing registry; this is the only role-assignment scope."
  type        = string

  validation {
    condition     = can(regex("(?i)^/subscriptions/[0-9a-f-]{36}/resourceGroups/[^/]+/providers/Microsoft.ContainerRegistry/registries/[^/]+$", var.registry_resource_id))
    error_message = "registry_resource_id must be a full Azure Container Registry resource ID."
  }
}

variable "tags" {
  description = "Non-sensitive tags for the new resources."
  type        = map(string)
  default     = {}
}

variable "app_config" {
  description = "Non-sensitive setup-bound settings; required only in the private phase."
  type = object({
    api_name                     = string
    web_name                     = string
    container_app_environment_id = string
    environment_default_domain   = string
    registry_server              = string
    obo_identity_resource_id     = string
    obo_identity_client_id       = string
    tenant_id                    = string
    api_audience                 = string
    api_required_user_scope      = string
    obo_audience                 = string
    obo_scope                    = string
    allowed_spa_client_id        = string
    fabric_workspace_id          = string
    fabric_data_agent_id         = string
    submit_not_after_utc         = string
    poll_not_after_utc           = string
    not_after_utc                = string
    api_image                    = string
    web_image                    = string
    api_port                     = number # The pilot API image listens on 8080.
    web_port                     = number # The pilot web image listens on 3000.
    web_liveness_path            = string
    web_readiness_path           = string
  })
  default  = null
  nullable = true
}

variable "pilot_grants_json" {
  description = "Sensitive one-user grant map filtered from the already-approved input; never supply production API settings."
  type        = string
  sensitive   = true
  default     = null
  nullable    = true
}

variable "pilot_claims_policy_json" {
  description = "Sensitive pilot JSON policy containing only oid and tid."
  type        = string
  sensitive   = true
  default     = null
  nullable    = true
}
