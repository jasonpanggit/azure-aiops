"""Read-only verification of the already-published inventory product."""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.dataset as ds
from azure.core.exceptions import AzureError
from deltalake import DeltaTable
from deltalake.exceptions import DeltaError

from fabric.product_manifest import (
    DomainProductManifest,
    ProductQuality,
    ProductTable,
    ProductTableManifest,
    canonical_schema,
    schema_hash,
)
from storage.datasets import GenerationPointer, GenerationPointerSnapshot
from storage.fs import ONELAKE_HOST, is_onelake_uri
from storage.product_reads import BoundedProductDocuments, ProductReadError

from .attestation_signing import (
    AttestationVerifier,
    SignatureMode,
    verify_document,
)
from .fabric_contracts import (
    INVENTORY_PRODUCT_SCHEMA_VERSION,
    generation_qualified_inventory_contracts,
)
from .gate_attestation import (
    ATTESTATION_MAX_BYTES,
    GateAttestation,
    attestation_documents,
    verify_gate_attestation,
)

_NAME = re.compile(r"[A-Za-z0-9_-]+\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_READ_ERRORS = (OSError, AzureError, DeltaError, pa.ArrowException, ValueError, TypeError, KeyError)


def _manifest_from_payload(payload: dict[str, Any]) -> DomainProductManifest:
    # Keep the publisher's wire format and canonical hash semantics exactly.
    data = dict(payload)
    if data.pop("complete", None) is not True:
        raise ValueError("incomplete")
    tables = []
    for item in data.pop("tables"):
        table = dict(item)
        quality = dict(table.pop("quality"))
        quality["rules"] = tuple(tuple(rule) for rule in quality["rules"])
        tables.append(ProductTableManifest(quality=ProductQuality(**quality), **table))
    data["tables"] = tuple(tables)
    data["lineage"] = tuple(data["lineage"])
    data["compatibility"] = tuple(data["compatibility"])
    return DomainProductManifest(**data)


def validate_inventory_manifest(manifest: DomainProductManifest) -> None:
    """Reject missing, extra, corrupt or incompatible product declarations."""
    contracts = generation_qualified_inventory_contracts()
    if (
        manifest.product_name != "inventory"
        or manifest.atomic_group != "inventory"
        or manifest.schema_version != INVENTORY_PRODUCT_SCHEMA_VERSION
        or not _NAME.fullmatch(manifest.product_generation_id)
        or not isinstance(manifest.source_generation, str)
        or not manifest.source_generation.strip()
        or not manifest.lineage or not manifest.compatibility
        or any(not isinstance(value, str) or not value.strip()
               for value in (*manifest.lineage, *manifest.compatibility))
        or len(set(manifest.compatibility)) != len(manifest.compatibility)
        or not _HASH.fullmatch(manifest.product_hash)
        or manifest.computed_hash() != manifest.product_hash
        or len(manifest.tables) != len(contracts)
        or {table.logical_name for table in manifest.tables} != set(contracts)
    ):
        raise ProductReadError("Invalid inventory product manifest")
    for table in manifest.tables:
        contract = contracts[table.logical_name]
        quality = table.quality
        if (
            table.physical_name != contract.table_name
            or table.schema_version != INVENTORY_PRODUCT_SCHEMA_VERSION
            or table.schema_hash != schema_hash(contract.schema)
            or type(table.row_count) is not int or table.row_count < 0
            or not _HASH.fullmatch(table.content_hash)
            or quality.passed is not True
            or type(quality.failed_records) is not int or quality.failed_records != 0
            or any(
                not isinstance(rule, str) or not rule.strip()
                or type(count) is not int or count != 0
                for rule, count in quality.rules
            )
            or len({rule for rule, _ in quality.rules}) != len(quality.rules)
        ):
            raise ProductReadError("Invalid inventory product table declaration")


def _remote_table_root(product_root: str, table_root: str | None) -> str:
    roots = [urlsplit(product_root), urlsplit(table_root or "")]
    for root in roots:
        if (
            root.scheme != "abfss" or root.query or root.fragment
            or root.netloc.count("@") != 1
            or root.netloc.split("@")[1].casefold() != ONELAKE_HOST
            or not _NAME.fullmatch(root.netloc.split("@")[0])
            or any(not _NAME.fullmatch(part) for part in root.path.strip("/").split("/"))
        ):
            raise ValueError("Explicit same-lakehouse OneLake roots are required")
    documents, tables = roots
    files, parts = documents.path.strip("/").split("/"), tables.path.strip("/").split("/")
    if (
        len(files) < 3 or files[1] != "Files" or files[-1] != "inventory-products"
        or len(parts) not in {2, 3} or parts[1] != "Tables"
        or documents.netloc.casefold() != tables.netloc.casefold() or files[0] != parts[0]
    ):
        raise ValueError("Product documents and tables must share one lakehouse")
    return str(table_root).rstrip("/")


class InventoryProductAuthority:
    """Inspect product evidence without exposing publication or pointer mutation.

    Document downloads have hard byte limits. Delta scans use small batches and
    reject row/Arrow-byte/canonical-byte totals above the configured budgets;
    these are acceptance limits, not a bound on Delta's internal decoding memory.
    Every operation re-verifies evidence rather than caching mutable Delta data.
    """

    def __init__(
        self,
        product_root: Path | str,
        *,
        table_root: str | None = None,
        storage_options_provider: Callable[[], Mapping[str, str]] | None = None,
        max_rows: int = 50_000,
        max_total_bytes: int = 128 * 1024 * 1024,
        max_document_bytes: int = 4 * 1024 * 1024,
        attestation_verifier: AttestationVerifier | None = None,
        signature_mode: SignatureMode = SignatureMode.OFF,
    ) -> None:
        for value in (max_rows, max_total_bytes, max_document_bytes):
            if type(value) is not int or value < 1:
                raise ValueError("Product read budgets must be positive integers")
        self.product_root = product_root
        self._remote = is_onelake_uri(product_root)
        if self._remote:
            self._tables_root: Path | str = _remote_table_root(str(product_root), table_root)
            if storage_options_provider is None:
                raise ValueError("OneLake reads require explicit storage options")
        else:
            if table_root is not None or storage_options_provider is not None:
                raise ValueError("Remote options require OneLake")
            self._tables_root = Path(product_root) / "tables"
        self._options = storage_options_provider
        self._documents = BoundedProductDocuments(
            product_root, max_document_bytes=max_document_bytes
        )
        self._attestation_documents = BoundedProductDocuments(
            product_root, max_document_bytes=ATTESTATION_MAX_BYTES
        )
        self._attestation_verifier = attestation_verifier
        self._signature_mode = signature_mode
        self._max_rows = max_rows
        self._max_total_bytes = max_total_bytes

    def _declared_manifest(self, generation: str) -> DomainProductManifest:
        if not isinstance(generation, str) or not _NAME.fullmatch(generation):
            raise ProductReadError("Invalid inventory product generation")
        snapshot = self._documents.read_snapshot(f"generations/{generation}/manifest.json")
        if not snapshot.exists:
            raise ProductReadError("Inventory product manifest is missing")
        manifest = _manifest_from_payload(snapshot.payload)
        validate_inventory_manifest(manifest)
        if manifest.product_generation_id != generation:
            raise ProductReadError("Inventory product generation mismatch")
        return manifest

    def probe_pointer_etag(self) -> str | None:
        """Return ``current.json``'s ETag from one metadata read; ``None`` if absent.

        A pointer snapshot read earlier with this same ETag is still the active
        pointer, so callers may skip re-reading its manifest and receipt.
        """
        try:
            return self._documents.probe_etag("current.json")
        except _READ_ERRORS as exc:
            raise ProductReadError("Inventory product pointer is unavailable") from exc

    def read_pointer(self) -> GenerationPointerSnapshot:
        """Return only a pointer bound to its exact qualified promotion receipt."""
        try:
            current = self._documents.read_snapshot("current.json")
            if not current.exists:
                return GenerationPointerSnapshot(pointer=None, etag=None)
            pointer = GenerationPointer.from_payload(current.payload)
            manifest = self._declared_manifest(pointer.active_generation)
            owner_hash = hashlib.sha256(pointer.owner_id.encode()).hexdigest()
            receipt = self._documents.read_snapshot(
                f"generations/{pointer.active_generation}/promotion-receipts/"
                f"{pointer.fence}-{owner_hash}.json"
            )
            if (
                not receipt.exists or receipt.payload.get("event") != "product_qualified"
                or receipt.payload.get("pointer") != pointer.to_payload()
                or receipt.payload.get("etag") != current.etag
                or receipt.payload.get("product_hash") != manifest.product_hash
                or manifest.source_generation != pointer.source_generation
            ):
                raise ProductReadError("Inventory product pointer is unqualified")
            return GenerationPointerSnapshot(pointer=pointer, etag=current.etag)
        except _READ_ERRORS as exc:
            raise ProductReadError("Inventory product pointer is unavailable") from exc

    def read_gate_attestation(self, generation: str) -> GateAttestation:
        """Return the publisher gate's pass for exactly this generation, or fail closed.

        One bounded document read from the same store as the pointer and receipts, bound
        to the generation's declared manifest hash. Absent or mismatched evidence (for
        example a generation promoted before the gate existed) raises ``ProductReadError``.
        """
        try:
            manifest = self._declared_manifest(generation)
            rejected: ProductReadError | None = None
            for document in attestation_documents():
                snapshot = self._attestation_documents.read_snapshot(
                    f"generations/{generation}/{document}"
                )
                if not snapshot.exists:
                    continue
                try:
                    attestation = verify_gate_attestation(
                        snapshot.payload, generation=generation, product_hash=manifest.product_hash
                    )
                    verify_document(
                        snapshot.payload, self._attestation_verifier, self._signature_mode,
                        generation=generation,
                    )
                    return attestation
                except ProductReadError as exc:
                    rejected = exc  # an inadmissible marker never hides a later valid one
            raise rejected or ProductReadError("Inventory product gate attestation is missing")
        except _READ_ERRORS as exc:
            raise ProductReadError("Inventory product gate attestation is unavailable") from exc

    def read_manifest(self, generation: str) -> DomainProductManifest:
        """Verify the complete five-table generation against its persisted Delta rows."""
        try:
            manifest = self._declared_manifest(generation)
            intent = self._documents.read_snapshot(f"generations/{generation}/stage-intent.json")
            if not intent.exists or intent.payload != {"product_hash": manifest.product_hash}:
                raise ProductReadError("Inventory product stage identity is missing")
            remaining_rows, remaining_bytes = self._max_rows, self._max_total_bytes
            for entry in manifest.tables:
                if entry.row_count > remaining_rows:
                    raise ProductReadError("Inventory product exceeds row limit")
                table, used_bytes = self._read_table(entry, generation, remaining_bytes)
                remaining_rows -= len(table.canonical_rows)
                remaining_bytes -= used_bytes
            return manifest
        except _READ_ERRORS as exc:
            raise ProductReadError("Inventory product is incomplete or invalid") from exc

    def _read_table(
        self, entry: ProductTableManifest, generation: str, max_bytes: int
    ) -> tuple[ProductTable, int]:
        contract = generation_qualified_inventory_contracts()[entry.logical_name]
        document = self._documents.read_snapshot(
            f"generations/{generation}/schemas/{entry.physical_name}.json"
        )
        if not document.exists or set(document.payload) != {"arrow_schema"}:
            raise ProductReadError("Inventory product schema is missing")
        schema = pa.ipc.read_schema(pa.BufferReader(
            base64.b64decode(document.payload["arrow_schema"], validate=True)
        ))
        if schema_hash(schema) != entry.schema_hash:
            raise ProductReadError("Inventory product schema hash mismatch")
        path = f"{self._tables_root}/{entry.physical_name}"
        if not self._remote:
            root = Path(self._tables_root).resolve()
            if not Path(path).resolve().is_relative_to(root):
                raise ProductReadError("Inventory product table escapes its root")
        options = dict(self._options()) if self._options is not None else None
        if self._remote and (
            not options or not options.get("azure_storage_token")
            or options.get("azure_use_fabric_endpoint", "").casefold() != "true"
        ):
            raise ProductReadError("Invalid OneLake storage options")
        delta = DeltaTable(path, storage_options=options)
        if not canonical_schema(pa.schema(delta.schema().to_arrow())).equals(
            canonical_schema(contract.schema), check_metadata=True
        ):
            raise ProductReadError("Inventory product persisted schema mismatch")
        rows: list[dict[str, Any]] = []
        used_bytes = 0
        scanner = delta.to_pyarrow_dataset().scanner(
            filter=ds.field("product_generation_id") == generation,
            batch_size=128,
            batch_readahead=0,
            fragment_readahead=0,
            use_threads=False,
        )
        for batch in scanner.to_batches():
            used_bytes += batch.nbytes
            if used_bytes > max_bytes or len(rows) + batch.num_rows > entry.row_count:
                raise ProductReadError("Inventory product exceeds declared read budget")
            rows.extend(batch.to_pylist())
        table = ProductTable.from_rows(
            logical_name=entry.logical_name,
            physical_name=entry.physical_name,
            schema=schema,
            rows=rows,
        )
        canonical_bytes = sum(len(row.encode("utf-8")) for row in table.canonical_rows)
        used_bytes = max(used_bytes, canonical_bytes)
        if used_bytes > max_bytes:
            raise ProductReadError("Inventory product exceeds canonical byte limit")
        if len(rows) != entry.row_count or table.content_hash != entry.content_hash:
            raise ProductReadError("Inventory product persisted integrity mismatch")
        return table, used_bytes
