"""Receipt-pinned, independently verified source snapshots for Gold admission."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ontology_discovery.maintenance_materialization import (
    PinnedProductReader,
    ProductReceiptStore,
    _hash,
    _membership,
    _normalize,
)
from ontology_discovery.publisher import PublicationSafetyError
from storage.onelake_documents import OneLakeDocumentStore

_TABLE = "ontology_entities"
_GENERATION = "generation-1"
_RESOURCE = (
    "/subscriptions/sub-a/resourceGroups/rg/"
    "providers/Microsoft.Compute/virtualMachines/vm-a"
)


def _entity() -> dict[str, Any]:
    return {
        "tenant_id": "tenant-a",
        "subscription_id": "sub-a",
        "resource_id": _RESOURCE,
        "timestamp": "2026-11-09T00:00:00+00:00",
        "change_version": "change-1",
        "ingestion_run_id": "source-1",
        "entity_type": "VirtualMachine",
        "name": "vm-a",
        "resource_type": "Microsoft.Compute/virtualMachines",
        "location": "eastus",
        "payload_json": "{}",
        "lineage_json": "{}",
        "semantic_metadata_json": "{}",
        "lifecycle_status": "active",
        "valid_from": "2026-11-09T00:00:00+00:00",
        "retired_at": "",
        "ontology_version": "1",
    }


class Delta:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.reads: list[tuple[str, int]] = []
        self.after_read = None

    def read(self, uri: str, *, version: int) -> list[dict[str, Any]]:
        self.reads.append((uri, version))
        result = deepcopy(self.rows)
        if self.after_read is not None:
            self.after_read()
        return result


class OneLake:
    def table_uri(self, layer: str, logical: str) -> str:
        return f"{layer}/{logical}"


def _reader(
    tmp_path: Path,
    *,
    rows: list[dict[str, Any]] | None = None,
    product_overrides: dict[str, Any] | None = None,
) -> tuple[PinnedProductReader, ProductReceiptStore, Delta, SimpleNamespace]:
    rows = [_entity()] if rows is None else rows
    receipts = ProductReceiptStore(OneLakeDocumentStore(tmp_path))
    product = {
        "version": 3,
        "rows": len(rows),
        "hash": _hash(_membership(rows, _TABLE)),
        **(product_overrides or {}),
    }
    receipts.put(_GENERATION, {"generation_id": _GENERATION, "products": {_TABLE: product}})
    pointer = SimpleNamespace(active_generation=_GENERATION)
    delta = Delta(rows)
    reader = PinnedProductReader(
        read_pointer=lambda: SimpleNamespace(pointer=pointer),
        receipts=receipts,
        delta=delta,
        onelake=OneLake(),
    )
    return reader, receipts, delta, pointer


def test_snapshot_verifies_and_copies_exact_pinned_rows(tmp_path: Path) -> None:
    reader, _receipts, delta, _pointer = _reader(tmp_path)
    snapshot = reader.read_verified_snapshot(_TABLE, max_rows=1, max_bytes=10_000)

    assert snapshot.generation_id == _GENERATION
    assert snapshot.table == _TABLE
    assert snapshot.table_version == 3
    assert snapshot.row_count == 1
    assert delta.reads == [("ontology/entities", 3)]
    assert snapshot.rows() == [_entity()]
    delta.rows[0]["name"] = "changed"
    first_copy = snapshot.rows()
    first_copy[0]["name"] = "tampered"
    assert snapshot.rows()[0]["name"] == "vm-a"
    assert _RESOURCE not in repr(snapshot)


def test_snapshot_refuses_membership_mismatch(tmp_path: Path) -> None:
    reader, _receipts, delta, _pointer = _reader(tmp_path)
    delta.rows[0]["lifecycle_status"] = "retired"

    with pytest.raises(PublicationSafetyError, match="product_readback_mismatch"):
        reader.read_verified_snapshot(_TABLE, max_rows=10, max_bytes=10_000)


def test_row_limit_is_checked_before_table_read(tmp_path: Path) -> None:
    reader, _receipts, delta, _pointer = _reader(tmp_path, rows=[_entity(), _entity()])

    with pytest.raises(PublicationSafetyError, match="product_snapshot_row_limit"):
        reader.read_verified_snapshot(_TABLE, max_rows=1, max_bytes=10_000)
    assert delta.reads == []


def test_snapshot_byte_limit_is_exact(tmp_path: Path) -> None:
    reader, _receipts, _delta, _pointer = _reader(tmp_path)
    encoded = json.dumps(
        [_normalize(_entity(), _TABLE)],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()

    assert reader.read_verified_snapshot(
        _TABLE, max_rows=1, max_bytes=len(encoded)
    ).rows() == [_entity()]
    with pytest.raises(PublicationSafetyError, match="product_snapshot_byte_limit"):
        reader.read_verified_snapshot(_TABLE, max_rows=1, max_bytes=len(encoded) - 1)


def test_snapshot_refuses_pointer_change_during_read(tmp_path: Path) -> None:
    reader, _receipts, delta, pointer = _reader(tmp_path)
    delta.after_read = lambda: setattr(pointer, "active_generation", "generation-2")

    with pytest.raises(PublicationSafetyError, match="product_snapshot_changed"):
        reader.read_verified_snapshot(_TABLE, max_rows=1, max_bytes=10_000)


def test_snapshot_refuses_new_receipt_for_same_generation(tmp_path: Path) -> None:
    reader, receipts, delta, _pointer = _reader(tmp_path)
    previous = receipts.latest(_GENERATION)
    assert previous is not None
    product = previous["products"][_TABLE]
    delta.after_read = lambda: receipts.put(
        _GENERATION,
        {"generation_id": _GENERATION, "products": {_TABLE: product}},
    )

    with pytest.raises(PublicationSafetyError, match="product_snapshot_changed"):
        reader.read_verified_snapshot(_TABLE, max_rows=1, max_bytes=10_000)


@pytest.mark.parametrize(
    "overrides",
    [
        {"version": True},
        {"version": -1},
        {"rows": True},
        {"rows": -1},
        {"hash": "not-a-digest"},
    ],
)
def test_snapshot_rejects_malformed_receipt_before_read(
    tmp_path: Path, overrides: dict[str, Any],
) -> None:
    reader, _receipts, delta, _pointer = _reader(tmp_path, product_overrides=overrides)

    with pytest.raises(PublicationSafetyError, match="product_snapshot_invalid"):
        reader.read_verified_snapshot(_TABLE, max_rows=1, max_bytes=10_000)
    assert delta.reads == []


@pytest.mark.parametrize(
    ("max_rows", "max_bytes"),
    [(0, 100), (1, 0), (True, 100), (1, True), (-1, 100)],
)
def test_snapshot_requires_explicit_positive_limits(
    tmp_path: Path, max_rows: int, max_bytes: int,
) -> None:
    reader, _receipts, delta, _pointer = _reader(tmp_path)

    with pytest.raises(ValueError, match="positive integers"):
        reader.read_verified_snapshot(_TABLE, max_rows=max_rows, max_bytes=max_bytes)
    assert delta.reads == []
