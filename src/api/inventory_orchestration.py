"""API-owned inventory orchestration.

This module contains the multi-connection refresh used by API-triggered sync.
It is the single entry point for inventory refresh; the standalone connector
package it replaced has been removed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
from typing import Any

from onboarding.config import ConnectorConfig
from storage.datasets import source_run_binding
from storage.locking import LeaseLostError, RunLock
from storage.renewing_run import renewing_run_lock

logger = logging.getLogger(__name__)

def validate_inventory_product_receipt(publication: Any, source_run: str) -> None:
    """Require a complete receipt for the exact five-table inventory generation."""
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )

    product = publication.get("inventoryProduct") if isinstance(publication, dict) else None
    tables = publication.get("fabricTables") if isinstance(publication, dict) else None
    expected_tables = {contract.physical_name for contract in inventory_product_table_contracts()}
    if (
        not source_run
        or not isinstance(publication, dict)
        or publication.get("status") != "completed"
        or publication.get("sourceRunId") != source_run
        or not isinstance(product, dict)
        or product.get("status") != "completed"
        or product.get("generationId") != source_run
        or not isinstance(tables, list)
        or any(not isinstance(table, str) for table in tables)
        or len(tables) != len(expected_tables)
        or set(tables) != expected_tables
    ):
        raise RuntimeError("Fabric inventory product publication returned an invalid receipt")


def run_inventory_refresh_all_connections(
    config_path: str,
    *,
    fabric_config_path: str = "",
    registry_root: str = "",
    connection_id: str = "",
    require_all_connections: bool = False,
    assert_lock_held: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Refresh, merge, and optionally publish registered connections.

    Scheduled publishers require every connection to succeed before replacing
    shared datasets; API callers retain the existing partial-refresh behavior.
    A caller supplying an ownership check must hold the shared publication
    lease already, including during any preceding acquisition.
    """
    config = ConnectorConfig.load(config_path)
    refresh = partial(
        _run_inventory_refresh_locked,
        config,
        fabric_config_path=fabric_config_path,
        registry_root=registry_root,
        connection_id=connection_id,
        require_all_connections=require_all_connections,
    )
    if assert_lock_held is not None:
        return refresh(assert_lock_held=assert_lock_held)
    with renewing_run_lock(RunLock(config.output_dir)) as lock:
        return refresh(assert_lock_held=lock.assert_held)


