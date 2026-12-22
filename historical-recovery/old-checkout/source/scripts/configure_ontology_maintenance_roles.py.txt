"""Reconcile explicit maintenance app roles without replacing unrelated roles."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import subprocess
import uuid
from collections.abc import Callable

GRAPH = "https://graph.microsoft.com/v1.0"
MAINTENANCE_ROLE_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "aiops/roles/ontology_maintainer"))
Request = Callable[[str, str, dict[str, object] | None], dict[str, object]]


def _request(method: str, url: str, body: dict[str, object] | None = None) -> dict[str, object]:
    command = ["az", "rest", "--method", method, "--url", url, "-o", "json"]
    if body is not None:
        command.extend(["--headers", "Content-Type=application/json", "--body", json.dumps(body)])
    result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=120)
    return json.loads(result.stdout) if result.stdout.strip() else {}


def _roles(application: dict[str, object]) -> list[dict[str, object]]:
    roles = application.get("appRoles")
    if not isinstance(roles, list) or not all(isinstance(role, dict) for role in roles):
        raise ValueError("Application roles are unavailable")
    allowed = {"allowedMemberTypes", "description", "displayName", "id", "isEnabled", "value", "origin"}
    result: list[dict[str, object]] = []
    for role in roles:
        if set(role) - allowed or role.get("origin", "Application") != "Application":
            raise ValueError("Unreviewed app role fields or origin")
        result.append({key: copy.deepcopy(value) for key, value in role.items() if key != "origin"})
    if len({role["id"] for role in result}) != len(result):
        raise ValueError("Duplicate app role IDs")
    return result


def reconcile_maintenance_roles(
    application_id: str,
    principal_id: str,
    *,
    expected_plan_sha256: str | None = None,
    request: Request = _request,
) -> dict[str, object]:
    """Plan or apply only reader and explicit maintainer for one service principal.

    Applying requires the SHA-256 from a prior read-only plan. Existing roles and
    assignments are retained; operator/admin Application membership is not added.
    """
    application_id = str(uuid.UUID(application_id))
    principal_id = str(uuid.UUID(principal_id))
    app_url = f"{GRAPH}/applications(appId='{application_id}')"
    application = request("GET", app_url + "?$select=id,appId,appRoles", None)
    resource = request("GET", f"{GRAPH}/servicePrincipals(appId='{application_id}')?$select=id,appId", None)
    principal = request("GET", f"{GRAPH}/servicePrincipals/{principal_id}?$select=id", None)
    if application.get("appId") != application_id or resource.get("appId") != application_id or principal.get("id") != principal_id:
        raise ValueError("Application or service principal identity mismatch")
    roles = _roles(application)
    desired = copy.deepcopy(roles)
    reader = [role for role in desired if role.get("value") == "reader"]
    maintainer = [role for role in desired if role.get("value") == "ontology_maintainer"]
    if len(reader) != 1 or len(maintainer) > 1:
        raise ValueError("Reader or maintainer role is ambiguous")
    if not reader[0].get("isEnabled") or not isinstance(reader[0].get("allowedMemberTypes"), list):
        raise ValueError("Reader role must already be enabled")
    if "Application" not in reader[0]["allowedMemberTypes"]:
        reader[0]["allowedMemberTypes"].append("Application")
    if not maintainer:
        if any(role["id"] == MAINTENANCE_ROLE_ID for role in desired):
            raise ValueError("Maintenance role ID already belongs to another role")
        desired.append({
            "allowedMemberTypes": ["Application"],
            "description": "Explicit non-production ontology reconciliation maintenance.",
            "displayName": "Ontology maintainer",
            "id": MAINTENANCE_ROLE_ID,
            "isEnabled": True,
            "value": "ontology_maintainer",
        })
    else:
        if not maintainer[0].get("isEnabled") or "Application" not in maintainer[0].get("allowedMemberTypes", []):
            raise ValueError("Existing maintenance role does not permit application assignment")
    assignment_url = f"{GRAPH}/servicePrincipals/{principal_id}/appRoleAssignments"
    listing = request("GET", assignment_url, None)
    if listing.get("@odata.nextLink") or not isinstance(listing.get("value"), list):
        raise ValueError("Assignments listing is incomplete")
    current = listing["value"]
    if not all(isinstance(row, dict) and row.get("principalId") == principal_id for row in current):
        raise ValueError("Assignment principal mismatch")
    wanted = [
        {"principalId": principal_id, "resourceId": resource["id"], "appRoleId": role["id"]}
        for role in desired if role.get("value") in {"reader", "ontology_maintainer"}
    ]
    missing = [row for row in wanted if not any(all(old.get(key) == value for key, value in row.items()) for old in current)]
    plan = {"application_object_id": application["id"], "roles_before": roles, "roles_after": desired, "assignments_before": sorted(current, key=lambda row: row["id"]), "assignments_to_add": missing}
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if expected_plan_sha256 is not None:
        if expected_plan_sha256 != digest:
            raise ValueError("Maintenance role plan changed; review a fresh read-only plan")
        latest = request("GET", app_url + "?$select=id,appId,appRoles", None)
        if latest != application:
            raise ValueError("Application changed concurrently")
        if desired != roles:
            request("PATCH", f"{GRAPH}/applications/{application['id']}", {"appRoles": desired})
        if _roles(request("GET", app_url + "?$select=id,appId,appRoles", None)) != desired:
            raise ValueError("App role preservation verification failed")
        for row in missing:
            request("POST", f"{GRAPH}/servicePrincipals/{resource['id']}/appRoleAssignedTo", row)
        verified = request("GET", assignment_url, None)
        if verified.get("@odata.nextLink") or not isinstance(verified.get("value"), list):
            raise ValueError("Assignment verification listing is incomplete")
        for row in [*wanted, *current]:
            if not any(all(result.get(key) == value for key, value in row.items()) for result in verified["value"]):
                raise ValueError("Assignment preservation verification failed")
    return {"status": "APPLIED" if expected_plan_sha256 is not None else "PLANNED", "plan_sha256": digest, "plan": plan}


def main() -> None:
    """Plan by default; apply only against an explicitly reviewed plan hash."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application-id", required=True)
    parser.add_argument("--principal-id", required=True)
    parser.add_argument("--apply-plan-sha256")
    args = parser.parse_args()
    print(json.dumps(reconcile_maintenance_roles(
        args.application_id, args.principal_id,
        expected_plan_sha256=args.apply_plan_sha256,
    ), sort_keys=True))


if __name__ == "__main__":
    main()
