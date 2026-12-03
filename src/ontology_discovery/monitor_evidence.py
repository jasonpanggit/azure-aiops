"""Bounded, inventory-bound Azure Monitor dependency evidence acquisition."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, TypeAlias
from urllib.parse import urlsplit

from onboarding.monitor_logs import validate_workspace_id
from ontology.subscription_connection import SubscriptionConnection

_MAX_MONITOR_WORKSPACES = 20
_MAX_APP_DEPENDENCY_ROWS = 25_000
_MONITOR_ROLE_TAG = "aiops.monitorAppRoleNames"
_MAX_MONITOR_ROLES_PER_RESOURCE = 32
_ENDPOINT_KEYS = frozenset(
    {
        "defaulthostname",
        "dnsname",
        "fqdn",
        "fullyqualifieddomainname",
        "hostnames",
        "hostname",
        "privatefqdn",
        "publicfqdn",
    }
)

MonitorBindingMap: TypeAlias = Mapping[str, str | Iterable[str]]
MonitorIdentityBindings: TypeAlias = Mapping[str, MonitorBindingMap]


def read_application_dependency_rows(
    connection: SubscriptionConnection,
    *,
    logs_client: Any,
    inventory_records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    """Query AppDependencies only from linked workspaces in this subscription.

    ``None`` means no in-scope workspace-based Application Insights source was
    found. Unresolved linked workspaces and query/authentication failures are
    deliberately propagated to the caller.
    """

    workspace_ids = _linked_workspace_ids(connection, inventory_records)
    if not workspace_ids:
        return None
    if len(workspace_ids) > _MAX_MONITOR_WORKSPACES:
        raise RuntimeError("monitor_dependency_workspace_limit_exceeded")
    query = getattr(logs_client, "query_application_dependencies", None)
    if not callable(query):
        raise TypeError("monitor_dependency_reader_unavailable")

    rows: list[dict[str, Any]] = []
    for workspace_id in workspace_ids:
        result = query(workspace_id)
        if not isinstance(result, (list, tuple)):
            raise TypeError("monitor_dependency_query_rows_invalid")
        if len(rows) + len(result) > _MAX_APP_DEPENDENCY_ROWS:
            raise RuntimeError("monitor_dependency_row_limit_exceeded")
        for row in result:
            if not isinstance(row, Mapping):
                raise TypeError("monitor_dependency_query_row_invalid")
            rows.append(dict(row))
    return rows


def build_monitor_identity_bindings(
    connection: SubscriptionConnection,
    monitor_rows: Sequence[Mapping[str, Any]] | None,
    inventory_records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, list[str]]]:
    """Bind role and target labels through exact in-scope inventory identities.

    ``AppRoleName`` is authorized only by the explicit
    ``aiops.monitorAppRoleNames`` tag (a role name or JSON list of role names)
    on an in-scope Application Insights component; projection then requires
    that binding to match the row's ``_ResourceId``. Role and target bindings
    occupy distinct namespaces. Targets are bound only by exact ARM resource ID
    or exact known endpoint properties. Ambiguous labels retain all candidates
    so projection abstains.
    """

    return _build_monitor_identity_bindings(
        connection.subscription_id, monitor_rows, inventory_records
    )


def _build_monitor_identity_bindings(
    subscription_id: str,
    monitor_rows: Sequence[Mapping[str, Any]] | None,
    inventory_records: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, list[str]]]:
    subscription_id = subscription_id.casefold()
    scoped_ids: set[str] = set()
    target_index: dict[str, set[str]] = defaultdict(set)
    role_index: dict[str, set[str]] = defaultdict(set)
    for row in inventory_records:
        payload = _payload(row)
        resource_id = _resource_id(row, payload)
        if not resource_id or _resource_subscription_id(row, payload, resource_id) != subscription_id:
            continue
        scoped_ids.add(resource_id)
        target_index[resource_id].add(resource_id)
        properties = _value(payload, "properties")
        if isinstance(properties, Mapping):
            for alias in _endpoint_aliases(properties):
                target_index[alias].add(resource_id)
        if _resource_type(row, payload) == "microsoft.insights/components":
            for role in _monitor_role_names(_value(payload, "tags")):
                role_index[role].add(resource_id)

    roles: dict[str, set[str]] = defaultdict(set)
    targets: dict[str, set[str]] = defaultdict(set)
    for row in monitor_rows or ():
        row_subscription = str(row.get("_SubscriptionId") or "").strip().casefold()
        if row_subscription and row_subscription != subscription_id:
            continue
        emitter_id = str(row.get("_ResourceId") or "").strip().casefold()
        if emitter_id not in scoped_ids:
            continue
        role = _normalize_role(row.get("AppRoleName"))
        if role and emitter_id in role_index.get(role, set()):
            roles[role].update(role_index[role])
        target = _normalize_target(row.get("Target"))
        if target:
            target_ids = target_index.get(target, set())
            if target_ids:
                targets[target].update(target_ids)

    return {
        "roles": {label: sorted(ids) for label, ids in sorted(roles.items())},
        "targets": {label: sorted(ids) for label, ids in sorted(targets.items())},
    }


def _linked_workspace_ids(
    connection: SubscriptionConnection,
    inventory_records: Sequence[Mapping[str, Any]],
) -> list[str]:
    subscription_id = connection.subscription_id.casefold()
    linked_resource_ids: set[str] = set()
    workspaces: dict[str, object] = {}
    for row in inventory_records:
        payload = _payload(row)
        resource_id = _resource_id(row, payload)
        if not resource_id or _resource_subscription_id(row, payload, resource_id) != subscription_id:
            continue
        resource_type = _resource_type(row, payload)
        properties = _value(payload, "properties")
        if not isinstance(properties, Mapping):
            continue
        if resource_type == "microsoft.insights/components":
            workspace_resource_id = _value(properties, "workspaceResourceId")
            if workspace_resource_id is None or workspace_resource_id == "":
                continue
            if not isinstance(workspace_resource_id, str):
                raise RuntimeError("monitor_dependency_linked_workspace_invalid")
            workspace_resource_id = workspace_resource_id.strip().casefold()
            if not workspace_resource_id:
                continue
            workspace_subscription = _resource_subscription_id({}, {}, workspace_resource_id)
            if not workspace_subscription:
                raise RuntimeError("monitor_dependency_linked_workspace_invalid")
            if workspace_subscription == subscription_id:
                linked_resource_ids.add(workspace_resource_id)
        elif resource_type == "microsoft.operationalinsights/workspaces":
            workspaces[resource_id] = (
                row.get("workspace_id")
                or row.get("workspaceId")
                or _value(properties, "customerId")
            )
    workspace_ids: set[str] = set()
    for resource_id in sorted(linked_resource_ids):
        workspace_id = workspaces.get(resource_id)
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise RuntimeError("monitor_dependency_linked_workspace_unresolved")
        try:
            validated = validate_workspace_id(workspace_id.strip())
        except ValueError as exc:
            raise RuntimeError("monitor_dependency_linked_workspace_invalid") from exc
        workspace_ids.add(validated)
    return sorted(workspace_ids, key=str.casefold)


def _monitor_role_names(value: Any) -> set[str]:
    if not isinstance(value, Mapping):
        return set()
    raw = next(
        (
            item
            for key, item in value.items()
            if str(key).casefold() == _MONITOR_ROLE_TAG.casefold()
        ),
        None,
    )
    if not isinstance(raw, str) or not raw.strip():
        return set()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = raw
    candidates = [parsed] if isinstance(parsed, str) else parsed
    if (
        not isinstance(candidates, list)
        or not candidates
        or len(candidates) > _MAX_MONITOR_ROLES_PER_RESOURCE
        or any(not isinstance(item, str) for item in candidates)
    ):
        return set()
    return {
        label.casefold()
        for item in candidates
        if (label := item.strip()) and len(label) <= 128
    }


def _resource_type(row: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    return str(
        row.get("resource_type")
        or row.get("resourceType")
        or _value(payload, "type")
        or ""
    ).strip().casefold()


def _endpoint_aliases(payload: Mapping[str, Any]) -> set[str]:
    aliases: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                if str(key).casefold() in _ENDPOINT_KEYS:
                    for candidate in _strings(item):
                        normalized = _normalize_target(candidate)
                        if normalized:
                            aliases.add(normalized)
                if isinstance(item, (Mapping, list, tuple)):
                    visit(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                visit(item)

    visit(payload)
    return aliases


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for value_item in value for item in _strings(value_item)]
    return []


def _normalize_role(value: object) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _normalize_target(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    lowered = text.casefold().rstrip("/")
    if lowered.startswith("/subscriptions/"):
        return lowered
    try:
        parsed = urlsplit(text if "://" in text else f"//{text}")
        hostname = parsed.hostname
    except ValueError:
        hostname = None
    return str(hostname or lowered).rstrip(".").casefold()


def _resource_id(row: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    return str(row.get("resource_id") or row.get("id") or _value(payload, "id") or "").strip().casefold()


def _resource_subscription_id(
    row: Mapping[str, Any], payload: Mapping[str, Any], resource_id: str
) -> str:
    supplied = str(
        row.get("subscription_id")
        or row.get("subscriptionId")
        or _value(payload, "subscriptionId")
        or ""
    ).strip()
    segments = [segment for segment in resource_id.split("/") if segment]
    lowered = [segment.casefold() for segment in segments]
    derived = ""
    if "subscriptions" in lowered:
        index = lowered.index("subscriptions")
        if index + 1 < len(segments):
            derived = segments[index + 1].casefold()
    supplied = supplied.casefold()
    if supplied and derived and supplied != derived:
        return ""
    return supplied or derived


def _payload(row: Mapping[str, Any]) -> Mapping[str, Any]:
    value = row.get("payload_json", row.get("payload", row))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, Mapping) else {}


def _value(mapping: Mapping[str, Any], key: str) -> Any:
    return next(
        (value for name, value in mapping.items() if str(name).casefold() == key.casefold()),
        None,
    )


__all__ = [
    "MonitorBindingMap",
    "MonitorIdentityBindings",
    "build_monitor_identity_bindings",
    "read_application_dependency_rows",
]
