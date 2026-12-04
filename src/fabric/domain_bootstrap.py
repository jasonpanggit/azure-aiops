"""Fail-closed initialization of the independent domain owner's history."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from onboarding.ingestion_state import StateStore
from onboarding.inventory_coverage import (
    INVENTORY_COVERAGE_VERSION,
    inventory_history,
    validate_inventory_coverage,
)
from onboarding.paths import connection_dataset_root
from ontology.subscription_connection import SubscriptionConnection
from storage.datasets import DatasetStore
from storage.locking import RunLock
from storage.renewing_run import renewing_run_lock


def _domain_dataset(name: str) -> bool:
    return not (
        name == "ontology/ontology"
        or name.startswith(("inventory/", "inventory_", "queries/inventory_"))
    )


def _same_generation(store: DatasetStore, generation: str, current: str | None) -> bool:
    expected = store.generation_path(generation)
    if expected is None or current is None:
        return False
    if store.is_remote:
        return str(expected) == str(current)
    return Path(expected).resolve() == Path(current).resolve()


def _checked_state(store: DatasetStore, state: dict[str, Any]) -> dict[str, Any]:
    run = state.get("lastRunId")
    if not isinstance(run, str) or not run:
        raise ValueError("domain_bootstrap_predecessor_state_missing")
    try:
        manifest, _ = store.read_verified_generation(
            run, required_datasets={"changes/resource_changes"}
        )
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError("domain_bootstrap_predecessor_unverified") from exc
    if (
        state.get("watermarkVersion") != 2
        or state.get("contentHash") != manifest.get("contentHash")
        or "resourceChangesWatermark" not in manifest
        or state.get("resourceChangesWatermark") != manifest["resourceChangesWatermark"]
    ):
        raise ValueError("domain_bootstrap_predecessor_state_unproved")
    return manifest


def _validate_arg_history(
    store: DatasetStore,
    manifest: dict[str, Any],
    datasets: dict[str, list[dict[str, Any]]],
    connection: SubscriptionConnection,
) -> None:
    proof = manifest.get("ontologyInventory")
    if not isinstance(proof, dict) or not isinstance(proof.get("history_ancestors"), list):
        raise TypeError("domain_bootstrap_predecessor_coverage_missing")
    ancestors = proof["history_ancestors"]
    for index, generation in enumerate([*ancestors, manifest["runId"]]):
        if generation == manifest["runId"]:
            previous, rows = manifest, datasets
        else:
            try:
                previous, rows = store.read_verified_generation(generation)
            except (OSError, ValueError, TypeError) as exc:
                raise ValueError("domain_bootstrap_history_unverified") from exc
        previous_proof = previous.get("ontologyInventory")
        if not isinstance(previous_proof, dict) or previous_proof.get("history_ancestors") != ancestors[:index]:
            raise ValueError("domain_bootstrap_history_unverified")
        try:
            times = [datetime.fromisoformat(str(previous["startedAt"]))]
            for query in previous_proof.get("queries", []):
                if isinstance(query, dict) and query.get("completed_at"):
                    times.append(datetime.fromisoformat(query["completed_at"]))
            observed = max(times)
            validate_inventory_coverage(
                manifest=previous,
                source_datasets=rows,
                connection_id=connection.connection_id,
                tenant_id=connection.tenant_id,
                subscription_id=connection.subscription_id,
                observed_at=observed,
                now=observed,
            )
        except (KeyError, TypeError, ValueError, RuntimeError) as exc:
            raise ValueError("domain_bootstrap_history_unverified") from exc


def _unproved_initial_predecessor(
    manifest: dict[str, Any],
    generation: str,
    connection: SubscriptionConnection,
    identity_source: str,
) -> bool:
    proof = manifest.get("ontologyInventory")
    if not isinstance(proof, dict):
        return False
    subscriptions = proof.get("subscriptions")
    return (
        manifest.get("status") == "completed"
        and manifest.get("runId") == generation
        and manifest.get("subscriptions") == [connection.subscription_id]
        and proof.get("version") == INVENTORY_COVERAGE_VERSION
        and proof.get("predecessor_consistent") is False
        and proof.get("generation_id") == generation
        and proof.get("previous_generation_id") == ""
        and proof.get("history_lineage_id") == generation
        and proof.get("history_ancestors") == []
        and isinstance(subscriptions, list)
        and [str(item).casefold() for item in subscriptions]
        == [connection.subscription_id.casefold()]
        and str(proof.get("connection_id") or "").casefold()
        == connection.connection_id.casefold()
        and str(proof.get("tenant_id") or "").casefold()
        == connection.tenant_id.casefold()
        and (
            identity_source != "arg"
            or proof.get("identity_source") == "arg"
        )
    )


def _combined_subscription_scope(
    datasets: dict[str, list[dict[str, Any]]],
    source: dict[str, Any],
    connection: SubscriptionConnection,
    started: datetime,
    completed: datetime,
) -> bool:
    """Bind a retained snapshot to its same-run ARG subscription observation."""
    run = source["runId"]
    subscription = connection.subscription_id.casefold()
    connection_id = connection.connection_id.casefold()
    expected_id = f"/subscriptions/{subscription}"
    statuses = [
        row for row in datasets.get("situations/source_status", [])
        if row.get("source_family") == "resource_containers"
    ]
    if len(statuses) != 1:
        return False
    status = statuses[0]
    scope = status.get("requested_scope")
    if (
        str(status.get("connection_id") or "").casefold() != connection_id
        or not isinstance(scope, dict)
        or scope.get("subscription") != [connection.subscription_id]
        or status.get("status") != "succeeded"
        or status.get("completeness") != "complete"
        or any(status.get(field) != run for field in (
            "run_id", "attempted_generation", "effective_generation"
        ))
    ):
        return False
    try:
        source_completed = datetime.fromisoformat(source["completedAt"])
        observed = datetime.fromisoformat(status["observed_at"])
        if (
            source_completed.tzinfo is None or observed.tzinfo is None
            or not started <= observed <= source_completed <= completed
        ):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    rows = datasets.get("entities/Subscription", [])
    if len(rows) != 1:
        return False
    row = rows[0]
    try:
        row_observed = datetime.fromisoformat(row["lastObservedTimestamp"])
    except (KeyError, TypeError, ValueError):
        return False
    return (
        row_observed.tzinfo is not None
        and row_observed == started
        and str(row.get("connection_id") or "").casefold() == connection_id
        and str(row.get("tenantId") or "").casefold() == connection.tenant_id.casefold()
        and str(row.get("subscriptionId") or "").casefold() == subscription
        and str(row.get("id") or "").casefold() == expected_id
        and str(row.get("sourceId") or "").casefold() == expected_id
        and row.get("sourceSystem") == "arg:ResourceContainers"
    )


def _bootstrap_combined(
    shared_root: str,
    shared_store: DatasetStore,
    target_store: DatasetStore,
    target_state: StateStore,
    connection: SubscriptionConnection,
    generation: str,
    guard: Callable[[], None],
) -> None:
    source = DatasetStore(shared_root)
    verified = source.verify_combined_activation_generation(generation)
    manifest, datasets = source.read_verified_generation(generation)
    if verified != manifest:
        raise ValueError("domain_bootstrap_combined_manifest_conflict")
    current_path = shared_store.current_generation()
    if current_path is None:
        raise ValueError("domain_bootstrap_shared_current_missing")
    current_id = str(current_path).rstrip("/").rsplit("/", 1)[-1]
    current, retained_datasets = shared_store.read_verified_generation(current_id)
    retained_dataset_hashes: dict[str, str] = {}
    for name, details in current["datasets"].items():
        if not _domain_dataset(name):
            continue
        if name not in manifest["datasets"]:
            datasets[name] = retained_datasets[name]
            retained_dataset_hashes[name] = details["integrityHash"]
        elif details["integrityHash"] != manifest["datasets"][name]["integrityHash"]:
            raise ValueError("domain_bootstrap_combined_retained_data_conflict")
    provenance = manifest.get("sourceProvenance")
    sources = provenance.get("sources") if isinstance(provenance, dict) else None
    if (
        manifest.get("sourceConnectionIds") != [connection.connection_id]
        or not isinstance(sources, list)
        or len(sources) != 1
        or sources[0].get("connectionId") != connection.connection_id
        or sources[0].get("subscriptions") != [connection.subscription_id]
    ):
        raise ValueError("domain_bootstrap_combined_scope_unproved")
    try:
        started = datetime.fromisoformat(sources[0]["startedAt"])
        completed = datetime.fromisoformat(manifest["completedAt"])
        now = datetime.now(UTC)
        if (
            started.tzinfo is None or completed.tzinfo is None
            or started > completed or completed > now + timedelta(minutes=5)
            or started <= now - timedelta(days=7)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("domain_bootstrap_combined_window_unproved") from exc
    if "changes/resource_changes" not in datasets:
        raise ValueError("domain_bootstrap_combined_changes_missing")
    statuses = datasets.get("situations/source_status")
    tenant_status = isinstance(statuses, list) and any(
        str(row.get("connection_id") or "").casefold() == connection.connection_id.casefold()
        and str(row.get("tenant_id") or "").casefold() == connection.tenant_id.casefold()
        and isinstance(row.get("requested_scope"), dict)
        and row["requested_scope"].get("subscription") == [connection.subscription_id]
        for row in statuses
    )
    subscription_scope = _combined_subscription_scope(
        datasets, sources[0], connection, started, completed
    )
    if not tenant_status and not subscription_scope:
        raise ValueError("domain_bootstrap_combined_tenant_unproved")
    seen: set[str] = set()
    for row in datasets["changes/resource_changes"]:
        identity = str(row.get("id") or "").strip().casefold()
        target = str(row.get("targetResourceId") or "").strip().split("/")
        try:
            changed = datetime.fromisoformat(str(row.get("changedAt") or ""))
        except ValueError as exc:
            raise ValueError("domain_bootstrap_combined_change_invalid") from exc
        if (
            not identity or identity in seen or changed.tzinfo is None
            or changed > now + timedelta(minutes=5)
            or str(row.get("connection_id") or "").casefold() != connection.connection_id.casefold()
            or len(target) < 3 or target[0] or target[1].casefold() != "subscriptions"
            or target[2].casefold() != connection.subscription_id.casefold()
        ):
            raise ValueError("domain_bootstrap_combined_change_invalid")
        seen.add(identity)
    for name, rows in datasets.items():
        if not _domain_dataset(name):
            continue
        for row in rows:
            owner = row.get("connection_id")
            tenant = row.get("tenant_id") or row.get("tenantId")
            subscription = row.get("subscription_id") or row.get("subscriptionId")
            if (
                (owner and str(owner).casefold() != connection.connection_id.casefold())
                or (tenant and str(tenant).casefold() not in {connection.tenant_id.casefold(), "system"})
                or (subscription and str(subscription).casefold() != connection.subscription_id.casefold())
            ):
                raise ValueError("domain_bootstrap_combined_scope_unproved")
    seed = f"domain-bootstrap-{uuid.uuid4()}"
    ontology = datasets.pop("ontology/ontology")[0]
    metadata = {
        "runId": seed,
        "status": "completed",
        "startedAt": manifest["startedAt"],
        "subscriptions": [connection.subscription_id],
        "queryVersion": "domain-combined-bootstrap/v1",
        "resourceChangesWatermark": None,
        "ontologyInventory": {
            "version": INVENTORY_COVERAGE_VERSION,
            "connection_id": connection.connection_id,
            "tenant_id": connection.tenant_id,
            "subscriptions": [connection.subscription_id],
            "generation_id": seed,
            "previous_generation_id": "",
            "predecessor_consistent": True,
            "history_lineage_id": seed,
            "history_ancestors": [],
            "identity_source": "combined_snapshot",
            "queries": [],
        },
        "domainBootstrap": {
            "kind": "combined-retained-history",
            "source_run_id": generation,
            "source_integrity_hash": manifest["integrityHash"],
            "source_started_at": started.isoformat(),
            "retained_shared_generation_id": current_id,
            "retained_shared_integrity_hash": current["integrityHash"],
            "retained_dataset_integrity_hashes": retained_dataset_hashes,
            "scope_evidence": (
                "tenant-bound-source-status" if tenant_status
                else "same-run-arg-subscription-observation"
            ),
        },
    }
    guard()
    copied = target_store.publish(datasets, {}, metadata, ontology=ontology, assert_lock_held=guard)
    guard()
    target_state.save({
        "lastRunId": seed,
        "lastSuccessfulRun": None,
        "resourceChangesWatermark": None,
        "watermarkVersion": 2,
        "contentHash": copied["contentHash"],
        "subscriptions": [connection.subscription_id],
    })


def bootstrap_domain_connection(
    shared_root: str,
    domain_root: str,
    connection: SubscriptionConnection,
    *,
    assert_lock_held: Callable[[], None],
    combined_source_generation: str = "",
    identity_source: str = "inventory",
) -> None:
    """Seed empty domain history from verified shared or combined evidence."""
    shared = connection_dataset_root(shared_root, connection.connection_id)
    target = connection_dataset_root(domain_root, connection.connection_id)
    target_state = StateStore(target)
    target_store = DatasetStore(target)
    with renewing_run_lock(RunLock(target)) as target_lock:
        assert_lock_held()
        if target_state.fs.exists(target_state.path):
            state = target_state.load()
            manifest = _checked_state(target_store, state)
            if not _same_generation(target_store, state["lastRunId"], target_store.current_generation()):
                raise ValueError("domain_bootstrap_target_state_conflict")
            proof = manifest.get("ontologyInventory")
            if (
                not isinstance(proof, dict)
                or proof.get("version") != INVENTORY_COVERAGE_VERSION
                or (
                    identity_source == "arg"
                    and proof.get("identity_source") != "arg"
                )
                or str(proof.get("connection_id") or "").casefold() != connection.connection_id.casefold()
                or str(proof.get("tenant_id") or "").casefold() != connection.tenant_id.casefold()
                or [str(item).casefold() for item in proof.get("subscriptions", [])]
                != [connection.subscription_id.casefold()]
            ):
                raise ValueError("domain_bootstrap_target_scope_conflict")
            inventory_history(proof, state["lastRunId"])
            return
        target_pointer_exists = target_state.fs.exists(str(target_store.pointer_path))
        if not target_store.is_remote:
            target_pointer_exists |= Path(target_store.current).is_symlink()
        if target_store.current_generation() is not None or target_pointer_exists:
            raise ValueError("domain_bootstrap_target_incomplete")

        shared_state = StateStore(shared)
        if not shared_state.fs.exists(shared_state.path):
            if combined_source_generation:
                if not shared_state.fs.exists(str(shared)):
                    raise ValueError("domain_bootstrap_shared_root_missing")
                with renewing_run_lock(RunLock(shared)) as shared_lock:
                    def combined_guard() -> None:
                        assert_lock_held()
                        target_lock.assert_held()
                        shared_lock.assert_held()

                    combined_guard()
                    if shared_state.fs.exists(shared_state.path):
                        raise ValueError("domain_bootstrap_shared_state_changed")
                    _bootstrap_combined(
                        shared_root, DatasetStore(shared), target_store, target_state,
                        connection, combined_source_generation, combined_guard,
                    )
                return
            raise ValueError("domain_bootstrap_predecessor_state_missing")
        with renewing_run_lock(RunLock(shared)) as shared_lock:
            assert_lock_held()
            shared_lock.assert_held()
            state = shared_state.load()
            shared_store = DatasetStore(shared)
            predecessor = _checked_state(shared_store, state)
            run = state["lastRunId"]
            if combined_source_generation and _unproved_initial_predecessor(
                predecessor, run, connection, identity_source
            ):
                def combined_guard() -> None:
                    assert_lock_held()
                    shared_lock.assert_held()
                    target_lock.assert_held()

                _bootstrap_combined(
                    shared_root, shared_store, target_store, target_state,
                    connection, combined_source_generation, combined_guard,
                )
                return
            manifest, datasets = shared_store.read_verified_generation(run)
            if manifest != predecessor:
                raise ValueError("domain_bootstrap_predecessor_changed")
            _validate_arg_history(shared_store, manifest, datasets, connection)
            current_path = shared_store.current_generation()
            if current_path is None:
                raise ValueError("domain_bootstrap_shared_current_missing")
            current_id = str(current_path).rstrip("/").rsplit("/", 1)[-1]
            current, _ = shared_store.read_verified_generation(current_id)
            previous_domains = {
                name: details["integrityHash"]
                for name, details in manifest["datasets"].items()
                if _domain_dataset(name)
            }
            current_domains = {
                name: details["integrityHash"]
                for name, details in current["datasets"].items()
                if _domain_dataset(name)
            }
            if previous_domains != current_domains:
                raise ValueError("domain_bootstrap_retained_data_conflict")

            ontology = datasets.pop("ontology/ontology")[0]
            metadata = {
                key: value for key, value in manifest.items()
                if key not in {"datasets", "changedDatasets", "contentHash", "integrityHash"}
            }
            metadata["domainBootstrap"] = {
                "source_run_id": run,
                "source_integrity_hash": manifest["integrityHash"],
                "shared_current_run_id": current_id,
                "shared_current_integrity_hash": current["integrityHash"],
            }
            assert_lock_held()
            shared_lock.assert_held()
            target_lock.assert_held()

            def guard() -> None:
                assert_lock_held()
                shared_lock.assert_held()
                target_lock.assert_held()

            copied = target_store.publish(datasets, {}, metadata, ontology=ontology, assert_lock_held=guard)
            guard()
            target_state.save({**state, "contentHash": copied["contentHash"]})
