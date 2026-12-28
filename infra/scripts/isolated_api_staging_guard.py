"""Offline validation primitives for a future isolated API staging procedure.

These checks do not authorize or execute a plan, bind the Terraform template
to an ARM template, or prove that platform state remains unchanged.
"""

from __future__ import annotations

import copy
import re
from typing import Any

_API_ADDRESS = "azurerm_container_app.api"
_AZURERM = "registry.terraform.io/hashicorp/azurerm"


class StagingGuardError(ValueError):
    """The supplied plan or platform observation is not safe to admit."""


def _require(condition: bool) -> None:
    if not condition:
        raise StagingGuardError("isolated API staging evidence is invalid or incomplete")


def _one(value: Any) -> dict[str, Any]:
    _require(isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict))
    return value[0]


def _unknown(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_unknown(item) for item in value.values())
    if isinstance(value, list):
        return any(_unknown(item) for item in value)
    return value is not False


def _env(container: dict[str, Any]) -> dict[str, dict[str, Any]]:
    entries = container.get("env")
    _require(isinstance(entries, list))
    result: dict[str, dict[str, Any]] = {}
    for entry in entries:
        _require(isinstance(entry, dict))
        name = entry.get("name")
        _require(isinstance(name, str) and bool(name) and name not in result)
        result[name] = entry
    return result


def _inputs(
    resource_id: str, image: str, revision_suffix: str, mode: str, percentage: str
) -> str:
    _require(
        isinstance(resource_id, str)
        and re.fullmatch(
            r"/subscriptions/[a-z0-9-]+/resourceGroups/[a-z0-9._()-]+/"
            r"providers/Microsoft\.App/containerApps/[a-z0-9][a-z0-9-]*",
            resource_id,
            re.IGNORECASE,
        )
        is not None
        and isinstance(image, str)
        and re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", image) is not None
        and isinstance(revision_suffix, str)
        and re.fullmatch(r"[a-z][a-z0-9-]{0,62}[a-z0-9]", revision_suffix) is not None
        and "--" not in revision_suffix
        and mode == "compatibility"
        and percentage == "0"
    )
    return resource_id.rsplit("/", 1)[1] + "--" + revision_suffix


def _serving_suffix(resource_id: str, serving_revision: str) -> str:
    prefix = resource_id.rsplit("/", 1)[1] + "--"
    _require(isinstance(serving_revision, str) and serving_revision.startswith(prefix))
    suffix = serving_revision[len(prefix) :]
    _require(re.fullmatch(r"[a-z0-9][a-z0-9-]*", suffix) is not None)
    return suffix


def _require_serving_values(values: dict[str, Any], resource_id: str, serving_suffix: str) -> None:
    _require(values.get("id") == resource_id and values.get("revision_mode") == "Multiple")
    _require(_one(values.get("template")).get("revision_suffix") == serving_suffix)
    route = _one(_one(values.get("ingress")).get("traffic_weight"))
    _require(
        route.get("revision_suffix") == serving_suffix
        and route.get("latest_revision") is False
        and type(route.get("percentage")) is int
        and route["percentage"] == 100
        and not route.get("label")
    )


def validate_unstaged_state(
    state: dict[str, Any], *, resource_id: str, serving_revision: str
) -> None:
    """Require the stored API template and ingress to identify the serving revision."""
    suffix = _serving_suffix(resource_id, serving_revision)
    _require(
        isinstance(state, dict)
        and isinstance(state.get("format_version"), str)
        and re.fullmatch(r"1\.\d+", state["format_version"]) is not None
    )
    _require(isinstance(state.get("values"), dict))
    root = state["values"].get("root_module", {})
    _require(isinstance(root, dict))
    resources = root.get("resources", [])
    _require(isinstance(resources, list) and all(isinstance(item, dict) for item in resources))
    resource = _one([item for item in resources if item.get("address") == _API_ADDRESS])
    _require(
        resource.get("mode") == "managed"
        and resource.get("type") == "azurerm_container_app"
        and resource.get("provider_name") == _AZURERM
        and isinstance(resource.get("values"), dict)
    )
    _require_serving_values(resource["values"], resource_id, suffix)


