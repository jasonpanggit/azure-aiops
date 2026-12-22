output "pull_identity_resource_id" {
  description = "Resource ID of the new pull-only identity."
  value       = azurerm_user_assigned_identity.pull.id
}

output "pilot_api_origin" {
  description = "Deterministic pilot API origin; verify against the exact built web image and environment domain."
  value       = local.apps_enabled ? "https://${local.app.api_name}.${local.app.environment_default_domain}" : null
}

output "pilot_web_origin" {
  description = "Deterministic pilot web origin; verify prior SPA redirect and logout registration."
  value       = local.apps_enabled ? local.web_origin : null
}
