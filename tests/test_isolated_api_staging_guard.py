"""Offline tests for isolated API staging evidence checks."""

from __future__ import annotations

from copy import deepcopy

import pytest

from infra.scripts.isolated_api_staging_guard import (
    StagingGuardError,
    validate_platform_observation,
    validate_staging_plan,
    validate_unstaged_state,
)

RESOURCE_ID = "/subscriptions/example/resourceGroups/example/providers/Microsoft.App/containerApps/example-api"
SERVING = "example-api--serving"
SUFFIX = "candidate-123"
CANDIDATE = f"example-api--{SUFFIX}"
IMAGE = "registry.example/aiops-api@sha256:" + "a" * 64


def _environment(mode: str = "compatibility", percentage: str = "0") -> list[dict]:
    return [
        {"name": "UNCHANGED", "value": "value"},
        {"name": "AIOPS_COPILOT_ROLLOUT_MODE", "value": mode},
        {"name": "AIOPS_COPILOT_CANARY_PERCENTAGE", "value": percentage},
        {"name": "AIOPS_API_IMAGE_DIGEST", "value": IMAGE.split("@")[1]},
    ]


def _plan() -> dict:
    before = {
        "id": RESOURCE_ID,
        "revision_mode": "Multiple",
        "identity": [{"type": "UserAssigned"}],
        "ingress": [
            {"traffic_weight": [
                {"revision_suffix": "serving", "latest_revision": False, "percentage": 100}
            ]}
        ],
        "template": [{
            "revision_suffix": None,
            "container": [{"name": "api", "image": "registry.example/old:tag", "env": _environment()}],
        }],
    }
    after = deepcopy(before)
    after["template"][0]["revision_suffix"] = SUFFIX
    after["template"][0]["container"][0]["image"] = IMAGE
    return {
        "format_version": "1.2",
        "applyable": True,
        "complete": True,
        "errored": False,
        "resource_changes": [{
            "address": "azurerm_container_app.api",
            "mode": "managed",
            "type": "azurerm_container_app",
            "change": {
                "actions": ["update"], "before": before, "after": after, "after_unknown": {}
            },
        }],
    }


def _check_plan(plan: dict) -> None:
    validate_staging_plan(
        plan,
        resource_id=RESOURCE_ID,
        image=IMAGE,
        revision_suffix=SUFFIX,
        serving_revision=SERVING,
        mode="compatibility",
        percentage="0",
    )


def _state_with_suffix(suffix) -> dict:
    return {
        "format_version": "1.0",
        "values": {"root_module": {"resources": [{
            "address": "azurerm_container_app.api",
            "mode": "managed",
            "type": "azurerm_container_app",
            "values": {"template": [{"revision_suffix": suffix}]},
        }]}},
    }


@pytest.mark.parametrize("suffix", [None, ""])
def test_unstaged_state_allows_no_candidate_suffix(suffix) -> None:
    validate_unstaged_state(_state_with_suffix(suffix))


def test_unstaged_state_allows_empty_terraform_state() -> None:
    validate_unstaged_state({"format_version": "1.0"})


@pytest.mark.parametrize("state", [
    _state_with_suffix(SUFFIX),
    {"format_version": "1.0", "values": {"root_module": {"resources": [
        {"address": "azurerm_container_app.api", "mode": "managed",
         "type": "azurerm_container_app", "values": {"template": [{}]}},
    ]}}},
    {"format_version": "1.0", "values": None},
])
def test_unstaged_state_refuses_staged_or_incomplete_state(state: dict) -> None:
    with pytest.raises(StagingGuardError):
        validate_unstaged_state(state)


def _observations() -> tuple[dict, list[dict]]:
    app = {
        "id": RESOURCE_ID,
        "properties": {"configuration": {
            "activeRevisionsMode": "Multiple",
            "ingress": {"traffic": [
                {"revisionName": SERVING, "latestRevision": False, "weight": 100}
            ]},
        }},
    }
    revisions = [
        {"name": SERVING, "properties": {
            "active": True, "healthState": "Healthy", "trafficWeight": 100,
            "provisioningState": "Provisioned", "runningState": "Running",
        }},
        {"name": CANDIDATE, "properties": {
            "active": True, "healthState": "Healthy", "trafficWeight": 0,
            "provisioningState": "Provisioned", "runningState": "Running",
            "template": {"containers": [{"image": IMAGE, "env": _environment()}]},
        }},
    ]
    return app, revisions


def _check_observation(app: dict, revisions: list[dict], *, expected: bool = True) -> None:
    validate_platform_observation(
        app,
        revisions,
        resource_id=RESOURCE_ID,
        serving_revision=SERVING,
        candidate_revision=CANDIDATE,
        candidate_image=IMAGE,
        revision_suffix=SUFFIX,
        candidate_mode="compatibility",
        candidate_percentage="0",
        candidate_expected=expected,
        revisions_complete=True,
        expected_candidate_template={"containers": [{"image": IMAGE, "env": _environment()}]},
    )


def test_safe_plan_requires_only_the_expected_template_change() -> None:
    _check_plan(_plan())


