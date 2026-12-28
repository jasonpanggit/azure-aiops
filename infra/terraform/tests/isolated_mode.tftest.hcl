mock_provider "azurerm" {}
mock_provider "azapi" {}
mock_provider "fabric" {}
mock_provider "random" {}

variables {
  subscription_id               = "11111111-1111-1111-1111-111111111111"
  tenant_id                     = "22222222-2222-2222-2222-222222222222"
  client_id                     = "33333333-3333-3333-3333-333333333333"
  client_secret                 = "synthetic"
  entra_web_client_id           = "33333333-3333-3333-3333-333333333333"
  entra_api_audience            = "api://synthetic"
  entra_grants_json             = "{}"
  api_live_environment          = []
  allow_empty_api_environment   = true
  enable_role_assignments       = false
  deploy_images                 = true
  api_image_digest              = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  api_traffic_revision          = "aiops-dev-api--serving"
  api_isolated_staging          = true
  api_candidate_revision_suffix = "candidate"
}

run "candidate_keeps_serving_pin" {
  command = plan
  plan_options {
    target = [azurerm_container_app.api]
  }
  assert {
    condition     = azurerm_container_app.api.template[0].revision_suffix == "candidate"
    error_message = "Candidate suffix was not rendered."
  }
  assert {
    condition     = azurerm_container_app.api.ingress[0].traffic_weight[0].revision_suffix == "serving" && azurerm_container_app.api.ingress[0].traffic_weight[0].percentage == 100
    error_message = "Serving pin was not rendered."
  }
}

run "normal_rejects_candidate" {
  command = plan
  plan_options {
    target = [azurerm_container_app.api]
  }
  variables {
    api_isolated_staging = false
  }
  expect_failures = [var.api_candidate_revision_suffix]
}

run "isolated_rejects_empty_candidate" {
  command = plan
  plan_options {
    target = [azurerm_container_app.api]
  }
  variables {
    api_candidate_revision_suffix = ""
  }
  expect_failures = [var.api_candidate_revision_suffix]
}

run "isolated_rejects_serving_candidate" {
  command = plan
  plan_options {
    target = [azurerm_container_app.api]
  }
  variables {
    api_candidate_revision_suffix = "serving"
  }
  expect_failures = [azurerm_container_app.api]
}

run "isolated_requires_serving_pin" {
  command = plan
  plan_options {
    target = [azurerm_container_app.api]
  }
  variables {
    api_traffic_revision = ""
  }
  expect_failures = [azurerm_container_app.api]
}

run "isolated_rejects_legacy_traffic_selector" {
  command = plan
  plan_options {
    target = [azurerm_container_app.api]
  }
  variables {
    api_traffic_revision = ""
    api_revision_suffix  = "serving"
  }
  expect_failures = [azurerm_container_app.api]
}

run "isolated_rejects_missing_digest" {
  command = plan
  plan_options {
    target = [azurerm_container_app.api]
  }
  variables {
    api_image_digest = ""
  }
  expect_failures = [azurerm_container_app.api]
}
