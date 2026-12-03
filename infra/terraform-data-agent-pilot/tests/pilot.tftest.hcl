mock_provider "azurerm" {
  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot-test/providers/Microsoft.ManagedIdentity/userAssignedIdentities/pilot-pull"
      principal_id = "99999999-9999-4999-8999-999999999999"
      client_id    = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    }
  }
}

variables {
  resource_group_name  = "pilot-test"
  location             = "eastus"
  pull_identity_name   = "pilot-pull"
  registry_resource_id = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot-test/providers/Microsoft.ContainerRegistry/registries/pilotregistry"
  app_config = {
    api_name                     = "pilot-api"
    web_name                     = "pilot-web"
    container_app_environment_id = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot-test/providers/Microsoft.App/managedEnvironments/pilot-env"
    environment_default_domain   = "pilot.example.invalid"
    registry_server              = "pilotregistry.azurecr.io"
    obo_identity_resource_id     = "/subscriptions/11111111-1111-4111-8111-111111111111/resourceGroups/pilot-test/providers/Microsoft.ManagedIdentity/userAssignedIdentities/obo"
    obo_identity_client_id       = "22222222-2222-4222-8222-222222222222"
    tenant_id                    = "11111111-1111-4111-8111-111111111111"
    api_audience                 = "api://33333333-3333-4333-8333-333333333333"
    api_required_user_scope      = "api://33333333-3333-4333-8333-333333333333/access_as_user"
    obo_audience                 = "api://44444444-4444-4444-8444-444444444444"
    obo_scope                    = "api://44444444-4444-4444-8444-444444444444/access_as_user"
    allowed_spa_client_id        = "55555555-5555-4555-8555-555555555555"
    fabric_workspace_id          = "66666666-6666-4666-8666-666666666666"
    fabric_data_agent_id         = "77777777-7777-4777-8777-777777777777"
    submit_not_after_utc         = "2099-01-01T00:20:00Z"
    poll_not_after_utc           = "2099-01-01T00:29:00Z"
    not_after_utc                = "2099-01-01T00:45:00Z"
    api_image                    = "pilotregistry.azurecr.io/api@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    web_image                    = "pilotregistry.azurecr.io/web@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    api_port                     = 8080
    web_port                     = 3000
    web_liveness_path            = "/data-agent-pilot"
    web_readiness_path           = "/data-agent-pilot"
  }
  pilot_claims_policy_json = jsonencode({
    oid = "88888888-8888-4888-8888-888888888888"
    tid = "11111111-1111-4111-8111-111111111111"
  })
  pilot_grants_json = jsonencode({
    "reader@example.test" = [{ role = "reader", scope = {} }]
  })
}

run "identity_phase_creates_no_apps" {
  command = plan

  variables {
    app_config               = null
    pilot_claims_policy_json = null
    pilot_grants_json        = null
  }
  assert {
    condition     = length(azurerm_container_app.api) == 0 && length(azurerm_container_app.web) == 0
    error_message = "The identity phase must not create either app."
  }
  assert {
    condition     = azurerm_role_assignment.pull.role_definition_name == "AcrPull"
    error_message = "The new identity must have the registry pull role only."
  }
}

run "private_requires_identity_attestation" {
  command = plan

  variables {
    phase = "private"
  }
  expect_failures = [azurerm_user_assigned_identity.pull]
}

run "private_apps_have_no_ingress" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
  }

  assert {
    condition = (
      length(azurerm_container_app.api) == 1 &&
      length(azurerm_container_app.web) == 1 &&
      length(azurerm_container_app.api[0].ingress) == 0 &&
      length(azurerm_container_app.web[0].ingress) == 0
    )
    error_message = "Private app phases must have neither internal nor external ingress."
  }
  assert {
    condition = (
      azurerm_container_app.api[0].revision_mode == "Single" &&
      one(azurerm_container_app.api[0].template).min_replicas == 1 &&
      one(azurerm_container_app.api[0].template).max_replicas == 1
    )
    error_message = "The API must use one replica in single-revision mode."
  }
}

run "private_accepts_existing_subject_key_grant" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
    pilot_grants_json = jsonencode({
      "reader@example.test" = [{ role = "reader", scope = {} }]
    })
  }

  assert {
    condition     = length(azurerm_container_app.api) == 1
    error_message = "The existing resolver subject grant must be accepted without an OID grant alias."
  }
}

run "private_rejects_oid_only_grant_key" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
    pilot_grants_json = jsonencode({
      "88888888-8888-4888-8888-888888888888" = [{ role = "reader", scope = {} }]
    })
  }
  expect_failures = [azurerm_container_app.api]
}

run "private_rejects_unicode_whitespace_grant_key" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
    pilot_grants_json = jsonencode({
      "reader\u00a0@example.test" = [{ role = "reader", scope = {} }]
    })
  }
  expect_failures = [azurerm_container_app.api]
}

run "private_rejects_overlong_unicode_grant_key" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
    pilot_grants_json = jsonencode({
      "${join("", [for i in range(110) : "\U0001F469\u200d\U0001F52C"])}@x" = [{ role = "reader", scope = {} }]
    })
  }
  expect_failures = [azurerm_container_app.api]
}

run "private_rejects_null_grant_scope" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
    pilot_grants_json = jsonencode({
      "reader@example.test" = [{ role = "reader", scope = null }]
    })
  }
  expect_failures = [azurerm_container_app.api]
}

run "private_rejects_unknown_grant_field" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
    pilot_grants_json = jsonencode({
      "reader@example.test" = [{ role = "reader", extra = true }]
    })
  }
  expect_failures = [azurerm_container_app.api]
}

run "private_rejects_mismatched_image_port" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
    app_config                         = merge(var.app_config, { api_port = 8081 })
  }
  expect_failures = [azurerm_container_app.api, azurerm_container_app.web]
}

run "terraform_ingress_phase_is_rejected" {
  command = plan

  variables {
    phase = "ingress"
  }
  expect_failures = [var.phase]
}

run "identity_mock_apply" {
  command = apply

  variables {
    app_config               = null
    pilot_claims_policy_json = null
    pilot_grants_json        = null
  }
}

run "private_mock_plan" {
  command = plan

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
  }
}

run "private_mock_apply" {
  command = apply

  variables {
    phase                              = "private"
    identity_propagation_verified      = true
    pilot_contract_and_inputs_verified = true
  }
}
