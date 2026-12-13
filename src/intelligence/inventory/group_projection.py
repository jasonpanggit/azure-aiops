"""Pure grouped-inventory projection helpers shared by every serving implementation.

Nothing here reads a snapshot or a service: the in-memory ``InventoryService`` (the
reconciliation reference), the SQL-served port and the SQL software reader all group,
facet, filter and summarize the same group dictionaries through these functions.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from api.scope import Scope

from .models import SoftwareGroup
from .scope_attribution import scope_dimension_warnings


def qualify_scope(scope: Scope) -> dict[str, Any]:
    """Qualify count semantics without inferring unpublished connection attribution."""
    if scope.values("subscription_connection"):
        return {
            "status": "unsupported",
            "unsupported_dimensions": ["subscription_connection"],
            "reason": "connection_attribution_unavailable",
        }
    return {"status": "supported", "unsupported_dimensions": []}


def scope_warnings(scope: Scope, families: tuple[str, ...] | None = None) -> list[str]:
    """Warnings that derive from the scope alone, identical for every implementation."""
    from .scope_attribution import INVENTORY_FAMILIES

    warnings = scope_dimension_warnings(scope, INVENTORY_FAMILIES if families is None else families)
    if qualify_scope(scope)["status"] == "unsupported":
        warnings.append(
            "Published inventory lacks trusted connection attribution; "
            "empty scoped results do not establish zero resources for this connection."
        )
    return warnings


def status_warnings(statuses: dict[str, dict[str, Any]]) -> list[str]:
    return [
        (
            f"{source} inventory source is {payload['state']}; "
            f"results may be incomplete."
        )
        for source, payload in statuses.items()
        if payload["state"] != "ready"
    ]


def group_lifecycle(group: dict[str, Any]) -> str:
    status = str(group.get("lifecycle_status") or "").casefold()
    if group.get("review_required") or status == "unknown":
        return "review"
    if status in {"eol", "expired"}:
        return "expired"
    days = group.get("days_remaining")
    if days is not None and 0 <= days <= 90:
        return "expiring"
    return "supported"


def group_values(group: dict[str, Any], field: str) -> list[str]:
    if field == "lifecycle":
        return [group_lifecycle(group)]
    if field == "provider":
        return [str(group["resource_type"]).split("/")[0]]
    if field == "sku_tier":
        sku, tier = group.get("sku"), group.get("tier")
        missing = "\u2014"
        return [f"{sku or missing} / {tier or missing}" if sku or tier else "No SKU"]
    value = group.get({"source_type": "source_types", "publisher": "publishers"}.get(field, field))
    return [str(item) for item in (value if isinstance(value, list) else [value]) if item]


def group_page(
    groups: list[dict[str, Any]], offset: int, limit: int | None, query: str,
    filters: dict[str, str], facet_fields: tuple[str, ...], search_fields: tuple[str, ...],
) -> dict[str, Any]:
    if set(filters) - set(facet_fields):
        raise ValueError("Unknown grouped inventory filter")
    facets = {
        field: [
            {"value": value, "count": count}
            for value, count in sorted(Counter(
                value for group in groups for value in set(group_values(group, field))
            ).items())
        ]
        for field in facet_fields
    }
    wanted = query.strip().casefold()
    matching = [
        group for group in groups
        if wanted in " ".join(str(group.get(field) or "") for field in search_fields).casefold()
        and all(
            not value or value.casefold() in {item.casefold() for item in group_values(group, field)}
            for field, value in filters.items()
        )
    ]
    summary = {
        field: sum(int(group.get(field) or 0) for group in matching)
        for field in ("machine_count", "install_count", "unlinked_count", "resource_count")
    }
    summary.update({
        "review_group_count": sum(bool(group.get("review_required")) for group in matching),
        "expired_machine_count": sum(
            int(group.get("machine_count") or 0) for group in matching
            if group_lifecycle(group) == "expired"
        ),
        "expiring_machine_count": sum(
            int(group.get("machine_count") or 0) for group in matching
            if group_lifecycle(group) == "expiring"
        ),
        "provider_count": len({
            str(group["resource_type"]).split("/")[0].casefold()
            for group in matching if group.get("resource_type")
        }),
    })
    return {
        "data": {
            "groups": matching[offset:None if limit is None else offset + limit],
            "facets": facets, "represented_group_count": len(groups), "summary": summary,
        },
        "total": len(matching),
    }


def resource_group_key(row: Any) -> str:
    resource_type = row.resource_type.replace("/", ":")
    return f"{resource_type}|{row.sku or 'Unknown'}|{row.tier or 'Unknown'}"


def paas_group_dicts(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Group resource rows (ordered by casefolded id) by type, SKU and tier, ordered by key.

    Takes any rows exposing ``resource_type``, ``sku`` and ``tier`` so the SQL adapter
    groups exactly as the in-memory service does when it must read text SQL cannot compare.
    """
    grouped: dict[str, list[Any]] = {}
    for row in rows:
        grouped.setdefault(resource_group_key(row), []).append(row)
    return [
        {
            "key": key,
            "resource_type": items[0].resource_type,
            "sku": items[0].sku,
            "tier": items[0].tier,
            "resource_count": len(items),
        }
        for key, items in sorted(grouped.items(), key=lambda pair: pair[0].casefold())
    ]


