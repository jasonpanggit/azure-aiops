"""Combine per-connection inventory snapshots into one Fabric-facing snapshot.

Mirrors ``onboarding.activation.publish_combined_snapshot``'s dedupe-and-merge
pattern, but for the inventory-owned datasets. Inventory remains the sole
owner of these dataset names, so this module performs the merge and the
five-table inventory product publication. Missing source generations and all-empty primary
inventory datasets fail closed by default so a transient source-resolution
problem cannot replace a healthy canonical snapshot. ``allow_empty`` is
reserved for explicitly authorized empty-subscription activation.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from storage.datasets import (
    DatasetStore,
    GenerationPointerConditions,
    validate_source_run_bindings,
)

from .source_provenance import (
    INVENTORY_SOURCE_PROVENANCE_CONTRACT,
    validate_connection_identities,
)
from .sources.logs import missing_software_source_status

_INVENTORY_DATASETS = (
    "inventory/os_observations",
    "inventory/source_status",
    "inventory/software_observations",
    "inventory/software_source_status",
    "inventory/resource_observations",
)
INVENTORY_DATASETS = _INVENTORY_DATASETS


def _wait_for_product_sql_visibility(
    generation: str,
    verifier: Callable[[str], bool],
    *,
    attempts: int,
    lease_guard: Callable[[], None] | None = None,
) -> None:
    """Wait for all staged product relations to become SQL-visible."""
    from fabric.product_publisher import PreCasRejectionError

    from .query_adapter import InventoryQueryUnavailableError

    for attempt in range(attempts):
        if lease_guard is not None:
            lease_guard()
        try:
            visible = verifier(generation)
        except InventoryQueryUnavailableError as exc:
            raise PreCasRejectionError(
                "inventory product SQL visibility check failed before promotion",
                probe="visibility", generation=generation,
            ) from exc
        if visible:
            return
        if attempt + 1 < attempts:
            time.sleep(min(2 ** attempt, 30))
    detail = getattr(verifier, "last_failure", None)
    suffix = f" ({detail})" if isinstance(detail, str) and detail else ""
    raise PreCasRejectionError(
        "inventory product SQL visibility was not established before promotion"
        + suffix,
        probe="visibility", generation=generation,
    )


# Each visibility attempt issues SQL queries that are not themselves time-bounded.
_QUERY_ALLOWANCE_SECONDS = 30.0


def pre_cas_budget_seconds(visibility_attempts: int, gate_deadline_seconds: float) -> float:
    """Explicit overall bound on everything that runs between staging and the pointer CAS.

    The SQL visibility wait (its sleeps plus a per-attempt query allowance) and the
    candidate gate (its own deadline, which only starts once visibility is established)
    run back to back; their sum is the longest the publisher may hold an unpromoted
    candidate before it refuses to promote it.
    """
    sleeps = sum(min(2 ** attempt, 30) for attempt in range(max(visibility_attempts - 1, 0)))
    return sleeps + visibility_attempts * _QUERY_ALLOWANCE_SECONDS + gate_deadline_seconds


class _PreCasBudget:
    """Starts with the first pre-CAS step and refuses promotion once the budget is spent."""

    def __init__(self, seconds: float, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.seconds = seconds
        self._monotonic = monotonic
        self._started: float | None = None

    def start(self) -> None:
        """Begin counting at the first pre-CAS step of a publication attempt."""
        self._started = self._monotonic()

    def ensure_started(self) -> None:
        if self._started is None:
            self.start()

    def check(self, generation: str = "") -> None:
        from fabric.product_publisher import PreCasRejectionError

        if self._started is not None and self._monotonic() - self._started > self.seconds:
            raise PreCasRejectionError(
                "inventory pre-promotion work exceeded its overall time budget",
                probe="budget", generation=generation,
            )


def _build_candidate_gate(
    *,
    sql_reader: Any,
    verifier: Any,
    publisher: Any,
    store: DatasetStore,
    source_manifest: Mapping[str, Any],
    source_datasets: Mapping[str, Any],
    assert_lock_held: Callable[[], None] | None,
    table_root: str | None = None,
    storage_options_provider: Callable[[], Mapping[str, str]] | None = None,
) -> Callable[[Any], None] | None:
    """Build the pre-promotion candidate gate, or None when its mode is ``off``."""
    from .attestation_signing import SignatureMode, signing_from_environment
    from .product_authority import InventoryProductAuthority
    from .publisher_gate import (
        GateMode,
        InventoryCandidateGate,
        default_reference_services,
        gate_settings_from_environment,
        read_source_datasets,
    )
    from .query_adapter import InventorySqlReader

    mode, deadline = gate_settings_from_environment()
    if mode is GateMode.OFF:
        return None
    attestation_signer, attestation_verifier, signature_mode = signing_from_environment()
    if signature_mode is SignatureMode.REQUIRED and attestation_signer is None:
        raise ValueError("required signature mode needs a signer client id on the publisher")
    root = store.document_root
    resident_run = str(source_manifest.get("runId") or "")

    def source_for(source_generation: str) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        # The candidate's own verified rows are already resident; only a recovered
        # generation from another source run is read back.
        if source_generation == resident_run:
            return source_manifest, source_datasets
        return read_source_datasets(root, source_generation)

    return InventoryCandidateGate(
        mode=mode,
        reader=InventorySqlReader(sql_reader),
        verifier=verifier,
        publisher=publisher,
        source_root=root,
        source_datasets=source_for,
        reference_services=lambda: default_reference_services(root),
        assert_lock_held=assert_lock_held,
        deadline_seconds=deadline,
        # The API's own authority with its default budgets: what the gate passes the API loads.
        admission_authority=InventoryProductAuthority(
            publisher.product_root, table_root=table_root,
            storage_options_provider=storage_options_provider,
            attestation_verifier=attestation_verifier, signature_mode=signature_mode,
        ),
        attestation_signer=attestation_signer,
        signature_mode=signature_mode,
    )


def _inventory_sql_endpoint(lakehouse: dict, config: Any) -> dict[str, str]:
    properties = (lakehouse.get("properties") or {}).get("sqlEndpointProperties") or {}
    server = str(properties.get("connectionString") or "").strip()
    database = str(properties.get("id") or lakehouse.get("displayName") or "").strip()
    schema = config.table_schema or "dbo"
    if not server or not database:
        server = config.sql_endpoint.server
        database = config.sql_endpoint.database
        schema = config.sql_endpoint.schema
    return {"server": server, "database": database, "schema": schema}


def _connection_status(
    row: Mapping[str, Any], connection_id: str, *, include_connection: bool
) -> dict[str, Any]:
    result = dict(row)
    scope = result.get("requested_scope")
    if isinstance(scope, str):
        try:
            scope = json.loads(scope)
        except ValueError:
            return result
    if not isinstance(scope, Mapping):
        return result
    bound = scope.get("subscription_connection")
    if bound is not None and (
        not isinstance(bound, (list, tuple))
        or {str(value).strip().casefold() for value in bound}
        != {connection_id.strip().casefold()}
    ):
        raise ValueError("Inventory source status is bound to another connection")
    if include_connection:
        result["requested_scope"] = {
            **scope,
            "subscription_connection": [connection_id],
        }
    return result


def publish_combined_inventory_snapshot(
    connection_output_dirs: dict[str, str | Path],
    target_root: str | Path,
    *,
    connection_ids: list[str] | None = None,
    allow_empty: bool = False,
    source_run_ids: Mapping[str, str] | None = None,
    source_manifest_hashes: Mapping[str, str] | None = None,
    source_connection_identities: Mapping[str, Mapping[str, str]] | None = None,
    assert_lock_held: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Merge each connection's isolated inventory snapshot into one target root.

    Each row is keyed by ``resource_id`` (os/resource rows) or by
    ``resource_id`` + ``canonical_identity`` (software rows, which are
    per-machine-per-package). A genuine identity collision across two
    different connections' subscriptions is treated as an error, matching the
    safety policy already used for discovery entities in
    ``onboarding.activation.publish_combined_snapshot`` -- this should not
    normally happen since Azure resource IDs embed the subscription ID.
    """
    selected = connection_ids or sorted(connection_output_dirs)
    if not selected:
        raise ValueError("At least one subscription connection is required")
    validate_source_run_bindings(selected, source_run_ids, source_manifest_hashes)
    identities = None
    if source_connection_identities is not None:
        if source_run_ids is None or source_manifest_hashes is None:
            raise ValueError("Inventory source identities require bound acquisition runs and hashes")
        identities = validate_connection_identities(selected, source_connection_identities)

    os_rows: dict[str, dict[str, Any]] = {}
    resource_rows: dict[str, dict[str, Any]] = {}
    software_rows: dict[str, dict[str, Any]] = {}
    os_statuses: list[dict[str, Any]] = []
    software_statuses: list[dict[str, Any]] = []
    source_runs: list[str] = []
    provenance_sources: list[dict[str, str]] = []
    missing_generations: list[str] = []
    latest_started_at = ""

    def _merge(
        bucket: dict[str, dict[str, Any]], identifier: str, row: dict[str, Any]
    ) -> None:
        if not identifier:
            return
        existing = bucket.get(identifier)
        existing_connection = str((existing or {}).get("connection_id") or "")
        incoming_connection = str(row.get("connection_id") or "")
        if (
            existing is not None
            and existing_connection
            and incoming_connection
            and existing_connection != incoming_connection
        ):
            raise ValueError(
                "Inventory row identity collision across connections: "
                f"'{identifier}' is present in both '{existing_connection}' and "
                f"'{incoming_connection}'"
            )
        if existing is not None and str(existing.get("observed_at") or "") > str(
            row.get("observed_at") or ""
        ):
            # Same identity, same connection: keep the freshest observation
            # instead of whichever connection happened to be processed last.
            # This closes the race where a stale/partial refresh from one
            # connection could silently overwrite a newer row already merged
            # from another pass over the same connection's history.
            return
        bucket[identifier] = row

    for connection_id in selected:
        root = connection_output_dirs[connection_id]
        store = DatasetStore(root)
        generation = (
            store.generation_path(source_run_ids[connection_id])
            if source_run_ids is not None
            else store.current_generation()
        )
        if generation is None:
            missing_generations.append(connection_id)
            continue
        selected_manifest = _read_manifest(store, generation=generation)
        source_run = selected_manifest.get("runId")
        if not isinstance(source_run, str) or not source_run:
            raise ValueError("Inventory source run identity is missing")
        if source_run_ids is not None and source_run != source_run_ids[connection_id]:
            raise ValueError("Selected inventory source run does not match its manifest")
        if (
            source_manifest_hashes is not None
            and selected_manifest.get("integrityHash")
            != source_manifest_hashes[connection_id]
        ):
            raise ValueError("Selected inventory source run manifest does not match acquisition")
        manifest, connection_datasets = store.read_verified_generation(
            _generation_name(generation),
            required_datasets=_INVENTORY_DATASETS,
            expected_run_id=source_run,
        )
        if manifest != selected_manifest:
            raise ValueError("Selected inventory source run does not match its generation")
        if identities is not None:
            identity = identities[connection_id]
            subscriptions = manifest.get("subscriptions")
            if (
                not isinstance(subscriptions, list)
                or len(subscriptions) != 1
                or not isinstance(subscriptions[0], str)
                or subscriptions[0].strip().casefold() != identity["subscriptionId"].casefold()
            ):
                raise ValueError("Inventory acquisition subscription does not match source identity")
            provenance_sources.append({
                "connectionId": connection_id,
                "tenantId": identity["tenantId"],
                "subscriptionId": identity["subscriptionId"],
                "runId": source_run,
                "manifestIntegrityHash": manifest["integrityHash"],
            })
        source_runs.append(source_run)
        latest_started_at = max(latest_started_at, str(manifest.get("startedAt") or ""))

        for row in connection_datasets["inventory/os_observations"]:
            _merge(os_rows, str(row.get("resource_id") or ""), dict(row))
        for row in connection_datasets["inventory/resource_observations"]:
            _merge(resource_rows, str(row.get("resource_id") or ""), dict(row))
        for row in connection_datasets["inventory/software_observations"]:
            key = "|".join(
                str(row.get(field) or "")
                for field in ("resource_id", "canonical_identity")
            )
            _merge(software_rows, key, dict(row))
        connection_software_statuses = connection_datasets["inventory/software_source_status"]
        if not any(
            str(row.get("source_type") or "").strip().casefold() == "logs"
            for row in connection_software_statuses
        ):
            connection_software_statuses = [
                *connection_software_statuses,
                missing_software_source_status(
                    staged_rows=len(connection_datasets["inventory/software_observations"]),
                    observed_at=str(manifest.get("completedAt") or manifest.get("startedAt") or ""),
                    subscriptions=manifest.get("subscriptions"),
                ),
            ]
        for statuses, bucket in (
            (connection_datasets["inventory/source_status"], os_statuses),
            (connection_software_statuses, software_statuses),
        ):
            bucket.extend(
                _connection_status(row, connection_id, include_connection=len(selected) > 1)
                for row in statuses
            )

    if missing_generations:
        raise RuntimeError(
            "Active inventory generation unavailable for connections: "
            + ", ".join(sorted(missing_generations))
        )
    if not allow_empty and not (os_rows or resource_rows):
        raise RuntimeError(
            "Refusing to activate an all-empty combined inventory primary snapshot"
        )

    now = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    run_id = f"inventory-activation-{uuid.uuid4()}"
    datasets = {
        "inventory/os_observations": sorted(
            os_rows.values(), key=lambda row: str(row.get("resource_id") or "")
        ),
        "inventory/source_status": os_statuses,
        "inventory/software_observations": sorted(
            software_rows.values(),
            key=lambda row: (
                str(row.get("resource_id") or ""),
                str(row.get("canonical_identity") or ""),
            ),
        ),
        "inventory/software_source_status": software_statuses,
        "inventory/resource_observations": sorted(
            resource_rows.values(), key=lambda row: str(row.get("resource_id") or "")
        ),
    }
    return DatasetStore(target_root).publish(
        datasets,
        {},
        {
            "runId": run_id,
            "status": "completed",
            "startedAt": latest_started_at or now,
            "completedAt": now,
            "queryVersion": "combined-subscription-connections-v1",
            "sourceConnectionIds": sorted(selected),
            "sourceRunIds": sorted(source_runs),
            **(
                {"inventorySourceProvenance": {
                    "contract": INVENTORY_SOURCE_PROVENANCE_CONTRACT,
                    "sources": sorted(provenance_sources, key=lambda source: source["connectionId"]),
                }}
                if identities is not None else {}
            ),
        },
        ontology={},
        **({"assert_lock_held": assert_lock_held} if assert_lock_held is not None else {}),
    )


