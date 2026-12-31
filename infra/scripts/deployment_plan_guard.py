"""Verify that a saved Terraform plan uses the selected setup inputs."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from uuid import UUID


class PlanBindingError(ValueError):
    """A plan is missing or conflicts with an explicit setup binding."""


def _validate_candidate_suffix(plan: dict, variables: dict) -> None:
    name = "api_candidate_revision_suffix"
    mode_name = "api_isolated_staging"
    error = "Terraform saved plan cannot prove an unset API candidate template suffix"
    if name in variables and (
        not isinstance(variables[name], dict) or variables[name].get("value") != ""
    ):
        raise PlanBindingError(error)
    if mode_name in variables:
        mode = variables[mode_name]
        if not isinstance(mode, dict) or not (
            mode.get("value") is False or mode.get("value") == "false"
        ):
            raise PlanBindingError(error)

    configuration = plan.get("configuration")
    root = configuration.get("root_module") if isinstance(configuration, dict) else None
    declared = root.get("variables") if isinstance(root, dict) else None
    resources = root.get("resources") if isinstance(root, dict) else None
    if not isinstance(declared, dict) or not isinstance(resources, list):
        raise PlanBindingError(error)
    if (mode_name in declared) != (mode_name in variables):
        raise PlanBindingError(error)
    if mode_name in declared and (
        not isinstance(declared[mode_name], dict)
        or declared[mode_name].get("default") is not False
    ):
        raise PlanBindingError(error)
    api = [
        resource for resource in resources
        if isinstance(resource, dict) and resource.get("address") == "azurerm_container_app.api"
    ]
    expressions = api[0].get("expressions") if len(api) == 1 else None
    template = expressions.get("template") if isinstance(expressions, dict) else None
    if not isinstance(template, list) or len(template) != 1 or not isinstance(template[0], dict):
        raise PlanBindingError(error)

    # AzureRM may populate revision_suffix in state even when the plan does
    # not configure it. Check the configuration and input, not computed state.
    if name not in declared:
        if name in variables or "revision_suffix" in template[0]:
            raise PlanBindingError(error)
        return
    declaration = declared[name]
    suffix = template[0].get("revision_suffix")
    refs = suffix.get("references") if isinstance(suffix, dict) else None
    if (
        not isinstance(declaration, dict) or declaration.get("default") != ""
        or not isinstance(refs, list) or not refs
        or any(ref != f"var.{name}" for ref in refs)
        or "constant_value" in suffix
    ):
        raise PlanBindingError(error)


def _scope_name(audience: str, scope: str) -> str:
    prefixes = (f"{audience}/", f"api://{audience.removeprefix('api://')}/")
    return next(
        (scope[len(prefix) :] for prefix in prefixes if scope.startswith(prefix)),
        "",
    )


def _canonical_uuid(value: str) -> bool:
    try:
        parsed = UUID(value)
        return parsed.int != 0 and str(parsed) == value
    except (AttributeError, TypeError, ValueError):
        return False


def validate_plan_settings(plan: dict, settings: Mapping[str, str]) -> None:
    """Fail without revealing values if plan inputs differ from setup."""
    variables = plan.get("variables")
    if not isinstance(variables, dict):
        raise PlanBindingError("Terraform plan is missing its input variables")
    _validate_candidate_suffix(plan, variables)
    # A saved canary/default plan would skip the staged compatibility apply in deploy.sh.
    rollout = variables.get("copilot_rollout_mode")
    rollout_mode = rollout.get("value") if isinstance(rollout, dict) else None
    if rollout_mode not in ("compatibility", "shadow"):
        raise PlanBindingError(
            "Saved plans cannot carry an API authorization release "
            "(copilot_rollout_mode); use the two-apply workflow"
        )
    expected = {
        "subscription_id": "AZURE_SUBSCRIPTION_ID",
        "tenant_id": "AZURE_TENANT_ID",
        "client_id": "AZURE_CLIENT_ID",
        "client_secret": "AZURE_CLIENT_SECRET",
        "entra_web_client_id": "NEXT_PUBLIC_ENTRA_CLIENT_ID",
        "entra_api_audience": "AIOPS_ENTRA_API_AUDIENCE",
        "entra_api_user_scope": "NEXT_PUBLIC_ENTRA_API_SCOPE",
        "entra_grants_json": "AIOPS_ENTRA_GRANTS_JSON",
    }
    fabric_settings = {
        "fabric_workspace_owner_object_id": "AIOPS_FABRIC_WORKSPACE_OWNER_OBJECT_ID",
        "fabric_workspace_provisioning_group_object_id": (
            "AIOPS_FABRIC_WORKSPACE_PROVISIONING_GROUP_OBJECT_ID"
        ),
    }
    fabric_variable = variables.get("enable_fabric")
    fabric_enabled = (
        fabric_variable.get("value") if isinstance(fabric_variable, dict) else None
    )
    if not isinstance(fabric_enabled, bool):
        raise PlanBindingError("Terraform plan is missing enable_fabric")
    obo_variable = variables.get("enable_fabric_data_agent_obo_identity")
    if "enable_fabric_data_agent_obo_identity" not in variables:
        obo_enabled = False
    elif isinstance(obo_variable, dict):
        obo_enabled = obo_variable.get("value")
    else:
        obo_enabled = None
    # Terraform preserves CLI -var boolean inputs as strings in saved-plan JSON.
    if isinstance(obo_enabled, str) and obo_enabled in ("true", "false"):
        obo_enabled = obo_enabled == "true"
    if not isinstance(obo_enabled, bool):
        raise PlanBindingError(
            "Terraform plan has an invalid enable_fabric_data_agent_obo_identity"
        )
    attachment_variable = variables.get("enable_fabric_data_agent_obo_identity_attachment")
    if "enable_fabric_data_agent_obo_identity_attachment" not in variables:
        if obo_enabled:
            raise PlanBindingError(
                "Terraform plan predates the identity attachment gate; generate a new plan"
            )
        attachment_enabled = False
    elif isinstance(attachment_variable, dict):
        attachment_enabled = attachment_variable.get("value")
    else:
        attachment_enabled = None
    if isinstance(attachment_enabled, str) and attachment_enabled in ("true", "false"):
        attachment_enabled = attachment_enabled == "true"
    if not isinstance(attachment_enabled, bool):
        raise PlanBindingError(
            "Terraform plan has an invalid enable_fabric_data_agent_obo_identity_attachment"
        )
    attachment_setting = settings.get("AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY", "")
    if attachment_setting not in {"", "false", "true"}:
        raise PlanBindingError(
            "AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY must be true or false"
        )
    if attachment_enabled != (attachment_setting == "true"):
        raise PlanBindingError(
            "Terraform plan enable_fabric_data_agent_obo_identity_attachment "
            "does not match the setup file"
        )
    check_variable = variables.get("enable_fabric_data_agent_delegation_check")
    if "enable_fabric_data_agent_delegation_check" not in variables:
        check_enabled = False
    elif isinstance(check_variable, dict):
        check_enabled = check_variable.get("value")
    else:
        check_enabled = None
    if not isinstance(check_enabled, bool):
        raise PlanBindingError(
            "Terraform plan has an invalid enable_fabric_data_agent_delegation_check"
        )
    check_setting = settings.get("AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK", "")
    if check_setting not in {"", "false", "true"}:
        raise PlanBindingError(
            "AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK must be true or false"
        )
    if check_enabled != (check_setting == "true"):
        raise PlanBindingError(
            "Terraform plan enable_fabric_data_agent_delegation_check "
            "does not match the setup file"
        )
    if check_enabled and (
        not obo_enabled
        or not attachment_enabled
        or not settings.get("AIOPS_DATA_AGENT_OBO_AUDIENCE", "")
        or not settings.get("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", "")
    ):
        raise PlanBindingError(
            "The Data Agent delegation check requires dedicated OBO bindings"
        )
    if attachment_enabled and not obo_enabled:
        raise PlanBindingError(
            "Data Agent OBO attachment requires the OBO identity to be provisioned"
        )
    dedicated_bindings = {
        "entra_data_agent_obo_audience": "AIOPS_DATA_AGENT_OBO_AUDIENCE",
        "entra_data_agent_obo_user_scope": "NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE",
    }
    for variable, setting in dedicated_bindings.items():
        wanted = settings.get(setting, "")
        value = variables.get(variable)
        if variable not in variables and not wanted:
            continue
        if not isinstance(value, dict) or value.get("value") != wanted:
            raise PlanBindingError(
                f"Terraform plan {variable} does not match {setting} in the setup file"
            )
    if obo_enabled:
        api_scope = settings.get("NEXT_PUBLIC_ENTRA_API_SCOPE", "")
        audience = settings.get("AIOPS_ENTRA_API_AUDIENCE", "")
        scope_name = _scope_name(audience, api_scope)
        if (
            not audience
            or not re.fullmatch(r"[\x21\x23-\x5B\x5D-\x7E]{1,120}", scope_name)
            or scope_name.startswith(".")
        ):
            raise PlanBindingError(
                "NEXT_PUBLIC_ENTRA_API_SCOPE must identify a delegated scope "
                "for the configured API audience"
            )
        primary_application = audience.strip().casefold().removeprefix("api://")
        dedicated_audience = settings.get("AIOPS_DATA_AGENT_OBO_AUDIENCE", "")
        dedicated_scope = settings.get("NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE", "")
        dedicated_requested = bool(dedicated_audience or dedicated_scope)
        api_application = primary_application
        if dedicated_requested:
            dedicated_application = dedicated_audience.removeprefix("api://")
            web_application = settings.get("NEXT_PUBLIC_ENTRA_CLIENT_ID", "").strip().casefold()
            dedicated_scope_name = _scope_name(dedicated_audience, dedicated_scope)
            if (
                dedicated_audience not in {
                    dedicated_application, f"api://{dedicated_application}"
                }
                or not _canonical_uuid(dedicated_application)
                or not _canonical_uuid(primary_application)
                or not _canonical_uuid(web_application)
                or dedicated_application in {primary_application, web_application}
                or not re.fullmatch(
                    r"[\x21\x23-\x5B\x5D-\x7E]{1,120}", dedicated_scope_name
                )
                or dedicated_scope_name.startswith(".")
            ):
                raise PlanBindingError(
                    "Dedicated Data Agent OBO audience, scope, and web client "
                    "must be separate and valid"
                )
            api_application = dedicated_application
        deployer_application = settings.get("AZURE_CLIENT_ID", "").strip().casefold()
        if (
            not api_application
            or not deployer_application
            or api_application == deployer_application
        ):
            raise PlanBindingError(
                "The Data Agent OBO API application must be distinct from "
                "the deployment service principal"
            )
    expected.update(fabric_settings)
    optional = {
        "deployer_object_id": "AIOPS_DEPLOYER_OBJECT_ID",
        "apim_publisher_email": "AIOPS_APIM_PUBLISHER_EMAIL",
        "apim_name": "AIOPS_APIM_NAME",
        "foundry_model_capacity": "AIOPS_FOUNDRY_MODEL_CAPACITY",
        "agent_orchestration_mode": "AIOPS_AGENT_ORCHESTRATION_MODE",
        "nvd_api_key": "NVD_API_KEY",
    }
    expected.update(
        (variable, setting)
        for variable, setting in optional.items()
        if settings.get(setting)
    )
    for variable, setting in expected.items():
        value = variables.get(variable)
        actual = value.get("value") if isinstance(value, dict) else None
        wanted = settings.get(setting, "")
        if (
            not wanted
            and variable != "entra_api_user_scope"
            and (variable not in fabric_settings or fabric_enabled)
        ):
            raise PlanBindingError(f"{setting} is required in the setup file")
        if variable == "entra_api_user_scope" and not wanted and not obo_enabled:
            matches = variable not in variables or (
                isinstance(value, dict) and actual == ""
            )
        elif variable == "entra_grants_json":
            try:
                matches = json.loads(actual) == json.loads(wanted)
            except (TypeError, ValueError):
                matches = False
        elif variable == "foundry_model_capacity":
            try:
                matches = Decimal(str(actual)) == Decimal(wanted)
            except InvalidOperation:
                matches = False
        elif variable in {
            "subscription_id",
            "tenant_id",
            "client_id",
            "entra_web_client_id",
            "deployer_object_id",
            *fabric_settings,
        }:
            matches = isinstance(actual, str) and actual.casefold() == wanted.casefold()
        else:
            matches = actual == wanted
        if not matches:
            raise PlanBindingError(
                f"Terraform plan {variable} does not match {setting} in the setup file"
            )


def main() -> int:
    """Read plan JSON from stdin and emit only a sanitized failure."""
    try:
        plan = json.load(sys.stdin)
        if not isinstance(plan, dict):
            raise PlanBindingError("Terraform plan must be a JSON object")
        validate_plan_settings(plan, os.environ)
    except (PlanBindingError, json.JSONDecodeError) as exc:
        print(f"deploy: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