def validate_staging_plan(
    plan: dict[str, Any],
    *,
    resource_id: str,
    image: str,
    revision_suffix: str,
    serving_revision: str,
    mode: str,
    percentage: str,
) -> None:
    """Validate a narrowly scoped saved-plan JSON representation.

    Only the image, revision suffix and rollout environment fields may differ
    in the target resource. Plan provenance and the relationship between the
    Terraform plan and ARM template need separate verification.
    """
    candidate_revision = _inputs(resource_id, image, revision_suffix, mode, percentage)
    serving_suffix = _serving_suffix(resource_id, serving_revision)
    _require(serving_revision != candidate_revision)
    _require(
        isinstance(plan, dict)
        and isinstance(plan.get("format_version"), str)
        and re.fullmatch(r"1\.\d+", plan["format_version"]) is not None
        and plan.get("applyable") is True
        and plan.get("complete") is True
        and plan.get("errored") is False
        and plan.get("resource_drift", []) == []
        and plan.get("deferred_changes", []) == []
        and plan.get("action_invocations", []) == []
    )
    variables = plan.get("variables")
    _require(isinstance(variables, dict))
    candidate_input = variables.get("api_candidate_revision_suffix")
    _require(isinstance(candidate_input, dict) and candidate_input.get("value") == revision_suffix)
    isolated_input = variables.get("api_isolated_staging")
    _require(
        isinstance(isolated_input, dict)
        and (isolated_input.get("value") is True or isolated_input.get("value") == "true")
    )
    outputs = plan.get("output_changes", {})
    _require(isinstance(outputs, dict))
    for change in outputs.values():
        _require(isinstance(change, dict) and change.get("actions") == ["no-op"])
    rows = plan.get("resource_changes")
    _require(isinstance(rows, list))
    target: dict[str, Any] | None = None
    seen: set[str] = set()
    for row in rows:
        _require(isinstance(row, dict))
        address = row.get("address")
        _require(
            isinstance(address, str)
            and address not in seen
            and not ({"deposed", "previous_address"} & row.keys())
        )
        seen.add(address)
        change = row.get("change")
        _require(isinstance(change, dict) and "importing" not in change)
        if address == _API_ADDRESS:
            target = change
            _require(
                row.get("mode") == "managed"
                and row.get("type") == "azurerm_container_app"
                and row.get("provider_name") == _AZURERM
            )
            _require(change.get("actions") == ["update"])
        else:
            _require(change.get("actions") == ["no-op"])
    _require(target is not None)
    assert target is not None
    unknown = target.get("after_unknown")
    _require(isinstance(unknown, dict) and not _unknown(unknown))
    before = copy.deepcopy(target.get("before"))
    after = copy.deepcopy(target.get("after"))
    _require(isinstance(before, dict) and isinstance(after, dict))
    _require_serving_values(before, resource_id, serving_suffix)
    old_template = _one(before.get("template"))
    new_template = _one(after.get("template"))
    old_container = _one(old_template.get("container"))
    new_container = _one(new_template.get("container"))
    _require(new_container.get("image") == image and new_template.get("revision_suffix") == revision_suffix)
    old_container.pop("image", None)
    new_container.pop("image")
    old_template.pop("revision_suffix", None)
    new_template.pop("revision_suffix")
    old_env = _env(old_container)
    new_env = _env(new_container)
    expected = {
        "AIOPS_COPILOT_ROLLOUT_MODE": mode,
        "AIOPS_COPILOT_CANARY_PERCENTAGE": percentage,
        "AIOPS_API_IMAGE_DIGEST": image.rsplit("@", 1)[1],
    }
    for name, value in expected.items():
        entry = new_env.pop(name, None)
        _require(isinstance(entry, dict) and entry.get("value") == value)
        _require(entry.get("secret_name") in (None, ""))
        _require(not (entry.keys() - {"name", "value", "secret_name"}))
        old_env.pop(name, None)
    _require(old_env == new_env)
    old_container.pop("env")
    new_container.pop("env")
    _require(before == after)


