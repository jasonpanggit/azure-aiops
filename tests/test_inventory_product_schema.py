from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pyarrow as pa
import pytest

from fabric.product_manifest import schema_hash
from intelligence.inventory.fabric_contracts import (
    INVENTORY_FABRIC_CONTRACTS,
    INVENTORY_PRODUCT_GENERATION_FIELD,
    INVENTORY_PRODUCT_SCHEMA_VERSION,
    INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD,
    INVENTORY_SUBSCRIPTION_SCOPE_FIELD,
    InventoryProductRelationStrategy,
    InventoryProductTableEvidence,
    generation_qualified_inventory_contracts,
    plan_inventory_product_schema_migration,
)
from storage.datasets import GenerationPointerConditions


def _evidence() -> dict[str, InventoryProductTableEvidence]:
    return {
        name: InventoryProductTableEvidence(
            schema=contract.schema,
            row_count=index,
            content_hash=f"{index:064x}",
            schema_hash=f"sha256:{schema_hash(contract.schema)}",
        )
        for index, (name, contract) in enumerate(
            generation_qualified_inventory_contracts().items()
        )
    }


def _plan(
    evidence: dict[str, InventoryProductTableEvidence] | None = None,
    predecessor: GenerationPointerConditions | None = None,
):
    return plan_inventory_product_schema_migration(
        source_generation="source-1",
        product_generation_id="product-1",
        table_evidence=_evidence() if evidence is None else evidence,
        predecessor_pointer=(
            GenerationPointerConditions.initial() if predecessor is None else predecessor
        ),
    )


def test_five_shadow_contracts_are_isolated_and_generation_qualified() -> None:
    shadows = generation_qualified_inventory_contracts()
    assert len(shadows) == 5
    assert set(shadows) == set(INVENTORY_FABRIC_CONTRACTS)
    assert len({contract.table_name for contract in shadows.values()}) == 5

    for name, shadow in shadows.items():
        legacy = INVENTORY_FABRIC_CONTRACTS[name]
        assert shadow.table_name == f"{legacy.table_name}_product_v1"
        extra = {INVENTORY_PRODUCT_GENERATION_FIELD}
        if name in {
            "inventory/os_observations",
            "inventory/software_observations",
            "inventory/resource_observations",
        }:
            extra.add(INVENTORY_SUBSCRIPTION_SCOPE_FIELD)
            assert shadow.schema.field(INVENTORY_SUBSCRIPTION_SCOPE_FIELD) == pa.field(
                INVENTORY_SUBSCRIPTION_SCOPE_FIELD, pa.string(), nullable=False
            )
        if name == "inventory/resource_observations":
            extra.add(INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD)
            assert shadow.schema.field(INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD) == pa.field(
                INVENTORY_RESOURCE_PAYLOAD_HASH_FIELD, pa.string(), nullable=False
            )
        assert pa.schema([field for field in shadow.schema if field.name not in extra]).equals(
            legacy.schema, check_metadata=True
        )
        assert shadow.schema.field(INVENTORY_PRODUCT_GENERATION_FIELD) == pa.field(
            "product_generation_id", pa.string(), nullable=False
        )
        assert INVENTORY_PRODUCT_GENERATION_FIELD in shadow.required_fields
        assert INVENTORY_PRODUCT_GENERATION_FIELD in shadow.identity_fields
        assert INVENTORY_PRODUCT_GENERATION_FIELD not in legacy.schema.names
        if legacy.source_status_table:
            assert shadow.source_status_table == f"{legacy.source_status_table}_product_v1"


def test_migration_pins_source_targets_predecessor_and_safe_order() -> None:
    predecessor = GenerationPointerConditions(
        etag='"v1"', owner_id="owner", fence=3,
        source_generation="source-0", active_generation="product-0",
    )
    migration = _plan(predecessor=predecessor)
    assert migration.source_generation == "source-1"
    assert migration.product_generation_id == "product-1"
    assert migration.predecessor_pointer == predecessor
    assert migration.schema_version == INVENTORY_PRODUCT_SCHEMA_VERSION
    assert migration.strategy is (
        InventoryProductRelationStrategy.GENERATION_SHADOW_NAMESPACED_POINTER
    )
    assert migration.pointer_path == "inventory-products/current.json"
    assert {relation.source.logical_name for relation in migration.relations} == set(
        INVENTORY_FABRIC_CONTRACTS
    )
    assert len(migration.relations) == 5
    assert all(
        relation.target == generation_qualified_inventory_contracts()[relation.source.logical_name]
        for relation in migration.relations
    )
    assert migration.steps.index("stage_all_relations_from_immutable_source") < (
        migration.steps.index("verify_persisted_schema_count_and_hashes")
    ) < migration.steps.index("write_completeness_marker_last") < (
        migration.steps.index("conditional_pointer_cas")
    )
    assert set(migration.retained_history) == {
        "legacy_relations", "source_generations", "product_generations",
        "ontology_generations", "exposure_generations", "audit_records",
    }
    with pytest.raises(FrozenInstanceError):
        migration.source_generation = "other"


