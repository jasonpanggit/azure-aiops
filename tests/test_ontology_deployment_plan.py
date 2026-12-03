from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scripts.validate_ontology_deployment_plan import (
    EXPECTED_PRODUCTION_ADDRESSES,
    EXPECTED_VALIDATION_ADDRESSES,
    MARKER_VALUE,
    PlanValidationError,
    validate_deployment_evidence,
    validate_fixture_environment,
    validate_live_qualification,
    validate_saved_plan,
)

ROOT = Path(__file__).resolve().parents[1]
JOB_TF = ROOT / "infra" / "terraform" / "ontology_discovery_job.tf"
IDENTITY_TF = ROOT / "infra" / "terraform" / "ontology_discovery_identity.tf"
CONTAINER_APPS_TF = ROOT / "infra" / "terraform" / "container_apps.tf"
VARIABLES_TF = ROOT / "infra" / "terraform" / "variables.tf"

API_DIGEST = "sha256:" + ("a" * 64)
WEB_DIGEST = "sha256:" + ("b" * 64)
TENANT_ID = "262a3a77-7d74-4684-8937-897d98d2a17a"
SUBSCRIPTION_ID = "890c9bfc-d09c-4143-9ce5-465e75e3eecc"
API_ONTOLOGY_ROOTS = (
    "AIOPS_CONNECTION_HOME",
    "AIOPS_ONTOLOGY_COMMAND_HOME",
    "AIOPS_ONTOLOGY_STATE_HOME",
    "AIOPS_ONTOLOGY_PUBLICATION_HOME",
)


def _bound_fixture_environment() -> dict[str, str]:
    return {
        "AIOPS_ONTOLOGY_ENVIRONMENT": "validation",
        "AIOPS_CONNECTION_HOME": "abfss://state@onelake/Files/aiops/validation/connection-registry",
        "AIOPS_ONTOLOGY_STATE_HOME": "abfss://state@onelake/Files/aiops/ontology/state",
        "AIOPS_ONTOLOGY_FIXTURE_HOME": "abfss://state@onelake/Files/aiops/validation/fixture-control",
        "AZURE_CLIENT_ID": "coordinator-client",
        "AIOPS_SOURCE_CONNECTION_HOME": "abfss://ops@onelake/Files/aiops/connections",
        "AIOPS_ONTOLOGY_FIXTURE_TENANT_ID": TENANT_ID,
        "AIOPS_ONTOLOGY_FIXTURE_SUBSCRIPTION_ID": SUBSCRIPTION_ID,
    }


def _coordinator_secret_role_contract() -> dict:
    vault = f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/dev/providers/Microsoft.KeyVault/vaults/dev"
    scope = f"{vault}/secrets/source-credential"
    return {
        "principal_id": "coordinator",
        "definitions": [
            {"roleName": "AcrPull", "permissions": []},
            {
                "roleName": "Key Vault Secrets User",
                "permissions": [{
                    "actions": ["Microsoft.KeyVault/vaults/read"],
                    "dataActions": [
                        "Microsoft.KeyVault/vaults/secrets/getSecret/action",
                        "Microsoft.KeyVault/vaults/secrets/readMetadata/action",
                    ],
                }],
            },
        ],
        "assignments": [
            {"roleDefinitionName": "AcrPull", "scope": "registry"},
            {
                "roleDefinitionName": "Key Vault Secrets User",
                "scope": scope,
                "principalId": "coordinator",
            },
        ],
        "reviewed_resources": {
            "vault": {
                "type": "azurerm_key_vault", "name": "main",
                "values": {"id": vault},
            },
            "source": {
                "type": "azurerm_role_assignment",
                "name": "ontology_coordinator_source_credential",
                "values": {
                    "scope": scope, "principal_id": "coordinator",
                    "role_definition_name": "Key Vault Secrets User",
                },
            },
        },
    }


def test_coordinator_qualification_accepts_only_reviewed_secret_read_access() -> None:
    from scripts.collect_ontology_deployment_evidence import _assert_coordinator_roles

    contract = _coordinator_secret_role_contract()
    scope = contract["assignments"][1]["scope"]
    assert _assert_coordinator_roles(**contract) == [scope.casefold()]
    contract["definitions"].pop()
    contract["assignments"].pop()
    contract["reviewed_resources"].pop("source")
    assert _assert_coordinator_roles(**contract) == []


def test_coordinator_qualification_keeps_each_reviewed_secret_scope() -> None:
    from scripts.collect_ontology_deployment_evidence import _assert_coordinator_roles

    contract = _coordinator_secret_role_contract()
    extra = copy.deepcopy(contract["reviewed_resources"]["source"])
    extra["values"]["scope"] += "-second"
    contract["reviewed_resources"]["second"] = extra
    assignment = copy.deepcopy(contract["assignments"][1])
    assignment["scope"] = extra["values"]["scope"]
    contract["assignments"].append(assignment)
    assert _assert_coordinator_roles(**contract) == sorted(
        row["scope"].casefold()
        for row in contract["assignments"]
        if row["roleDefinitionName"] == "Key Vault Secrets User"
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "vault_scope", "other_secret", "reviewed_vault_scope",
        "reviewed_wrong_principal", "actual_wrong_principal",
        "write_action", "wildcard_data", "unreviewed_role",
        "unreviewed_secret", "missing_assignment", "missing_vault",
        "reviewed_version_scope",
    ],
)
def test_coordinator_qualification_rejects_widened_credential_roles(mutation: str) -> None:
    from scripts.collect_ontology_deployment_evidence import _assert_coordinator_roles

    contract = _coordinator_secret_role_contract()
    grant = contract["reviewed_resources"]["source"]["values"]
    actual = contract["assignments"][1]
    permission = contract["definitions"][1]["permissions"][0]
    if mutation == "vault_scope":
        actual["scope"] = contract["reviewed_resources"]["vault"]["values"]["id"]
    elif mutation == "other_secret":
        actual["scope"] += "-unreviewed"
    elif mutation == "reviewed_vault_scope":
        grant["scope"] = contract["reviewed_resources"]["vault"]["values"]["id"]
    elif mutation == "reviewed_wrong_principal":
        grant["principal_id"] = "publisher"
    elif mutation == "actual_wrong_principal":
        actual["principalId"] = "publisher"
    elif mutation == "write_action":
        permission["actions"] = ["Microsoft.KeyVault/vaults/write"]
    elif mutation == "wildcard_data":
        permission["dataActions"] = ["*"]
    elif mutation == "unreviewed_role":
        contract["definitions"].append({"roleName": "Owner"})
        contract["assignments"].append({"roleDefinitionName": "Owner"})
    elif mutation == "unreviewed_secret":
        contract["reviewed_resources"].pop("source")
    elif mutation == "missing_assignment":
        contract["assignments"].pop()
    elif mutation == "missing_vault":
        contract["reviewed_resources"].pop("vault")
    elif mutation == "reviewed_version_scope":
        grant["scope"] += "/version"
    with pytest.raises(PlanValidationError):
        _assert_coordinator_roles(**contract)


def test_fixture_qualification_accepts_the_exact_reviewed_source_binding() -> None:
    env = _bound_fixture_environment()
    validate_fixture_environment(
        env,
        source_connection_home=env["AIOPS_SOURCE_CONNECTION_HOME"],
        tenant_id=TENANT_ID,
        subscription_id=SUBSCRIPTION_ID,
    )


def _coordinator_invocation_contract() -> dict:
    contract = _coordinator_secret_role_contract()
    project = f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/dev/providers/Microsoft.CognitiveServices/accounts/dev/projects/ops"
    resources = contract["reviewed_resources"]
    resources["project"] = {
        "type": "azurerm_cognitive_account_project", "name": "ops",
        "values": {"id": project},
    }
    for name, role, action in (
        ("ontology_coordinator_foundry_consumer", "Foundry Agent Consumer",
         "Microsoft.CognitiveServices/accounts/AIServices/endpoints/interact/action"),
        ("ontology_coordinator_foundry_runtime", "Foundry Project Runtime User",
         "Microsoft.CognitiveServices/accounts/AIServices/responses/*"),
    ):
        resources[name] = {
            "type": "azurerm_role_assignment", "name": name,
            "values": {"scope": project, "principal_id": "coordinator",
                       "role_definition_name": role},
        }
        contract["assignments"].append({
            "roleDefinitionName": role, "scope": project,
            "principalId": "coordinator",
        })
        contract["definitions"].append({
            "roleName": role,
            "permissions": [{"actions": [], "dataActions": [action]}],
        })
    return contract


