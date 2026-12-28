from __future__ import annotations

import json

import pytest
from test_deployment_scripts import (
    SETTINGS,
    SYNTHETIC_SAVED_PLAN,
    _dedicated_obo_setup,
    _saved_obo_plan,
    offline_scripts,  # noqa: F401
)

from infra.scripts.deployment_plan_guard import PlanBindingError, validate_plan_settings


def test_saved_plan_allows_an_explicit_dedicated_delegation_check():
    settings = _dedicated_obo_setup(
        AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK="true",
        AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="true",
    )
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_delegation_check"] = {"value": True}
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": True}
    validate_plan_settings(plan, settings)


@pytest.mark.parametrize("value", [True, False, "true", "false"])
def test_saved_plan_accepts_terraform_cli_obo_identity_boolean(value):
    settings = _dedicated_obo_setup()
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity"] = {"value": value}
    validate_plan_settings(plan, settings)


@pytest.mark.parametrize("value", [None, "TRUE", "False", "1", 1, [], {}])
def test_saved_plan_rejects_an_invalid_obo_identity_flag(value):
    settings = _dedicated_obo_setup()
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity"] = {"value": value}
    with pytest.raises(PlanBindingError, match="invalid enable_fabric_data_agent_obo_identity"):
        validate_plan_settings(plan, settings)


def test_saved_plan_cli_identity_flag_still_checks_the_application_binding():
    settings = _dedicated_obo_setup()
    settings["AIOPS_DATA_AGENT_OBO_AUDIENCE"] = settings["AIOPS_ENTRA_API_AUDIENCE"]
    settings["NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE"] = settings["NEXT_PUBLIC_ENTRA_API_SCOPE"]
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity"] = {"value": "true"}
    with pytest.raises(PlanBindingError, match="must be separate and valid"):
        validate_plan_settings(plan, settings)


@pytest.mark.parametrize("value", [None, "true", 1, [], {}])
def test_saved_plan_rejects_an_invalid_delegation_check_flag(value):
    settings = _dedicated_obo_setup()
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_delegation_check"] = {"value": value}
    with pytest.raises(PlanBindingError, match="invalid enable_fabric_data_agent_delegation_check"):
        validate_plan_settings(plan, settings)


@pytest.mark.parametrize("missing", ["identity", "audience", "scope"])
@pytest.mark.parametrize("disabled_identity", [False, "false"])
def test_saved_plan_rejects_a_check_without_dedicated_obo(missing, disabled_identity):
    settings = _dedicated_obo_setup(
        AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK="true",
        AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="true",
    )
    if missing == "audience":
        settings["AIOPS_DATA_AGENT_OBO_AUDIENCE"] = ""
    elif missing == "scope":
        settings["NEXT_PUBLIC_DATA_AGENT_OBO_SCOPE"] = ""
    plan = _saved_obo_plan(settings)
    if missing == "identity":
        plan["variables"]["enable_fabric_data_agent_obo_identity"] = {"value": disabled_identity}
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": True}
    plan["variables"]["enable_fabric_data_agent_delegation_check"] = {"value": True}
    with pytest.raises(PlanBindingError, match="requires dedicated OBO bindings"):
        validate_plan_settings(plan, settings)


def test_legacy_plan_without_a_check_flag_remains_compatible():
    plan = _saved_obo_plan(SETTINGS)
    plan["variables"]["enable_fabric_data_agent_obo_identity"] = {"value": False}
    del plan["variables"]["entra_data_agent_obo_audience"]
    del plan["variables"]["entra_data_agent_obo_user_scope"]
    validate_plan_settings(plan, SETTINGS)


@pytest.mark.parametrize(("value", "setting"), [
    (True, "true"), ("true", "true"), (False, ""), ("false", "false"),
])
def test_saved_plan_attachment_flag_matches_explicit_setup(value, setting):
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY=setting)
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": value}
    validate_plan_settings(plan, settings)


@pytest.mark.parametrize("value", [None, "TRUE", "False", "1", 1, [], {}])
def test_saved_plan_rejects_an_invalid_attachment_flag(value):
    settings = _dedicated_obo_setup()
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": value}
    with pytest.raises(PlanBindingError, match="invalid enable_fabric_data_agent_obo_identity_attachment"):
        validate_plan_settings(plan, settings)


@pytest.mark.parametrize(("setting", "value"), [("", True), ("false", True), ("true", False)])
def test_saved_plan_rejects_an_attachment_not_approved_in_setup(setting, value):
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY=setting)
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": value}
    with pytest.raises(PlanBindingError, match="does not match the setup file"):
        validate_plan_settings(plan, settings)


def test_saved_plan_rejects_attachment_without_provisioning():
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="true")
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity"] = {"value": False}
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": True}
    with pytest.raises(PlanBindingError, match="requires the OBO identity to be provisioned"):
        validate_plan_settings(plan, settings)


def test_saved_plan_rejects_diagnostic_without_attachment():
    settings = _dedicated_obo_setup(AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK="true")
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_delegation_check"] = {"value": True}
    with pytest.raises(PlanBindingError, match="requires dedicated OBO bindings"):
        validate_plan_settings(plan, settings)


