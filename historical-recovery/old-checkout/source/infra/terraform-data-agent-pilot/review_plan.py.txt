"""Check phase-specific Terraform plan changes without displaying plan values."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

IDENTITY = "azurerm_user_assigned_identity.pull"
ROLE = "azurerm_role_assignment.pull"
API = "azurerm_container_app.api[0]"
WEB = "azurerm_container_app.web[0]"
_MAX_PLAN_BYTES = 64 * 1024 * 1024
_ADDRESSES = frozenset({IDENTITY, ROLE, API, WEB})
_PHASE_ADDRESSES = {
    "identity": frozenset({IDENTITY, ROLE}),
    "private": _ADDRESSES,
    "teardown": _ADDRESSES,
}


def _unknown(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_unknown(item) for item in value.values())
    if isinstance(value, list):
        return any(_unknown(item) for item in value)
    return value is not False


def _permitted_drift(drift: object, deleted: set[str]) -> bool:
    if not isinstance(drift, list):
        return False
    seen: set[str] = set()
    for resource in drift:
        if not isinstance(resource, dict) or resource.get("mode") != "managed":
            return False
        address = resource.get("address")
        change = resource.get("change")
        if (
            not isinstance(address, str)
            or address not in {API, WEB}
            or address not in deleted
            or address in seen
            or resource.get("deposed") is not None
            or resource.get("previous_address") is not None
            or not isinstance(change, dict)
            or change.get("actions") != ["update"]
            or not isinstance(change.get("before"), dict)
            or not isinstance(change.get("after"), dict)
            or not isinstance(change.get("after_unknown", {}), dict)
            or _unknown(change.get("after_unknown", {}))
        ):
            return False
        seen.add(address)
        before = {key: value for key, value in change["before"].items() if key != "ingress"}
        after = {key: value for key, value in change["after"].items() if key != "ingress"}
        if before != after:
            return False
    return True


def validate_plan(plan: object, phase: str) -> bool:
    """Return whether a plan satisfies the narrow phase allowlist."""
    expected = _PHASE_ADDRESSES.get(phase)
    if (
        expected is None
        or not isinstance(plan, dict)
        or not isinstance(plan.get("format_version"), str)
        or plan["format_version"].split(".", 1)[0] != "1"
        or plan.get("errored") is not False
        or plan.get("complete") is not True
        or plan.get("applyable") is not True
    ):
        return False
    changes = plan.get("resource_changes")
    if not isinstance(changes, list) or not changes:
        return False
    seen: set[str] = set()
    deleted: set[str] = set()
    changed = False
    for resource in changes:
        if not isinstance(resource, dict) or resource.get("mode") != "managed":
            return False
        address = resource.get("address")
        if (
            not isinstance(address, str)
            or address not in expected
            or address in seen
            or resource.get("deposed") is not None
            or resource.get("previous_address") is not None
        ):
            return False
        seen.add(address)
        change = resource.get("change")
        if not isinstance(change, dict) or change.get("importing") is not None:
            return False
        actions = change.get("actions")
        if actions == ["no-op"]:
            if (
                not isinstance(change.get("before"), dict)
                or change.get("before") != change.get("after")
                or not isinstance(change.get("after_unknown", {}), dict)
                or _unknown(change.get("after_unknown", {}))
            ):
                return False
        elif phase == "teardown" and actions == ["delete"]:
            if (
                not isinstance(change.get("before"), dict)
                or change.get("after") is not None
                or not isinstance(change.get("after_unknown", {}), dict)
                or _unknown(change.get("after_unknown", {}))
            ):
                return False
            deleted.add(address)
            changed = True
            continue
        elif (
            phase in {"identity", "private"}
            and actions == ["create"]
            and (phase != "private" or address in {API, WEB})
        ):
            if change.get("before") is not None or not isinstance(change.get("after"), dict):
                return False
            changed = True
        else:
            return False
        if phase == "private" and address in {API, WEB}:
            if change["after"].get("ingress") != []:
                return False
            unknown = change.get("after_unknown", {})
            if not isinstance(unknown, dict):
                return False
            unknown_ingress = unknown.get("ingress", False)
            if unknown_ingress is not False and unknown_ingress != []:
                return False
    if not changed or (phase != "teardown" and seen != expected):
        return False
    drift = plan.get("resource_drift", [])
    return _permitted_drift(drift, deleted) if phase == "teardown" else drift == []


def main() -> int:
    """Validate a JSON plan on stdin without writing any plan content."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=tuple(_PHASE_ADDRESSES), required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(_MAX_PLAN_BYTES + 1)
        if len(raw) > _MAX_PLAN_BYTES:
            raise ValueError("Plan is too large")
        plan = json.loads(raw)
        valid = validate_plan(plan, args.phase)
    except (ValueError, TypeError, RecursionError, UnicodeError):
        valid = False
    if not valid:
        print("Pilot plan rejected; review the private plan.", file=sys.stderr)
        return 1
    print("Phase allowlist passed; sanitized review and exact-plan hash binding remain required.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