@pytest.mark.parametrize("mismatch", ["missing", "extra", "schema", "count", "content", "schema_hash"])
def test_persisted_verification_rejects_incomplete_or_mismatched_evidence(mismatch: str) -> None:
    evidence = _evidence()
    migration = _plan(evidence)
    assert migration.persisted_matches(evidence)
    name = next(iter(evidence))
    if mismatch == "missing":
        del evidence[name]
    elif mismatch == "extra":
        evidence["inventory/extra"] = evidence[name]
    elif mismatch == "schema":
        evidence[name] = replace(evidence[name], schema=pa.schema([]))
    elif mismatch == "count":
        evidence[name] = replace(evidence[name], row_count=evidence[name].row_count + 1)
    elif mismatch == "content":
        evidence[name] = replace(evidence[name], content_hash="f" * 64)
    else:
        evidence[name] = replace(evidence[name], schema_hash="f" * 64)
    assert not migration.persisted_matches(evidence)


def test_persisted_verification_rejects_incomplete_descriptor() -> None:
    migration = _plan()
    truncated = replace(migration, relations=migration.relations[:-1])
    assert not truncated.persisted_matches(
        {relation.source.logical_name: relation.expected for relation in truncated.relations}
    )


def test_persisted_verification_rejects_forged_schema_hash_in_descriptor() -> None:
    migration = _plan()
    relation = migration.relations[0]
    forged = replace(relation.expected, schema_hash="f" * 64)
    altered = replace(migration, relations=(replace(relation, expected=forged), *migration.relations[1:]))
    persisted = {
        item.source.logical_name: item.expected for item in altered.relations
    }
    assert not altered.persisted_matches(persisted)


def test_persisted_verification_rejects_forged_source_relation() -> None:
    migration = _plan()
    relation = migration.relations[0]
    forged = replace(relation.source, table_name="unrelated_table")
    altered = replace(migration, relations=(replace(relation, source=forged), *migration.relations[1:]))
    assert not altered.persisted_matches(_evidence())


@pytest.mark.parametrize("invalid", ["missing", "extra", "schema", "count", "content", "schema_hash"])
def test_planning_rejects_invalid_expected_evidence(invalid: str) -> None:
    evidence = _evidence()
    name = next(iter(evidence))
    if invalid == "missing":
        del evidence[name]
    elif invalid == "extra":
        evidence["inventory/extra"] = evidence[name]
    elif invalid == "schema":
        evidence[name] = replace(evidence[name], schema=pa.schema([]))
    elif invalid == "count":
        evidence[name] = replace(evidence[name], row_count=-1)
    elif invalid == "content":
        evidence[name] = replace(evidence[name], content_hash="bad")
    else:
        evidence[name] = replace(evidence[name], schema_hash="bad")
    with pytest.raises(ValueError):
        _plan(evidence)


def test_planning_requires_valid_predecessor_and_generation_identifiers() -> None:
    incomplete = GenerationPointerConditions(
        etag=None, owner_id="owner", fence=1,
        source_generation="old", active_generation="old",
    )
    with pytest.raises(ValueError, match="predecessor"):
        _plan(predecessor=incomplete)
    with pytest.raises(ValueError, match="predecessor"):
        _plan(predecessor=replace(GenerationPointerConditions.initial(), fence=False))
    with pytest.raises(ValueError, match="generation"):
        plan_inventory_product_schema_migration(
            source_generation=" ",
            product_generation_id="product-1",
            table_evidence=_evidence(),
            predecessor_pointer=GenerationPointerConditions.initial(),
        )
