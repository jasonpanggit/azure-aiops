# Attestation signing key for the inventory publisher gate (plan 03.7-20).
#
# Everything here is opt-in: with enable_inventory_attestation_signing false (the
# default) no resource, output value or environment entry is created, so a plan
# from existing inputs is unchanged. Signing itself stays off: the mode value
# below is "off" until plan 03.7-21 raises it, and the application performs no
# signing and no Key Vault call in that mode even though the key id and signer
# client id are present.

variable "enable_inventory_attestation_signing" {
  description = "Create the inventory gate attestation key and its dedicated signer identity, and hand the key id to the inventory job and API. Signing stays off: the mode is fixed to off in this change. Requires enable_inventory_publication_job."
  type        = bool
  default     = false
  nullable    = false

  validation {
    condition     = !var.enable_inventory_attestation_signing || var.enable_inventory_publication_job
    error_message = "enable_inventory_attestation_signing requires enable_inventory_publication_job: the signer identity is attached only to that job."
  }
}

variable "inventory_attestation_key_name" {
  description = "Key Vault key name for the inventory gate attestation. Rotation is manual: verification accepts any enabled version of this named key."
  type        = string
  default     = "inventory-gate-attestation"
  nullable    = false

  validation {
    condition     = can(regex("^[0-9A-Za-z-]{1,127}$", var.inventory_attestation_key_name))
    error_message = "inventory_attestation_key_name must be 1-127 letters, digits or hyphens."
  }
}

locals {
  inventory_attestation_active = var.enable_inventory_attestation_signing && local.inventory_job_dispatch_enabled
  # Role definitions and assignments are written only by an Owner; the deployer
  # SPN cannot write them, exactly like inventory_job_trigger.
  inventory_attestation_roles_active = local.inventory_attestation_active && var.enable_role_assignments

  # Plan 03.7-21 is the only place this value changes.
  inventory_attestation_signature_mode = "off"

  # Versionless key URL; the vault URI already ends with a slash.
  inventory_attestation_key_url = "${azurerm_key_vault.main.vault_uri}keys/${var.inventory_attestation_key_name}"

  inventory_attestation_job_env = local.inventory_attestation_active ? {
    AIOPS_INVENTORY_ATTESTATION_SIGNING_KEY_ID   = local.inventory_attestation_key_url
    AIOPS_INVENTORY_ATTESTATION_SIGNER_CLIENT_ID = azurerm_user_assigned_identity.inventory_attestation_signer[0].client_id
    AIOPS_INVENTORY_ATTESTATION_SIGNATURE_MODE   = local.inventory_attestation_signature_mode
  } : {}

  # The API only verifies: it needs the key id and mode, never a signer client id.
  inventory_attestation_api_env = local.inventory_attestation_active ? {
    AIOPS_INVENTORY_ATTESTATION_SIGNING_KEY_ID = local.inventory_attestation_key_url
    AIOPS_INVENTORY_ATTESTATION_SIGNATURE_MODE = local.inventory_attestation_signature_mode
  } : {}
}

# The key is created through the Key Vault management plane. The vault has no
# public network access, so a data-plane key create from the deployer would be
# unreachable, and the management plane needs no data-plane role for the
# deployer. EC P-256, sign and verify only, no expiry (an expiry would silently
# break signing).
resource "azapi_resource" "inventory_attestation_key" {
  count = local.inventory_attestation_active ? 1 : 0

  type      = "Microsoft.KeyVault/vaults/keys@2023-07-01"
  name      = var.inventory_attestation_key_name
  parent_id = azurerm_key_vault.main.id
  body = {
    properties = {
      kty       = "EC"
      curveName = "P-256"
      keyOps    = ["sign", "verify"]
      attributes = {
        enabled = true
      }
    }
  }
}

# The only principal granted sign. Attached to the inventory publication job
# alone; shared identities never receive the signer role.
resource "azurerm_user_assigned_identity" "inventory_attestation_signer" {
  count               = local.inventory_attestation_active ? 1 : 0
  name                = "${local.base}-inventory-attestation-signer-id"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  tags                = local.tags
}

# Custom roles are defined at subscription scope because a key resource id is not
# a valid role-definition scope; they are assigned at the key, which is what
# makes them key-specific.
resource "azurerm_role_definition" "inventory_attestation_signer" {
  count = local.inventory_attestation_roles_active ? 1 : 0

  name        = "${local.base}-inventory-attestation-signer"
  scope       = "/subscriptions/${var.subscription_id}"
  description = "Read the public part of and sign with the inventory gate attestation key."
  permissions {
    data_actions = [
      "Microsoft.KeyVault/vaults/keys/read",
      "Microsoft.KeyVault/vaults/keys/sign/action",
    ]
  }
  assignable_scopes = ["/subscriptions/${var.subscription_id}"]
}

resource "azurerm_role_definition" "inventory_attestation_verifier" {
  count = local.inventory_attestation_roles_active ? 1 : 0

  name        = "${local.base}-inventory-attestation-verifier"
  scope       = "/subscriptions/${var.subscription_id}"
  description = "Read the public part of the inventory gate attestation key to verify signatures."
  permissions {
    data_actions = [
      "Microsoft.KeyVault/vaults/keys/read",
    ]
  }
  assignable_scopes = ["/subscriptions/${var.subscription_id}"]
}

resource "azurerm_role_assignment" "inventory_attestation_signer" {
  count                            = local.inventory_attestation_roles_active ? 1 : 0
  scope                            = azapi_resource.inventory_attestation_key[0].id
  role_definition_id               = azurerm_role_definition.inventory_attestation_signer[0].role_definition_resource_id
  principal_id                     = azurerm_user_assigned_identity.inventory_attestation_signer[0].principal_id
  skip_service_principal_aad_check = true
}

# The API runs as the shared apps identity, so other apps workloads also gain
# public-key read; a public key is not secret.
resource "azurerm_role_assignment" "inventory_attestation_verifier_api" {
  count                            = local.inventory_attestation_roles_active ? 1 : 0
  scope                            = azapi_resource.inventory_attestation_key[0].id
  role_definition_id               = azurerm_role_definition.inventory_attestation_verifier[0].role_definition_resource_id
  principal_id                     = azurerm_user_assigned_identity.apps.principal_id
  skip_service_principal_aad_check = true
}
