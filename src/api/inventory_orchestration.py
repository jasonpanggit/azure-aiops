"""API-owned inventory orchestration.

This module contains the multi-connection refresh shared by API-triggered sync
and the scheduled publisher. The standalone connector package it replaced
has been removed.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING, Any, Literal

from onboarding.config import ConnectorConfig
from storage.datasets import source_run_binding
from storage.fs import is_onelake_uri
from storage.locking import RunLock
from storage.renewing_run import renewing_run_lock

if TYPE_CHECKING:
    from ontology.subscription_connection import SubscriptionConnection

logger = logging.getLogger(__name__)

InventoryPublicationMode = Literal["product", "legacy_full_sync_rollback"]


def select_inventory_publication_path(value: str) -> InventoryPublicationMode:
    """Validate the explicitly selected inventory publication path."""
    if value == "product":
        return "product"
    if value == "legacy_full_sync_rollback":
        return "legacy_full_sync_rollback"
    raise ValueError(f"Unknown inventory publication mode: {value!r}")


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


def _connection_publication_scope(
    connections: list[SubscriptionConnection],
) -> dict[str, str]:
    scope: dict[str, str] = {}
    for connection in connections:
        definition = connection.to_dict()
        definition.pop("sync_state", None)
        definition.pop("health", None)
        scope[connection.connection_id] = json.dumps(
            definition, sort_keys=True, separators=(",", ":")
        )
    return scope


def run_inventory_refresh_all_connections(
    config_path: str,
    *,
    fabric_config_path: str = "",
    registry_root: str = "",
    connection_id: str = "",
) -> dict[str, Any]:
    """Refresh registered connections; Fabric publication requires the full scope."""
    config = ConnectorConfig.load(config_path)
    with renewing_run_lock(RunLock(config.output_dir)) as lock:
        return _run_inventory_refresh_locked(
            config,
            fabric_config_path=fabric_config_path,
            registry_root=registry_root,
            connection_id=connection_id,
            assert_lock_held=lock.assert_held,
        )


def _run_inventory_refresh_locked(
    config: ConnectorConfig,
    *,
    fabric_config_path: str,
    registry_root: str,
    connection_id: str,
    assert_lock_held: Callable[[], None],
    discovery_mode: Literal["manual", "scheduled"] = "manual",
    publication_mode: InventoryPublicationMode = "legacy_full_sync_rollback",
) -> dict[str, Any]:
    """Refresh while the caller owns the renewable source lease."""
    publication_mode = select_inventory_publication_path(publication_mode)
    if publication_mode == "product" and not fabric_config_path:
        raise ValueError("Product publication requires a Fabric configuration")
    from onboarding.credentials import CredentialResolver, default_secret_provider
    from onboarding.registry import ConnectionRegistry
    from onboarding.runtime import (
        build_connection_ingestion,
        build_connection_inventory_pipeline,
    )
    from onboarding.service import SubscriptionOnboardingService
    from onboarding.sync import ConnectionSyncCoordinator

    assert_lock_held()
    root = registry_root or str(config.output_dir)
    registry = ConnectionRegistry(root, require_unique_ids=bool(fabric_config_path))
    if is_onelake_uri(root):
        registry.fence_source_run(assert_lock_held)
    active_connections = registry.list(include_disabled=False)
    if connection_id:
        connections = [registry.get(connection_id)]
        if not connections[0].is_active:
            raise RuntimeError(f"Connection '{connection_id}' is disabled")
        if fabric_config_path and len(active_connections) != 1:
            raise RuntimeError(
                "Fabric inventory publication requires all active connections; "
                "a single-connection refresh cannot replace a shared snapshot"
            )
    else:
        connections = active_connections
    if not connections:
        raise RuntimeError("No active subscription connections are registered")
    publication_scope = (
        _connection_publication_scope(active_connections) if fabric_config_path else {}
    )
    if fabric_config_path:
        parent_guard = assert_lock_held

        def assert_publication_ready() -> None:
            parent_guard()
            current_scope = _connection_publication_scope(
                registry.list(include_disabled=False)
            )
            parent_guard()
            if current_scope != publication_scope:
                raise RuntimeError(
                    "Active connection definitions changed during inventory refresh; "
                    "Fabric publication cannot continue"
                )

        assert_lock_held = assert_publication_ready
        assert_lock_held()

    resolver = CredentialResolver(provider=default_secret_provider())
    # ``registry`` (this module's ``root``) and the connection dataset
    # storage root (``config.output_dir``, used by
    # ``build_connection_inventory_pipeline``/``build_connection_ingestion``)
    # may legitimately differ, so ``sync_coordinator`` must be rooted at
    # ``config.output_dir`` -- matching where ingestion actually writes --
    # while ``registry`` stays pointed at this module's real registry.
    onboarding_service = SubscriptionOnboardingService(
        config.output_dir,
        registry=registry,
        resolver=resolver,
        # A refresh-local service cannot determine another process's workers.
        reconcile_orphaned_syncs=False,
        source_lock_root=config.output_dir,
        sync_coordinator=ConnectionSyncCoordinator(
            config.output_dir,
            ingestion_factory=lambda connection: build_connection_ingestion(
                config, connection, resolver
            ),
        ),
    )
    connection_output_dirs: dict[str, str] = {}
    connection_results: dict[str, Any] = {}
    max_workers = max(1, min(config.max_query_workers, len(connections)))
    started = time.monotonic()

    def refresh_connection(connection) -> tuple[str, str, dict[str, Any]]:
        connection_started = time.monotonic()
        try:
            assert_lock_held()
            pipeline = build_connection_inventory_pipeline(config, connection, resolver)
            result = pipeline.refresh(assert_source_lock_held=assert_lock_held)
            assert_lock_held()
            try:
                inventory_run, inventory_hash = source_run_binding(result.manifest)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    "Inventory acquisition did not provide a valid source generation"
                ) from exc
            discovery_run: str | None = None
            discovery_hash: str | None = None
            if publication_mode == "legacy_full_sync_rollback":
                discovery = onboarding_service.sync(
                    connection.connection_id,
                    mode=discovery_mode,
                    assert_source_lock_held=assert_lock_held,
                )
                assert_lock_held()
                if discovery.get("status") != "succeeded":
                    raise RuntimeError(
                        f"Discovery did not succeed for connection '{connection.connection_id}' "
                        f"(status={discovery.get('status')!r})"
                    )
                if fabric_config_path:
                    try:
                        discovery_run, discovery_hash = source_run_binding(
                            discovery.get("manifest")
                        )
                    except (TypeError, ValueError) as exc:
                        raise RuntimeError(
                            "Discovery did not provide a valid source generation for Fabric publication"
                        ) from exc
        except Exception as exc:  # noqa: BLE001 - isolate one connection's failure
            assert_lock_held()
            outcome = {"status": "failed", "error": str(exc)}
            output_dir = ""
        else:
            outcome = {
                "status": "completed",
                "manifest": result.manifest,
                "_inventory_source_run": inventory_run,
                "_inventory_manifest_hash": inventory_hash,
                "_inventory_source_identity": {
                    "tenantId": connection.tenant_id,
                    "subscriptionId": connection.subscription_id,
                },
                "_discovery_source_run": discovery_run,
                "_discovery_manifest_hash": discovery_hash,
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
    discovery_source_runs: dict[str, str] = {}
    discovery_manifest_hashes: dict[str, str] = {}
    for connection_id, outcome in connection_results.items():
        inventory_run = outcome.pop("_inventory_source_run", None)
        inventory_hash = outcome.pop("_inventory_manifest_hash", None)
        inventory_identity = outcome.pop("_inventory_source_identity", None)
        discovery_run = outcome.pop("_discovery_source_run", None)
        discovery_hash = outcome.pop("_discovery_manifest_hash", None)
        if isinstance(inventory_run, str):
            inventory_source_runs[connection_id] = inventory_run
        if isinstance(inventory_hash, str):
            inventory_manifest_hashes[connection_id] = inventory_hash
        if isinstance(inventory_identity, dict):
            inventory_source_identities[connection_id] = inventory_identity
        if isinstance(discovery_run, str):
            discovery_source_runs[connection_id] = discovery_run
        if isinstance(discovery_hash, str):
            discovery_manifest_hashes[connection_id] = discovery_hash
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
    if fabric_config_path and len(succeeded) != len(connections):
        failed = sorted(
            identifier
            for identifier, outcome in connection_results.items()
            if outcome["status"] != "completed"
        )
        required = (
            "acquisition and discovery"
            if publication_mode == "legacy_full_sync_rollback"
            else "acquisition"
        )
        raise RuntimeError(
            f"Fabric inventory publication requires successful {required} "
            "for all active connections; failed: " + ", ".join(failed)
        )
    if not succeeded:
        return {"status": "failed", "connections": connection_results}
    from fabric.config import FabricRuntimeConfig
    from fabric.deployment_bindings import validate_setup_fabric_runtime
    from fabric.runtime import FabricRuntimeMode, build_runtime
    from intelligence.inventory.combine import (
        publish_combined_inventory_product,
        publish_combined_inventory_snapshot,
        read_combined_inventory_snapshot,
        republish_combined_snapshot_to_fabric,
    )
    from onboarding.activation import publish_combined_snapshot

    if fabric_config_path:
        fabric_config = FabricRuntimeConfig.load(fabric_config_path)
        if fabric_config.local_onelake_root is None:
            validate_setup_fabric_runtime(fabric_config)

    combined_manifest = publish_combined_inventory_snapshot(
        connection_output_dirs,
        config.output_dir,
        connection_ids=succeeded,
        source_run_ids={
            connection_id: inventory_source_runs[connection_id]
            for connection_id in succeeded
        },
        source_manifest_hashes={
            connection_id: inventory_manifest_hashes[connection_id]
            for connection_id in succeeded
        },
        **(
            {
                "source_connection_identities": {
                    connection_id: inventory_source_identities[connection_id]
                    for connection_id in succeeded
                }
            }
            if fabric_config_path else {}
        ),
        assert_lock_held=assert_lock_held,
    )
    inventory_publication: dict[str, Any] | None = None
    fabric_publication: dict[str, Any] | None = None
    entities_manifest: dict[str, Any] | None = None
    if fabric_config_path:
        combined_run, combined_hash = source_run_binding(combined_manifest)
        if publication_mode == "product":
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
                "status": "completed",
                "connections": connection_results,
                "combined_manifest": combined_manifest,
                "entities_manifest": None,
                "inventory_publication": inventory_publication,
                "fabric_publication": inventory_publication,
            }
        pinned_inventory = read_combined_inventory_snapshot(
            config.output_dir,
            source_run_id=combined_run,
            expected_manifest_hash=combined_hash,
        )
        from storage.datasets import DatasetStore

        connections_by_id = {connection.connection_id: connection for connection in connections}
        unavailable_sources = 0
        for selected_id in succeeded:
            source_root = onboarding_service.sync_coordinator.connection_output_dir(
                connections_by_id[selected_id]
            )
            source_manifest, source_datasets = DatasetStore(source_root).read_verified_generation(
                discovery_source_runs[selected_id],
                required_datasets=(),
                optional_datasets={"situations/source_status"},
            )
            if source_manifest.get("integrityHash") != discovery_manifest_hashes[selected_id]:
                raise ValueError("Selected discovery source run manifest does not match acquisition")
            unavailable_sources += sum(
                row.get("completeness") == "unavailable"
                for row in source_datasets.get("situations/source_status", [])
            )
        # The bronze/silver/gold family is built from `entities/*.jsonl`
        # (written per-connection above by ``onboarding_service.sync``), not
        # from ``combined_manifest`` (which only carries the narrow
        # inventory/os/software datasets). Merge a separate,
        # entities-aware combined snapshot -- mirroring
        # ``onboarding.activation.activate_runtime`` -- and replay *that*
        # generation into the Fabric sync instead.
        if not unavailable_sources:
            entities_manifest = publish_combined_snapshot(
                onboarding_service,
                succeeded,
                config.output_dir,
                pinned_datasets=pinned_inventory,
                source_run_ids={
                    connection_id: discovery_source_runs[connection_id]
                    for connection_id in succeeded
                },
                source_manifest_hashes={
                    connection_id: discovery_manifest_hashes[connection_id]
                    for connection_id in succeeded
                },
                assert_lock_held=assert_lock_held,
            )
        # Verify and bind both source families before writing either family
        # of Fabric tables; each publication still has its own commit boundary.
        inventory_publication = republish_combined_snapshot_to_fabric(
            config.output_dir,
            fabric_config_path,
            source_run_id=combined_run,
            expected_manifest_hash=combined_hash,
            assert_lock_held=assert_lock_held,
        )
        if inventory_publication.get("status") != "completed":
            raise RuntimeError(
                "Fabric inventory table publication returned "
                f"{inventory_publication.get('status')!r}"
            )
        assert_lock_held()
        if unavailable_sources:
            logger.warning(
                "Retained existing Fabric graph: %d source partitions are unavailable",
                unavailable_sources,
            )
            return {
                "status": "partial",
                "connections": connection_results,
                "combined_manifest": combined_manifest,
                "entities_manifest": None,
                "inventory_publication": inventory_publication,
                "fabric_publication": {
                    "status": "incomplete_source",
                    "unavailableSourceCount": unavailable_sources,
                    "fabricTables": [],
                },
            }
        if entities_manifest is None:
            raise RuntimeError("Combined discovery snapshot was not published")
        runtime = build_runtime(
            dataclasses.replace(
                fabric_config,
                source_data_root=config.output_dir,
            ),
            mode=FabricRuntimeMode.PUBLISH,
        )
        requested_subscriptions = sorted(
            {
                str(connection.subscription_id)
                for connection in connections
                if connection.connection_id in succeeded and connection.subscription_id
            }
        )
        from storage.onelake_documents import OneLakeDocumentStore

        publication = runtime.service.sync(
            replay_source_run_id=str(entities_manifest["runId"]),
            requested_scope={"subscription": requested_subscriptions},
            # Gold curation (exposure facts/facets/summaries) is only staged
            # and activated when a pointer store is supplied. Without it,
            # this connection-triggered sync path silently skips Gold-layer
            # publication even though bronze/silver tables complete normally.
            exposure_pointer_store=OneLakeDocumentStore(root),
            assert_source_lock_held=assert_lock_held,
        )
        if publication.status != "completed":
            raise RuntimeError(
                f"Fabric publication returned {publication.status!r}"
            )
        fabric_publication = {
            "runId": publication.run_id,
            "sourceRunId": publication.source_run_id,
            "status": publication.status,
            "fabricTables": list(publication.tables),
        }

    return {
        "status": "completed" if len(succeeded) == len(connections) else "partial",
        "connections": connection_results,
        "combined_manifest": combined_manifest,
        "entities_manifest": entities_manifest,
        "inventory_publication": inventory_publication,
        "fabric_publication": fabric_publication,
    }
