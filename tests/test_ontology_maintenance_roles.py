import copy
import json

import pytest

from scripts.configure_ontology_maintenance_roles import reconcile_maintenance_roles

APP = "11111111-1111-4111-8111-111111111111"
PRINCIPAL = "22222222-2222-4222-8222-222222222222"


def graph():
    application = {
        "id": "application-object", "appId": APP,
        "appRoles": [
            {"id": value, "value": value, "allowedMemberTypes": ["User"],
             "isEnabled": True, "displayName": value, "description": value,
             "origin": "Application"}
            for value in ("reader", "operator", "admin", "custom")
        ],
    }
    assignments = [{"id": "existing", "principalId": PRINCIPAL, "resourceId": "other", "appRoleId": "unrelated"}]
    writes = []

    def request(method, url, body):
        if method == "PATCH":
            writes.append((method, copy.deepcopy(body)))
            application["appRoles"] = copy.deepcopy(body["appRoles"])
            return {}
        if method == "POST":
            writes.append((method, copy.deepcopy(body)))
            assignments.append({"id": f"assignment-{len(assignments)}", **body})
            return copy.deepcopy(assignments[-1])
        if "/applications" in url:
            return copy.deepcopy(application)
        if "/appRoleAssignments" in url:
            return {"value": copy.deepcopy(assignments)}
        if "appId=" in url:
            return {"id": "resource-object", "appId": APP}
        return {"id": PRINCIPAL}

    return application, assignments, writes, request


def test_additive_roles_preserve_ids_metadata_and_unrelated_assignments():
    application, assignments, writes, request = graph()
    before = copy.deepcopy(application["appRoles"])
    planned = reconcile_maintenance_roles(APP, PRINCIPAL, request=request)
    assert not writes
    assert len(planned["plan"]["assignments_to_add"]) == 2
    result = reconcile_maintenance_roles(APP, PRINCIPAL, request=request, expected_plan_sha256=planned["plan_sha256"])
    assert result["status"] == "APPLIED"
    for role in application["appRoles"]:
        if role["value"] in ("operator", "admin", "custom"):
            expected = next(row for row in before if row["value"] == role["value"])
            expected.pop("origin")
            assert role == expected
    reader = next(role for role in application["appRoles"] if role["value"] == "reader")
    assert reader["id"] == "reader"
    assert reader["allowedMemberTypes"] == ["User", "Application"]
    assert any(row["appRoleId"] == "unrelated" for row in assignments)
    writes.clear()
    planned = reconcile_maintenance_roles(APP, PRINCIPAL, request=request)
    reconcile_maintenance_roles(APP, PRINCIPAL, request=request, expected_plan_sha256=planned["plan_sha256"])
    assert writes == []


@pytest.mark.parametrize("drift", ["disabled", "duplicate", "unknown", "changed"])
def test_unsafe_role_state_fails_before_writes(drift):
    application, _, writes, request = graph()
    planned = reconcile_maintenance_roles(APP, PRINCIPAL, request=request)
    if drift == "disabled":
        application["appRoles"][0]["isEnabled"] = False
    elif drift == "duplicate":
        application["appRoles"].append(copy.deepcopy(application["appRoles"][0]))
    elif drift == "unknown":
        application["appRoles"][0]["unexpected"] = True
    else:
        application["appRoles"][0]["description"] = "concurrent edit"
    with pytest.raises(ValueError):
        reconcile_maintenance_roles(APP, PRINCIPAL, request=request, expected_plan_sha256=planned["plan_sha256"])
    assert writes == []


def test_incomplete_listing_fails_before_writes():
    _, _, writes, request = graph()

    def paged(method, url, body):
        result = request(method, url, body)
        if "/appRoleAssignments" in url:
            result["@odata.nextLink"] = "unreviewed-page"
        return result

    with pytest.raises(ValueError, match="incomplete"):
        reconcile_maintenance_roles(APP, PRINCIPAL, request=paged)
    assert writes == []


@pytest.mark.parametrize(
    ("roles", "expected"),
    [
        ([], ["reader"]),
        (["reader"], ["reader"]),
        (["admin"], []),
        (["operator"], []),
        (["ontology_maintainer"], ["ontology_maintainer"]),
        (["reader", "ontology_maintainer"], ["reader", "ontology_maintainer"]),
    ],
)
def test_maintenance_grant_requires_explicit_asserted_role(monkeypatch, roles, expected):
    from api.runtime import _gateway_grants

    monkeypatch.setenv("AIOPS_API_GATEWAY_GRANTS", json.dumps({
        PRINCIPAL: [
            {"role": role, "scope": {"subscription": ["reviewed-subscription"]}}
            for role in ("reader", "ontology_maintainer")
        ],
    }))
    assert [grant.role for grant in _gateway_grants()(PRINCIPAL, roles)] == expected


def test_maintenance_patch_keeps_existing_live_containers_and_grants():
    from pathlib import Path

    terraform = (Path(__file__).parents[1] / "infra/terraform/foundry.tf").read_text()
    patch = terraform.split(
        'resource "azapi_resource_action" "ontology_maintenance_api_grant" {', 1
    )[1].split("\n# Second project connection:", 1)[0]
    projections = (
        Path(__file__).parents[1] / "infra/terraform/ontology_grant_reconciliation.tf"
    ).read_text()
    assert 'method      = "PATCH"' in patch
    assert "body        = local.ontology_maintenance_api_patch" in patch
    assert "local.ontology_maintenance_reconciled_live_grants" in projections
    assert 'env.name != "AIOPS_API_GATEWAY_GRANTS" ? env' in projections
    assert 'container.name != "api" ? container' in projections
    assert "The proposal-only curator cannot also be the maintenance principal." in patch
    assert 'for role in ["reader", "ontology_maintainer"]' in terraform
    for forbidden in ("secrets", "configuration =", "traffic"):
        assert forbidden not in patch