def test_coordinator_qualification_accepts_reviewed_project_invocation_only() -> None:
    from scripts.collect_ontology_deployment_evidence import _assert_coordinator_roles

    contract = _coordinator_invocation_contract()
    assert _assert_coordinator_roles(**contract) == [
        contract["assignments"][1]["scope"].casefold()
    ]


@pytest.mark.parametrize(
    "mutation",
    ["unreviewed", "incomplete", "missing_project", "account_scope", "other_project",
     "wrong_principal", "reviewed_scope", "reviewed_principal", "reviewed_role",
     "missing_assignment", "write_permission", "authoring", "missing_definition"],
)
def test_coordinator_qualification_rejects_widened_invocation(mutation: str) -> None:
    from scripts.collect_ontology_deployment_evidence import _assert_coordinator_roles

    contract = _coordinator_invocation_contract()
    resources = contract["reviewed_resources"]
    grant = resources["ontology_coordinator_foundry_runtime"]["values"]
    actual = contract["assignments"][-1]
    permission = contract["definitions"][-1]["permissions"][0]
    if mutation == "unreviewed":
        resources.pop("ontology_coordinator_foundry_consumer")
        resources.pop("ontology_coordinator_foundry_runtime")
    elif mutation == "incomplete":
        resources.pop("ontology_coordinator_foundry_consumer")
    elif mutation == "missing_project":
        resources.pop("project")
    elif mutation == "account_scope":
        actual["scope"] = actual["scope"].rsplit("/projects/", 1)[0]
    elif mutation == "other_project":
        actual["scope"] += "-other"
    elif mutation == "wrong_principal":
        actual["principalId"] = "publisher"
    elif mutation == "reviewed_scope":
        grant["scope"] = grant["scope"].rsplit("/projects/", 1)[0]
    elif mutation == "reviewed_principal":
        grant["principal_id"] = "publisher"
    elif mutation == "reviewed_role":
        grant["role_definition_name"] = "Foundry Project Manager"
    elif mutation == "missing_assignment":
        contract["assignments"].pop()
    elif mutation == "write_permission":
        permission["actions"] = ["Microsoft.CognitiveServices/accounts/write"]
    elif mutation == "authoring":
        permission["dataActions"].append("Microsoft.CognitiveServices/accounts/AIServices/agents/*")
    elif mutation == "missing_definition":
        contract["definitions"].pop()
    with pytest.raises(PlanValidationError):
        _assert_coordinator_roles(**contract)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AIOPS_ONTOLOGY_ENVIRONMENT", "production"),
        ("AIOPS_SOURCE_CONNECTION_HOME", "abfss://wrong@onelake/connections"),
        ("AIOPS_ONTOLOGY_FIXTURE_TENANT_ID", "11111111-1111-1111-1111-111111111111"),
        ("AIOPS_ONTOLOGY_FIXTURE_SUBSCRIPTION_ID", "11111111-1111-1111-1111-111111111111"),
        ("AIOPS_ONTOLOGY_FIXTURE_SUBSCRIPTION_ID", "not-a-guid"),
        ("UNREVIEWED_OVERRIDE", "value"),
        ("AZURE_CLIENT_ID", ""),
        ("AIOPS_ONTOLOGY_STATE_HOME", "abfss://ops@onelake/Files/aiops/connections"),
    ],
)
def test_fixture_qualification_rejects_unreviewed_bindings(name: str, value: str) -> None:
    env = _bound_fixture_environment()
    env[name] = value
    with pytest.raises(PlanValidationError):
        validate_fixture_environment(
            env,
            source_connection_home="abfss://ops@onelake/Files/aiops/connections",
            tenant_id=TENANT_ID,
            subscription_id=SUBSCRIPTION_ID,
        )


def test_fixture_qualification_rejects_partial_or_unbound_target() -> None:
    env = _bound_fixture_environment()
    with pytest.raises(PlanValidationError, match="reviewed target"):
        validate_fixture_environment(env, source_connection_home=env["AIOPS_SOURCE_CONNECTION_HOME"])
    env.pop("AIOPS_ONTOLOGY_FIXTURE_TENANT_ID")
    with pytest.raises(PlanValidationError, match="surface"):
        validate_fixture_environment(
            env,
            source_connection_home=env["AIOPS_SOURCE_CONNECTION_HOME"],
            tenant_id=TENANT_ID,
            subscription_id=SUBSCRIPTION_ID,
        )


def test_fixture_qualification_rejects_equivalent_onelake_roots() -> None:
    env = _bound_fixture_environment()
    env["AIOPS_SOURCE_CONNECTION_HOME"] = env["AIOPS_CONNECTION_HOME"].replace(
        "abfss://", "abfs://", 1
    )
    with pytest.raises(PlanValidationError, match="fixture capability roots"):
        validate_fixture_environment(
            env,
            source_connection_home=env["AIOPS_SOURCE_CONNECTION_HOME"],
            tenant_id=TENANT_ID,
            subscription_id=SUBSCRIPTION_ID,
        )


def test_fixture_qualification_rejects_nested_onelake_roots() -> None:
    env = _bound_fixture_environment()
    env["AIOPS_ONTOLOGY_STATE_HOME"] = (
        "abfss://state@onelake/Files/aiops/validation"
    )
    with pytest.raises(PlanValidationError, match="fixture capability roots"):
        validate_fixture_environment(
            env,
            source_connection_home=env["AIOPS_SOURCE_CONNECTION_HOME"],
            tenant_id=TENANT_ID,
            subscription_id=SUBSCRIPTION_ID,
        )


def _job(
    *,
    name: str,
    module: str,
    argument: str,
    identity: str,
    environment: dict[str, str],
    image_digest: str = API_DIGEST,
) -> dict[str, object]:
    return {
        "name": name,
        "replica_timeout_in_seconds": 300,
        "replica_retry_limit": 0,
        "identity": [{"type": "UserAssigned", "identity_ids": [identity]}],
        "manual_trigger_config": [
            {"parallelism": 1, "replica_completion_count": 1}
        ],
        "template": [
            {
                "container": [
                    {
                        "name": name,
                        "image": f"registry.example/aiops-api@{image_digest}",
                        "command": ["python", "-m", module],
                        "args": [argument],
                        "env": [
                            {"name": key, "value": value}
                            for key, value in sorted(environment.items())
                        ],
                    }
                ]
            }
        ],
    }


def _resource(address: str, values: dict[str, object]) -> dict[str, object]:
    resource_type, indexed_name = address.split(".", maxsplit=1)
    name = indexed_name.split("[", maxsplit=1)[0]
    return {
        "address": address,
        "mode": "managed",
        "type": resource_type,
        "name": name,
        "values": values,
    }