def family_availability_map(
    *, os_state: str, os_rows: int, software_state: str, software_rows: int, paas_rows: int,
    registry: Any = None,
) -> dict[str, dict[str, Any]]:
    """Per-family availability from generation-global states and row counts."""
    from .registry import default_inventory_registry

    registry = registry or default_inventory_registry()
    base = {
        "os": {
            "family": "os", "state": os_state, "row_count": os_rows,
            "logical_dataset": "inventory/os_observations",
        },
        "software": {
            "family": "software", "state": software_state, "row_count": software_rows,
            "logical_dataset": "inventory/software_observations",
        },
        "paas": {
            "family": "paas", "state": "ready" if paas_rows else "unavailable",
            "row_count": paas_rows, "logical_dataset": "inventory/resource_observations",
        },
    }
    return {
        family.family: base.get(
            family.family,
            {
                "family": family.family, "state": "unavailable", "row_count": 0,
                "logical_dataset": family.logical_dataset,
            },
        )
        for family in registry.families
    }


def make_software_group(key: str, rows: list[Any]) -> SoftwareGroup:
    """One installation group from its rows, in the grain the collections use."""
    selected = rows[0]
    source_types = sorted({row.source_type for row in rows if row.source_type})
    if any(row.join_status == "unlinked" for row in rows):
        source_types.append("unlinked")
    return SoftwareGroup(
        key=key,
        software_name=selected.software_name,
        software_version=selected.software_version,
        install_count=len(rows),
        source_types=tuple(source_types),
        linked_count=sum(row.join_status == "linked" for row in rows),
        unlinked_count=sum(row.join_status == "unlinked" for row in rows),
        publishers=tuple(sorted({row.publisher for row in rows if row.publisher})),
    )


def containment_for(row: dict[str, Any]) -> dict[str, Any]:
    """Subscription and resource-group containment ids derived from one resource row."""
    subscription_id = str(row.get("subscription_id") or "").strip()
    resource_group = str(row.get("resource_group") or "").strip()
    subscription_key = f"/subscriptions/{subscription_id}".casefold() if subscription_id else ""
    resource_group_id = (
        f"{subscription_key}/resourcegroups/{resource_group}".casefold()
        if subscription_key and resource_group
        else ""
    )
    return {
        # Management group ancestry is not carried on resource rows; absent, not fabricated.
        "management_group_id": None,
        "subscription_id": subscription_key or None,
        "resource_group_id": resource_group_id or None,
    }
