locals {
  ontology_live_subjects_unique = length(distinct([
    for subject in keys(local.ontology_curator_live_grants) : lower(subject)
  ])) == length(keys(local.ontology_curator_live_grants))

  ontology_curator_live_subjects = local.ontology_curator_isolated_mcp ? [
    for subject in keys(local.ontology_curator_live_grants) : subject
    if lower(subject) == lower(var.ontology_curator_mcp_identity.principal_id)
  ] : []
  ontology_maintenance_live_subjects = local.ontology_maintenance_enabled ? [
    for subject in keys(local.ontology_curator_live_grants) : subject
    if lower(subject) == local.ontology_maintenance_subject
  ] : []

  ontology_curator_live_subject = length(local.ontology_curator_live_subjects) == 1 ? one(local.ontology_curator_live_subjects) : (
    local.ontology_curator_isolated_mcp ? lower(var.ontology_curator_mcp_identity.principal_id) : ""
  )
  ontology_maintenance_live_subject = length(local.ontology_maintenance_live_subjects) == 1 ? one(local.ontology_maintenance_live_subjects) : local.ontology_maintenance_subject

  ontology_curator_live_grant_compatible = length(local.ontology_curator_live_subjects) == 0 ? true : (
    length(local.ontology_curator_live_subjects) == 1 ? jsonencode(local.ontology_curator_live_grants[local.ontology_curator_live_subject]) == jsonencode(local.ontology_curator_api_grant) : false
  )
  ontology_maintenance_live_grant_compatible = length(local.ontology_maintenance_live_subjects) == 0 ? true : (
    length(local.ontology_maintenance_live_subjects) == 1 ? jsonencode(local.ontology_curator_live_grants[local.ontology_maintenance_live_subject]) == jsonencode(local.ontology_maintenance_api_grants) : false
  )
  ontology_curator_maintenance_subjects_distinct = var.ontology_curator_mcp_identity == null ? true : (
    !local.ontology_maintenance_enabled || lower(var.ontology_curator_mcp_identity.principal_id) != local.ontology_maintenance_subject
  )

  ontology_curator_reconciled_live_grants = jsondecode(local.ontology_curator_isolated_mcp ? jsonencode(merge(
    local.ontology_curator_live_grants,
    { (local.ontology_curator_live_subject) = local.ontology_curator_api_grant },
  )) : jsonencode(local.ontology_curator_live_grants))

  ontology_maintenance_reconciled_live_grants = jsondecode(local.ontology_maintenance_enabled ? jsonencode(merge(
    local.ontology_curator_reconciled_live_grants,
    { (local.ontology_maintenance_live_subject) = local.ontology_maintenance_api_grants },
  )) : jsonencode(local.ontology_curator_reconciled_live_grants))

  ontology_curator_api_patch = {
    properties = {
      template = {
        containers = [
          for container in local.ontology_curator_live_containers : container.name != "api" ? container : merge(container, {
            env = [
              for env in container.env : env.name != "AIOPS_API_GATEWAY_GRANTS" ? env : merge(env, {
                value = jsonencode(local.ontology_curator_reconciled_live_grants)
              })
            ]
          })
        ]
      }
    }
  }
  ontology_maintenance_api_patch = {
    properties = {
      template = {
        containers = [
          for container in local.ontology_curator_live_containers : container.name != "api" ? container : merge(container, {
            image = local.api_image
            env = [
              for env in container.env : env.name != "AIOPS_API_GATEWAY_GRANTS" ? env : merge(env, {
                value = jsonencode(local.ontology_maintenance_reconciled_live_grants)
              })
            ]
          })
        ]
      }
    }
  }
}