def _plan(environment: str) -> dict[str, object]:
    identity = "/identities/ontology-coordinator"
    connection = "abfss://connection@onelake/registry"
    command = "abfss://command@onelake/commands"
    state = "abfss://state@onelake/state"
    dispatch = "abfss://dispatch@onelake/dispatch"
    publication = "abfss://publication@onelake/publication"
    validation_connection = (
        "abfss://state@onelake/Files/aiops/validation/connection-registry"
    )
    coordinator_connection = (
        validation_connection if environment == "validation" else connection
    )
    coordinator_tag = (
        {"aiops_validation_fixture": MARKER_VALUE}
        if environment == "validation"
        else {}
    )
    values_by_address: dict[str, dict[str, object]] = {
        "azurerm_container_app.api": {
            "identity": [{"type": "UserAssigned", "identity_ids": ["/identities/apps"]}],
            "template": [
                {
                    "container": [
                        {
                            "image": f"registry.example/aiops-api@{API_DIGEST}",
                            "env": [
                                {"name": "AIOPS_CONNECTION_HOME", "value": connection},
                                {"name": "AIOPS_ONTOLOGY_COMMAND_HOME", "value": command},
                                {"name": "AIOPS_ONTOLOGY_STATE_HOME", "value": state},
                                {
                                    "name": "AIOPS_ONTOLOGY_PUBLICATION_HOME",
                                    "value": publication,
                                },
                                {"name": "AZURE_CLIENT_ID", "value": "apps-client"},
                            ],
                        }
                    ]
                }
            ],
        },
        "azurerm_container_app.web": {
            "template": [
                {
                    "container": [
                        {"image": f"registry.example/aiops-web@{WEB_DIGEST}"}
                    ]
                }
            ]
        },
        "azurerm_container_app_job.ontology_discovery": _job(
            name="ontology-discovery",
            module="ontology_discovery.cli",
            argument="run-once",
            identity=identity,
            environment={
                "AIOPS_ONTOLOGY_ENVIRONMENT": environment,
                "AIOPS_CONNECTION_HOME": coordinator_connection,
                "AIOPS_ONTOLOGY_COMMAND_HOME": command,
                "AIOPS_ONTOLOGY_STATE_HOME": state,
                "AIOPS_ONTOLOGY_DISPATCH_HOME": dispatch,
            },
        ),
        "azurerm_container_app_job.ontology_publisher": _job(
            name="ontology-publisher",
            module="ontology_discovery.publisher_cli",
            argument="run-once",
            identity="/identities/ontology-publisher",
            environment={
                "AIOPS_CONNECTION_HOME": connection,
                "AIOPS_ONTOLOGY_COMMAND_HOME": command,
                "AIOPS_ONTOLOGY_DISPATCH_HOME": dispatch,
                "AIOPS_ONTOLOGY_PUBLICATION_HOME": publication,
                "AIOPS_IDENTITY_CLASS": "publisher",
            },
        ),
        "azurerm_container_app_job.ontology_rbac_validation[0]": _job(
            name="ontology-rbac-check",
            module="scripts.validate_ontology_publisher_rbac",
            argument="--non-production",
            identity=identity,
            environment={},
        ),
        "azurerm_user_assigned_identity.ontology_coordinator": {
            "tags": coordinator_tag
        },
    }
    if environment == "validation":
        fixture_environment = {
            "AIOPS_ONTOLOGY_ENVIRONMENT": "validation",
            "AIOPS_CONNECTION_HOME": validation_connection,
            "AIOPS_ONTOLOGY_STATE_HOME": state,
            "AIOPS_ONTOLOGY_FIXTURE_HOME": (
                "abfss://state@onelake/Files/aiops/validation/fixture-control"
            ),
            "AZURE_CLIENT_ID": "coordinator-client",
        }
        values_by_address.update(
            {
                "azurerm_container_app_job.ontology_fixture_prepare[0]": _job(
                    name="ontology-fixture-prepare",
                    module="ontology_discovery.runtime",
                    argument="fixture-prepare",
                    identity=identity,
                    environment=fixture_environment,
                ),
                "azurerm_container_app_job.ontology_fixture_cleanup[0]": _job(
                    name="ontology-fixture-cleanup",
                    module="ontology_discovery.runtime",
                    argument="fixture-cleanup",
                    identity=identity,
                    environment=fixture_environment,
                ),
            }
        )

    expected = (
        EXPECTED_VALIDATION_ADDRESSES
        if environment == "validation"
        else EXPECTED_PRODUCTION_ADDRESSES
    )
    for address in expected:
        values_by_address.setdefault(address, {})
    resources = [
        _resource(address, values_by_address[address]) for address in sorted(expected)
    ]
    return {
        "format_version": "1.2",
        "terraform_version": "1.13.0",
        "planned_values": {"root_module": {"resources": resources}},
        "resource_changes": [
            {
                "address": address,
                "mode": "managed",
                "type": address.split(".", maxsplit=1)[0],
                "name": address.split(".", maxsplit=1)[1].split("[", maxsplit=1)[0],
                "change": {
                    "actions": ["create"],
                    "before": None,
                    "after": values_by_address[address],
                },
            }
            for address in sorted(expected)
        ],
    }


def test_accepted_addresses_are_exact_and_exclude_runtime_job_start_grants() -> None:
    required = {
        "azurerm_container_app.api",
        "azurerm_container_app.web",
        "azurerm_container_app_job.ontology_discovery",
        "azurerm_container_app_job.ontology_publisher",
        "azurerm_container_app_job.ontology_rbac_validation[0]",
        "fabric_workspace.ontology_command[0]",
        "fabric_lakehouse.ontology_command[0]",
        "fabric_workspace.ontology_dispatch[0]",
        "fabric_lakehouse.ontology_dispatch[0]",
        "fabric_workspace.ontology_publication[0]",
        "fabric_lakehouse.ontology_publication[0]",
    }
    assert required <= EXPECTED_PRODUCTION_ADDRESSES
    assert EXPECTED_VALIDATION_ADDRESSES == EXPECTED_PRODUCTION_ADDRESSES | {
        "azurerm_container_app_job.ontology_fixture_prepare[0]",
        "azurerm_container_app_job.ontology_fixture_cleanup[0]",
    }
    forbidden_fragments = (
        "fixture_identity",
        "fixture_principal",
        "resource_group",
        "job_start",
        "*",
    )
    assert not any(
        fragment in address
        for address in EXPECTED_VALIDATION_ADDRESSES
        for fragment in forbidden_fragments
    )


@pytest.mark.parametrize("environment", ["production", "validation"])
def test_saved_plan_accepts_only_exact_zero_destroy_digest_pinned_topology(
    environment: str,
) -> None:
    result = validate_saved_plan(
        _plan(environment),
        environment=environment,
        expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
    )

    assert result["environment"] == environment
    assert result["delete_count"] == 0
    assert result["replace_count"] == 0
    assert result["accepted_addresses"] == sorted(
        EXPECTED_VALIDATION_ADDRESSES
        if environment == "validation"
        else EXPECTED_PRODUCTION_ADDRESSES
    )
    assert set(result["template_hashes"]) == {
        "ontology_discovery",
        "ontology_publisher",
        "ontology_rbac_validation",
        *(
            ("ontology_fixture_prepare", "ontology_fixture_cleanup")
            if environment == "validation"
            else ()
        ),
    }


