from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionSuccess,
    successful_rows_by_query,
)
from storage.datasets import DatasetStore
from storage.locking import RunLock
from storage.renewing_run import renewing_run_lock

from .fabric_publication import InventoryFabricPublisher
from .models import SoftwareObservation, _subscription_from_id
from .normalization import normalize_os_inventory, normalize_paas_resources
from .software_normalization import normalize_configuration_data
from .sources.arg import (
    InventoryQuerySpec,
    inventory_log_analytics_workspace_specs,
    inventory_os_specs,
    inventory_resource_specs,
)
from .sources.logs import fetch_software_inventory


def _checked_query_rows(
    results: Any,
    specs: Sequence[InventoryQuerySpec],
    subscriptions: Sequence[str],
    connection_id: str,
) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(results, Mapping):
        raise TypeError("Inventory acquisition returned an invalid query batch")
    expected_names = {spec.name for spec in specs}
    if len(expected_names) != len(specs) or set(results) != expected_names:
        raise RuntimeError("Inventory acquisition query outcomes do not match requested queries")

    typed = [
        isinstance(result, (AcquisitionSuccess, AcquisitionFailure))
        for result in results.values()
    ]
    if any(typed) and not all(typed):
        raise TypeError("Inventory acquisition returned mixed query result formats")
    if all(typed):
        expected_scope = {str(value).strip().casefold() for value in subscriptions}
        for name, result in results.items():
            if result.query_name != name or result.source_family != name:
                raise RuntimeError("Inventory acquisition query identity does not match")
            scope = {str(value).strip().casefold() for value in result.scope}
            if not scope or scope != expected_scope:
                raise RuntimeError("Inventory acquisition scope does not match")
            if result.connection_id.strip().casefold() != connection_id.strip().casefold():
                raise RuntimeError("Inventory acquisition connection does not match")
            if isinstance(result, AcquisitionSuccess) and result.paging.provider_count_conflict:
                raise RuntimeError(
                    f"Inventory query '{name}' returned conflicting provider counts"
                )
        return successful_rows_by_query(results)

    if any(
        not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows)
        for rows in results.values()
    ):
        raise TypeError("Inventory acquisition returned an invalid query result format")
    return {
        name: [dict(row) for row in rows]
        for name, rows in results.items()
    }


def _previous_software_scope(status_rows: list[dict[str, Any]]) -> set[str]:
    if len(status_rows) != 1 or status_rows[0].get("source_type") != "logs":
        raise RuntimeError("Previous software inventory has no unambiguous source status")
    scope = status_rows[0].get("requested_scope")
    subscriptions = scope.get("subscription") if isinstance(scope, Mapping) else None
    if (
        not isinstance(scope, Mapping)
        or set(scope) != {"subscription"}
        or not isinstance(subscriptions, (list, tuple))
        or not subscriptions
        or any(not isinstance(value, str) or not value.strip() for value in subscriptions)
    ):
        raise RuntimeError("Previous software inventory has no valid subscription scope")
    return {value.strip().casefold() for value in subscriptions}


@dataclass(frozen=True)
class InventoryRefreshResult:
    manifest: dict[str, Any]
    fabric_tables: dict[str, list[dict[str, Any]]]


