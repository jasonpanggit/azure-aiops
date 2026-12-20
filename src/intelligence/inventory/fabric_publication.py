from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from fabric.product_manifest import (
    DomainProduct,
    DomainProductManifest,
    ProductQuality,
    ProductTable,
    ProductTableManifest,
    schema_hash,
)
from fabric.product_publisher import ProductPublicationSafetyError, ProductTableContract
from storage.datasets import (
    DatasetStore,
    GenerationPointerConditions,
    GenerationPointerSnapshot,
)

from .fabric_contracts import (
    INVENTORY_FABRIC_CONTRACTS,
    INVENTORY_PRODUCT_GENERATION_FIELD,
    INVENTORY_PRODUCT_SCHEMA_VERSION,
    INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD,
    INVENTORY_SUBSCRIPTION_SCOPE_FIELD,
    InventoryFabricContract,
    generation_qualified_inventory_contracts,
    validate_inventory_dataset,
)
from .models import resource_payload_hash
from .onelake_publication import InventoryOneLakePublisher, _fabric_row
from .payload_store import InventoryPayloadStager
from .status_store import InventoryStatusStager

if TYPE_CHECKING:
    from fabric.product_publisher import FabricProductPublisher


@dataclass
class InventoryFabricPublisher:
    """Publish inventory logical datasets through Fabric contracts.

    The local ``DatasetStore`` remains the compatibility/staging writer for
    existing readers.  ``fabric_tables`` records the Fabric-native table payloads
    that a real OneLake/Delta writer can persist without changing read shapes.
    """

    store: DatasetStore
    onelake: InventoryOneLakePublisher | None = None
    fabric_tables: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    table_writes: dict[str, dict[str, Any]] = field(default_factory=dict)

    def publish(
        self,
        datasets: Mapping[str, list[dict[str, Any]]],
        *,
        query_results: Mapping[str, list[dict[str, Any]]] | None = None,
        run_metadata: Mapping[str, Any] | None = None,
        persist_compatibility: bool = True,
        assert_lock_held: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Publish validated inventory tables and optionally update the store."""
        if assert_lock_held is not None:
            assert_lock_held()
        logical_datasets = {name: list(rows) for name, rows in datasets.items()}
        for logical_name, rows in logical_datasets.items():
            report = validate_inventory_dataset(logical_name, rows)
            if not report.passed:
                raise ValueError(f"Inventory quality validation failed: {report.to_dict()}")

        published_datasets: dict[str, list[dict[str, Any]]] = {}
        for logical_name, rows in logical_datasets.items():
            contract = INVENTORY_FABRIC_CONTRACTS[logical_name]
            self.fabric_tables[contract.table_name] = list(rows)
            if self.onelake is not None:
                if assert_lock_held is not None:
                    assert_lock_held()
                write = self.onelake.publish_table(contract, rows)
                self.table_writes[contract.table_name] = {
                    "tableUri": write.table_uri,
                    "rowsProcessed": write.result.rows_processed,
                    "rowsAdded": write.result.rows_added,
                    "rowsRemoved": write.result.rows_removed,
                    "skipped": write.result.skipped,
                    "version": write.result.version,
                }
            # Every dataset is written under both its logical ("inventory/x")
            # and Fabric table ("inventory_x") name. Readers -- the connection
            # merge in combine.py and the republish path -- address datasets by
            # logical name, so omitting it here makes the rows unreadable and
            # the next republish silently writes the dataset back as empty.
            published_datasets[logical_name] = list(rows)
            published_datasets[contract.table_name] = list(rows)

        metadata = {
            "runId": "inventory-refresh",
            "status": "completed",
            "queryVersion": "1.0.0",
            **dict(run_metadata or {}),
            "fabricTables": {
                logical_name: INVENTORY_FABRIC_CONTRACTS[logical_name].table_name
                for logical_name in logical_datasets
            },
            "fabricTableWrites": dict(self.table_writes),
        }
        if not persist_compatibility:
            return {
                **metadata,
                "datasets": {
                    name: {"rowCount": len(rows)}
                    for name, rows in sorted(published_datasets.items())
                },
            }
        return self.store.publish(
            published_datasets,
            dict(query_results or {}),
            metadata,
            ontology={},
            **({"assert_lock_held": assert_lock_held} if assert_lock_held is not None else {}),
        )


__all__ = ["InventoryFabricPublisher"]


_SOFTWARE = "inventory/software_observations"


_SOFTWARE_STATUS = "inventory/software_source_status"


_RETAINED_SOFTWARE_MESSAGE = (
    "Fabric software observations retained; source count describes staged acquisition"
)


@dataclass(frozen=True, slots=True)
class InventoryProductSubmission:
    """A product and the exact predecessor conditions for its promotion."""

    product: DomainProduct
    pointer_conditions: GenerationPointerConditions
    owner_id: str
    fence: int


def inventory_product_table_contracts() -> tuple[ProductTableContract, ...]:
    """Return inventory-owned declarations independently of a candidate product."""
    return tuple(
        ProductTableContract(
            logical_name=name,
            physical_name=contract.table_name,
            schema_version=INVENTORY_PRODUCT_SCHEMA_VERSION,
            schema_hash=schema_hash(contract.schema),
        )
        for name, contract in sorted(generation_qualified_inventory_contracts().items())
    )


def _product_row(
    contract: InventoryFabricContract, row: Mapping[str, Any], product_generation_id: str
) -> dict[str, Any]:
    normalized = _fabric_row(contract, row)
    normalized[INVENTORY_PRODUCT_GENERATION_FIELD] = product_generation_id
    if INVENTORY_SUBSCRIPTION_SCOPE_FIELD in contract.schema.names:
        normalized[INVENTORY_SUBSCRIPTION_SCOPE_FIELD] = str(
            row.get("subscription_id") or ""
        ).strip().casefold()
    if INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD in contract.schema.names:
        normalized[INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD] = resource_payload_hash(
            normalized.get("tags_json"), normalized.get("provider_payload_json")
        )
    return normalized


def build_inventory_domain_product(
    *,
    datasets: Mapping[str, Sequence[Mapping[str, Any]]],
    source_generation: str,
    product_generation_id: str,
) -> DomainProduct:
    """Build the immutable five-table product from one computed source generation."""
    contracts = generation_qualified_inventory_contracts()
    if set(datasets) != set(contracts):
        raise ValueError("inventory product requires the exact five declared datasets")
    if any(
        not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]+", value) is None
        for value in (source_generation, product_generation_id)
    ):
        raise ValueError("source and product generation IDs must be safe path segments")

    tables: list[ProductTable] = []
    manifests: list[ProductTableManifest] = []
    for logical_name, contract in sorted(contracts.items()):
        source_rows = datasets[logical_name]
        quality = validate_inventory_dataset(logical_name, source_rows)
        if not quality.passed:
            raise ValueError(f"inventory product quality validation failed for {logical_name} {quality.failures[:2]}")
        table = ProductTable.from_rows(
            logical_name=logical_name,
            physical_name=contract.table_name,
            schema=contract.schema,
            rows=[_product_row(contract, row, product_generation_id) for row in source_rows],
        )
        tables.append(table)
        manifests.append(
            ProductTableManifest(
                logical_name=logical_name,
                physical_name=contract.table_name,
                schema_version=INVENTORY_PRODUCT_SCHEMA_VERSION,
                row_count=len(table.canonical_rows),
                content_hash=table.content_hash,
                schema_hash=schema_hash(table.schema),
                quality=ProductQuality(
                    passed=quality.passed,
                    failed_records=quality.failed_records,
                    rules=tuple(sorted(quality.rule_counts.items())),
                ),
            )
        )

    manifest = DomainProductManifest(
        product_name="inventory",
        product_generation_id=product_generation_id,
        source_generation=source_generation,
        schema_version=INVENTORY_PRODUCT_SCHEMA_VERSION,
        atomic_group="inventory",
        tables=tuple(manifests),
        lineage=(source_generation,),
        compatibility=("inventory-read/v1",),
        product_hash="",
    )
    return DomainProduct(
        manifest=replace(manifest, product_hash=manifest.computed_hash()),
        tables=tuple(tables),
    )


def submit_inventory_domain_product(
    publisher: FabricProductPublisher,
    submission: InventoryProductSubmission,
    *,
    lease_guard: Callable[[], None] | None = None,
    rollback_fence_allocator: Callable[[], int] | None = None,
    visibility_check: Callable[[str], None] | None = None,
    candidate_gate: Callable[[DomainProduct], None] | None = None,
) -> GenerationPointerSnapshot:
    """Submit the inventory-owned product to the generic fenced publisher.

    ``visibility_check`` then ``candidate_gate`` run before the pointer CAS and on the
    already-active retry path; the gate (``publisher_gate``) is passed the candidate
    product and decides by its own mode whether a failure blocks.
    """
    product = submission.product
    generation = product.manifest.product_generation_id

    def pre_cas() -> None:
        if visibility_check is not None:
            visibility_check(generation)
        if candidate_gate is not None:
            candidate_gate(product)

    if lease_guard is not None:
        lease_guard()
    InventoryPayloadStager(publisher.product_root).stage(
        submission.product, lease_guard=lease_guard
    )
    InventoryStatusStager(publisher.product_root).stage(
        submission.product, lease_guard=lease_guard
    )
    if lease_guard is not None:
        lease_guard()
    current = publisher.read_pointer()
    if (
        current.pointer is not None
        and current.pointer.active_generation
        == submission.product.manifest.product_generation_id
    ):
        existing = publisher.read_manifest(
            submission.product.manifest.product_generation_id
        )
        if existing != submission.product.manifest:
            raise ProductPublicationSafetyError(
                "active inventory product generation is immutable"
            )
        pre_cas()
        return current
    return publisher.publish(
        submission.product,
        pointer_conditions=submission.pointer_conditions,
        owner_id=submission.owner_id,
        fence=submission.fence,
        lease_guard=lease_guard,
        rollback_fence_allocator=rollback_fence_allocator,
        pre_cas_hook=pre_cas if visibility_check is not None or candidate_gate is not None else None,
    )


def _retained_software_status(status: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(status)
    if str(result["state"]).casefold() == "ready":
        result["state"] = "stale"
    error = str(result.get("error") or "")
    available = 2048 - len(_RETAINED_SOFTWARE_MESSAGE) - 2
    result["error"] = (
        f"{error[:available]}; {_RETAINED_SOFTWARE_MESSAGE}"
        if error
        else _RETAINED_SOFTWARE_MESSAGE
    )
    return result