def _run_inventory_refresh_locked(
    config: ConnectorConfig,
    *,
    fabric_config_path: str,
    registry_root: str,
    connection_id: str,
    require_all_connections: bool,
    assert_lock_held: Callable[[], None],
) -> dict[str, Any]:
    from onboarding.credentials import CredentialResolver, default_secret_provider
    from onboarding.registry import ConnectionRegistry
    from onboarding.runtime import build_connection_inventory_pipeline

    assert_lock_held()
    root = registry_root or str(config.output_dir)
    registry = ConnectionRegistry(root)
    if connection_id:
        connections = [registry.get(connection_id)]
        if not connections[0].is_active:
            raise RuntimeError(f"Connection '{connection_id}' is disabled")
    else:
        connections = registry.list(include_disabled=False)
    if not connections:
        raise RuntimeError("No active subscription connections are registered")
    resolver = CredentialResolver(provider=default_secret_provider())
    connection_output_dirs: dict[str, str] = {}
    connection_results: dict[str, Any] = {}
    max_workers = max(1, min(config.max_query_workers, len(connections)))
    started = time.monotonic()

    def refresh_connection(connection) -> tuple[str, str, dict[str, Any]]:
        connection_started = time.monotonic()
        try:
            pipeline = build_connection_inventory_pipeline(config, connection, resolver)
            result = pipeline.refresh(assert_source_lock_held=assert_lock_held)
        except LeaseLostError:
            raise
        except Exception as exc:  # noqa: BLE001 - isolate one connection's failure
            outcome = {"status": "failed", "error": str(exc)}
            output_dir = ""
        else:
            try:
                inventory_run, inventory_hash = source_run_binding(result.manifest)
            except (TypeError, ValueError) as exc:
                return (
                    connection.connection_id,
                    "",
                    {
                        "status": "failed",
                        "error": "Inventory acquisition did not provide a valid source generation",
                        "_duration_seconds": round(time.monotonic() - connection_started, 3),
                        "_cause": str(exc),
                    },
                )
            outcome = {
                "status": "completed",
                "manifest": result.manifest,
                "_inventory_source_run": inventory_run,
                "_inventory_manifest_hash": inventory_hash,
                "_inventory_source_identity": {
                    "tenantId": connection.tenant_id,
                    "subscriptionId": connection.subscription_id,
                },
            }
            # DatasetStore.root is fsspec's scheme-less internal path for
            # remote stores. Preserve the configured URI so the merge opens
            # OneLake rather than treating that path as a local directory.
            output_dir = str(getattr(pipeline.store, "uri_root", pipeline.store.root))
        return (
            connection.connection_id,
            output_dir,
            {
                **outcome,
                "_duration_seconds": round(time.monotonic() - connection_started, 3),
            },
        )

    # Acquisition is independently scoped per connection, so it can run in
    # parallel. Merge and Fabric publication below remain single-writer steps.
    with ThreadPoolExecutor(
        max_workers=max_workers, thread_name_prefix="inventory-connection"
    ) as executor:
        futures = [
            executor.submit(refresh_connection, connection)
            for connection in connections
        ]
        for future in as_completed(futures):
            connection_id, output_dir, outcome = future.result()
            connection_output_dirs[connection_id] = output_dir
            connection_results[connection_id] = outcome

    assert_lock_held()
    inventory_source_runs: dict[str, str] = {}
    inventory_manifest_hashes: dict[str, str] = {}
    inventory_source_identities: dict[str, dict[str, str]] = {}
    for result_id, outcome in connection_results.items():
        outcome.pop("_cause", None)
        run = outcome.pop("_inventory_source_run", None)
        manifest_hash = outcome.pop("_inventory_manifest_hash", None)
        identity = outcome.pop("_inventory_source_identity", None)
        if isinstance(run, str):
            inventory_source_runs[result_id] = run
        if isinstance(manifest_hash, str):
            inventory_manifest_hashes[result_id] = manifest_hash
        if isinstance(identity, dict):
            inventory_source_identities[result_id] = identity
        duration = outcome.pop("_duration_seconds", None)
        if duration is not None:
            logger.info("inventory_connection_refresh duration_seconds=%s", duration)
    logger.info(
        "inventory_connections_refresh duration_seconds=%s connections=%s workers=%s",
        round(time.monotonic() - started, 3),
        len(connections),
        max_workers,
    )

    succeeded = [
        connection_id
        for connection_id, outcome in connection_results.items()
        if outcome["status"] == "completed"
    ]
    if not succeeded:
        return {"status": "failed", "connections": connection_results}
    if require_all_connections and len(succeeded) != len(connections):
        return {"status": "partial", "connections": connection_results}

    from intelligence.inventory.combine import (
        publish_combined_inventory_product,
        publish_combined_inventory_snapshot,
    )

    assert_lock_held()
    combined_manifest = publish_combined_inventory_snapshot(
        connection_output_dirs,
        config.output_dir,
        connection_ids=succeeded,
        source_run_ids={name: inventory_source_runs[name] for name in succeeded},
        source_manifest_hashes={
            name: inventory_manifest_hashes[name] for name in succeeded
        },
        source_connection_identities={
            name: inventory_source_identities[name] for name in succeeded
        },
        assert_lock_held=assert_lock_held,
    )
    inventory_publication: dict[str, Any] | None = None
    if fabric_config_path:
        combined_run, combined_hash = source_run_binding(combined_manifest)
        inventory_publication = publish_combined_inventory_product(
            config.output_dir,
            fabric_config_path,
            source_run_id=combined_run,
            expected_manifest_hash=combined_hash,
            assert_lock_held=assert_lock_held,
        )
        validate_inventory_product_receipt(inventory_publication, combined_run)
    assert_lock_held()
    return {
        "status": "completed" if len(succeeded) == len(connections) else "partial",
        "connections": connection_results,
        "combined_manifest": combined_manifest,
        "inventory_publication": inventory_publication,
        "fabric_publication": inventory_publication,
    }
