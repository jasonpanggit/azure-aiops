#!/usr/bin/env python3
"""Collect closed, hash-only evidence for the Plan 19 validation rollout."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.validate_ontology_deployment_plan import (
    MARKER_VALUE,
    PlanValidationError,
    _change_map,
    _resource_map,
    live_job_secret_refs,
    reviewed_container_app_target,
    reviewed_job_secret_refs,
    validate_deployment_evidence,
    validate_fixture_environment,
    validate_live_qualification,
    validate_saved_plan,
)

_FIXTURE_JOBS = {
    "ontology_fixture_prepare": ("ontology-fixture-prepare", "fixture-prepare"),
    "ontology_fixture_cleanup": ("ontology-fixture-cleanup", "fixture-cleanup"),
}
_JOB_RESOURCE_NAMES = {
    "coordinator": "ontology_discovery",
    "publisher": "ontology_publisher",
    "rbac_validator": "ontology_rbac_validation",
    **{name: name for name in _FIXTURE_JOBS},
}
_RUNTIME_IDENTITIES = {
    "api": ("azurerm_user_assigned_identity", "apps"),
    "coordinator": (
        "azurerm_user_assigned_identity",
        "ontology_coordinator",
    ),
    "publisher": (
        "azurerm_user_assigned_identity",
        "ontology_publisher",
    ),
    "curator": ("azurerm_cognitive_account_project", "ops"),
}
_JOB_READ = "Microsoft.App/jobs/read"
_JOB_START = "Microsoft.App/jobs/start/action"


def _run_json(command: list[str]) -> Any:
    output = subprocess.check_output(command, text=True)
    return json.loads(output)


def _hash(value: object) -> str:
    canonical = json.dumps(
        value, sort_keys=True, separators=(",", ":"), default=str
    ).encode()
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def _load(path: Path) -> Mapping[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise PlanValidationError(f"{path} must contain a JSON object")
    return payload


def _state_resources(path: Path) -> dict[tuple[str, str], Mapping[str, Any]]:
    state = _load(path)
    result: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in state.get("resources") or []:
        if not isinstance(row, Mapping) or row.get("module"):
            continue
        instances = row.get("instances")
        if not isinstance(instances, list) or len(instances) != 1:
            continue
        instance = instances[0]
        if not isinstance(instance, Mapping) or instance.get("index_key") not in (None, 0):
            continue
        attributes = instance.get("attributes")
        if isinstance(attributes, Mapping):
            key = (str(row["type"]), str(row["name"]))
            if key in result:
                raise PlanValidationError("Terraform state resource is ambiguous")
            result[key] = attributes
    return result


def _plan_state_resources(plan: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    result: dict[tuple[str, str], Mapping[str, Any]] = {}
    for address, row in _resource_map(plan).items():
        resource_type = row.get("type")
        name = row.get("name")
        values = row.get("values")
        if (
            not isinstance(resource_type, str)
            or not isinstance(name, str)
            or not isinstance(values, Mapping)
            or address not in {f"{resource_type}.{name}", f"{resource_type}.{name}[0]"}
        ):
            continue
        key = (resource_type, name)
        if key in result:
            raise PlanValidationError("reviewed Terraform resource is ambiguous")
        result[key] = values
    return result


def _state_value(
    resources: Mapping[tuple[str, str], Mapping[str, Any]],
    resource_type: str,
    name: str,
) -> Mapping[str, Any]:
    try:
        return resources[(resource_type, name)]
    except KeyError as exc:
        raise PlanValidationError(
            f"live Terraform state is missing {resource_type}.{name}"
        ) from exc


def _principal(
    resources: Mapping[tuple[str, str], Mapping[str, Any]],
    identity_class: str,
) -> str:
    resource_type, name = _RUNTIME_IDENTITIES[identity_class]
    values = _state_value(resources, resource_type, name)
    if identity_class == "curator":
        identity = values.get("identity")
        if not isinstance(identity, list) or len(identity) != 1:
            raise PlanValidationError("curator identity is unavailable")
        value = identity[0].get("principal_id")
    else:
        value = values.get("principal_id")
    if not isinstance(value, str) or not value:
        raise PlanValidationError(f"{identity_class} principal is unavailable")
    return value


def _job_projection(job: Mapping[str, Any]) -> dict[str, Any]:
    properties = job.get("properties") or {}
    configuration = properties.get("configuration") or {}
    template = properties.get("template") or {}
    identity = job.get("identity") or {}
    containers = template.get("containers") or []
    projected_containers = []
    for container in containers:
        environment = {
            str(row.get("name") or ""): str(row.get("value") or "")
            for row in container.get("env") or []
        }
        projected_containers.append(
            {
                "name": container.get("name"),
                "image": container.get("image"),
                "command": container.get("command") or [],
                "args": container.get("args") or [],
                "environment": dict(sorted(environment.items())),
                "cpu": (container.get("resources") or {}).get("cpu"),
                "memory": (container.get("resources") or {}).get("memory"),
            }
        )
    return {
        "name": job.get("name"),
        "identity_type": identity.get("type"),
        "identity_count": len(identity.get("userAssignedIdentities") or {}),
        "trigger_type": configuration.get("triggerType"),
        "replica_timeout": configuration.get("replicaTimeout"),
        "replica_retry_limit": configuration.get("replicaRetryLimit"),
        "manual_trigger": configuration.get("manualTriggerConfig"),
        "schedule_trigger": configuration.get("scheduleTriggerConfig"),
        "event_trigger": configuration.get("eventTriggerConfig"),
        "containers": projected_containers,
    }


def _terraform_job_projection(values: Mapping[str, Any]) -> dict[str, Any]:
    """Project reviewed Terraform values using the same fixed live contract."""

    template = values["template"][0]
    containers = []
    for container in template["container"]:
        containers.append({
            "name": container["name"],
            "image": container["image"],
            "command": container.get("command") or [],
            "args": container.get("args") or [],
            "environment": {
                row["name"]: row.get("value") or ""
                for row in container.get("env") or []
            },
            "cpu": container.get("cpu"),
            "memory": container.get("memory"),
        })
    identity = values["identity"][0]
    manual = values.get("manual_trigger_config") or []
    schedule = values.get("schedule_trigger_config") or []
    event = values.get("event_trigger_config") or []
    if event or (bool(manual) == bool(schedule)):
        raise PlanValidationError("qualification requires one fixed manual or scheduled trigger")
    trigger = (manual or schedule)[0]
    projected_trigger = {
        "parallelism": trigger["parallelism"],
        "replicaCompletionCount": trigger["replica_completion_count"],
    }
    if schedule:
        projected_trigger["cronExpression"] = trigger["cron_expression"]
    return {
        "name": values["name"],
        "identity_type": identity["type"],
        "identity_count": len(identity["identity_ids"]),
        "trigger_type": "Manual" if manual else "Schedule",
        "replica_timeout": values["replica_timeout_in_seconds"],
        "replica_retry_limit": values["replica_retry_limit"],
        "manual_trigger": projected_trigger if manual else None,
        "schedule_trigger": projected_trigger if schedule else None,
        "event_trigger": None,
        "containers": containers,
    }


def _read_jobs(
    resource_group: str,
    *,
    subscription_id: str,
    reviewed_resources: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    result = {}
    for key, terraform_name in _JOB_RESOURCE_NAMES.items():
        values = _state_value(
            reviewed_resources, "azurerm_container_app_job", terraform_name
        )
        name, resource_id = reviewed_container_app_target(
            values,
            subscription_id=subscription_id,
            resource_group=resource_group,
            resource_type="jobs",
        )
        job = _run_json(
            [
                "az",
                "containerapp",
                "job",
                "show",
                "--resource-group",
                resource_group,
                "--name",
                name,
                "--subscription",
                subscription_id,
                "--output",
                "json",
            ]
        )
        if (
            not isinstance(job, Mapping)
            or str(job.get("id") or "").casefold() != resource_id.casefold()
            or str(job.get("name") or "").casefold() != name.casefold()
        ):
            raise PlanValidationError("live Job differs from the reviewed target")
        assigned = set((job.get("identity") or {}).get("userAssignedIdentities") or {})
        try:
            expected = set(values["identity"][0]["identity_ids"])
        except (KeyError, IndexError, TypeError) as exc:
            raise PlanValidationError("reviewed Job identity is unavailable") from exc
        if {value.casefold() for value in assigned} != {
            value.casefold() for value in expected
        }:
            raise PlanValidationError("live Job identity differs from the reviewed plan")
        if live_job_secret_refs(job) != reviewed_job_secret_refs(values):
            raise PlanValidationError("live Job secret references differ from the reviewed plan")
        result[key] = _job_projection(job)
    return result


def _assert_fixture_templates(
    jobs: Mapping[str, Mapping[str, Any]],
    *,
    source_connection_home: str,
    tenant_id: str,
    subscription_id: str,
) -> None:
    for key, (name, argument) in _FIXTURE_JOBS.items():
        job = jobs[key]
        if (
            job["name"] != name
            or job["identity_type"] != "UserAssigned"
            or job["identity_count"] != 1
            or job["trigger_type"] != "Manual"
            or job["manual_trigger"]
            != {"parallelism": 1, "replicaCompletionCount": 1}
            or job["schedule_trigger"] not in (None, {})
            or job["event_trigger"] not in (None, {})
            or job["replica_retry_limit"] != 0
            or len(job["containers"]) != 1
        ):
            raise PlanValidationError(f"live {name} template changed")
        container = job["containers"][0]
        if (
            container["name"] != name
            or container["command"]
            != ["python", "-m", "ontology_discovery.runtime"]
            or container["args"] != [argument]
        ):
            raise PlanValidationError(f"live {name} command changed")
        environment = container["environment"]
        validate_fixture_environment(
            environment,
            source_connection_home=source_connection_home,
            tenant_id=tenant_id,
            subscription_id=subscription_id,
        )


def _role_assignments(
    principal_id: str, *, subscription_id: str
) -> list[Mapping[str, Any]]:
    return _run_json(
        [
            "az",
            "role",
            "assignment",
            "list",
            "--assignee-object-id",
            principal_id,
            "--all",
            "--include-inherited",
            "--subscription",
            subscription_id,
            "--output",
            "json",
        ]
    )


def _role_definitions(
    principal_id: str,
    *,
    subscription_id: str,
    assignments: list[Mapping[str, Any]] | None = None,
) -> list[Mapping[str, Any]]:
    if assignments is None:
        assignments = _role_assignments(
            principal_id, subscription_id=subscription_id
        )
    definitions = []
    for role_name in sorted(
        {
            str(row.get("roleDefinitionName") or "")
            for row in assignments
            if row.get("roleDefinitionName")
        }
    ):
        rows = _run_json(
            [
                "az",
                "role",
                "definition",
                "list",
                "--name",
                role_name,
                "--subscription",
                subscription_id,
                "--output",
                "json",
            ]
        )
        if len(rows) != 1:
            raise PlanValidationError("role definition resolution failed")
        definitions.append(rows[0])
    return definitions


def _assert_coordinator_roles(
    *,
    principal_id: str,
    definitions: list[Mapping[str, Any]],
    assignments: list[Mapping[str, Any]],
    reviewed_resources: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    secret_grants = [
        row.get("values") or {}
        for row in reviewed_resources.values()
        if row.get("type") == "azurerm_role_assignment"
        and row.get("name") == "ontology_coordinator_source_credential"
    ]
    expected_scopes: set[str] = set()
    if secret_grants:
        vaults = [
            row.get("values") or {}
            for row in reviewed_resources.values()
            if row.get("type") == "azurerm_key_vault" and row.get("name") == "main"
        ]
        if len(vaults) != 1 or not vaults[0].get("id"):
            raise PlanValidationError("reviewed source credential vault is unavailable")
        prefix = str(vaults[0]["id"]).casefold() + "/secrets/"
        for grant in secret_grants:
            scope = str(grant.get("scope") or "").casefold()
            secret_name = scope.removeprefix(prefix)
            if (
                not scope.startswith(prefix)
                or not 1 <= len(secret_name) <= 127
                or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in secret_name)
                or str(grant.get("principal_id") or "").casefold() != principal_id.casefold()
                or grant.get("role_definition_name") != "Key Vault Secrets User"
            ):
                raise PlanValidationError("reviewed source credential grant is not secret-scoped")
            expected_scopes.add(scope)
    expected_roles = {"AcrPull"} | (
        {"Key Vault Secrets User"} if expected_scopes else set()
    )
    invocation_roles = {
        "ontology_coordinator_foundry_consumer": (
            "Foundry Agent Consumer",
            "microsoft.cognitiveservices/accounts/aiservices/endpoints/interact/action",
        ),
        "ontology_coordinator_foundry_runtime": (
            "Foundry Project Runtime User",
            "microsoft.cognitiveservices/accounts/aiservices/responses/*",
        ),
    }
    invocation_grants = [
        row for row in reviewed_resources.values()
        if row.get("type") == "azurerm_role_assignment"
        and row.get("name") in invocation_roles
    ]
    if invocation_grants:
        projects = [
            row.get("values") or {}
            for row in reviewed_resources.values()
            if row.get("type") == "azurerm_cognitive_account_project"
            and row.get("name") == "ops"
        ]
        if (
            len(projects) != 1
            or not projects[0].get("id")
            or len(invocation_grants) != len(invocation_roles)
            or {row["name"] for row in invocation_grants} != set(invocation_roles)
        ):
            raise PlanValidationError("reviewed coordinator invocation grants are incomplete")
        project = str(projects[0]["id"]).casefold()
        for resource in invocation_grants:
            grant = resource.get("values") or {}
            role, data_action = invocation_roles[resource["name"]]
            if (
                str(grant.get("scope") or "").casefold() != project
                or str(grant.get("principal_id") or "").casefold() != principal_id.casefold()
                or grant.get("role_definition_name") != role
            ):
                raise PlanValidationError("reviewed coordinator invocation grant differs")
            actual = [
                row for row in assignments if row.get("roleDefinitionName") == role
            ]
            if not actual or any(
                str(row.get("scope") or "").casefold() != project
                or str(row.get("principalId") or "").casefold() != principal_id.casefold()
                for row in actual
            ):
                raise PlanValidationError("coordinator invocation grant is not project-scoped")
            matched = [row for row in definitions if row.get("roleName") == role]
            if len(matched) != 1:
                raise PlanValidationError("coordinator invocation role is unavailable")
            permissions = matched[0].get("permissions") or []
            if {
                str(action).casefold()
                for permission in permissions
                for action in permission.get("dataActions") or []
            } != {data_action} or any(
                permission.get("actions")
                or permission.get("notActions")
                or permission.get("notDataActions")
                for permission in permissions
            ):
                raise PlanValidationError("coordinator invocation role is not invocation-only")
            expected_roles.add(role)
    if (
        {row.get("roleName") for row in definitions} != expected_roles
        or {row.get("roleDefinitionName") for row in assignments} != expected_roles
    ):
        raise PlanValidationError("coordinator Azure role set widened")
    actual_scopes = {
        str(row.get("scope") or "").casefold()
        for row in assignments
        if row.get("roleDefinitionName") == "Key Vault Secrets User"
    }
    if actual_scopes != expected_scopes:
        raise PlanValidationError("coordinator source credential scopes differ from reviewed secrets")
    if any(
        str(row.get("principalId") or "").casefold() != principal_id.casefold()
        for row in assignments
        if row.get("roleDefinitionName") == "Key Vault Secrets User"
    ):
        raise PlanValidationError("coordinator source credential principal differs")
    for definition in definitions:
        if definition.get("roleName") != "Key Vault Secrets User":
            continue
        permissions = definition.get("permissions") or []
        data_actions = {
            str(action).casefold()
            for permission in permissions
            for action in permission.get("dataActions") or []
        }
        if data_actions != {
            "microsoft.keyvault/vaults/secrets/getsecret/action",
            "microsoft.keyvault/vaults/secrets/readmetadata/action",
        } or any(
            "*" in str(action) or not str(action).casefold().endswith("/read")
            for permission in permissions
            for action in permission.get("actions") or []
        ):
            raise PlanValidationError("coordinator source credential role is not read-only")
    return sorted(expected_scopes)


def _allows(definition: Mapping[str, Any], action: str) -> bool:
    target = action.casefold()
    for permission in definition.get("permissions") or []:
        denied = [
            str(pattern).casefold()
            for pattern in (
                permission.get("notActions") or []
            )
        ]
        if any(fnmatch.fnmatchcase(target, pattern) for pattern in denied):
            continue
        allowed = [
            str(pattern).casefold()
            for pattern in permission.get("actions") or []
        ]
        if any(fnmatch.fnmatchcase(target, pattern) for pattern in allowed):
            return True
    return False


def _role_projection(definitions: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [
            {
                "name": row.get("roleName"),
                "actions_hash": _hash(
                    [
                        {
                            "actions": sorted(permission.get("actions") or []),
                            "not_actions": sorted(
                                permission.get("notActions") or []
                            ),
                            "data_actions": sorted(
                                permission.get("dataActions") or []
                            ),
                            "not_data_actions": sorted(
                                permission.get("notDataActions") or []
                            ),
                        }
                        for permission in row.get("permissions") or []
                    ]
                ),
            }
            for row in definitions
        ],
        key=lambda row: str(row["name"]),
    )


def _app(
    resource_group: str,
    *,
    subscription_id: str,
    values: Mapping[str, Any],
) -> Mapping[str, Any]:
    name, resource_id = reviewed_container_app_target(
        values,
        subscription_id=subscription_id,
        resource_group=resource_group,
        resource_type="containerApps",
    )
    app = _run_json(
        [
            "az",
            "containerapp",
            "show",
            "--resource-group",
            resource_group,
            "--name",
            name,
            "--subscription",
            subscription_id,
            "--output",
            "json",
        ]
    )
    if (
        not isinstance(app, Mapping)
        or str(app.get("id") or "").casefold() != resource_id.casefold()
        or str(app.get("name") or "").casefold() != name.casefold()
    ):
        raise PlanValidationError("live app differs from the reviewed target")
    return app


def _app_projection(app: Mapping[str, Any]) -> dict[str, Any]:
    properties = app.get("properties") or {}
    containers = (properties.get("template") or {}).get("containers") or []
    if len(containers) != 1:
        raise PlanValidationError("live app must contain one container")
    container = containers[0]
    environment = {
        str(row.get("name") or ""): str(row.get("value") or "")
        for row in container.get("env") or []
        if row.get("value") is not None
    }
    return {
        "identity_type": (app.get("identity") or {}).get("type"),
        "identity_count": len(
            (app.get("identity") or {}).get("userAssignedIdentities") or {}
        ),
        "identity_ids": sorted(
            str(value).casefold()
            for value in (app.get("identity") or {}).get("userAssignedIdentities") or {}
        ),
        "image": container.get("image"),
        "environment": environment,
    }


def _assert_api_identity(api: Mapping[str, Any], expected_identity_id: str) -> None:
    if (
        not expected_identity_id
        or api["identity_type"] != "UserAssigned"
        or api["identity_ids"] != [expected_identity_id.casefold()]
        or api["environment"].get("AIOPS_ONTOLOGY_DISPATCH_HOME")
        or api["environment"].get("AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID")
    ):
        raise PlanValidationError("live API identity or publisher denial changed")


def _image_digest(image: object) -> str:
    text = str(image or "")
    marker = "@sha256:"
    if marker not in text:
        raise PlanValidationError("live image is not digest-pinned")
    digest = "sha256:" + text.rsplit(marker, maxsplit=1)[1]
    if len(digest) != 71:
        raise PlanValidationError("live image digest is malformed")
    return digest


def collect(args: argparse.Namespace) -> dict[str, Any]:
    if args.live_validation_plan_json is not None and (
        args.terraform_state is not None
        or args.production_plan_json is not None
        or args.validation_plan_json is not None
    ):
        raise PlanValidationError("read-only qualification cannot mix deployment inputs")
    live_plan = (
        _load(args.live_validation_plan_json)
        if args.live_validation_plan_json is not None else None
    )
    if live_plan is not None:
        if _change_map(live_plan):
            raise PlanValidationError("live qualification plan contains resource changes")
        resources = _plan_state_resources(live_plan)
    else:
        if args.terraform_state is None:
            raise PlanValidationError("--terraform-state is required for deployment collection")
        resources = _state_resources(args.terraform_state)
    resource_group = str(
        _state_value(resources, "azurerm_resource_group", "main").get("name")
        or ""
    )
    if not resource_group:
        raise PlanValidationError("resource group is unavailable")

    expected_digests = {
        "api": args.api_digest,
        "web": args.web_digest,
    }
    if args.job_image_digests_json is not None:
        job_digests = _load(args.job_image_digests_json)
        allowed = {
            "ontology_discovery", "ontology_publisher", "ontology_rbac_validation",
            *_FIXTURE_JOBS,
        }
        if set(job_digests) - allowed:
            raise PlanValidationError("reviewed Job image mapping contains an unknown Job")
        expected_digests.update(job_digests)
    if live_plan is not None:
        validation_plan = live_plan
        plans = {"validation": validate_saved_plan(
            live_plan,
            environment="validation",
            expected_image_digests=expected_digests,
        )}
    else:
        if args.production_plan_json is None or args.validation_plan_json is None:
            raise PlanValidationError("both reviewed deployment plans are required")
        validation_plan = _load(args.validation_plan_json)
        plans = {
            environment: validate_saved_plan(
                validation_plan if environment == "validation" else _load(path),
                environment=environment,
                expected_image_digests=expected_digests,
            )
            for environment, path in (
                ("production", args.production_plan_json),
                ("validation", args.validation_plan_json),
            )
        }

    account = _run_json(["az", "account", "show", "--output", "json"])
    account = account if isinstance(account, Mapping) else {}
    target = {
        "tenant_id": str(account.get("tenantId") or ""),
        "subscription_id": str(account.get("id") or ""),
    }
    variables = validation_plan.get("variables")
    variables = variables if isinstance(variables, Mapping) else {}
    for name in ("tenant_id", "subscription_id"):
        row = variables.get(name)
        reviewed = row.get("value") if isinstance(row, Mapping) else None
        if (
            not isinstance(reviewed, str)
            or not reviewed
            or reviewed.casefold() != target[name].casefold()
        ):
            raise PlanValidationError(
                "active Azure account differs from the reviewed deployment target"
            )
    resource_group_id = str(
        _state_value(resources, "azurerm_resource_group", "main").get("id") or ""
    )
    if resource_group_id.casefold() != (
        f"/subscriptions/{target['subscription_id']}/resourceGroups/{resource_group}"
    ).casefold():
        raise PlanValidationError("resource group differs from the reviewed target")
    api = _app_projection(
        _app(
            resource_group,
            subscription_id=target["subscription_id"],
            values=_state_value(resources, "azurerm_container_app", "api"),
        )
    )
    source_connection_home = api["environment"].get("AIOPS_CONNECTION_HOME", "")
    before = _read_jobs(
        resource_group,
        subscription_id=target["subscription_id"],
        reviewed_resources=resources,
    )
    _assert_fixture_templates(before, source_connection_home=source_connection_home, **target)
    principals = {
        identity_class: _principal(resources, identity_class)
        for identity_class in _RUNTIME_IDENTITIES
    }
    runtime_assignments = {
        identity_class: _role_assignments(
            principal, subscription_id=target["subscription_id"]
        )
        for identity_class, principal in principals.items()
    }
    runtime_roles = {
        identity_class: _role_definitions(
            principal,
            subscription_id=target["subscription_id"],
            assignments=runtime_assignments[identity_class],
        )
        for identity_class, principal in principals.items()
    }
    offenders = [
        identity_class
        for identity_class, definitions in runtime_roles.items()
        if any(_allows(definition, _JOB_START) for definition in definitions)
    ]
    if offenders:
        raise PlanValidationError(
            "runtime identity can start Container Apps Jobs: "
            + ",".join(sorted(offenders))
        )

    deployer_object_id = _run_json(
        [
            "az",
            "ad",
            "sp",
            "show",
            "--id",
            args.deployer_client_id,
            "--output",
            "json",
        ]
    ).get("id")
    if not deployer_object_id:
        raise PlanValidationError("deployment principal is unavailable")
    deployer_roles = _role_definitions(
        str(deployer_object_id), subscription_id=target["subscription_id"]
    )
    deployer_access = any(
        _allows(definition, _JOB_READ) and _allows(definition, _JOB_START)
        for definition in deployer_roles
    )
    if not deployer_access:
        raise PlanValidationError(
            "deployment principal lacks fixture Job read/start authority"
        )

    web = _app_projection(
        _app(
            resource_group,
            subscription_id=target["subscription_id"],
            values=_state_value(resources, "azurerm_container_app", "web"),
        )
    )
    api_roots = {
        name: api["environment"].get(name, "")
        for name in (
            "AIOPS_CONNECTION_HOME",
            "AIOPS_ONTOLOGY_COMMAND_HOME",
            "AIOPS_ONTOLOGY_STATE_HOME",
            "AIOPS_ONTOLOGY_PUBLICATION_HOME",
        )
    }
    if any(not value for value in api_roots.values()) or len(
        set(api_roots.values())
    ) != 4:
        raise PlanValidationError("live API ontology roots are not exact")
    if {
        name: _hash(value) for name, value in api_roots.items()
    } != {
        name: value for name, value in plans["validation"]["root_hashes"].items()
        if name != "coordinator_connection"
    }:
        raise PlanValidationError("live API roots differ from the reviewed plan")
    _assert_api_identity(
        api,
        str(_state_value(resources, "azurerm_user_assigned_identity", "apps").get("id") or ""),
    )

    jobs_after = _read_jobs(
        resource_group,
        subscription_id=target["subscription_id"],
        reviewed_resources=resources,
    )
    _assert_fixture_templates(jobs_after, source_connection_home=source_connection_home, **target)
    before_hashes = {key: _hash(value) for key, value in before.items()}
    after_hashes = {key: _hash(value) for key, value in jobs_after.items()}
    if before_hashes != after_hashes:
        raise PlanValidationError("live Job template changed during read audit")
    if live_plan is not None:
        job_names = {
            "coordinator": "ontology_discovery",
            "publisher": "ontology_publisher",
            "rbac_validator": "ontology_rbac_validation",
            **{name: name for name in _FIXTURE_JOBS},
        }
        for logical_name, terraform_name in job_names.items():
            values = _state_value(resources, "azurerm_container_app_job", terraform_name)
            expected_job = _terraform_job_projection(values)
            if expected_job != jobs_after[logical_name]:
                raise PlanValidationError("live Job differs from the reviewed qualification plan")

    live_images = {
        "api": _image_digest(api["image"]),
        "web": _image_digest(web["image"]),
        **{
            key: _image_digest(job["containers"][0]["image"])
            for key, job in jobs_after.items()
        },
    }
    if live_images["api"] != args.api_digest or live_images["web"] != args.web_digest:
        raise PlanValidationError("live app image digest differs from reviewed image")
    image_keys = {
        "coordinator": "ontology_discovery",
        "publisher": "ontology_publisher",
        "rbac_validator": "ontology_rbac_validation",
        **{name: name for name in _FIXTURE_JOBS},
    }
    if any(
        live_images[key] != expected_digests.get(name, args.api_digest)
        for key, name in image_keys.items()
    ):
        raise PlanValidationError("live worker image digest differs from reviewed image")

    coordinator = _state_value(
        resources,
        "azurerm_user_assigned_identity",
        "ontology_coordinator",
    )
    tags = coordinator.get("tags") or {}
    if tags.get("aiops_validation_fixture") != MARKER_VALUE:
        raise PlanValidationError("live coordinator injection tag changed")
    coordinator_role_names = sorted(
        str(row.get("roleName") or "") for row in runtime_roles["coordinator"]
    )
    credential_scopes = _assert_coordinator_roles(
        principal_id=principals["coordinator"],
        definitions=runtime_roles["coordinator"],
        assignments=runtime_assignments["coordinator"],
        reviewed_resources=_resource_map(
            live_plan if live_plan is not None else _load(args.validation_plan_json)
        ),
    )

    evidence = {
        "schema_version": "2.0.0" if live_plan is not None else "1.0.0",
        "status": "qualified" if live_plan is not None else "applied",
        "generated_at": datetime.now(UTC).isoformat(),
        "plans": plans,
        "live": {
            "applied": live_plan is None,
            "resource_classes": {
                "container_apps": 2,
                "container_app_jobs": 5,
                "fabric_roots": 5,
            },
            "image_digests": live_images,
            "template_hashes_before": before_hashes,
            "template_hashes_after": after_hashes,
            "root_hashes": {
                name: _hash(value) for name, value in sorted(api_roots.items())
            },
            "runtime_action_set_hashes": {
                identity_class: _hash(_role_projection(definitions))
                for identity_class, definitions in sorted(runtime_roles.items())
            },
            "deployment_action_set_hash": _hash(
                _role_projection(deployer_roles)
            ),
            "no_runtime_job_start_grants": True,
            "deployment_principal_fixture_access": True,
            "coordinator_role_set_hash": _hash(coordinator_role_names),
            "coordinator_source_credential_scopes_hash": _hash(credential_scopes),
            "coordinator_tag_hash": _hash(MARKER_VALUE),
            "api_apps_identity": True,
            "api_has_no_publisher_credential": True,
        },
    }
    if live_plan is not None:
        evidence["qualification_mode"] = "read_only_live_validation"
        evidence["live"]["reviewed_plan_matches_live"] = True
        validate_live_qualification(evidence)
    else:
        validate_deployment_evidence(evidence, require_applied=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return evidence


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--terraform-state", type=Path)
    parser.add_argument("--production-plan-json", type=Path)
    parser.add_argument("--validation-plan-json", type=Path)
    parser.add_argument("--live-validation-plan-json", type=Path)
    parser.add_argument("--api-digest", required=True)
    parser.add_argument("--web-digest", required=True)
    parser.add_argument("--job-image-digests-json", type=Path)
    parser.add_argument("--deployer-client-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    evidence = collect(_parser().parse_args(argv))
    print(
        json.dumps(
            {
                "status": evidence["status"],
                "schema_version": evidence["schema_version"],
                "evidence_digest": _hash(evidence),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
