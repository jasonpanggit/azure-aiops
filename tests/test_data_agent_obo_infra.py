"""Source contracts for the opt-in, default-off Data Agent OBO deployment."""

from pathlib import Path

INFRA = Path(__file__).resolve().parents[1] / "infra" / "terraform"
OBO = (INFRA / "data_agent_obo.tf").read_text(encoding="utf-8")
VARIABLES = (INFRA / "variables.tf").read_text(encoding="utf-8")
APPS = (INFRA / "container_apps.tf").read_text(encoding="utf-8")
API = APPS.split('resource "azurerm_container_app" "api"', 1)[1].split(
    'resource "azurerm_container_app_job" "exposure_enrichment"', 1
)[0]


def _variable(name: str) -> str:
    return VARIABLES.split(f'variable "{name}" {{', 1)[1].split("\n}", 1)[0]


def test_every_obo_switch_defaults_off_or_empty():
    for name in (
        "enable_fabric_data_agent_obo_identity",
        "enable_fabric_data_agent_obo_identity_attachment",
        "enable_fabric_data_agent_delegation_check",
    ):
        assert "default     = false" in _variable(name)
    for name in (
        "entra_api_user_scope",
        "entra_data_agent_obo_audience",
        "entra_data_agent_obo_user_scope",
    ):
        assert 'default     = ""' in _variable(name)


def test_identity_is_gated_and_distinct_from_the_deployer():
    assert "count = var.enable_fabric_data_agent_obo_identity ? 1 : 0" in OBO
    assert "local.api_data_agent_obo_supported" in OBO
    assert "local.api_data_agent_obo_distinct_deployer" in OBO


def test_api_attachment_and_settings_require_the_attachment_switch():
    assert (
        "local.api_data_agent_obo_identity_attached ? [azurerm_user_assigned_identity.data_agent_obo[0].id] : []"
        in API
    )
    for name in (
        "AIOPS_DATA_AGENT_OBO_IDENTITY_CLIENT_ID",
        "AIOPS_ENTRA_REQUIRED_USER_SCOPE",
        "AIOPS_DATA_AGENT_OBO_AUDIENCE",
        "AIOPS_DATA_AGENT_OBO_ALLOWED_CLIENT_IDS",
    ):
        assert name in API
    assert "local.api_data_agent_obo_identity_attached ? merge(" in API
    assert "var.enable_fabric_data_agent_delegation_check" in API


def test_misconfiguration_fails_the_plan_instead_of_warning():
    lifecycle = API.split("lifecycle {", 1)[1]
    assert "local.api_data_agent_obo_attachment_supported" in lifecycle
    assert "local.api_data_agent_delegation_check_supported" in lifecycle
    # A `check` block only warns; the guards must be preconditions.
    assert "\ncheck \"" not in OBO