def publish_combined_inventory_product(
    target_root: str | Path,
    fabric_config_path: str,
    *,
    retain_raw_queries: bool = False,
    source_run_id: str = "",
    expected_manifest_hash: str | None = None,
    assert_lock_held: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Publish only the five-table product for a verified combined generation."""
    return _publish_combined_snapshot_to_fabric(
        target_root,
        fabric_config_path,
        retain_raw_queries=retain_raw_queries,
        source_run_id=source_run_id,
        expected_manifest_hash=expected_manifest_hash,
        assert_lock_held=assert_lock_held,
    )


def _publish_combined_snapshot_to_fabric(
    target_root: str | Path,
    fabric_config_path: str,
    *,
    retain_raw_queries: bool,
    source_run_id: str,
    expected_manifest_hash: str | None,
    assert_lock_held: Callable[[], None] | None,
) -> dict[str, Any]:
    from fabric.config import FabricRuntimeConfig
    from fabric.deployment_bindings import validate_setup_fabric_runtime

    if assert_lock_held is not None:
        assert_lock_held()
    fabric_config = FabricRuntimeConfig.load(fabric_config_path)
    if fabric_config.local_onelake_root is None:
        validate_setup_fabric_runtime(fabric_config)

    store = DatasetStore(target_root, retain_raw_queries=retain_raw_queries)
    datasets, manifest = _load_combined_inventory_generation(
        store,
        source_run_id=source_run_id,
        expected_manifest_hash=expected_manifest_hash,
    )
    manifest_run_id = str(manifest.get("runId") or "")

    from fabric.auth import build_credential, build_delta_storage_options
    from fabric.fabric_client import FabricClient
    from fabric.lakehouse_manager import LakehouseManager
    from fabric.workspace_manager import WorkspaceManager
    from storage.onelake_writer import OneLakeWriter

    if fabric_config.local_onelake_root is not None:
        onelake = OneLakeWriter(
            fabric_config.workspace_id or fabric_config.workspace_name,
            fabric_config.lakehouse_id or fabric_config.lakehouse_name,
            table_schema=fabric_config.table_schema,
            local_root=fabric_config.local_onelake_root,
        )
        storage_options = None
        storage_options_provider = None
        sql_reader = None
        gate_sql_reader = None
    else:
        credential = build_credential(fabric_config.auth)
        client = FabricClient(credential)
        workspace = WorkspaceManager(client).resolve(
            workspace_id=fabric_config.workspace_id,
            workspace_name=fabric_config.workspace_name,
        )
        if assert_lock_held is not None:
            assert_lock_held()
        lakehouse = LakehouseManager(client, str(workspace["id"])).resolve(
            lakehouse_id=fabric_config.lakehouse_id,
            lakehouse_name=fabric_config.lakehouse_name,
            create_if_missing=fabric_config.create_lakehouse_if_missing,
            enable_schemas=bool(fabric_config.table_schema),
        )
        from fabric.sql_endpoint import build_sql_reader

        sql_endpoint = _inventory_sql_endpoint(lakehouse, fabric_config)
        sql_reader = (
            build_sql_reader(
                sql_endpoint,
                credential,
                # Visibility polling must observe each query on a fresh connection.
                pool_size=0,
            )
            if fabric_config.sql_endpoint_enabled
            else None
        )
        # The candidate gate issues many queries after visibility is established, so it
        # reuses pooled connections like the API reader it stands in for.
        gate_sql_reader = (
            build_sql_reader(sql_endpoint, credential) if sql_reader is not None else None
        )
        if sql_reader is None:
            raise RuntimeError(
                "Inventory product publication requires the Fabric SQL endpoint and ODBC driver"
            )
        storage_options = build_delta_storage_options(credential)
        storage_options_provider = lambda: build_delta_storage_options(credential)
        onelake = OneLakeWriter(
            str(workspace["id"]),
            str(lakehouse["id"]),
            workspace_name=str(workspace.get("displayName") or ""),
            lakehouse_name=str(lakehouse.get("displayName") or ""),
            table_schema=fabric_config.table_schema,
            credential=credential,
            storage_options=storage_options,
        )
    from fabric.product_publisher import (
        FabricProductPublisher,
        ProductPublicationSafetyError,
    )
    from fabric.telemetry import FabricMetrics
    from storage.locking import MonotonicFenceAllocator
    from storage.onelake_documents import OneLakeDocumentStore

    from .attestation_signing import signing_from_environment
    from .fabric_publication import (
        InventoryProductSubmission,
        build_inventory_domain_product,
        inventory_product_table_contracts,
        submit_inventory_domain_product,
    )
    from .payload_store import InventoryPayloadStager
    from .product_authority import InventoryProductAuthority
    from .status_store import InventoryStatusStager

    metrics = FabricMetrics()
    _signer, attestation_verifier, signature_mode = signing_from_environment()
    with metrics.inventory_product_phase("projection"):
        product = build_inventory_domain_product(
            datasets=datasets,
            source_generation=manifest_run_id,
            product_generation_id=manifest_run_id,
        )
    metrics.record_inventory_product_tables(kind="declared", count=len(product.manifest.tables))
    remote_table_root = None
    if store.is_remote:
        if onelake.local_root is not None:
            raise RuntimeError(
                "Remote inventory state requires remote OneLake product tables"
            )
        remote_table_root = onelake.table_uri(
            "inventory", "inventory_product_root"
        ).rsplit("/", 1)[0]
    product_publisher = FabricProductPublisher(
        store,
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
        table_root=remote_table_root,
        storage_options_provider=storage_options_provider,
        inventory_metrics=metrics,
        # Restoring a generation the API would refuse (no acceptable attestation) would
        # take serving down, so rollback checks the API's own admission evidence first.
        rollback_target_check=lambda generation: InventoryProductAuthority(
            product_publisher.product_root, table_root=remote_table_root,
            storage_options_provider=storage_options_provider,
            attestation_verifier=attestation_verifier, signature_mode=signature_mode,
        ).read_gate_attestation(generation),
    )
    visibility_check = None
    candidate_gate = None
    if sql_reader is not None:
        from .sql_generation import FabricSqlInventoryGenerationVerifier

        verifier = FabricSqlInventoryGenerationVerifier(
            reader=sql_reader, publisher=product_publisher
        )

        budget = _PreCasBudget(0.0)

        def visibility_check(generation: str) -> None:
            budget.start()
            _wait_for_product_sql_visibility(
                generation,
                verifier,
                attempts=fabric_config.registration_attempts,
                lease_guard=assert_lock_held,
            )
            budget.check(generation)

        gate = _build_candidate_gate(
            sql_reader=gate_sql_reader or sql_reader,
            verifier=verifier,
            publisher=product_publisher,
            store=store,
            source_manifest=manifest,
            source_datasets=datasets,
            assert_lock_held=assert_lock_held,
            table_root=remote_table_root,
            storage_options_provider=storage_options_provider,
        )
        budget.seconds = pre_cas_budget_seconds(
            fabric_config.registration_attempts, gate.deadline_seconds if gate else 0.0
        )
        if gate is not None:
            def candidate_gate(candidate_product: Any) -> None:
                budget.ensure_started()
                gate(candidate_product)
                budget.check(candidate_product.manifest.product_generation_id)

    if assert_lock_held is not None:
        assert_lock_held()
    try:
        pointer = product_publisher.read_pointer()
    except ProductPublicationSafetyError:
        def verify_recovery_sidecars(recovery_product) -> None:
            InventoryPayloadStager(product_publisher.product_root).stage(
                recovery_product, lease_guard=assert_lock_held
            )
            InventoryStatusStager(product_publisher.product_root).stage(
                recovery_product, lease_guard=assert_lock_held
            )
            if visibility_check is not None:
                visibility_check(recovery_product.manifest.product_generation_id)
            if candidate_gate is not None:
                candidate_gate(recovery_product)

        pointer = product_publisher.retry_unqualified_promotion(
            qualification_check=verify_recovery_sidecars,
            lease_guard=assert_lock_held,
        )
    owner_id = f"inventory-product-{uuid.uuid4()}"
    fences = MonotonicFenceAllocator(
        OneLakeDocumentStore(product_publisher.product_root)
    )
    fence = fences.allocate(scope="inventory", owner_id=owner_id).value
    with metrics.inventory_product_phase("publication"):
        promoted = submit_inventory_domain_product(
            product_publisher,
            InventoryProductSubmission(
                product=product,
                pointer_conditions=GenerationPointerConditions.from_snapshot(pointer),
                owner_id=owner_id,
                fence=fence,
            ),
            lease_guard=assert_lock_held,
            rollback_fence_allocator=lambda: fences.allocate(
                scope="inventory", owner_id=owner_id
            ).value,
            visibility_check=visibility_check,
            candidate_gate=candidate_gate,
        )
    if assert_lock_held is not None:
        assert_lock_held()
    if promoted.pointer is None:
        raise RuntimeError("Inventory product publication returned no active pointer")
    return {
        "status": "completed",
        "sourceRunId": manifest_run_id,
        "fabricTables": [table.physical_name for table in product.manifest.tables],
        "inventoryProduct": {
            "status": "completed",
            "generationId": promoted.pointer.active_generation,
            "productHash": product.manifest.product_hash,
        },
    }


def read_combined_inventory_snapshot(
    target_root: str | Path,
    *,
    source_run_id: str,
    expected_manifest_hash: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Read the verified inventory datasets from one explicit combined run."""
    if not source_run_id:
        raise ValueError("An inventory source run is required")
    datasets, _ = _load_combined_inventory_generation(
        DatasetStore(target_root),
        source_run_id=source_run_id,
        expected_manifest_hash=expected_manifest_hash,
    )
    return datasets


def _load_combined_inventory_generation(
    store: DatasetStore,
    *,
    source_run_id: str,
    expected_manifest_hash: str | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Load and verify one immutable combined generation."""
    generation = (
        store.generation_path(source_run_id)
        if source_run_id
        else store.current_generation()
    )
    if generation is None:
        raise RuntimeError("Combined inventory generation is unavailable")
    manifest = _read_manifest(store, generation=generation)
    manifest_run_id = str(manifest.get("runId") or "")
    if source_run_id and manifest_run_id != source_run_id:
        raise RuntimeError(
            "Combined inventory generation does not match the requested run"
        )
    if (
        expected_manifest_hash is not None
        and manifest.get("integrityHash") != expected_manifest_hash
    ):
        raise RuntimeError(
            "Combined inventory generation does not match the expected manifest"
        )
    if not manifest_run_id:
        raise RuntimeError("Combined inventory generation has no run identity")
    try:
        verified_manifest, datasets = store.read_verified_generation(
            _generation_name(generation),
            required_datasets=_INVENTORY_DATASETS,
            expected_run_id=manifest_run_id,
        )
    except (FileNotFoundError, TypeError, ValueError) as exc:
        raise RuntimeError(
            "Combined inventory generation does not match its manifest"
        ) from exc
    if verified_manifest != manifest:
        raise RuntimeError(
            "Combined inventory generation does not match its manifest"
        )
    return datasets, verified_manifest


def _generation_name(generation: Path | str) -> str:
    """Return the retained directory name, which may differ from its run ID."""
    return str(generation).rstrip("/").rsplit("/", 1)[-1]


def _read_manifest(
    store: DatasetStore,
    *,
    generation: Path | str | None = None,
) -> dict[str, Any]:
    import json

    generation = generation or store.current_generation()
    if generation is None:
        raise ValueError("Inventory generation is unavailable")
    path = f"{generation}/manifest.json"
    try:
        if store.is_remote:
            with store.fs.open(path, "rt") as handle:
                payload = json.loads(handle.read())
        else:
            payload = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Inventory manifest is unreadable for {generation}") from exc
    if not isinstance(payload, dict):
        raise TypeError(f"Inventory manifest is invalid for {generation}")
    return payload


__all__ = [
    "publish_combined_inventory_product",
    "publish_combined_inventory_snapshot",
    "read_combined_inventory_snapshot",
]