def test_saved_plan_rejects_unlisted_destroy_and_override_capability() -> None:
    base = _plan("validation")
    unexpected = copy.deepcopy(base)
    unexpected["resource_changes"].append(
        {
            "address": "azurerm_role_assignment.runtime_job_start",
            "change": {"actions": ["create"], "after": {}},
        }
    )
    with pytest.raises(PlanValidationError, match="unexpected address"):
        validate_saved_plan(
            unexpected,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )

    destroyed = copy.deepcopy(base)
    destroyed["resource_changes"][0]["change"]["actions"] = ["delete"]
    with pytest.raises(PlanValidationError, match="destroy"):
        validate_saved_plan(
            destroyed,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )

    overridden = copy.deepcopy(base)
    fixture = next(
        row
        for row in overridden["planned_values"]["root_module"]["resources"]
        if row["address"]
        == "azurerm_container_app_job.ontology_fixture_prepare[0]"
    )
    fixture["values"]["event_trigger_config"] = [{"scale": [{"rules": ["caller"]}]}]
    with pytest.raises(PlanValidationError, match="override|event"):
        validate_saved_plan(
            overridden,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize(
    "name",
    [
        "AIOPS_ONTOLOGY_DISPATCH_HOME",
        "AIOPS_ONTOLOGY_FIXTURE_HOME",
        "AIOPS_ONTOLOGY_DRILL_HOME",
        "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID",
        "AIOPS_PUBLISHER_CREDENTIAL",
    ],
)
@pytest.mark.parametrize("binding_kind", ["value", "secret", "empty"])
def test_saved_plan_rejects_forbidden_api_environment_names(
    name: str, binding_kind: str
) -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    env = api["values"]["template"][0]["container"][0]["env"]
    binding = (
        {"name": name, "secret_name": "synthetic-secret"}
        if binding_kind == "secret"
        else {"name": name, "value": "" if binding_kind == "empty" else "synthetic-capability"}
    )
    env.append(binding)

    with pytest.raises(PlanValidationError, match="API publisher, dispatch"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


def test_saved_plan_allows_unrelated_secret_backed_api_environment() -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    api["values"]["template"][0]["container"][0]["env"].append(
        {"name": "NVD_API_KEY", "secret_name": "synthetic-secret"}
    )

    validate_saved_plan(
        plan,
        environment="validation",
        expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
    )


@pytest.mark.parametrize("name", API_ONTOLOGY_ROOTS)
def test_saved_plan_rejects_missing_api_ontology_root(name: str) -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    env = api["values"]["template"][0]["container"][0]["env"]
    env[:] = [row for row in env if row["name"] != name]

    with pytest.raises(PlanValidationError, match="API ontology roots"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


def test_saved_plan_rejects_aliased_api_ontology_roots() -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    env = api["values"]["template"][0]["container"][0]["env"]
    connection = next(row for row in env if row["name"] == API_ONTOLOGY_ROOTS[0])
    command = next(row for row in env if row["name"] == API_ONTOLOGY_ROOTS[1])
    command["value"] = connection["value"]

    with pytest.raises(PlanValidationError, match="API ontology roots"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize(
    "alias",
    ["case", "trailing-slash", "onelake-scheme", "dot-segment", "nested", "percent-encoded"],
)
def test_saved_plan_rejects_equivalent_api_ontology_roots(alias: str) -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    env = api["values"]["template"][0]["container"][0]["env"]
    connection = next(row for row in env if row["name"] == API_ONTOLOGY_ROOTS[0])
    command = next(row for row in env if row["name"] == API_ONTOLOGY_ROOTS[1])
    if alias == "case":
        command["value"] = connection["value"].upper()
    elif alias == "trailing-slash":
        command["value"] = connection["value"] + "/"
    elif alias == "onelake-scheme":
        command["value"] = connection["value"].replace("abfss://", "abfs://", 1)
    elif alias == "nested":
        command["value"] = connection["value"] + "/commands"
    elif alias == "percent-encoded":
        command["value"] = connection["value"].replace("/registry", "/reg%69stry/commands")
    else:
        command["value"] = connection["value"] + "/../registry"

    with pytest.raises(PlanValidationError, match="API ontology roots"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize("kind", ["missing", "exact", "onelake-scheme", "nested"])
def test_saved_plan_rejects_missing_or_aliased_coordinator_roots(kind: str) -> None:
    plan = _plan("validation")
    coordinator = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app_job.ontology_discovery"
    )
    env = coordinator["values"]["template"][0]["container"][0]["env"]
    state = next(row for row in env if row["name"] == "AIOPS_ONTOLOGY_STATE_HOME")
    dispatch = next(row for row in env if row["name"] == "AIOPS_ONTOLOGY_DISPATCH_HOME")
    if kind == "missing":
        env.remove(dispatch)
    elif kind == "exact":
        dispatch["value"] = state["value"]
    elif kind == "nested":
        dispatch["value"] = state["value"] + "/dispatch"
    else:
        dispatch["value"] = state["value"].replace("abfss://", "abfs://", 1)

    with pytest.raises(PlanValidationError, match="coordinator capability roots"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize("kind", ["missing", "nested", "onelake-scheme"])
def test_saved_plan_rejects_overlapping_publisher_roots(kind: str) -> None:
    plan = _plan("validation")
    publisher = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app_job.ontology_publisher"
    )
    env = publisher["values"]["template"][0]["container"][0]["env"]
    dispatch = next(row for row in env if row["name"] == "AIOPS_ONTOLOGY_DISPATCH_HOME")
    publication = next(
        row for row in env if row["name"] == "AIOPS_ONTOLOGY_PUBLICATION_HOME"
    )
    if kind == "missing":
        env.remove(publication)
    elif kind == "nested":
        publication["value"] = dispatch["value"] + "/publication"
    else:
        publication["value"] = dispatch["value"].replace("abfss://", "abfs://", 1)
    with pytest.raises(PlanValidationError, match="publisher capability roots"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize(
    "name",
    ["AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME", "AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME"],
)
def test_saved_plan_rejects_overlapping_optional_api_roots(name: str) -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    env = api["values"]["template"][0]["container"][0]["env"]
    state = next(row for row in env if row["name"] == "AIOPS_ONTOLOGY_STATE_HOME")
    env.append({"name": name, "value": state["value"] + "/validation"})
    with pytest.raises(PlanValidationError, match="API ontology roots"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize(
    ("address", "name"),
    [
        ("azurerm_container_app.api", "AIOPS_ONTOLOGY_COMMAND_HOME"),
        (
            "azurerm_container_app_job.ontology_discovery",
            "AIOPS_ONTOLOGY_COMMAND_HOME",
        ),
        (
            "azurerm_container_app_job.ontology_publisher",
            "AIOPS_ONTOLOGY_DISPATCH_HOME",
        ),
        (
            "azurerm_container_app_job.ontology_fixture_prepare[0]",
            "AIOPS_ONTOLOGY_STATE_HOME",
        ),
    ],
)
def test_saved_plan_rejects_unresolved_capability_roots(
    address: str, name: str
) -> None:
    plan = _plan("validation")
    resource = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == address
    )
    env = resource["values"]["template"][0]["container"][0]["env"]
    next(row for row in env if row["name"] == name)["value"] = None

    with pytest.raises(PlanValidationError, match="resolved"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize(
    "name",
    ["AIOPS_ONTOLOGY_VALIDATION_CONNECTION_HOME", "AIOPS_ONTOLOGY_VALIDATION_FIXTURE_HOME"],
)
def test_saved_plan_rejects_unresolved_optional_api_roots(name: str) -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    api["values"]["template"][0]["container"][0]["env"].append(
        {"name": name, "value": None}
    )
    with pytest.raises(PlanValidationError, match="resolved"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize(
    "name", ["AIOPS_CONNECTION_HOME", "AIOPS_ONTOLOGY_COMMAND_HOME"]
)
@pytest.mark.parametrize("duplicate_first", [False, True])
@pytest.mark.parametrize("duplicate_kind", ["secret", "unknown"])
def test_saved_plan_rejects_duplicate_api_roots_with_hidden_values(
    name: str, duplicate_first: bool, duplicate_kind: str
) -> None:
    plan = _plan("validation")
    api = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"] == "azurerm_container_app.api"
    )
    env = api["values"]["template"][0]["container"][0]["env"]
    duplicate = (
        {"name": name, "secret_name": "synthetic-secret"}
        if duplicate_kind == "secret"
        else {"name": name, "value": None}
    )
    env.insert(0 if duplicate_first else len(env), duplicate)

    with pytest.raises(PlanValidationError, match="duplicate"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


@pytest.mark.parametrize(
    "name", ["AIOPS_SOURCE_CONNECTION_HOME", "UNEXPECTED_CAPABILITY"]
)
def test_saved_plan_rejects_secret_backed_fixture_environment(name: str) -> None:
    plan = _plan("validation")
    fixture = next(
        row
        for row in plan["planned_values"]["root_module"]["resources"]
        if row["address"]
        == "azurerm_container_app_job.ontology_fixture_cleanup[0]"
    )
    fixture["values"]["template"][0]["container"][0]["env"].append(
        {"name": name, "secret_name": "synthetic-secret"}
    )

    with pytest.raises(PlanValidationError, match="fixture.*secret"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


def test_saved_plan_rejects_duplicate_fixture_source_root() -> None:
    plan = _plan("validation")
    plan["variables"] = {
        "tenant_id": {"value": TENANT_ID},
        "subscription_id": {"value": SUBSCRIPTION_ID},
    }
    for row in plan["planned_values"]["root_module"]["resources"]:
        if not row["name"].startswith("ontology_fixture_"):
            continue
        env = _bound_fixture_environment()
        env["AIOPS_SOURCE_CONNECTION_HOME"] = "abfss://connection@onelake/registry"
        row["values"]["template"][0]["container"][0]["env"] = [
            {"name": name, "value": value} for name, value in env.items()
        ]
        if row["name"] == "ontology_fixture_cleanup":
            row["values"]["template"][0]["container"][0]["env"].append(
                {
                    "name": "AIOPS_SOURCE_CONNECTION_HOME",
                    "secret_name": "synthetic-secret",
                }
            )

    with pytest.raises(PlanValidationError, match="duplicate environment variable"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


def test_saved_plan_qualifies_separately_reviewed_images_and_bound_fixtures() -> None:
    plan = _plan("validation")
    plan["variables"] = {
        "tenant_id": {"value": TENANT_ID},
        "subscription_id": {"value": SUBSCRIPTION_ID},
    }
    images = {"api": API_DIGEST, "web": WEB_DIGEST}
    for row in plan["planned_values"]["root_module"]["resources"]:
        if row["type"] != "azurerm_container_app_job":
            continue
        image = "sha256:" + ("c" * 64)
        images[row["name"]] = image
        container = row["values"]["template"][0]["container"][0]
        container["image"] = f"registry.example/aiops-api@{image}"
        if row["name"].startswith("ontology_fixture_"):
            env = _bound_fixture_environment()
            env["AIOPS_SOURCE_CONNECTION_HOME"] = "abfss://connection@onelake/registry"
            container["env"] = [{"name": name, "value": value} for name, value in env.items()]

    validate_saved_plan(plan, environment="validation", expected_image_digests=images)
    with pytest.raises(PlanValidationError, match="digest"):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


def test_terraform_declares_exact_roots_identities_and_fixed_templates() -> None:
    jobs = JOB_TF.read_text(encoding="utf-8")
    identities = IDENTITY_TF.read_text(encoding="utf-8")
    api = CONTAINER_APPS_TF.read_text(encoding="utf-8")
    variables = VARIABLES_TF.read_text(encoding="utf-8")

    assert 'variable "ontology_discovery_environment"' in variables
    assert 'variable "api_image_digest"' in variables
    assert 'variable "web_image_digest"' in variables
    for resource in ("ontology_command", "ontology_dispatch", "ontology_publication"):
        assert f'resource "fabric_workspace" "{resource}"' in identities
        assert f'resource "fabric_lakehouse" "{resource}"' in identities
    assert 'resource "azurerm_container_app_job" "ontology_publisher"' in jobs
    assert 'args    = ["run-once"]' in jobs
    assert "ontology_publisher.client_id" in jobs
    assert "AIOPS_ONTOLOGY_PUBLICATION_HOME" in jobs
    assert "AIOPS_ONTOLOGY_DISPATCH_HOME" in jobs
    assert "AIOPS_ONTOLOGY_COMMAND_HOME" in jobs
    assert "AIOPS_CONNECTION_HOME" in jobs
    assert "AIOPS_ONTOLOGY_ENVIRONMENT" in jobs
    assert 'value = "publisher"' in jobs
    assert MARKER_VALUE in jobs

    api_resource = api.split(
        'resource "azurerm_container_app" "api"', maxsplit=1
    )[1].split('resource "azurerm_container_app_job"', maxsplit=1)[0]
    assert "api_live_environment_names = nonsensitive([" in api
    assert "for item in var.api_live_environment : item.name" in api
    assert 'variable "api_live_environment"' in variables
    assert 'dynamic "env" {' in api_resource
    assert "for_each = local.api_live_environment_names" in api_resource
    assert "name        = env.value" in api_resource
    assert "value       = var.api_live_environment[env.key].value" in api_resource
    assert (
        "secret_name = var.api_live_environment[env.key].secret_name"
        in api_resource
    )
    assert "AIOPS_ONTOLOGY_DISPATCH_HOME" not in api_resource
    assert "AIOPS_ONTOLOGY_PUBLISHER_CLIENT_ID" not in api_resource


def test_sanitized_applied_evidence_is_closed_and_hash_only() -> None:
    plan = validate_saved_plan(
        _plan("validation"),
        environment="validation",
        expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
    )
    evidence = {
        "schema_version": "1.0.0",
        "status": "applied",
        "generated_at": "2026-09-07T12:00:00+00:00",
        "plans": {
            "validation": plan,
            "production": validate_saved_plan(
                _plan("production"),
                environment="production",
                expected_image_digests={
                    "api": API_DIGEST,
                    "web": WEB_DIGEST,
                },
            ),
        },
        "live": {
            "applied": True,
            "image_digests": {"api": API_DIGEST, "web": WEB_DIGEST},
            "template_hashes_before": plan["template_hashes"],
            "template_hashes_after": plan["template_hashes"],
            "no_runtime_job_start_grants": True,
            "deployment_principal_fixture_access": True,
            "coordinator_role_set_hash": "sha256:" + ("c" * 64),
            "coordinator_tag_hash": "sha256:" + ("d" * 64),
            "api_apps_identity": True,
            "api_has_no_publisher_credential": True,
        },
    }
    validated = validate_deployment_evidence(evidence, require_applied=True)
    assert validated["status"] == "applied"
    serialized = json.dumps(validated, sort_keys=True)
    for forbidden in (
        "client_secret",
        "access_token",
        "https://",
        "abfss://",
        "marker=ontology",
    ):
        assert forbidden not in serialized

    superseded = copy.deepcopy(evidence)
    superseded["status"] = "superseded"
    superseded["superseded_at"] = "2026-09-07T15:02:00+00:00"
    superseded["superseded_reason_code"] = "concurrent_shared_deployment"
    superseded["live"]["applied"] = False
    assert (
        validate_deployment_evidence(
            superseded, require_applied=False
        )["status"]
        == "superseded"
    )
    with pytest.raises(PlanValidationError, match="not applied"):
        validate_deployment_evidence(superseded, require_applied=True)


def _qualification() -> dict[str, object]:
    raw = _plan("validation")
    for row in raw["resource_changes"]:
        row["change"]["actions"] = ["no-op"]
    plan = validate_saved_plan(
        raw, environment="validation",
        expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
    )
    names = {
        "coordinator", "publisher", "rbac_validator",
        "ontology_fixture_prepare", "ontology_fixture_cleanup",
    }
    templates = {name: "sha256:" + "c" * 64 for name in names}
    return {
        "schema_version": "2.0.0",
        "status": "qualified",
        "qualification_mode": "read_only_live_validation",
        "generated_at": "2026-11-03T08:00:00+00:00",
        "plans": {"validation": plan},
        "live": {
            "applied": False,
            "no_runtime_job_start_grants": True,
            "deployment_principal_fixture_access": True,
            "api_apps_identity": True,
            "api_has_no_publisher_credential": True,
            "reviewed_plan_matches_live": True,
            "coordinator_tag_hash": "sha256:" + "d" * 64,
            "template_hashes_before": templates,
            "template_hashes_after": dict(templates),
            "root_hashes": {
                name: value for name, value in plan["root_hashes"].items()
                if name != "coordinator_connection"
            },
            "image_digests": {name: API_DIGEST for name in names | {"api", "web"}},
        },
    }


def test_read_only_live_qualification_is_distinct_from_deployment_apply(tmp_path: Path) -> None:
    from scripts.validate_ontology_discovery_live import load_plan19_deployment_contract

    evidence = _qualification()
    assert validate_live_qualification(evidence)["status"] == "qualified"
    with pytest.raises(PlanValidationError):
        validate_deployment_evidence(evidence, require_applied=True)
    path = tmp_path / "qualification.json"
    path.write_text(json.dumps(evidence))
    contract = load_plan19_deployment_contract(path)
    assert contract.status == "qualified"
    assert contract.template_hashes == evidence["live"]["template_hashes_before"]


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("live", "applied", True),
        ("live", "no_runtime_job_start_grants", False),
        ("live", "deployment_principal_fixture_access", False),
        ("live", "reviewed_plan_matches_live", False),
        ("live", "api_has_no_publisher_credential", False),
        ("live", "template_hashes_after", {}),
        ("live", "image_digests", {}),
        ("live", "root_hashes", {}),
        ("plan", "changed_addresses", ["azurerm_container_app.api"]),
        ("plan", "delete_count", 1),
        ("plan", "plan_digest", "unqualified"),
    ],
)
def test_read_only_qualification_rejects_weakened_proof(
    section: str, key: str, value: object,
) -> None:
    evidence = _qualification()
    target = evidence["live"] if section == "live" else evidence["plans"]["validation"]
    target[key] = value
    with pytest.raises(PlanValidationError):
        validate_live_qualification(evidence)


def test_refresh_only_plan_validates_actual_observations_without_claiming_changes() -> None:
    plan = _plan("validation")
    resources = plan.pop("planned_values")
    plan.pop("resource_changes")
    plan["prior_state"] = {"values": resources}
    plan["planned_values"] = {"root_module": {}}
    result = validate_saved_plan(
        plan, environment="validation",
        expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
    )
    assert result["changed_addresses"] == []


@pytest.mark.parametrize(
    "defect",
    [
        "planned-values",
        "resource-row",
        "child-module",
        "null-child-module",
        "duplicate-resource",
        "change-row",
        "change-actions",
        "duplicate-change",
        "variables",
        "environment-row",
    ],
)
def test_reviewed_plan_rejects_malformed_or_ambiguous_structure(defect: str) -> None:
    plan = _plan("validation")
    root = plan["planned_values"]["root_module"]
    resources = root["resources"]
    changes = plan["resource_changes"]
    if defect == "planned-values":
        plan["planned_values"] = ["invalid"]
    elif defect == "resource-row":
        resources.append("invalid")
    elif defect == "child-module":
        root["child_modules"] = ["invalid"]
    elif defect == "null-child-module":
        root["child_modules"] = [None]
    elif defect == "duplicate-resource":
        resources.append(copy.deepcopy(resources[0]))
    elif defect == "change-row":
        changes.append("invalid")
    elif defect == "change-actions":
        changes[0]["change"]["actions"] = "no-op"
    elif defect == "duplicate-change":
        changes.append(copy.deepcopy(changes[0]))
    elif defect == "variables":
        plan["variables"] = ["invalid"]
    else:
        coordinator = next(
            row for row in resources
            if row["address"] == "azurerm_container_app_job.ontology_discovery"
        )
        coordinator["values"]["template"][0]["container"][0]["env"].append("invalid")
    with pytest.raises(PlanValidationError):
        validate_saved_plan(
            plan,
            environment="validation",
            expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
        )


def test_read_only_qualification_rejects_malformed_plan_roots() -> None:
    evidence = _qualification()
    evidence["plans"]["validation"]["root_hashes"] = ["invalid"]
    with pytest.raises(PlanValidationError):
        validate_live_qualification(evidence)


def test_collector_uses_root_plan_resources_not_shadowing_module_resources() -> None:
    from scripts.collect_ontology_deployment_evidence import _plan_state_resources

    plan = _plan("validation")
    root = plan["planned_values"]["root_module"]
    api = next(row for row in root["resources"] if row["address"] == "azurerm_container_app.api")
    shadow = copy.deepcopy(api)
    shadow["address"] = "module.shadow.azurerm_container_app.api"
    shadow["values"]["identity"] = []
    root["child_modules"] = [{"resources": [shadow]}]
    resources = _plan_state_resources(plan)
    assert resources[("azurerm_container_app", "api")] == api["values"]


def test_collector_rejects_ambiguous_root_plan_instances() -> None:
    from scripts.collect_ontology_deployment_evidence import _plan_state_resources

    plan = _plan("validation")
    resources = plan["planned_values"]["root_module"]["resources"]
    api = next(row for row in resources if row["address"] == "azurerm_container_app.api")
    duplicate = copy.deepcopy(api)
    duplicate["address"] += "[0]"
    resources.append(duplicate)
    with pytest.raises(PlanValidationError, match="ambiguous"):
        _plan_state_resources(plan)


def test_live_validator_rejects_malformed_terraform_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from scripts import validate_ontology_discovery_live as live

    monkeypatch.setattr(
        live.subprocess, "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="[]"),
    )
    with pytest.raises(live.EvidenceError, match="Terraform state is invalid"):
        live._current_terraform_job_values()


def test_live_collector_rejects_mutating_plan_before_any_azure_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import collect_ontology_deployment_evidence as collector

    path = tmp_path / "plan.json"
    path.write_text(json.dumps(_plan("validation")))
    args = collector._parser().parse_args([
        "--live-validation-plan-json", str(path),
        "--api-digest", API_DIGEST, "--web-digest", WEB_DIGEST,
        "--deployer-client-id", "deployer",
        "--output", str(tmp_path / "result.json"),
    ])
    monkeypatch.setattr(collector, "_run_json", lambda _: pytest.fail("unexpected Azure call"))
    with pytest.raises(PlanValidationError, match="resource changes"):
        collector.collect(args)
    assert not args.output.exists()


def test_live_job_projection_matches_reviewed_plan_and_rejects_identity_substitution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import collect_ontology_deployment_evidence as collector

    env = _bound_fixture_environment()
    values = _job(
        name="ontology-fixture-prepare",
        module="ontology_discovery.runtime",
        argument="fixture-prepare",
        identity="/identities/coordinator",
        environment=env,
    )
    values["resource_group_name"] = "rg"
    values["id"] = (
        f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/rg"
        "/providers/Microsoft.App/jobs/ontology-fixture-prepare"
    )
    container = values["template"][0]["container"][0]
    container.update(cpu=2, memory="4Gi")
    live = {
        "name": values["name"],
        "id": values["id"],
        "identity": {"type": "UserAssigned", "userAssignedIdentities": {"/identities/coordinator": {}}},
        "properties": {
            "configuration": {
                "triggerType": "Manual", "replicaTimeout": 300, "replicaRetryLimit": 0,
                "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
            },
            "template": {"containers": [{
                "name": container["name"], "image": container["image"],
                "command": container["command"], "args": container["args"],
                "env": container["env"], "resources": {"cpu": 2, "memory": "4Gi"},
            }]},
        },
    }
    assert collector._terraform_job_projection(values) == collector._job_projection(live)
    collector._assert_fixture_templates(
        {"ontology_fixture_prepare": collector._job_projection(live),
         "ontology_fixture_cleanup": {
             **collector._job_projection(live),
             "name": "ontology-fixture-cleanup",
             "containers": [{
                 **collector._job_projection(live)["containers"][0],
                 "name": "ontology-fixture-cleanup",
                 "args": ["fixture-cleanup"],
             }],
         }},
        source_connection_home=env["AIOPS_SOURCE_CONNECTION_HOME"],
        tenant_id=TENANT_ID,
        subscription_id=SUBSCRIPTION_ID,
    )
    live["identity"]["userAssignedIdentities"] = {"/identities/substituted": {}}
    monkeypatch.setattr(collector, "_run_json", lambda _: live)
    with pytest.raises(PlanValidationError, match="identity differs"):
        collector._read_jobs(
            "rg",
            subscription_id=SUBSCRIPTION_ID,
            reviewed_resources={("azurerm_container_app_job", "ontology_discovery"): values},
        )


def test_live_api_requires_the_reviewed_apps_identity_not_just_one_identity() -> None:
    from scripts import collect_ontology_deployment_evidence as collector

    app = {
        "identity": {
            "type": "UserAssigned",
            "userAssignedIdentities": {"/IDENTITIES/apps": {}},
        },
        "properties": {"template": {"containers": [{"image": API_DIGEST, "env": []}]}},
    }
    projection = collector._app_projection(app)
    collector._assert_api_identity(projection, "/identities/apps")
    with pytest.raises(PlanValidationError, match="API identity"):
        collector._assert_api_identity(projection, "/identities/substituted")
    with pytest.raises(PlanValidationError, match="API identity"):
        collector._assert_api_identity(projection, "")


def _portable_review_plan() -> dict:
    from scripts.validate_ontology_discovery_live import FIXED_JOB_TERRAFORM_ADDRESSES

    plan = _plan("validation")
    for row in plan["resource_changes"]:
        row["change"]["actions"] = ["no-op"]
    plan["variables"] = {
        "tenant_id": {"value": TENANT_ID},
        "subscription_id": {"value": SUBSCRIPTION_ID},
    }
    resources = plan["planned_values"]["root_module"]["resources"]
    group = "portable-validation-rg"
    resources.append(_resource("azurerm_resource_group.main", {
        "name": group,
        "id": f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/{group}",
    }))
    evidence = _job(
        name="ontology-evidence-read",
        module="ontology_discovery.runtime",
        argument="read",
        identity="/identities/evidence",
        environment={},
    )
    resources.append(_resource(
        FIXED_JOB_TERRAFORM_ADDRESSES["evidence"], evidence
    ))
    by_address = {row["address"]: row["values"] for row in resources}
    for logical, address in FIXED_JOB_TERRAFORM_ADDRESSES.items():
        values = by_address[address]
        if logical in {"coordinator", "publisher", "rbac_validator"}:
            values["name"] = f"tenant-two-{logical.replace('_', '-')}"
        values["resource_group_name"] = group
        values["id"] = (
            f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/{group}"
            f"/providers/Microsoft.App/jobs/{values['name']}"
        )
    coordinator = by_address[FIXED_JOB_TERRAFORM_ADDRESSES["coordinator"]]
    coordinator["template"][0]["container"][0]["env"].append({
        "name": "SOURCE_SECRET", "secret_name": "reviewed-secret",
    })
    return plan


def _portable_qualification(plan: dict) -> dict:
    from scripts.collect_ontology_deployment_evidence import _terraform_job_projection
    from scripts.validate_ontology_discovery_live import (
        FIXED_JOB_TERRAFORM_ADDRESSES,
        _full_opaque,
    )

    result = validate_saved_plan(
        plan,
        environment="validation",
        expected_image_digests={"api": API_DIGEST, "web": WEB_DIGEST},
    )
    resources = {
        row["address"]: row["values"]
        for row in plan["planned_values"]["root_module"]["resources"]
    }
    hashes = {
        logical: _full_opaque(_terraform_job_projection(resources[address]))
        for logical, address in FIXED_JOB_TERRAFORM_ADDRESSES.items()
        if logical != "evidence"
    }
    return {
        "schema_version": "2.0.0",
        "status": "qualified",
        "qualification_mode": "read_only_live_validation",
        "generated_at": "2026-11-07T00:00:00+00:00",
        "plans": {"validation": result},
        "live": {
            "applied": False,
            "no_runtime_job_start_grants": True,
            "deployment_principal_fixture_access": True,
            "api_apps_identity": True,
            "api_has_no_publisher_credential": True,
            "reviewed_plan_matches_live": True,
            "coordinator_tag_hash": "sha256:" + "d" * 64,
            "template_hashes_before": hashes,
            "template_hashes_after": dict(hashes),
            "root_hashes": {
                name: value for name, value in result["root_hashes"].items()
                if name != "coordinator_connection"
            },
            "image_digests": {
                **{name: API_DIGEST for name in hashes},
                "api": API_DIGEST,
                "web": WEB_DIGEST,
            },
        },
    }


def _portable_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict):
    from scripts import validate_ontology_discovery_live as live

    evidence = _portable_qualification(plan)
    plan_path = tmp_path / "reviewed-plan.json"
    plan_path.write_text(json.dumps(plan))
    plan_path.chmod(0o600)
    evidence_path = tmp_path / "qualification.json"
    evidence_path.write_text(json.dumps(evidence))
    resources = {
        row["address"]: row["values"]
        for row in plan["planned_values"]["root_module"]["resources"]
    }
    state = {
        logical: copy.deepcopy(resources[address])
        for logical, address in live.FIXED_JOB_TERRAFORM_ADDRESSES.items()
    }
    monkeypatch.setattr(live, "_current_terraform_job_values", lambda: state)
    monkeypatch.setattr(
        live, "_run_isolated_az_json",
        lambda *_args, **_kwargs: {"tenantId": TENANT_ID, "id": SUBSCRIPTION_ID},
    )
    contract = live.load_plan19_deployment_contract(evidence_path)
    contexts = live.AzureContexts(deployer=tmp_path)

    def resolve():
        return live._reviewed_job_registry(
            plan_path=plan_path,
            evidence_path=evidence_path,
            contract=contract,
            contexts=contexts,
        )

    return resolve, state, plan_path, evidence_path


def _live_reviewed_job(values: dict) -> dict:
    container = values["template"][0]["container"][0]
    rows = [
        {
            "name": row["name"],
            **(
                {"secretRef": row["secret_name"]}
                if row.get("secret_name")
                else {"value": row.get("value") or ""}
            ),
        }
        for row in container.get("env") or []
    ]
    return {
        "id": values["id"],
        "name": values["name"],
        "identity": {
            "type": "UserAssigned",
            "userAssignedIdentities": {
                identity: {} for identity in values["identity"][0]["identity_ids"]
            },
        },
        "properties": {
            "configuration": {
                "triggerType": "Manual",
                "replicaTimeout": values["replica_timeout_in_seconds"],
                "replicaRetryLimit": values["replica_retry_limit"],
                "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
            },
            "template": {"containers": [{
                "name": container["name"],
                "image": container["image"],
                "command": container["command"],
                "args": container["args"],
                "env": rows,
                "resources": {
                    "cpu": container.get("cpu"),
                    "memory": container.get("memory"),
                },
            }]},
        },
    }


def test_portable_registry_uses_qualified_plan_and_scoped_fixed_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import validate_ontology_discovery_live as live

    resolve, state, _, _ = _portable_registry(
        tmp_path, monkeypatch, _portable_review_plan()
    )
    registry = resolve()
    job = registry.jobs["coordinator"]
    assert job.name == "tenant-two-coordinator"
    assert job.secret_refs == (("SOURCE_SECRET", "reviewed-secret"),)
    response = _live_reviewed_job(state["coordinator"])
    calls = []

    def fake_az(command, **_kwargs):
        calls.append(command)
        if command[2:4] == ["job", "show"]:
            return response
        if command[2:4] == ["job", "start"]:
            return {"name": "execution"}
        if command[2:5] == ["job", "execution", "list"]:
            return [{"name": "execution", "properties": {"status": "Succeeded"}}]
        raise AssertionError(command)

    monkeypatch.setattr(live, "_run_isolated_az_json", fake_az)
    monkeypatch.setattr(live, "_run_isolated_az_text", lambda *_args, **_kwargs: "done")
    result = live.run_fixed_job(
        resource_group=registry.resource_group,
        job_name=job.name,
        expected_template_hash=job.template_hash,
        azure_config_dir=tmp_path,
        max_wait_seconds=1,
        registry=registry,
    )
    start = next(command for command in calls if command[2:4] == ["job", "start"])
    assert start[start.index("--subscription") + 1] == SUBSCRIPTION_ID
    assert start[start.index("--name") + 1] == job.name
    assert not set(start) & {"--command", "--args", "--env-vars", "--image"}
    assert result["template"]["before"] == job.template_hash

    for group, name in (("other-rg", job.name), (registry.resource_group, "other-job")):
        with pytest.raises(live.EvidenceError, match="reviewed deployment registry"):
            live.build_job_start_command(
                resource_group=group, job_name=name, registry=registry
            )


@pytest.mark.parametrize(
    "change",
    ["plan", "permissions", "tenant", "subscription", "state-id", "state-identity", "state-template"],
)
def test_portable_registry_rejects_stale_or_unreviewed_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    from scripts import validate_ontology_discovery_live as live

    resolve, state, plan_path, _ = _portable_registry(
        tmp_path, monkeypatch, _portable_review_plan()
    )
    if change == "plan":
        payload = json.loads(plan_path.read_text())
        payload["variables"]["tenant_id"]["value"] = "11111111-1111-1111-1111-111111111111"
        plan_path.write_text(json.dumps(payload))
    elif change == "permissions":
        plan_path.chmod(0o644)
    elif change in {"tenant", "subscription"}:
        account = {"tenantId": TENANT_ID, "id": SUBSCRIPTION_ID}
        account["tenantId" if change == "tenant" else "id"] = (
            "11111111-1111-1111-1111-111111111111"
        )
        monkeypatch.setattr(live, "_run_isolated_az_json", lambda *_a, **_kw: account)
    elif change == "state-id":
        state["coordinator"]["id"] = state["coordinator"]["id"].replace(
            "portable-validation-rg", "other-rg"
        )
    elif change == "state-identity":
        state["coordinator"]["identity"][0]["identity_ids"] = ["/identities/other"]
    else:
        state["coordinator"]["template"][0]["container"][0]["args"] = ["other"]
    with pytest.raises(live.EvidenceError):
        resolve()


@pytest.mark.parametrize(
    "change",
    ["resource-id", "identity", "secret-ref", "duplicate-env", "template", "mount", "init"],
)
def test_portable_start_rejects_live_job_drift_before_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    from scripts import validate_ontology_discovery_live as live

    resolve, state, _, _ = _portable_registry(
        tmp_path, monkeypatch, _portable_review_plan()
    )
    registry = resolve()
    reviewed = registry.jobs["coordinator"]
    response = _live_reviewed_job(state["coordinator"])
    container = response["properties"]["template"]["containers"][0]
    if change == "resource-id":
        response["id"] = response["id"].replace("portable-validation-rg", "other-rg")
    elif change == "identity":
        response["identity"]["userAssignedIdentities"] = {"/identities/other": {}}
    elif change == "secret-ref":
        next(row for row in container["env"] if row["name"] == "SOURCE_SECRET")["secretRef"] = "other"
    elif change == "duplicate-env":
        container["env"].append(dict(container["env"][0]))
    elif change == "mount":
        container["volumeMounts"] = [{"volumeName": "unreviewed", "mountPath": "/data"}]
    elif change == "init":
        response["properties"]["template"]["initContainers"] = [{"name": "unreviewed"}]
    else:
        container["args"] = ["other"]
    calls = []
    monkeypatch.setattr(
        live, "_run_isolated_az_json",
        lambda command, **_kwargs: calls.append(command) or response,
    )
    with pytest.raises(live.EvidenceError):
        live.run_fixed_job(
            resource_group=registry.resource_group,
            job_name=reviewed.name,
            expected_template_hash=reviewed.template_hash,
            azure_config_dir=tmp_path,
            max_wait_seconds=1,
            registry=registry,
        )
    assert calls and all(command[2:4] != ["job", "start"] for command in calls)


@pytest.mark.parametrize("change", ["duplicate", "other-group", "missing-id", "mount", "init"])
def test_portable_registry_rejects_invalid_reviewed_resource_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    from scripts import validate_ontology_discovery_live as live

    plan = _portable_review_plan()
    resources = {
        row["address"]: row["values"]
        for row in plan["planned_values"]["root_module"]["resources"]
    }
    coordinator = resources[live.FIXED_JOB_TERRAFORM_ADDRESSES["coordinator"]]
    publisher = resources[live.FIXED_JOB_TERRAFORM_ADDRESSES["publisher"]]
    if change == "duplicate":
        publisher["name"] = coordinator["name"]
        publisher["id"] = coordinator["id"]
    elif change == "other-group":
        publisher["resource_group_name"] = "other-rg"
    elif change == "missing-id":
        publisher["id"] = ""
    elif change == "mount":
        publisher["template"][0]["container"][0]["volume_mounts"] = [{"name": "unreviewed"}]
    else:
        publisher["template"][0]["init_container"] = [{"name": "unreviewed"}]
    resolve, _, _, _ = _portable_registry(tmp_path, monkeypatch, plan)
    with pytest.raises(live.EvidenceError):
        resolve()


def test_portable_resume_rejects_changed_or_removed_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import asdict, replace

    from scripts import validate_ontology_discovery_live as live

    resolve, _, _, evidence_path = _portable_registry(
        tmp_path, monkeypatch, _portable_review_plan()
    )
    registry = resolve()
    contract = live.load_plan19_deployment_contract(evidence_path)
    monkeypatch.setattr(live, "validate_azure_contexts", lambda: live.AzureContexts(tmp_path))
    monkeypatch.setattr(live, "load_plan19_deployment_contract", lambda _: contract)
    monkeypatch.setattr(live, "_reviewed_job_registry", lambda **_kwargs: registry)
    called = []

    def stage(*_args, **_kwargs):
        called.append(True)
        return {
            "status": "PASS",
            "contract_hash": live._full_opaque(asdict(contract)),
            "release_status": "BLOCKED/PENDING",
        }

    monkeypatch.setattr(live, "_run_preflight_stage", stage)
    monkeypatch.setattr(live, "_run_lifecycle_stage", stage)
    common = [
        "--shadow", "--environment", "validation",
        "--output", str(tmp_path / "output.json"),
        "--resume-file", str(tmp_path / "checkpoint.json"),
        "--deployment-evidence", str(evidence_path),
        "--fail-on-missing-evidence",
    ]
    portable = ["--reviewed-plan-json", str(tmp_path / "reviewed-plan.json")]
    assert live.main([*common, *portable, "--stage", "preflight"]) == 0
    assert len(called) == 1
    registry = replace(registry, plan_digest="sha256:" + "f" * 64)
    assert live.main([*common, *portable, "--stage", "lifecycle"]) == 1
    assert live.main([*common, "--stage", "lifecycle"]) == 1
    assert len(called) == 1


def test_collector_reads_reviewed_job_names_and_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import collect_ontology_deployment_evidence as collector
    from scripts import validate_ontology_discovery_live as live

    plan = _portable_review_plan()
    resources = {
        row["address"]: row["values"]
        for row in plan["planned_values"]["root_module"]["resources"]
    }
    reviewed = {
        ("azurerm_container_app_job", terraform_name): resources[
            live.FIXED_JOB_TERRAFORM_ADDRESSES[logical]
        ]
        for logical, terraform_name in collector._JOB_RESOURCE_NAMES.items()
    }
    live_by_name = {
        values["name"]: _live_reviewed_job(values)
        for values in reviewed.values()
    }
    calls = []

    def fake_az(command):
        calls.append(command)
        assert command[command.index("--subscription") + 1] == SUBSCRIPTION_ID
        return live_by_name[command[command.index("--name") + 1]]

    monkeypatch.setattr(collector, "_run_json", fake_az)
    actual = collector._read_jobs(
        "portable-validation-rg",
        subscription_id=SUBSCRIPTION_ID,
        reviewed_resources=reviewed,
    )
    assert actual["coordinator"]["name"] == "tenant-two-coordinator"
    assert actual["publisher"]["name"] == "tenant-two-publisher"
    assert len(calls) == 5

    live_by_name["tenant-two-coordinator"]["id"] = (
        live_by_name["tenant-two-coordinator"]["id"].replace(
            "portable-validation-rg", "other-rg"
        )
    )
    with pytest.raises(PlanValidationError, match="reviewed target"):
        collector._read_jobs(
            "portable-validation-rg",
            subscription_id=SUBSCRIPTION_ID,
            reviewed_resources=reviewed,
        )
