"""Fabric/OneLake table contracts for inventory-owned publication.

The inventory domain keeps the existing slash-delimited logical dataset names
as its compatibility API while publishing to Fabric-safe table names.  These
contracts are intentionally inventory-owned: generic Fabric modules may look up
schemas, but they do not encode inventory lifecycle knowledge.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import pyarrow as pa

from fabric.product_manifest import canonical_schema, schema_hash
from storage.datasets import GenerationPointerConditions

from .models import SOURCE_STATES


@dataclass(frozen=True)
class InventoryFabricContract:
    logical_name: str
    table_name: str
    schema: pa.Schema
    required_fields: tuple[str, ...]
    identity_fields: tuple[str, ...]
    source_status_table: str = ""


@dataclass(frozen=True)
class InventoryQualityReport:
    table_name: str
    rows_checked: int
    rule_counts: dict[str, int] = field(default_factory=dict)
    failures: tuple[dict[str, Any], ...] = ()

    @property
    def failed_records(self) -> int:
        return len({int(failure["row_index"]) for failure in self.failures})

    @property
    def passed(self) -> bool:
        return not self.failures

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_name": self.table_name,
            "rows_checked": self.rows_checked,
            "failed_records": self.failed_records,
            "passed": self.passed,
            "rule_counts": dict(self.rule_counts),
            "failures": list(self.failures),
        }


_OS_SCHEMA = pa.schema(
    [
        pa.field("resource_id", pa.string(), nullable=False),
        pa.field("machine_name", pa.string(), nullable=False),
        pa.field("source_type", pa.string(), nullable=False),
        pa.field("os_name", pa.string(), nullable=False),
        pa.field("os_version", pa.string(), nullable=False),
        pa.field("subscription_id", pa.string(), nullable=False),
        pa.field("resource_group", pa.string(), nullable=False),
        pa.field("environment", pa.string(), nullable=False),
        pa.field("observed_at", pa.string(), nullable=False),
        pa.field("evidence", pa.list_(pa.struct([
            pa.field("source_engine", pa.string()),
            pa.field("source_table", pa.string()),
            pa.field("observed_at", pa.string()),
            pa.field("source_id", pa.string()),
            pa.field("query_version", pa.string()),
        ]))),
        pa.field("source_status", pa.string(), nullable=False),
        pa.field("lifecycle_status", pa.string(), nullable=False),
        pa.field("support_end", pa.string()),
        pa.field("days_remaining", pa.int64()),
        pa.field("review_required", pa.bool_(), nullable=False),
        pa.field("query_version", pa.string(), nullable=False),
        pa.field("os_type", pa.string(), nullable=False),
        pa.field("image_publisher", pa.string(), nullable=False),
        pa.field("image_offer", pa.string(), nullable=False),
        pa.field("image_sku", pa.string(), nullable=False),
        pa.field("image_version", pa.string(), nullable=False),
        pa.field("computer_name", pa.string(), nullable=False),
        pa.field("machine_status", pa.string(), nullable=False),
        pa.field("support_channel", pa.string(), nullable=False),
        pa.field("lifecycle_evidence", pa.list_(pa.string())),
    ]
)

_SOURCE_STATUS_SCHEMA = pa.schema(
    [
        pa.field("source_type", pa.string(), nullable=False),
        pa.field("state", pa.string(), nullable=False),
        pa.field("observed_at", pa.string(), nullable=False),
        pa.field("query_version", pa.string(), nullable=False),
        pa.field("row_count", pa.int64(), nullable=False),
        pa.field("error", pa.string(), nullable=False),
        pa.field("run_id", pa.string(), nullable=False),
        pa.field("requested_scope", pa.string(), nullable=False),
    ]
)

_SOFTWARE_SCHEMA = pa.schema(
    [
        pa.field("software_name", pa.string(), nullable=False),
        pa.field("software_version", pa.string(), nullable=False),
        pa.field("canonical_name", pa.string(), nullable=False),
        pa.field("canonical_version", pa.string(), nullable=False),
        pa.field("canonical_identity", pa.string(), nullable=False),
        pa.field("raw_software_name", pa.string(), nullable=False),
        pa.field("raw_software_version", pa.string(), nullable=False),
        pa.field("raw_identity", pa.struct([
            pa.field("name", pa.string()),
            pa.field("version", pa.string()),
        ])),
        pa.field("resource_id", pa.string(), nullable=False),
        pa.field("machine_name", pa.string(), nullable=False),
        pa.field("computer", pa.string(), nullable=False),
        pa.field("source_computer_id", pa.string(), nullable=False),
        pa.field("source_type", pa.string()),
        pa.field("join_status", pa.string(), nullable=False),
        pa.field("resource_join_status", pa.string(), nullable=False),
        pa.field("subscription_id", pa.string(), nullable=False),
        pa.field("resource_group", pa.string(), nullable=False),
        pa.field("environment", pa.string(), nullable=False),
        pa.field("publisher", pa.string(), nullable=False),
        pa.field("software_type", pa.string(), nullable=False),
        pa.field("observed_at", pa.string(), nullable=False),
        pa.field("time_generated", pa.string(), nullable=False),
        pa.field("evidence", pa.list_(pa.struct([
            pa.field("source_engine", pa.string()),
            pa.field("source_table", pa.string()),
            pa.field("observed_at", pa.string()),
            pa.field("source_id", pa.string()),
            pa.field("query_version", pa.string()),
        ]))),
        pa.field("mapping_id", pa.string(), nullable=False),
        pa.field("mapping_status", pa.string(), nullable=False),
        pa.field("mapping_revision", pa.int64(), nullable=False),
        pa.field("mapping_method", pa.string(), nullable=False),
        pa.field("mapping_confidence", pa.float64(), nullable=False),
        pa.field("mapping_provenance", pa.string()),
        pa.field("mapping_source_timestamp", pa.string(), nullable=False),
    ]
)

_SOFTWARE_STATUS_SCHEMA = pa.schema(
    [
        pa.field("source_type", pa.string(), nullable=False),
        pa.field("state", pa.string(), nullable=False),
        pa.field("observed_at", pa.string(), nullable=False),
        pa.field("query_version", pa.string(), nullable=False),
        pa.field("row_count", pa.int64(), nullable=False),
        pa.field("error", pa.string(), nullable=False),
        pa.field("workspace_count", pa.int64(), nullable=False),
        pa.field("requested_scope", pa.string(), nullable=False),
    ]
)

_RESOURCE_OBSERVATION_SCHEMA = pa.schema(
    [
        pa.field("tenant_id", pa.string(), nullable=False),
        pa.field("subscription_id", pa.string(), nullable=False),
        pa.field("resource_id", pa.string(), nullable=False),
        pa.field("timestamp", pa.string(), nullable=False),
        pa.field("change_version", pa.string(), nullable=False),
        pa.field("ingestion_run_id", pa.string(), nullable=False),
        pa.field("resource_name", pa.string(), nullable=False),
        pa.field("resource_type", pa.string(), nullable=False),
        pa.field("resource_group", pa.string(), nullable=False),
        pa.field("location", pa.string(), nullable=False),
        pa.field("family", pa.string(), nullable=False),
        pa.field("sku", pa.string(), nullable=False),
        pa.field("tier", pa.string(), nullable=False),
        pa.field("runtime", pa.string(), nullable=False),
        pa.field("provisioning_state", pa.string(), nullable=False),
        pa.field("os_name", pa.string(), nullable=False),
        pa.field("os_version", pa.string(), nullable=False),
        pa.field("source_type", pa.string(), nullable=False),
        pa.field("source_table", pa.string(), nullable=False),
        pa.field("observed_at", pa.string(), nullable=False),
        pa.field("query_version", pa.string(), nullable=False),
        pa.field("provider_payload_json", pa.string(), nullable=False),
        pa.field("tags_json", pa.string(), nullable=False),
        pa.field("provenance_json", pa.string(), nullable=False),
    ]
)

INVENTORY_FABRIC_CONTRACTS: dict[str, InventoryFabricContract] = {
    "inventory/os_observations": InventoryFabricContract(
        logical_name="inventory/os_observations",
        table_name="inventory_os_observations",
        schema=_OS_SCHEMA,
        required_fields=(
            "resource_id",
            "machine_name",
            "source_type",
            "subscription_id",
            "resource_group",
            "observed_at",
            "evidence",
            "source_status",
            "query_version",
        ),
        identity_fields=("source_type", "resource_id"),
        source_status_table="inventory_source_status",
    ),
    "inventory/source_status": InventoryFabricContract(
        logical_name="inventory/source_status",
        table_name="inventory_source_status",
        schema=_SOURCE_STATUS_SCHEMA,
        required_fields=(
            "source_type",
            "state",
            "observed_at",
            "query_version",
            "row_count",
            "run_id",
            "requested_scope",
        ),
        identity_fields=("source_type", "requested_scope"),
    ),
    "inventory/software_observations": InventoryFabricContract(
        logical_name="inventory/software_observations",
        table_name="inventory_software_observations",
        schema=_SOFTWARE_SCHEMA,
        required_fields=(
            "software_name",
            "software_version",
            "canonical_identity",
            "resource_id",
            "machine_name",
            "source_computer_id",
            "join_status",
            "subscription_id",
            "resource_group",
            "environment",
            "observed_at",
            "evidence",
        ),
        identity_fields=("resource_id", "source_computer_id", "canonical_identity"),
        source_status_table="inventory_software_source_status",
    ),
    "inventory/software_source_status": InventoryFabricContract(
        logical_name="inventory/software_source_status",
        table_name="inventory_software_source_status",
        schema=_SOFTWARE_STATUS_SCHEMA,
        required_fields=(
            "source_type",
            "state",
            "observed_at",
            "query_version",
            "row_count",
            "workspace_count",
            "requested_scope",
        ),
        identity_fields=("source_type", "requested_scope"),
    ),
    "inventory/resource_observations": InventoryFabricContract(
        logical_name="inventory/resource_observations",
        table_name="inventory_resource_observations",
        schema=_RESOURCE_OBSERVATION_SCHEMA,
        required_fields=(
            "tenant_id",
            "subscription_id",
            "resource_id",
            "timestamp",
            "change_version",
            "ingestion_run_id",
            "resource_type",
            "family",
            "source_type",
            "source_table",
            "observed_at",
            "query_version",
            "provider_payload_json",
            "provenance_json",
        ),
        identity_fields=("family", "resource_id"),
    ),
}

INVENTORY_FABRIC_SCHEMAS_BY_TABLE = {
    contract.table_name: contract.schema
    for contract in INVENTORY_FABRIC_CONTRACTS.values()
}

INVENTORY_PRODUCT_GENERATION_FIELD = "product_generation_id"
INVENTORY_SUBSCRIPTION_SCOPE_FIELD = "subscription_scope_key"
INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD = "resource_payload_hash"
INVENTORY_PRODUCT_SCHEMA_VERSION = "inventory-product/v1"
_INVENTORY_PRODUCT_POINTER = "inventory-products/current.json"
_SHA256 = re.compile(r"(?:sha256:)?[0-9a-f]{64}\Z")


class InventoryProductRelationStrategy(str, Enum):
    """The selected, inventory-specific shadow relation and pointer strategy."""

    GENERATION_SHADOW_NAMESPACED_POINTER = "generation-shadow-namespaced-pointer"


@dataclass(frozen=True)
class InventoryProductTableEvidence:
    """Expected or persisted schema, count, and hashes for one product table."""

    schema: pa.Schema
    row_count: int
    content_hash: str
    schema_hash: str


@dataclass(frozen=True)
class InventoryProductMigrationRelation:
    """A legacy relation and its generation-qualified shadow target."""

    source: InventoryFabricContract
    target: InventoryFabricContract
    expected: InventoryProductTableEvidence


@dataclass(frozen=True)
class InventoryProductSchemaMigration:
    """Side-effect-free migration specification, not publication authority.

    The source is the captured active immutable source generation, not a live
    read from the mutable legacy Fabric relation. A false persisted_matches
    result blocks pointer CAS; a true result alone does not authorize CAS.
    Callers must obtain persisted evidence independently and still enforce
    audit, lease, and predecessor pointer conditions.
    """

    source_generation: str
    product_generation_id: str
    relations: tuple[InventoryProductMigrationRelation, ...]
    predecessor_pointer: GenerationPointerConditions
    schema_version: str = INVENTORY_PRODUCT_SCHEMA_VERSION
    strategy: InventoryProductRelationStrategy = (
        InventoryProductRelationStrategy.GENERATION_SHADOW_NAMESPACED_POINTER
    )
    pointer_path: str = _INVENTORY_PRODUCT_POINTER
    steps: tuple[str, ...] = (
        "stage_all_relations_from_immutable_source",
        "verify_persisted_schema_count_and_hashes",
        "write_completeness_marker_last",
        "persist_audit_intent",
        "recheck_predecessor_and_lease",
        "conditional_pointer_cas",
    )
    retained_history: tuple[str, ...] = (
        "legacy_relations",
        "source_generations",
        "product_generations",
        "ontology_generations",
        "exposure_generations",
        "audit_records",
    )

    def persisted_matches(
        self, persisted: Mapping[str, InventoryProductTableEvidence]
    ) -> bool:
        """Check all persisted tables; matching evidence alone does not perform CAS."""
        targets = generation_qualified_inventory_contracts()
        if len(self.relations) != len(targets):
            return False
        if any(
            not isinstance(relation, InventoryProductMigrationRelation)
            or not isinstance(relation.source, InventoryFabricContract)
            for relation in self.relations
        ):
            return False
        if {relation.source.logical_name for relation in self.relations} != set(targets):
            return False
        if any(
            relation.source != INVENTORY_FABRIC_CONTRACTS[relation.source.logical_name]
            or relation.target != targets[relation.source.logical_name]
            or not isinstance(relation.expected, InventoryProductTableEvidence)
            or not isinstance(relation.expected.schema, pa.Schema)
            or not relation.expected.schema.equals(
                relation.target.schema, check_metadata=True
            )
            or type(relation.expected.row_count) is not int
            or relation.expected.row_count < 0
            or not isinstance(relation.expected.content_hash, str)
            or not _SHA256.fullmatch(relation.expected.content_hash)
            or not isinstance(relation.expected.schema_hash, str)
            or not _SHA256.fullmatch(relation.expected.schema_hash)
            or relation.expected.schema_hash.removeprefix("sha256:")
            != schema_hash(relation.expected.schema)
            for relation in self.relations
        ):
            return False
        expected = {relation.source.logical_name: relation.expected for relation in self.relations}
        if set(persisted) != set(expected):
            return False
        for logical_name, wanted in expected.items():
            actual = persisted[logical_name]
            if not isinstance(actual, InventoryProductTableEvidence):
                return False
            if (
                not isinstance(actual.schema, pa.Schema)
                or not _same_physical_schema(actual.schema, wanted.schema)
                or type(actual.row_count) is not int
                or actual.row_count != wanted.row_count
                or actual.content_hash != wanted.content_hash
                or actual.schema_hash != wanted.schema_hash
            ):
                return False
        return True


def _same_physical_schema(left: pa.Schema, right: pa.Schema) -> bool:
    try:
        return canonical_schema(left).equals(canonical_schema(right), check_metadata=True)
    except (TypeError, ValueError):
        return False


def generation_qualified_inventory_contracts() -> dict[str, InventoryFabricContract]:
    """Return five isolated product shadow contracts, keyed by logical name."""
    shadow_names = {
        contract.table_name: f"{contract.table_name}_product_v1"
        for contract in INVENTORY_FABRIC_CONTRACTS.values()
    }
    return {
        logical_name: InventoryFabricContract(
            logical_name=logical_name,
            table_name=shadow_names[contract.table_name],
            schema=pa.schema([
                *contract.schema,
                pa.field(INVENTORY_PRODUCT_GENERATION_FIELD, pa.string(), nullable=False),
                *(
                    [pa.field(INVENTORY_SUBSCRIPTION_SCOPE_FIELD, pa.string(), nullable=False)]
                    if logical_name in {
                        "inventory/os_observations", "inventory/resource_observations",
                        "inventory/software_observations",
                    }
                    else []
                ),
                *(
                    [pa.field(INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD, pa.string(), nullable=False)]
                    if logical_name == "inventory/resource_observations"
                    else []
                ),
            ]),
            required_fields=(
                *contract.required_fields,
                INVENTORY_PRODUCT_GENERATION_FIELD,
                *(
                    (INVENTORY_SUBSCRIPTION_SCOPE_FIELD,)
                    if logical_name in {
                        "inventory/os_observations", "inventory/resource_observations",
                        "inventory/software_observations",
                    }
                    else ()
                ),
                *(
                    (INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD,)
                    if logical_name == "inventory/resource_observations"
                    else ()
                ),
            ),
            identity_fields=(INVENTORY_PRODUCT_GENERATION_FIELD, *contract.identity_fields),
            source_status_table=(
                shadow_names[contract.source_status_table]
                if contract.source_status_table
                else ""
            ),
        )
        for logical_name, contract in INVENTORY_FABRIC_CONTRACTS.items()
    }


def plan_inventory_product_schema_migration(
    *,
    source_generation: str,
    product_generation_id: str,
    table_evidence: Mapping[str, InventoryProductTableEvidence],
    predecessor_pointer: GenerationPointerConditions,
) -> InventoryProductSchemaMigration:
    """Describe a non-destructive backfill and verification-gated pointer CAS.

    Evidence is keyed by logical dataset and must describe the intended target
    rows (including the generation discriminator). It is not persisted here.
    """
    for value in (source_generation, product_generation_id):
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError("generation identifiers must be nonempty and canonical")
    if (
        not isinstance(predecessor_pointer, GenerationPointerConditions)
        or type(predecessor_pointer.fence) is not int
    ):
        raise ValueError("predecessor pointer conditions are required")
    if predecessor_pointer != GenerationPointerConditions.initial():
        predecessor_strings = (
            predecessor_pointer.etag,
            predecessor_pointer.owner_id,
            predecessor_pointer.source_generation,
            predecessor_pointer.active_generation,
        )
        if predecessor_pointer.fence < 1 or any(
            not isinstance(value, str) or not value.strip()
            for value in predecessor_strings
        ):
            raise ValueError("predecessor pointer conditions are incomplete")
    targets = generation_qualified_inventory_contracts()
    if set(table_evidence) != set(targets):
        raise ValueError("table evidence must cover exactly the five inventory datasets")
    relations = []
    for name, target in targets.items():
        evidence = table_evidence[name]
        if (
            not isinstance(evidence, InventoryProductTableEvidence)
            or not isinstance(evidence.schema, pa.Schema)
            or not evidence.schema.equals(target.schema, check_metadata=True)
            or type(evidence.row_count) is not int
            or evidence.row_count < 0
            or not isinstance(evidence.content_hash, str)
            or not _SHA256.fullmatch(evidence.content_hash)
            or not isinstance(evidence.schema_hash, str)
            or not _SHA256.fullmatch(evidence.schema_hash)
            or evidence.schema_hash.removeprefix("sha256:") != schema_hash(target.schema)
        ):
            raise ValueError(f"invalid target evidence for inventory dataset: {name}")
        relations.append(
            InventoryProductMigrationRelation(
                source=INVENTORY_FABRIC_CONTRACTS[name],
                target=target,
                expected=evidence,
            )
        )
    return InventoryProductSchemaMigration(
        source_generation=source_generation,
        product_generation_id=product_generation_id,
        relations=tuple(relations),
        predecessor_pointer=predecessor_pointer,
    )


def contract_for_logical_name(logical_name: str) -> InventoryFabricContract:
    try:
        return INVENTORY_FABRIC_CONTRACTS[logical_name]
    except KeyError as exc:
        raise KeyError(f"No inventory Fabric contract for dataset: {logical_name}") from exc


def contract_for_table_name(table_name: str) -> InventoryFabricContract:
    for contract in INVENTORY_FABRIC_CONTRACTS.values():
        if contract.table_name == table_name:
            return contract
    raise KeyError(f"No inventory Fabric contract for table: {table_name}")


def logical_name_for_table(table_name: str) -> str:
    return contract_for_table_name(table_name).logical_name


def fabric_table_for_logical_name(logical_name: str) -> str:
    return contract_for_logical_name(logical_name).table_name


def validate_inventory_dataset(
    logical_name: str,
    rows: Sequence[Mapping[str, Any]],
) -> InventoryQualityReport:
    contract = contract_for_logical_name(logical_name)
    failures: list[dict[str, Any]] = []
    counts = {
        "required_fields": 0,
        "duplicates": 0,
        "source_state": 0,
        "assessment_fields": 0,
    }
    seen: set[tuple[str, ...]] = set()
    for index, row in enumerate(rows):
        missing = [field for field in contract.required_fields if _missing(row.get(field))]
        if missing:
            counts["required_fields"] += 1
            failures.append(_failure(index, "required_fields", ",".join(missing)))

        identity = tuple(
            _identity_component(field, row.get(field))
            for field in contract.identity_fields
        )
        if any(identity):
            if identity in seen:
                counts["duplicates"] += 1
                failures.append(_failure(index, "duplicates", "|".join(identity)))
            seen.add(identity)

        state = row.get("state") if logical_name.endswith("source_status") else row.get("source_status")
        if state is not None and str(state).casefold() not in SOURCE_STATES:
            counts["source_state"] += 1
            failures.append(_failure(index, "source_state", str(state)))

        assessment_fields = sorted(set(row) - set(contract.schema.names))
        if assessment_fields:
            counts["assessment_fields"] += 1
            failures.append(_failure(index, "assessment_fields", ",".join(assessment_fields)))

    return InventoryQualityReport(
        table_name=contract.table_name,
        rows_checked=len(rows),
        rule_counts=counts,
        failures=tuple(failures),
    )


def _missing(value: Any) -> bool:
    return value is None or value == ""


def _identity_component(field: str, value: Any) -> str:
    if field == "requested_scope":
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return value.strip().casefold()
        if isinstance(value, Mapping):
            normalized = []
            for key, raw_values in value.items():
                values = raw_values if isinstance(raw_values, (list, tuple)) else [raw_values]
                normalized.append(
                    (
                        str(key).strip().casefold(),
                        sorted({str(item).strip().casefold() for item in values}),
                    )
                )
            return json.dumps(sorted(normalized), separators=(",", ":"))
    return str(value or "").strip().casefold()


def _failure(index: int, rule: str, detail: str) -> dict[str, Any]:
    return {"row_index": index, "rule": rule, "detail": detail}


__all__ = [
    "INVENTORY_FABRIC_CONTRACTS",
    "INVENTORY_FABRIC_SCHEMAS_BY_TABLE",
    "INVENTORY_PRODUCT_GENERATION_FIELD",
    "INVENTORY_PRODUCT_SCHEMA_VERSION",
    "INVENTORY_SUBSCRIPTION_SCOPE_FIELD",
    "InventoryFabricContract",
    "InventoryProductMigrationRelation",
    "InventoryProductRelationStrategy",
    "InventoryProductSchemaMigration",
    "InventoryProductTableEvidence",
    "InventoryQualityReport",
    "contract_for_logical_name",
    "contract_for_table_name",
    "fabric_table_for_logical_name",
    "generation_qualified_inventory_contracts",
    "logical_name_for_table",
    "plan_inventory_product_schema_migration",
    "validate_inventory_dataset",
]