def test_old_saved_plan_cannot_silently_attach_a_provisioned_identity():
    settings = _dedicated_obo_setup()
    plan = _saved_obo_plan(settings)
    del plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"]
    with pytest.raises(PlanBindingError, match="predates the identity attachment gate"):
        validate_plan_settings(plan, settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity"] = {"value": False}
    validate_plan_settings(plan, settings)


@pytest.mark.parametrize(
    ("setup_value", "ambient_value", "expected"),
    [("", "true", False), ("false", "true", False), ("true", "false", True)],
)
def test_deploy_uses_only_the_setup_file_for_identity_attachment(
    request, setup_value, ambient_value, expected
):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY=setup_value)
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    result, events = run(
        "deploy.sh",
        "plan",
        extra_env={"TF_VAR_enable_fabric_data_agent_obo_identity_attachment": ambient_value},
    )
    assert result.returncode == 0, result.stderr
    variables = next(event["setup_variables"] for event in events if event["args"][0] == "plan")
    assert variables["enable_fabric_data_agent_obo_identity_attachment"] is expected


def test_deploy_rejects_an_invalid_setup_attachment_flag(request):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup(AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="TRUE")
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    result, events = run("deploy.sh", "plan")
    assert result.returncode != 0
    assert "AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY must be true or false" in result.stderr
    assert not any(event["tool"] == "terraform" for event in events)


def test_saved_plan_cannot_attach_identity_without_setup_approval(request):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup()
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": True}
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh",
        "apply",
        str(plan_file),
        extra_env={
            "TEST_PLAN_JSON": json.dumps(plan),
            "AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY": "true",
        },
    )
    assert result.returncode != 0
    assert "does not match the setup file" in result.stderr
    assert not any(event["args"][0] == "apply" for event in events)


@pytest.mark.parametrize("diagnostic_enabled", [False, True])
def test_saved_plan_attachment_uses_the_selected_setup(request, diagnostic_enabled):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup(
        AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY="true",
        AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK=str(diagnostic_enabled).lower(),
    )
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"] = {"value": True}
    plan["variables"]["enable_fabric_data_agent_delegation_check"] = {
        "value": diagnostic_enabled
    }
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh",
        "apply",
        str(plan_file),
        extra_env={
            "TEST_PLAN_JSON": json.dumps(plan),
            "AIOPS_ATTACH_DATA_AGENT_OBO_IDENTITY": "false",
        },
    )
    assert result.returncode == 0, result.stderr
    assert any(event["tool"] == "terraform" and event["args"][0] == "apply" for event in events)


def test_deploy_rejects_an_old_saved_plan_that_could_attach_identity(request):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup()
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan = _saved_obo_plan(settings)
    del plan["variables"]["enable_fabric_data_agent_obo_identity_attachment"]
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh",
        "apply",
        str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert result.returncode != 0
    assert "predates the identity attachment gate" in result.stderr
    assert not any(event["args"][0] == "apply" for event in events)


@pytest.mark.parametrize(
    ("setup", "plan_value"),
    [("", True), ("false", True), ("true", False), ("TRUE", True)],
)
def test_saved_plan_rejects_a_check_flag_that_differs_from_setup(setup, plan_value):
    settings = _dedicated_obo_setup(AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK=setup)
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_delegation_check"] = {"value": plan_value}
    with pytest.raises(PlanBindingError, match="AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK|does not match"):
        validate_plan_settings(plan, settings)


@pytest.mark.parametrize(
    ("setup_value", "ambient_value", "expected"),
    [("", "true", False), ("false", "true", False), ("true", "false", True)],
)
def test_deploy_uses_only_the_setup_file_for_the_diagnostic_flag(
    request, setup_value, ambient_value, expected
):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup(AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK=setup_value)
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    result, events = run(
        "deploy.sh",
        "plan",
        extra_env={"TF_VAR_enable_fabric_data_agent_delegation_check": ambient_value},
    )
    assert result.returncode == 0, result.stderr
    variables = next(event["setup_variables"] for event in events if event["args"][0] == "plan")
    assert variables["enable_fabric_data_agent_delegation_check"] is expected


def test_deploy_rejects_an_invalid_setup_diagnostic_flag(request):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup(AIOPS_ENABLE_DATA_AGENT_DELEGATION_CHECK="TRUE")
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    result, events = run("deploy.sh", "plan")
    assert result.returncode != 0
    assert "must be true or false" in result.stderr
    assert not any(event["tool"] == "terraform" for event in events)


def test_saved_plan_cannot_enable_a_check_absent_from_setup(request):
    run, _, path = request.getfixturevalue("offline_scripts")
    settings = _dedicated_obo_setup()
    (path / "setup.env").write_text(
        "\n".join(f"{key}='{value}'" for key, value in settings.items()) + "\n"
    )
    plan = _saved_obo_plan(settings)
    plan["variables"]["enable_fabric_data_agent_delegation_check"] = {"value": True}
    plan_file = path / "saved.tfplan"
    plan_file.write_bytes(SYNTHETIC_SAVED_PLAN)
    result, events = run(
        "deploy.sh",
        "apply",
        str(plan_file),
        extra_env={"TEST_PLAN_JSON": json.dumps(plan)},
    )
    assert result.returncode != 0
    assert "does not match the setup file" in result.stderr
    assert not any(event["args"][0] == "apply" for event in events)
