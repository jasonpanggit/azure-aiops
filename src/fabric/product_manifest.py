"""Immutable domain-product metadata and canonical table payloads."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

import pyarrow as pa
from deltalake.schema import Schema as DeltaSchema


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def canonical_schema(schema: pa.Schema) -> pa.Schema:
    """Return the physical Delta schema, preserving field types and nullability."""
    if schema.metadata:
        raise ValueError("Delta product schemas cannot retain schema-level metadata")
    return pa.schema(DeltaSchema.from_arrow(schema).to_arrow())


def schema_hash(schema: pa.Schema) -> str:
    """Hash the Delta-normalized schema, including field metadata and nullability."""
    return hashlib.sha256(canonical_schema(schema).serialize().to_pybytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class ProductQuality:
    """Domain-owned validation result for one table."""

    passed: bool
    failed_records: int
    rules: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ProductTableManifest:
    """Immutable table identity, integrity, and quality metadata."""

    logical_name: str
    physical_name: str
    schema_version: str
    row_count: int
    content_hash: str
    schema_hash: str
    quality: ProductQuality


@dataclass(frozen=True, slots=True)
class DomainProductManifest:
    """Immutable visibility boundary for one domain product generation."""

    product_name: str
    product_generation_id: str
    source_generation: str
    schema_version: str
    atomic_group: str
    tables: tuple[ProductTableManifest, ...]
    lineage: tuple[str, ...]
    compatibility: tuple[str, ...]
    product_hash: str

    def computed_hash(self) -> str:
        """Return the digest over all manifest fields except the digest itself."""
        payload = asdict(self)
        del payload["product_hash"]
        return _digest(payload)


@dataclass(frozen=True, slots=True)
class ProductTable:
    """Canonical JSON rows and physical Arrow schema for one product table."""

    logical_name: str
    physical_name: str
    schema: pa.Schema
    canonical_rows: tuple[str, ...]

    @classmethod
    def from_rows(
        cls,
        *,
        logical_name: str,
        physical_name: str,
        schema: pa.Schema,
        rows: Sequence[Mapping[str, Any]],
    ) -> ProductTable:
        """Normalize physical values and freeze them independently of callers."""
        for row in rows:
            if set(row) - set(schema.names):
                raise ValueError("product table contains fields outside its declared schema")
        normalized = pa.Table.from_pylist([dict(row) for row in rows], schema=schema)
        if any(
            not column.nullable and normalized[column.name].null_count
            for column in schema
        ):
            raise ValueError("product table has null values in a non-nullable column")
        return cls(
            logical_name=logical_name,
            physical_name=physical_name,
            schema=schema,
            canonical_rows=tuple(
                sorted(_json_bytes(row).decode("utf-8") for row in normalized.to_pylist())
            ),
        )

    def rows(self) -> list[dict[str, Any]]:
        """Return a fresh mutable copy of the canonical table rows."""
        return [json.loads(row) for row in self.canonical_rows]

    @property
    def content_hash(self) -> str:
        """Hash canonical physical rows, preserving duplicates."""
        return _digest([json.loads(row) for row in self.canonical_rows])


@dataclass(frozen=True, slots=True)
class DomainProduct:
    """A manifest and its exact declared canonical tables, with no I/O authority."""

    manifest: DomainProductManifest
    tables: tuple[ProductTable, ...]