class InventoryPipeline:
    """Inventory-owned refresh pipeline for OS/software compatibility datasets."""

    def __init__(
        self,
        config: Any,
        *,
        source: Any,
        logs_client: Any = None,
        store: DatasetStore | None = None,
        publisher: InventoryFabricPublisher | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.source = source
        self.logs_client = logs_client
        self.clock = clock or (lambda: datetime.now(UTC))
        self.store = store or DatasetStore(
            config.output_dir,
            retain_raw_queries=getattr(config, "retain_raw_queries", False),
        )
        self.publisher = publisher or InventoryFabricPublisher(self.store)

    def refresh(
        self, *, assert_source_lock_held: Callable[[], None] | None = None
    ) -> InventoryRefreshResult:
        """Refresh inventory under the connection and optional source leases."""
        if assert_source_lock_held is not None:
            assert_source_lock_held()
        with renewing_run_lock(RunLock(self.config.output_dir)) as lock:
            if assert_source_lock_held is None:
                return self._refresh_locked(assert_lock_held=lock.assert_held)

            def assert_locks_held() -> None:
                assert_source_lock_held()
                lock.assert_held()

            return self._refresh_locked(assert_lock_held=assert_locks_held)

    def _refresh_locked(self, *, assert_lock_held: Callable[[], None]) -> InventoryRefreshResult:
        with self.store.fenced(assert_lock_held):
            return self._refresh_with_fenced_source(assert_lock_held=assert_lock_held)

    def _refresh_with_fenced_source(
        self, *, assert_lock_held: Callable[[], None]
    ) -> InventoryRefreshResult:
        started = self.clock().astimezone(UTC).replace(microsecond=0)
        subscriptions = list(getattr(self.config, "subscriptions", ()))
        if not subscriptions:
            discovered = self.source.list_subscriptions()
            subscriptions = [
                str(item.get("subscriptionId") or item.get("id") or "")
                for item in discovered
                if item.get("subscriptionId") or item.get("id")
            ]
        if not subscriptions:
            raise RuntimeError("No Azure subscriptions were returned by Azure inventory source")

        law_specs = inventory_log_analytics_workspace_specs()
        specs = [*inventory_os_specs(), *inventory_resource_specs(), *law_specs]
        query_results = _checked_query_rows(
            self.source.fetch(specs, subscriptions),
            specs,
            subscriptions,
            str(getattr(self.config, "connection_context", {}).get("connection_id") or ""),
        )
        requested_scope = {"subscription": sorted(subscriptions)}
        for spec in specs:
            for row in query_results.get(spec.name, []):
                row.setdefault("query_version", spec.version)
                row.setdefault("requested_scope", requested_scope)
                row.setdefault("provider_status", "ok")

        run_id = str(uuid.uuid4())
        observed = _iso(started)
        os_rows, os_status = normalize_os_inventory(
            query_results,
            observed,
            run_id=run_id,
            requested_scope=requested_scope,
        )
        discovered_law_workspaces = query_results["inventory_log_analytics_workspaces"]
        software_rows, software_status = fetch_software_inventory(
            self.logs_client,
            subscriptions,
            started,
            discovered_workspaces=discovered_law_workspaces,
        )
        software_observations = normalize_configuration_data(
            software_rows,
            os_rows,
            observed_at=observed,
        )
        staged_software_count = len(software_observations)
        if software_status["state"] != "ready":
            previous = self.store.read_datasets(
                ("inventory/software_observations", "inventory/software_source_status")
            )
            previous_rows = previous["inventory/software_observations"]
            if previous_rows:
                previous_scope = _previous_software_scope(
                    previous["inventory/software_source_status"]
                )
                current_scope = {value.strip().casefold() for value in subscriptions}
                if previous_scope != current_scope:
                    raise RuntimeError(
                        "Cannot replace software inventory after its subscription scope "
                        "changed while acquisition is incomplete"
                    )
                retained = [
                    SoftwareObservation.from_mapping(row) for row in previous_rows
                ]
                for row in retained:
                    declared = row.subscription_id.strip().casefold()
                    embedded = _subscription_from_id(row.resource_id).strip().casefold()
                    if (
                        (declared and declared not in current_scope)
                        or (embedded and embedded not in current_scope)
                        or (declared and embedded and declared != embedded)
                    ):
                        raise RuntimeError(
                            "Previous software inventory contains an out-of-scope observation"
                        )
                software_observations = retained
                software_status["observed_at"] = max(
                    row.observed_at for row in retained
                )
        software_dataset = [row.to_dict() for row in software_observations]
        software_status["row_count"] = staged_software_count
        resource_rows = normalize_paas_resources(
            query_results.get("inventory_resources", []),
            observed,
            run_id=run_id,
        )

        assert_lock_held()
        manifest = self.publisher.publish(
            {
                "inventory/os_observations": os_rows,
                "inventory/source_status": os_status,
                "inventory/software_observations": software_dataset,
                "inventory/software_source_status": [software_status],
                "inventory/resource_observations": resource_rows,
            },
            query_results=query_results,
            run_metadata={
                "runId": run_id,
                "startedAt": observed,
                "subscriptions": sorted(subscriptions),
                "queryVersion": "1.0.0",
                "status": "completed",
            },
            assert_lock_held=assert_lock_held,
        )
        return InventoryRefreshResult(manifest=manifest, fabric_tables=self.publisher.fabric_tables)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat()


__all__ = ["InventoryPipeline", "InventoryRefreshResult"]