def validate_platform_observation(
    app: dict[str, Any],
    revisions: list[dict[str, Any]],
    *,
    resource_id: str,
    serving_revision: str,
    candidate_revision: str,
    candidate_image: str,
    revision_suffix: str,
    candidate_mode: str,
    candidate_percentage: str,
    candidate_expected: bool,
    revisions_complete: bool,
    expected_candidate_template: dict[str, Any],
) -> None:
    """Check one observation, not its provenance or its binding to a plan.

    The caller must establish complete pagination and derive the expected ARM
    template from the reviewed plan; passing a boolean or template is not proof.
    """
    expected_revision = _inputs(
        resource_id, candidate_image, revision_suffix, candidate_mode, candidate_percentage
    )
    _require(isinstance(app, dict) and app.get("id") == resource_id)
    prefix = resource_id.rsplit("/", 1)[1] + "--"
    _require(
        isinstance(serving_revision, str)
        and serving_revision.startswith(prefix)
        and len(serving_revision) > len(prefix)
        and candidate_revision == expected_revision
        and serving_revision != candidate_revision
        and isinstance(candidate_expected, bool)
        and revisions_complete is True
        and isinstance(expected_candidate_template, dict)
    )
    properties = app.get("properties")
    _require(isinstance(properties, dict))
    config = properties.get("configuration")
    _require(isinstance(config, dict) and config.get("activeRevisionsMode") == "Multiple")
    ingress = config.get("ingress")
    _require(isinstance(ingress, dict))
    route = _one(ingress.get("traffic"))
    _require(
        route.get("revisionName") == serving_revision
        and route.get("latestRevision") is False
        and type(route.get("weight")) is int
        and route["weight"] == 100
        and not route.get("label")
    )
    _require(isinstance(revisions, list))
    by_name: dict[str, dict[str, Any]] = {}
    for revision in revisions:
        _require(isinstance(revision, dict))
        name = revision.get("name")
        _require(isinstance(name, str) and bool(name) and name not in by_name)
        by_name[name] = revision
    serving = by_name.get(serving_revision, {}).get("properties")
    _require(
        isinstance(serving, dict)
        and serving.get("active") is True
        and serving.get("healthState") == "Healthy"
        and serving.get("provisioningState") == "Provisioned"
        and serving.get("runningState") == "Running"
        and type(serving.get("trafficWeight")) is int
        and serving["trafficWeight"] == 100
    )
    candidate = by_name.get(candidate_revision)
    if not candidate_expected:
        _require(candidate is None)
        return
    _require(isinstance(candidate, dict))
    observed = candidate.get("properties")
    _require(
        isinstance(observed, dict)
        and observed.get("active") is True
        and observed.get("healthState") == "Healthy"
        and observed.get("provisioningState") == "Provisioned"
        and observed.get("runningState") == "Running"
        and type(observed.get("trafficWeight")) is int
        and observed["trafficWeight"] == 0
    )
    template = observed.get("template")
    _require(isinstance(template, dict) and template == expected_candidate_template)
    container = _one(template.get("containers"))
    _require(container.get("image") == candidate_image)
    env = _env(container)
    for name, value in {
        "AIOPS_COPILOT_ROLLOUT_MODE": candidate_mode,
        "AIOPS_COPILOT_CANARY_PERCENTAGE": candidate_percentage,
        "AIOPS_API_IMAGE_DIGEST": candidate_image.rsplit("@", 1)[-1],
    }.items():
        _require(name in env and env[name].get("value") == value)
