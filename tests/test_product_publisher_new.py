"""Adversarial local product publication tests."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pyarrow as pa
import pytest
from deltalake import DeltaTable, write_deltalake

from fabric.product_manifest import (
    DomainProduct,
    DomainProductManifest,
    ProductQuality,
    ProductTable,
    ProductTableManifest,
    schema_hash,
)
from fabric.product_publisher import (
    FabricProductPublisher,
    ProductPublicationSafetyError,
    ProductTableContract,
)
from storage.datasets import DatasetStore, GenerationPointerConditions

SCHEMA = pa.schema(
    [
        pa.field("product_generation_id", pa.string(), nullable=False),
        pa.field("value", pa.string(), nullable=False),
        pa.field("nested", pa.list_(pa.struct([pa.field("name", pa.string())]))),
    ]
)
TABLE_CONTRACTS = (
    ProductTableContract(
        "inventory/things", "things_product_v1", "1", schema_hash(SCHEMA)
    ),
)


def publisher_for(store):
    return FabricProductPublisher(
        store, product_name="inventory", table_contracts=TABLE_CONTRACTS
    )


def product(generation, value="a", *, empty=False):
    rows = (
        []
        if empty
        else [
            {
                "product_generation_id": generation,
                "value": value,
                "nested": [{"name": "x"}],
            },
            {
                "product_generation_id": generation,
                "value": value,
                "nested": [{"name": "x"}],
            },
        ]
    )
    table = ProductTable.from_rows(
        logical_name="inventory/things",
        physical_name="things_product_v1",
        schema=SCHEMA,
        rows=rows,
    )
    entry = ProductTableManifest(
        table.logical_name,
        table.physical_name,
        "1",
        len(rows),
        table.content_hash,
        schema_hash(SCHEMA),
        ProductQuality(True, 0),
    )
    manifest = DomainProductManifest(
        "inventory",
        generation,
        "source-1",
        "1",
        "inventory",
        (entry,),
        ("source-1",),
        ("inventory-read/v1",),
        "",
    )
    return DomainProduct(
        replace(manifest, product_hash=manifest.computed_hash()), (table,)
    )


def resign(candidate, **updates):
    manifest = replace(candidate.manifest, **updates)
    return replace(
        candidate, manifest=replace(manifest, product_hash=manifest.computed_hash())
    )


def conditions(publisher):
    return GenerationPointerConditions.from_snapshot(publisher.read_pointer())


def test_delta_retention_retry_and_rollback(tmp_path):
    store = DatasetStore(tmp_path)
    publisher = publisher_for(store)
    first, second = product("first"), product("second", "b")
    assert publisher.stage(first) == publisher.stage(first)
    publisher.publish(
        first, pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    publisher.publish(
        second, pointer_conditions=conditions(publisher), owner_id="b", fence=2
    )
    table = DeltaTable(str(tmp_path / "inventory-products/tables/things_product_v1"))
    assert table.count() == 4
    assert {
        row["product_generation_id"] for row in table.to_pyarrow_table().to_pylist()
    } == {"first", "second"}
    assert not (tmp_path / "current.json").exists()
    publisher.rollback(
        target_generation="first",
        pointer_conditions=conditions(publisher),
        owner_id="a",
        fence=3,
    )
    assert publisher.read_pointer().pointer.active_generation == "first"
    assert table.count() == 4


def test_rollback_refuses_a_target_the_reader_would_not_admit(tmp_path):
    from storage.product_reads import ProductReadError

    checked = []

    def reader_admits(generation):
        checked.append(generation)
        raise ProductReadError("no attestation the reader accepts")

    store = DatasetStore(tmp_path)
    publisher = FabricProductPublisher(
        store, product_name="inventory", table_contracts=TABLE_CONTRACTS,
        rollback_target_check=reader_admits,
    )
    first, second = product("first"), product("second", "b")
    publisher.publish(first, pointer_conditions=conditions(publisher), owner_id="a", fence=1)
    publisher.publish(second, pointer_conditions=conditions(publisher), owner_id="b", fence=2)
    with pytest.raises(ProductPublicationSafetyError, match="not admissible"):
        publisher.rollback(
            target_generation="first", pointer_conditions=conditions(publisher),
            owner_id="a", fence=3,
        )
    assert checked == ["first"]
    assert publisher.read_pointer().pointer.active_generation == "second"
    assert publisher.read_pointer().pointer.fence == 2  # no audit, CAS or receipt happened


def test_rollback_to_an_admitted_target_proceeds(tmp_path):
    checked = []
    publisher = FabricProductPublisher(
        DatasetStore(tmp_path), product_name="inventory", table_contracts=TABLE_CONTRACTS,
        rollback_target_check=checked.append,
    )
    publisher.publish(product("first"), pointer_conditions=conditions(publisher), owner_id="a", fence=1)
    publisher.publish(
        product("second", "b"), pointer_conditions=conditions(publisher), owner_id="b", fence=2
    )
    publisher.rollback(
        target_generation="first", pointer_conditions=conditions(publisher),
        owner_id="a", fence=3,
    )
    assert checked == ["first"]
    assert publisher.read_pointer().pointer.active_generation == "first"


@pytest.mark.parametrize("failure_point", ["stage", "verification"])
def test_failed_stage_or_verification_does_not_count_verified_tables(
    tmp_path, monkeypatch, failure_point
):
    from fabric.telemetry import FabricMetrics

    class Instrument:
        def __init__(self):
            self.values = []

        def record(self, value, attributes=None):
            self.values.append((value, dict(attributes or {})))

        add = record

    class Meter:
        def __init__(self):
            self.instruments = {}

        def create_counter(self, name, **_kwargs):
            return self.instruments.setdefault(name, Instrument())

        def create_histogram(self, name, **_kwargs):
            return self.create_counter(name)

    meter = Meter()
    publisher = FabricProductPublisher(
        DatasetStore(tmp_path),
        product_name="inventory",
        table_contracts=TABLE_CONTRACTS,
        inventory_metrics=FabricMetrics(meter=meter),
    )

    def fail(*_args, **_kwargs):
        raise ProductPublicationSafetyError("publication rejected")

    if failure_point == "stage":
        monkeypatch.setattr(publisher, "_stage_product", fail)
    else:
        monkeypatch.setattr(publisher, "_validate_manifest", fail)
    with pytest.raises(ProductPublicationSafetyError, match="publication rejected"):
        publisher._stage(product("candidate"))

    events = meter.instruments["fabric.inventory.product.events"].values
    assert (1, {"phase": failure_point, "outcome": "not_completed"}) in events
    assert meter.instruments["fabric.inventory.product.tables"].values == []


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "extra",
        "duplicate",
        "count",
        "hash",
        "schema",
        "quality",
        "generation",
        "compatibility",
    ],
)
def test_invalid_candidate_does_not_move_pointer(tmp_path, kind):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.publish(
        product("good"), pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    candidate = product("bad")
    entry = candidate.manifest.tables[0]
    if kind == "missing":
        candidate = replace(candidate, tables=())
    elif kind == "extra":
        candidate = replace(candidate, tables=candidate.tables * 2)
    elif kind == "duplicate":
        candidate = resign(candidate, tables=(entry, entry))
    elif kind == "count":
        candidate = resign(candidate, tables=(replace(entry, row_count=3),))
    elif kind == "hash":
        candidate = resign(candidate, tables=(replace(entry, content_hash="0" * 64),))
    elif kind == "schema":
        candidate = resign(candidate, tables=(replace(entry, schema_hash="0" * 64),))
    elif kind == "quality":
        candidate = resign(
            candidate, tables=(replace(entry, quality=ProductQuality(False, 1)),)
        )
    elif kind == "generation":
        candidate = resign(candidate, product_generation_id="other")
    else:
        candidate = resign(candidate, compatibility=())
    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            candidate, pointer_conditions=conditions(publisher), owner_id="a", fence=2
        )
    assert publisher.read_pointer().pointer.active_generation == "good"


def test_stale_writers_and_existing_generation_mutation(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    initial = conditions(publisher)
    publisher.publish(product("one"), pointer_conditions=initial, owner_id="a", fence=1)
    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            product("stale"), pointer_conditions=initial, owner_id="b", fence=2
        )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.stage(product("one", "changed"))
    assert publisher.read_pointer().pointer.active_generation == "one"


def test_persisted_delta_tampering_blocks_retry_and_rollback(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    first, second = product("one"), product("two")
    publisher.publish(
        first, pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    publisher.publish(
        second, pointer_conditions=conditions(publisher), owner_id="a", fence=2
    )
    path = tmp_path / "inventory-products/tables/things_product_v1"
    write_deltalake(
        str(path),
        pa.Table.from_pylist(first.tables[0].rows(), schema=first.tables[0].schema),
        mode="append",
    )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.stage(first)
    with pytest.raises(ProductPublicationSafetyError):
        publisher.rollback(
            target_generation="one",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=3,
        )
    assert publisher.read_pointer().pointer.active_generation == "two"


def test_audit_failure_cancellation_and_consumer_gate(tmp_path, monkeypatch):
    publisher = publisher_for(DatasetStore(tmp_path))
    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            product("bad"),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=1,
            consumer_compatibility={"inventory-read/v1": False},
        )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            product("bad"),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=1,
            cancellation_check=lambda: True,
        )
    monkeypatch.setattr(
        publisher,
        "_audit",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("audit failed")),
    )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            product("bad"),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=1,
        )
    assert publisher.read_pointer().pointer is None


def test_failed_postcheck_audited_rollback_and_unavailable_rollback(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.publish(
        product("one"), pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    with pytest.raises(ProductPublicationSafetyError, match="rollback succeeded"):
        publisher.publish(
            product("two"),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=2,
            post_check=lambda _: False,
            rollback_fence_allocator=lambda: 3,
        )
    assert publisher.read_pointer().pointer.active_generation == "one"
    assert publisher.read_pointer().pointer.fence == 3
    assert list(
        (tmp_path / "inventory-products/publication-audits").glob("rollback-*.json")
    )
    with pytest.raises(ProductPublicationSafetyError, match="rollback failed"):
        publisher.publish(
            product("three"),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=4,
            post_check=lambda _: False,
        )
    with pytest.raises(ProductPublicationSafetyError, match="unqualified"):
        publisher.read_pointer()
    with pytest.raises(ProductPublicationSafetyError):
        publisher.recover_unqualified(target_generation="three", owner_id="a", fence=5)
    with pytest.raises(ProductPublicationSafetyError):
        publisher.recover_unqualified(target_generation="one", owner_id="a", fence=4)
    restored = publisher.recover_unqualified(
        target_generation="one", owner_id="a", fence=5
    )
    assert restored.pointer.active_generation == "one"
    assert publisher.read_pointer() == restored
    with pytest.raises(ProductPublicationSafetyError, match="does not require"):
        publisher.recover_unqualified(target_generation="one", owner_id="a", fence=6)


def test_concurrent_initial_writers_only_one_wins(tmp_path):
    first = publisher_for(DatasetStore(tmp_path))
    second = publisher_for(DatasetStore(tmp_path))
    initial = GenerationPointerConditions.initial()

    def run(publisher, generation):
        try:
            publisher.publish(
                product(generation),
                pointer_conditions=initial,
                owner_id=generation,
                fence=1,
            )
            return True
        except ProductPublicationSafetyError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(lambda item: run(*item), [(first, "one"), (second, "two")])
        )
    assert sorted(outcomes) == [False, True]


def test_empty_table_is_a_real_delta_table(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.publish(
        product("empty", empty=True),
        pointer_conditions=conditions(publisher),
        owner_id="a",
        fence=1,
    )
    assert (
        DeltaTable(
            str(tmp_path / "inventory-products/tables/things_product_v1")
        ).count()
        == 0
    )


def test_remote_store_rejected():
    store = object.__new__(DatasetStore)
    store.is_remote = True
    with pytest.raises(ProductPublicationSafetyError, match="remote"):
        publisher_for(store)


def test_identical_publish_retry_and_changed_conditions_rejected(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    candidate = product("one")
    initial = conditions(publisher)
    promoted = publisher.publish(
        candidate, pointer_conditions=initial, owner_id="a", fence=1
    )
    assert (
        publisher.publish(candidate, pointer_conditions=initial, owner_id="a", fence=1)
        == promoted
    )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            candidate,
            pointer_conditions=replace(initial, source_generation="wrong"),
            owner_id="a",
            fence=1,
        )


def test_partial_stage_reserves_identity_and_can_resume(tmp_path, monkeypatch):
    publisher = publisher_for(DatasetStore(tmp_path))
    candidate = product("one")
    original = publisher._writer.write
    monkeypatch.setattr(
        publisher._writer,
        "write",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("interrupted")),
    )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.stage(candidate)
    with pytest.raises(ProductPublicationSafetyError, match="immutable"):
        publisher.stage(product("one", "changed"))
    assert not (tmp_path / "inventory-products/generations/one/manifest.json").exists()
    monkeypatch.setattr(publisher._writer, "write", original)
    publisher.stage(candidate)


def test_rollback_rejects_staged_but_unpromoted_generation(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.stage(product("staged"))
    publisher.publish(
        product("active"),
        pointer_conditions=conditions(publisher),
        owner_id="a",
        fence=1,
    )
    with pytest.raises(ProductPublicationSafetyError, match="not promoted"):
        publisher.rollback(
            target_generation="staged",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=2,
        )
    assert publisher.read_pointer().pointer.active_generation == "active"


def test_nested_nullability_mismatch_blocks_rollback(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    first = product("one")
    publisher.publish(
        first, pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    publisher.publish(
        product("two"), pointer_conditions=conditions(publisher), owner_id="a", fence=2
    )
    table_path = tmp_path / "inventory-products/tables/things_product_v1"
    original = first.tables[0].schema
    mismatched = original.set(
        2,
        pa.field(
            "nested",
            pa.list_(
                pa.field(
                    "element",
                    pa.struct([pa.field("name", pa.string())]),
                    nullable=False,
                )
            ),
        ),
    )
    write_deltalake(
        str(table_path),
        pa.Table.from_pylist(first.tables[0].rows(), schema=mismatched),
        mode="overwrite",
        schema_mode="overwrite",
    )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.rollback(
            target_generation="one",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=3,
        )
    assert publisher.read_pointer().pointer.active_generation == "two"


def test_pre_cas_table_tamper_leaves_old_pointer(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.publish(
        product("one"), pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    candidate = product("two")
    table_path = tmp_path / "inventory-products/tables/things_product_v1"

    def tamper():
        write_deltalake(
            str(table_path),
            pa.Table.from_pylist(
                candidate.tables[0].rows(), schema=candidate.tables[0].schema
            ),
            mode="append",
        )

    with pytest.raises(ProductPublicationSafetyError):
        publisher.publish(
            candidate,
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=2,
            pre_cas_hook=tamper,
        )
    assert publisher.read_pointer().pointer.active_generation == "one"


def test_receipt_failure_is_explicit_and_identical_retry_recovers(
    tmp_path, monkeypatch
):
    publisher = publisher_for(DatasetStore(tmp_path))
    candidate = product("one")
    initial = conditions(publisher)
    original = publisher._receipt
    monkeypatch.setattr(
        publisher,
        "_receipt",
        lambda *args: (_ for _ in ()).throw(OSError("receipt failed")),
    )
    with pytest.raises(ProductPublicationSafetyError, match="rollback failed"):
        publisher.publish(candidate, pointer_conditions=initial, owner_id="a", fence=1)
    with pytest.raises(ProductPublicationSafetyError, match="unqualified"):
        publisher.read_pointer()
    monkeypatch.setattr(publisher, "_receipt", original)
    publisher.publish(candidate, pointer_conditions=initial, owner_id="a", fence=1)
    assert list(
        (tmp_path / "inventory-products/generations/one/promotion-receipts").glob(
            "*.json"
        )
    )


def test_failed_rule_count_cannot_be_hidden_by_passed_flag(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    candidate = product("one")
    entry = candidate.manifest.tables[0]
    invalid = resign(
        candidate,
        tables=(replace(entry, quality=ProductQuality(True, 0, (("required", 1),))),),
    )
    with pytest.raises(ProductPublicationSafetyError):
        publisher.stage(invalid)


def test_retry_after_uncertain_delta_commit_verifies_existing_rows(
    tmp_path, monkeypatch
):
    publisher = publisher_for(DatasetStore(tmp_path))
    candidate = product("one")
    original = publisher._writer.write

    def commit_then_fail(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("uncertain write outcome")

    monkeypatch.setattr(publisher._writer, "write", commit_then_fail)
    with pytest.raises(ProductPublicationSafetyError):
        publisher.stage(candidate)
    assert not (tmp_path / "inventory-products/generations/one/manifest.json").exists()
    monkeypatch.setattr(publisher._writer, "write", original)
    publisher.stage(candidate)
    assert (
        DeltaTable(
            str(tmp_path / "inventory-products/tables/things_product_v1")
        ).count()
        == 2
    )


def test_authoritative_contract_required_and_checked(tmp_path):
    store = DatasetStore(tmp_path)
    with pytest.raises(TypeError):
        FabricProductPublisher(store, product_name="inventory")
    for contracts in ((), TABLE_CONTRACTS * 2):
        with pytest.raises(ProductPublicationSafetyError):
            FabricProductPublisher(
                store, product_name="inventory", table_contracts=contracts
            )

    candidate = product("two-tables")
    other_table = replace(
        candidate.tables[0], logical_name="inventory/other", physical_name="other_v1"
    )
    other_manifest = replace(
        candidate.manifest.tables[0],
        logical_name=other_table.logical_name,
        physical_name=other_table.physical_name,
    )
    complete = resign(
        replace(candidate, tables=(*candidate.tables, other_table)),
        tables=(*candidate.manifest.tables, other_manifest),
    )
    other_contract = ProductTableContract(
        "inventory/other", "other_v1", "1", schema_hash(SCHEMA)
    )
    publisher = FabricProductPublisher(
        store,
        product_name="inventory",
        table_contracts=(*TABLE_CONTRACTS, other_contract),
    )
    publisher.publish(
        complete, pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    missing_base = product("incomplete")
    missing = resign(
        replace(
            missing_base,
            tables=(
                *missing_base.tables,
                replace(
                    missing_base.tables[0],
                    logical_name=other_table.logical_name,
                    physical_name=other_table.physical_name,
                ),
            ),
        ),
        tables=(*missing_base.manifest.tables, other_manifest),
    )
    missing = resign(
        replace(missing, tables=missing.tables[:1]), tables=missing.manifest.tables[:1]
    )
    with pytest.raises(ProductPublicationSafetyError, match="contract mismatch"):
        publisher.publish(
            missing, pointer_conditions=conditions(publisher), owner_id="a", fence=2
        )
    assert publisher.read_pointer().pointer.active_generation == "two-tables"


@pytest.mark.parametrize(
    "kind", ["logical", "physical", "schema_version", "schema_hash"]
)
def test_rehashed_consistent_but_unauthorized_table_identity_fails(tmp_path, kind):
    publisher = publisher_for(DatasetStore(tmp_path))
    candidate = product("one")
    table, declaration = candidate.tables[0], candidate.manifest.tables[0]
    if kind == "logical":
        table = replace(table, logical_name="inventory/unapproved")
        declaration = replace(declaration, logical_name=table.logical_name)
    elif kind == "physical":
        table = replace(table, physical_name="unapproved_v1")
        declaration = replace(declaration, physical_name=table.physical_name)
    elif kind == "schema_version":
        declaration = replace(declaration, schema_version="2")
    else:
        schema = SCHEMA.append(pa.field("extra", pa.string()))
        table = ProductTable.from_rows(
            logical_name=table.logical_name,
            physical_name=table.physical_name,
            schema=schema,
            rows=[{**row, "extra": "value"} for row in table.rows()],
        )
        declaration = replace(
            declaration,
            schema_hash=schema_hash(schema),
            content_hash=table.content_hash,
        )
    candidate = resign(replace(candidate, tables=(table,)), tables=(declaration,))
    with pytest.raises(ProductPublicationSafetyError, match="contract mismatch"):
        publisher.publish(
            candidate, pointer_conditions=conditions(publisher), owner_id="a", fence=1
        )
    assert publisher.read_pointer().pointer is None


def test_failed_postcheck_generation_never_qualifies_for_rollback(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.publish(
        product("good"), pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    with pytest.raises(ProductPublicationSafetyError, match="rollback succeeded"):
        publisher.publish(
            product("failed"),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=2,
            post_check=lambda _: False,
            rollback_fence_allocator=lambda: 3,
        )
    assert not list(
        (tmp_path / "inventory-products/generations/failed/promotion-receipts").glob(
            "*.json"
        )
    )
    with pytest.raises(ProductPublicationSafetyError, match="not promoted"):
        publisher.rollback(
            target_generation="failed",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=4,
        )
    assert publisher.read_pointer().pointer.active_generation == "good"


def test_legacy_transition_receipt_does_not_qualify_failed_product(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.publish(
        product("good"), pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    candidate = product("failed")
    observed = {
        "event": "pointer_transition",
        "product_hash": candidate.manifest.product_hash,
        "pointer": {
            "active_generation": "failed",
            "source_generation": candidate.manifest.source_generation,
        },
        "etag": "legacy",
    }

    with pytest.raises(ProductPublicationSafetyError, match="rollback succeeded"):
        publisher.publish(
            candidate,
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=2,
            post_check=lambda _: False,
            rollback_fence_allocator=lambda: 3,
        )
    publisher._documents.create_only(
        "generations/failed/promotion-receipts/legacy.json", observed
    )
    with pytest.raises(ProductPublicationSafetyError, match="not promoted"):
        publisher.rollback(
            target_generation="failed",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=4,
        )
    assert publisher.read_pointer().pointer.active_generation == "good"


def test_receipt_error_rolls_back_to_qualified_predecessor(tmp_path, monkeypatch):
    publisher = publisher_for(DatasetStore(tmp_path))
    publisher.publish(
        product("good"), pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    original = publisher._receipt

    def fail_candidate(target, pointer):
        if target.product_generation_id == "failed":
            raise OSError("receipt failed")
        original(target, pointer)

    monkeypatch.setattr(publisher, "_receipt", fail_candidate)
    with pytest.raises(ProductPublicationSafetyError, match="rollback succeeded"):
        publisher.publish(
            product("failed"),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=2,
            post_check=lambda _: True,
            rollback_fence_allocator=lambda: 3,
        )
    assert publisher.read_pointer().pointer.active_generation == "good"
    with pytest.raises(ProductPublicationSafetyError, match="not promoted"):
        publisher.rollback(
            target_generation="failed",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=4,
        )


def test_retry_cannot_skip_original_postcheck(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    initial = conditions(publisher)
    candidate = product("one")
    with pytest.raises(ProductPublicationSafetyError, match="rollback failed"):
        publisher.publish(
            candidate,
            pointer_conditions=initial,
            owner_id="a",
            fence=1,
            post_check=lambda _: False,
        )
    with pytest.raises(ProductPublicationSafetyError, match="unaudited"):
        publisher.publish(candidate, pointer_conditions=initial, owner_id="a", fence=1)
    publisher.publish(
        candidate,
        pointer_conditions=initial,
        owner_id="a",
        fence=1,
        post_check=lambda _: True,
    )


def test_rollback_checks_authoritative_contract_again(tmp_path):
    store = DatasetStore(tmp_path)
    publisher = publisher_for(store)
    publisher.publish(
        product("first"),
        pointer_conditions=conditions(publisher),
        owner_id="a",
        fence=1,
    )
    publisher.publish(
        product("second"),
        pointer_conditions=conditions(publisher),
        owner_id="a",
        fence=2,
    )
    different_contract = (replace(TABLE_CONTRACTS[0], schema_version="2"),)
    other = FabricProductPublisher(
        store, product_name="inventory", table_contracts=different_contract
    )
    with pytest.raises(ProductPublicationSafetyError, match="unqualified"):
        other.read_pointer()
    with pytest.raises(ProductPublicationSafetyError, match="contract mismatch"):
        other.recover_unqualified(target_generation="first", owner_id="a", fence=3)
    with pytest.raises(ProductPublicationSafetyError, match="explicit recovery"):
        other.rollback(
            target_generation="first",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=3,
        )
    assert publisher.read_pointer().pointer.active_generation == "second"


def test_pointer_not_visible_in_postcheck_before_qualification(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    assert publisher.read_pointer().pointer is None

    def check(_):
        with pytest.raises(ProductPublicationSafetyError, match="unqualified"):
            publisher.read_pointer()
        return True

    published = publisher.publish(
        product("first"),
        pointer_conditions=conditions(publisher),
        owner_id="a",
        fence=1,
        post_check=check,
    )
    assert publisher.read_pointer() == published


def test_previous_receipt_cannot_qualify_new_failed_transition(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    first, second = product("first"), product("second")
    publisher.publish(
        first, pointer_conditions=conditions(publisher), owner_id="a", fence=1
    )
    publisher.publish(
        second, pointer_conditions=conditions(publisher), owner_id="a", fence=2
    )
    publisher.rollback(
        target_generation="first",
        pointer_conditions=conditions(publisher),
        owner_id="a",
        fence=3,
    )
    with pytest.raises(ProductPublicationSafetyError, match="rollback failed"):
        publisher.publish(
            second,
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=4,
            post_check=lambda _: False,
        )
    with pytest.raises(ProductPublicationSafetyError, match="unqualified"):
        publisher.read_pointer()
    publisher.recover_unqualified(target_generation="first", owner_id="a", fence=5)
    assert publisher.read_pointer().pointer.active_generation == "first"


def test_corrupt_pointer_receipt_fails_closed_and_can_recover(tmp_path):
    publisher = publisher_for(DatasetStore(tmp_path))
    for fence, generation in enumerate(("first", "second"), 1):
        publisher.publish(
            product(generation),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=fence,
        )
    receipt = next(
        (tmp_path / "inventory-products/generations/second/promotion-receipts").glob(
            "*.json"
        )
    )
    receipt.write_text("{", encoding="utf-8")
    with pytest.raises(ProductPublicationSafetyError, match="unqualified"):
        publisher.read_pointer()
    publisher.recover_unqualified(target_generation="first", owner_id="a", fence=3)
    assert publisher.read_pointer().pointer.active_generation == "first"


def test_failed_rollback_receipt_remains_invisible_until_recovery(
    tmp_path, monkeypatch
):
    publisher = publisher_for(DatasetStore(tmp_path))
    for fence, generation in enumerate(("first", "second"), 1):
        publisher.publish(
            product(generation),
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=fence,
        )
    original = publisher._receipt
    monkeypatch.setattr(
        publisher,
        "_receipt",
        lambda *args: (_ for _ in ()).throw(OSError("receipt failed")),
    )
    with pytest.raises(ProductPublicationSafetyError, match="rollback receipt failed"):
        publisher.rollback(
            target_generation="first",
            pointer_conditions=conditions(publisher),
            owner_id="a",
            fence=3,
        )
    with pytest.raises(ProductPublicationSafetyError, match="unqualified"):
        publisher.read_pointer()
    monkeypatch.setattr(publisher, "_receipt", original)
    publisher.recover_unqualified(target_generation="first", owner_id="a", fence=4)
    assert publisher.read_pointer().pointer.active_generation == "first"
