# Remote state for the application root, stored in Azure Blob Storage.
#
# Only non-secret, environment-independent settings live here. The storage
# account, container and state key are operator inputs supplied through partial
# configuration, so nothing environment-specific is committed:
#
#   terraform init -backend-config=backend.hcl
#
# See backend.hcl.example and docs/runbooks/terraform-remote-backend.md.
#
# `use_azuread_auth` makes the backend authenticate to the blob data plane with
# Microsoft Entra ID (Azure CLI login or the ARM_* service principal variables),
# so no storage account key or SAS token is ever configured. The backend takes
# a blob lease on the state blob for every state-writing operation.
#
# Offline validation does not need a backend:
#   terraform init -backend=false && terraform validate
terraform {
  backend "azurerm" {
    use_azuread_auth = true
  }
}