@pytest.mark.parametrize(
    "change",
    ["traffic", "wrong-pin", "identity", "wrong-image", "wrong-mode", "other-env",
     "template", "secret-ref", "unknown", "drift",
     "extra-resource", "duplicate", "moved", "imported", "replace", "missing-target",
     "wrong-suffix", "output-change", "malformed-outputs"],
)
def test_plan_rejects_unapproved_or_ambiguous_changes(change: str) -> None:
    plan = _plan()
    row = plan["resource_changes"][0]
    after = row["change"]["after"]
    container = after["template"][0]["container"][0]
    if change == "traffic":
        after["ingress"][0]["traffic_weight"][0]["latest_revision"] = True
    elif change == "wrong-pin":
        row["change"]["before"]["ingress"][0]["traffic_weight"][0]["revision_suffix"] = "other"
        after["ingress"][0]["traffic_weight"][0]["revision_suffix"] = "other"
    elif change == "identity":
        after["identity"][0]["type"] = "SystemAssigned"
    elif change == "wrong-image":
        container["image"] = "registry.example/aiops-api:latest"
    elif change == "wrong-mode":
        container["env"][1]["value"] = "default"
    elif change == "other-env":
        container["env"][0]["value"] = "changed"
    elif change == "template":
        after["template"][0]["min_replicas"] = 20
    elif change == "secret-ref":
        container["env"][1]["secret_name"] = "unexpected"
    elif change == "unknown":
        row["change"]["after_unknown"] = {"ingress": True}
    elif change == "drift":
        plan["resource_drift"] = [{"address": "azurerm_container_app.api"}]
    elif change == "extra-resource":
        plan["resource_changes"].append(
            {"address": "other.resource", "change": {"actions": ["update"]}}
        )
    elif change == "duplicate":
        plan["resource_changes"].append(deepcopy(row))
    elif change == "moved":
        row["previous_address"] = "azurerm_container_app.old"
    elif change == "imported":
        row["change"]["importing"] = {"id": RESOURCE_ID}
    elif change == "replace":
        row["change"]["actions"] = ["delete", "create"]
    elif change == "missing-target":
        plan["resource_changes"] = []
    elif change == "output-change":
        plan["output_changes"] = {"unapproved": {"actions": ["update"]}}
    elif change == "malformed-outputs":
        plan["output_changes"] = []
    else:
        after["template"][0]["revision_suffix"] = "unexpected"
    with pytest.raises(StagingGuardError):
        _check_plan(plan)


def test_platform_observation_checks_both_serving_and_candidate() -> None:
    app, revisions = _observations()
    _check_observation(app, revisions[:1], expected=False)
    _check_observation(app, revisions)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("mode", "canary"),
        ("percentage", "1"),
        ("resource_id", "not-an-arm-id"),
        ("image", "registry.example/aiops-api:latest"),
        ("serving_revision", CANDIDATE),
    ],
)
def test_plan_rejects_invalid_or_unbound_inputs(field: str, value: str) -> None:
    inputs = {
        "resource_id": RESOURCE_ID,
        "image": IMAGE,
        "revision_suffix": SUFFIX,
        "serving_revision": SERVING,
        "mode": "compatibility",
        "percentage": "0",
    }
    inputs[field] = value
    with pytest.raises(StagingGuardError):
        validate_staging_plan(_plan(), **inputs)


@pytest.mark.parametrize(
    "change",
    ["candidate-exists", "missing", "duplicate", "wrong-traffic", "latest",
     "candidate-traffic", "unhealthy-serving", "wrong-image", "wrong-mode",
     "template-mismatch", "failed-provisioning"],
)
def test_platform_observation_rejects_unsafe_or_ambiguous_state(change: str) -> None:
    app, revisions = _observations()
    candidate = revisions[1]["properties"]
    expected = True
    if change == "candidate-exists":
        expected = False
    elif change == "missing":
        revisions.pop()
    elif change == "duplicate":
        revisions.append(deepcopy(revisions[1]))
    elif change == "wrong-traffic":
        app["properties"]["configuration"]["ingress"]["traffic"][0]["weight"] = 99
    elif change == "latest":
        app["properties"]["configuration"]["ingress"]["traffic"][0]["latestRevision"] = True
    elif change == "candidate-traffic":
        candidate["trafficWeight"] = 1
    elif change == "unhealthy-serving":
        revisions[0]["properties"]["healthState"] = "Degraded"
    elif change == "wrong-image":
        candidate["template"]["containers"][0]["image"] = "registry.example/old:tag"
    elif change == "wrong-mode":
        candidate["template"]["containers"][0]["env"][1]["value"] = "default"
    elif change == "template-mismatch":
        candidate["template"]["containers"][0]["env"][0]["value"] = "different"
    else:
        candidate["provisioningState"] = "Failed"
    with pytest.raises(StagingGuardError):
        _check_observation(app, revisions, expected=expected)


def test_incomplete_revision_list_cannot_prove_candidate_absence() -> None:
    app, revisions = _observations()
    with pytest.raises(StagingGuardError):
        validate_platform_observation(
            app,
            revisions[:1],
            resource_id=RESOURCE_ID,
            serving_revision=SERVING,
            candidate_revision=CANDIDATE,
            candidate_image=IMAGE,
            revision_suffix=SUFFIX,
            candidate_mode="compatibility",
            candidate_percentage="0",
            candidate_expected=False,
            revisions_complete=False,
            expected_candidate_template={"containers": [{"image": IMAGE, "env": _environment()}]},
        )


def test_observation_rejects_empty_serving_revision_suffix() -> None:
    app, revisions = _observations()
    empty_suffix = "example-api--"
    app["properties"]["configuration"]["ingress"]["traffic"][0]["revisionName"] = empty_suffix
    revisions[0]["name"] = empty_suffix
    with pytest.raises(StagingGuardError):
        validate_platform_observation(
            app,
            revisions,
            resource_id=RESOURCE_ID,
            serving_revision=empty_suffix,
            candidate_revision=CANDIDATE,
            candidate_image=IMAGE,
            revision_suffix=SUFFIX,
            candidate_mode="compatibility",
            candidate_percentage="0",
            candidate_expected=True,
            revisions_complete=True,
            expected_candidate_template={"containers": [{"image": IMAGE, "env": _environment()}]},
        )
