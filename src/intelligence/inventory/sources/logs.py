from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from onboarding.monitor_logs import validate_workspace_id

from ..models import _subscription_from_id


def _valid_subscription_id(value: str, scope: set[str]) -> bool:
    if value in scope:
        return True
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def missing_software_source_status(
    *,
    staged_rows: int,
    observed_at: str = "",
    subscriptions: object = None,
) -> dict[str, Any]:
    """Report absent software acquisition status without claiming completeness."""
    scope = {}
    if (
        isinstance(subscriptions, (list, tuple))
        and subscriptions
        and all(isinstance(value, str) and value.strip() for value in subscriptions)
    ):
        scope = {"subscription": list(subscriptions)}
    return {
        "source_type": "logs",
        "state": "unavailable",
        "observed_at": observed_at or datetime.now(UTC).replace(microsecond=0).isoformat(),
        "query_version": "unknown",
        "row_count": staged_rows,
        "error": "Software source status is missing; acquisition completeness is unknown",
        "workspace_count": 0,
        "requested_scope": scope,
    }


def fetch_software_inventory(
    logs_client: Any,
    subscriptions: list[str],
    started: datetime,
    *,
    discovered_workspaces: list[dict] | None = None,
) -> tuple[list[dict], dict]:
    """Fetch ConfigurationData from the supplied discovered workspaces.

    The caller determines which workspaces are eligible for this connection.
    Rows are restricted to its subscriptions even when a workspace is shared.
    """

    if not subscriptions or any(
        not isinstance(value, str) or not value.strip() for value in subscriptions
    ):
        raise ValueError("Software inventory requires a valid subscription scope")
    subscription_scope = {value.strip().casefold() for value in subscriptions}

    workspace_ids: dict[str, str] = {}
    invalid_workspace = False
    for row in discovered_workspaces or []:
        raw_id = row.get("workspaceId")
        if not isinstance(raw_id, str):
            invalid_workspace = True
            continue
        try:
            workspace_id = validate_workspace_id(raw_id)
        except ValueError:
            invalid_workspace = True
            continue
        workspace_ids.setdefault(workspace_id.casefold(), workspace_id)
    workspaces = tuple(workspace_ids.values())
    discovery_error = (
        "A discovered Log Analytics workspace has a missing or invalid workspace ID"
        if invalid_workspace
        else ""
    )
    requested_scope = {"subscription": sorted(subscriptions)}
    query_version = "inventory-software-v1"
    if not workspaces:
        return [], {
            "source_type": "logs",
            "state": "unavailable",
            "observed_at": started.astimezone().replace(microsecond=0).isoformat(),
            "query_version": query_version,
            "row_count": 0,
            "error": discovery_error or (
                "No eligible Log Analytics workspace was discovered for software inventory "
                "in this connection's scope"
            ),
            "workspace_count": 0,
            "requested_scope": requested_scope,
        }
    if logs_client is None:
        return [], {
            "source_type": "logs",
            "state": "unavailable",
            "observed_at": started.astimezone().replace(microsecond=0).isoformat(),
            "query_version": query_version,
            "row_count": 0,
            "error": "; ".join(
                error for error in ("No Azure Monitor Logs client is configured", discovery_error)
                if error
            ),
            "workspace_count": len(workspaces),
            "requested_scope": requested_scope,
        }

    rows: list[dict] = []
    errors: list[str] = [discovery_error] if discovery_error else []
    ambiguous_scope = False
    for workspace_id in workspaces:
        try:
            result = logs_client.query_configuration_data(workspace_id)
        except Exception as exc:  # noqa: BLE001 - source failures are surfaced in status
            errors.append(f"{workspace_id}: {str(exc).strip() or exc.__class__.__name__}")
        else:
            for row in result:
                declared_value = row.get("_SubscriptionId")
                if declared_value is None or declared_value == "":
                    declared_value = row.get("subscription_id")
                resource_value = row.get("_ResourceId")
                if resource_value is None or resource_value == "":
                    resource_value = row.get("resource_id")
                if (
                    (declared_value is not None and not isinstance(declared_value, str))
                    or (resource_value is not None and not isinstance(resource_value, str))
                ):
                    ambiguous_scope = True
                    continue
                declared = (declared_value or "").strip().casefold()
                resource_id = (resource_value or "").strip()
                embedded = _subscription_from_id(resource_id).strip().casefold()
                if resource_id and (
                    not resource_id.casefold().startswith("/subscriptions/") or not embedded
                ):
                    ambiguous_scope = True
                    continue
                if any(
                    value and not _valid_subscription_id(value, subscription_scope)
                    for value in (declared, embedded)
                ):
                    ambiguous_scope = True
                    continue
                if declared and embedded and declared != embedded:
                    ambiguous_scope = (
                        ambiguous_scope
                        or declared in subscription_scope
                        or embedded in subscription_scope
                    )
                elif not declared and not embedded:
                    ambiguous_scope = True
                elif (declared or embedded) in subscription_scope:
                    rows.append(row)
    if ambiguous_scope:
        errors.append("One or more software rows have ambiguous subscription ownership")
    state = "ready" if not errors else "partial" if rows else "degraded"
    observed = max(
        (
            str(row.get("TimeGenerated") or row.get("time_generated") or "")
            for row in rows
        ),
        default=started.astimezone().replace(microsecond=0).isoformat(),
    )
    return rows, {
        "source_type": "logs",
        "state": state,
        "observed_at": observed,
        "query_version": query_version,
        "row_count": len(rows),
        "error": "; ".join(errors)[:2048],
        "workspace_count": len(workspaces),
        "requested_scope": requested_scope,
    }


__all__ = ["fetch_software_inventory", "missing_software_source_status"]
