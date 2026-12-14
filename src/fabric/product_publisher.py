"""Generation-qualified Delta product publication with a fenced pointer."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pyarrow as pa
from azure.core.exceptions import AzureError
from deltalake import DeltaTable, Schema, write_deltalake
from deltalake.exceptions import DeltaError

from fabric.product_manifest import (
    DomainProduct,
    DomainProductManifest,
    ProductQuality,
    ProductTable,
    ProductTableManifest,
    schema_hash,
)
from storage.datasets import (
    AuthoritativeDatasetPublisher,
    DatasetStore,
    GenerationPointerConditions,
    GenerationPointerSnapshot,
)
from storage.delta_writer import DeltaWriteMode, DeltaWriter
from storage.fs import ONELAKE_HOST, _create_onelake_path_if_absent
from storage.locking import LeaseLostError, RunLock, RunLockContended
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore
from storage.renewing_run import renewing_run_lock

if TYPE_CHECKING:
    from fabric.telemetry import FabricMetrics

_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
_DOCUMENT_PART = re.compile(r"^[A-Za-z0-9_-]+(\.json)?$")
_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_GENERATION = "product_generation_id"
_STORAGE_ERRORS = (
    OSError, AzureError, DocumentConflictError, DeltaError, pa.ArrowException,
    LeaseLostError, RunLockContended,
)
_DATA_ERRORS = (*_STORAGE_ERRORS, ValueError, TypeError, KeyError)
_CALLBACK_ERRORS = (OSError, DocumentConflictError, LeaseLostError, ValueError)


class ProductPublicationSafetyError(RuntimeError):
    """Publication could not safely establish or change product visibility."""


class ProductPublicationUncertainError(ProductPublicationSafetyError):
    """A write may or may not have taken effect; the pointer must be inspected before retrying."""


class PreCasRejectionError(ProductPublicationSafetyError):
    """The candidate was refused before the pointer CAS, so the previous generation still serves.

    ``probe`` is a fixed identifier of the failed step (never data) and ``generation`` the
    candidate's id.
    """

    def __init__(self, message: str, *, probe: str = "", generation: str = "") -> None:
        super().__init__(message)
        self.probe = probe
        self.generation = generation


@dataclass(frozen=True)
class ProductStageResult:
    """Identity of a complete, verified immutable stage."""

    product_generation_id: str
    product_hash: str


@dataclass(frozen=True)
class ProductTableContract:
    """Independently supplied identity of one required product table."""

    logical_name: str
    physical_name: str
    schema_version: str
    schema_hash: str


def _safe_name(value: object, pattern: re.Pattern[str] = _NAME) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _remote_roots(document_root: object, table_root: object) -> tuple[str, str]:
    """Require product documents and tables to share one lakehouse namespace."""
    def parse(value: object) -> tuple[Any, list[str]]:
        if not isinstance(value, str):
            raise ProductPublicationSafetyError("explicit OneLake roots required")
        parsed = urlsplit(value)
        parts = parsed.path.strip("/").split("/")
        if (
            parsed.scheme != "abfss"
            or parsed.query
            or parsed.fragment
            or parsed.netloc.count("@") != 1
            or parsed.netloc.split("@")[1].lower() != ONELAKE_HOST
            or not _safe_name(parsed.netloc.split("@")[0])
            or any(not _safe_name(part) for part in parts)
        ):
            raise ProductPublicationSafetyError("invalid OneLake root")
        return parsed, parts

    documents, files = parse(document_root)
    tables, table_parts = parse(table_root)
    if (
        len(files) < 2
        or files[1] != "Files"
        or len(table_parts) not in {2, 3}
        or table_parts[1] != "Tables"
        or documents.netloc.casefold() != tables.netloc.casefold()
        or files[0] != table_parts[0]
    ):
        raise ProductPublicationSafetyError("OneLake roots must share a lakehouse")
    return str(document_root).rstrip("/"), str(table_root).rstrip("/")


def _schema_equal(left: pa.Schema, right: pa.Schema) -> bool:
    """Compare schema semantics, ignoring only Delta's list element name."""

    def field_equal(a: pa.Field, b: pa.Field, *, name: bool = True) -> bool:
        if (
            (name and a.name != b.name)
            or a.nullable != b.nullable
            or (a.metadata or {}) != (b.metadata or {})
        ):
            return False
        x, y = a.type, b.type
        if pa.types.is_list(x) and pa.types.is_list(y):
            return field_equal(x.value_field, y.value_field, name=False)
        if pa.types.is_struct(x) and pa.types.is_struct(y):
            return len(x) == len(y) and all(
                field_equal(i, j) for i, j in zip(x, y, strict=True)
            )
        return x.equals(y)

    return (
        (left.metadata or {}) == (right.metadata or {})
        and len(left) == len(right)
        and all(field_equal(a, b) for a, b in zip(left, right, strict=True))
    )


def _manifest_from_payload(payload: dict[str, Any]) -> DomainProductManifest:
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


class FabricProductPublisher:
    """Publish immutable domain products through a namespaced pointer.

    Remote tables use the explicitly supplied OneLake Tables root; local tables
    remain under ``<root>/<product>-products/tables/<name>``. Consumers must
    filter by ``product_generation_id``. Writers bypassing this publisher can
    still corrupt Delta data. SQL visibility requires separate verification.
    Quality
    rule counts are failed-record counts. Compatibility identifiers are
    producer declarations, checked against consumer evidence when supplied;
    they are not independent proof of consumer compatibility.
    """

    def __init__(
        self,
        store: DatasetStore,
        *,
        product_name: str,
        table_contracts: tuple[ProductTableContract, ...],
        table_root: str | None = None,
        storage_options_provider: Callable[[], Mapping[str, str]] | None = None,
        inventory_metrics: FabricMetrics | None = None,
        rollback_target_check: Callable[[str], None] | None = None,
    ) -> None:
        if not _safe_name(product_name):
            raise ProductPublicationSafetyError("invalid product namespace")
        if inventory_metrics is not None and product_name != "inventory":
            raise ProductPublicationSafetyError("inventory metrics require inventory product")
        remote = store.is_remote
        if not remote and re.match(
            r"^[A-Za-z][A-Za-z0-9+.-]*://", str(store.document_root)
        ):
            raise ProductPublicationSafetyError(
                "remote product backend is not supported"
            )
        if remote:
            if not callable(storage_options_provider):
                raise ProductPublicationSafetyError(
                    "remote product backend requires fresh storage options"
                )
            root, tables_root = _remote_roots(store.document_root, table_root)
        elif table_root is not None or storage_options_provider is not None:
            raise ProductPublicationSafetyError("remote options require OneLake")
        if not isinstance(table_contracts, tuple) or not table_contracts:
            raise ProductPublicationSafetyError(
                "authoritative table contracts required"
            )
        logical: set[str] = set()
        physical: set[str] = set()
        for contract in table_contracts:
            if (
                not isinstance(contract, ProductTableContract)
                or not isinstance(contract.logical_name, str)
                or not contract.logical_name.strip()
                or not _safe_name(contract.physical_name, _TABLE)
                or not isinstance(contract.schema_version, str)
                or not contract.schema_version.strip()
                or not isinstance(contract.schema_hash, str)
                or not _HASH.fullmatch(contract.schema_hash)
                or contract.logical_name in logical
                or contract.physical_name.casefold() in physical
            ):
                raise ProductPublicationSafetyError(
                    "invalid authoritative table contracts"
                )
            logical.add(contract.logical_name)
            physical.add(contract.physical_name.casefold())
        self._table_contracts = frozenset(table_contracts)
        # A reader may refuse generations the publisher itself considers valid; restoring one
        # would swap a healthy pointer for one the reader rejects.
        self._rollback_target_check = rollback_target_check
        self.product_name = product_name
        self._inventory_metrics = inventory_metrics
        self._remote = remote
        self._root = (
            f"{root}/{product_name}-products"
            if remote else Path(store.document_root) / f"{product_name}-products"
        )
        self._tables_root = tables_root if remote else self._root / "tables"
        self._documents = OneLakeDocumentStore(self._root)
        self._pointer = AuthoritativeDatasetPublisher(
            store, self._documents, publisher_identity=f"{product_name}-product"
        )
        self._writer = DeltaWriter(storage_options_provider=storage_options_provider)
        self._pointer_lease: ContextVar[tuple[ExitStack, Any, Any] | None] = (
            ContextVar(f"product-pointer-lease-{id(self)}", default=None)
        )

    @property
    def product_root(self) -> Path | str:
        """Return the product metadata root used for auxiliary domain data."""
        return self._root

    @contextmanager
    def _lock(self, *, stage_only: bool = False) -> Iterator[None]:
        if self._remote:
            if stage_only:
                yield
                return
            with ExitStack() as stack:
                token = self._pointer_lease.set((stack, None, None))
                try:
                    if self._read_raw_pointer().pointer is not None:
                        self._acquire_pointer_lease()
                    yield
                finally:
                    self._pointer_lease.reset(token)
            return
        # A separate lock per namespace serializes writes, checks and CAS across
        # local processes, including independent publisher instances.
        import fcntl

        self._root.mkdir(parents=True, exist_ok=True)
        with (self._root / ".publication.lock").open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _acquire_pointer_lease(self) -> None:
        state = self._pointer_lease.get()
        if state is None or state[1] is not None:
            raise ProductPublicationSafetyError("pointer lease state is invalid")
        stack = state[0]
        lock = RunLock(self._root, lock_document="current.json", create_if_missing=False)
        guard = stack.enter_context(renewing_run_lock(lock))
        self._pointer_lease.set((stack, lock, guard))

    def _destination_lease_id(self) -> str:
        state = self._pointer_lease.get()
        if state is None or state[1] is None or state[2] is None:
            raise ProductPublicationSafetyError("pointer lease is required")
        state[2].assert_held()
        return state[1].lease_id

    def _read_raw_pointer(self) -> GenerationPointerSnapshot:
        try:
            return self._pointer.read_pointer()
        except _DATA_ERRORS as exc:
            raise ProductPublicationSafetyError(
                "product pointer is unavailable"
            ) from exc

    def _create_document(self, name: str, payload: dict[str, Any]) -> None:
        if self._remote:
            client = self._documents._client()
            base = str(self._documents._base).strip("/").split("/")
            parents = name.split("/")[:-1]
            for end in range(3, len(base) + len(parents) + 1):
                path = "/".join((base + parents)[:end])
                _create_onelake_path_if_absent(
                    client.get_directory_client(path).create_directory
                )
        self._documents.create_only(name, payload)

    def create_generation_document(
        self, generation: str, name: str, payload: dict[str, Any]
    ) -> None:
        """Create an immutable auxiliary document below one generation.

        Raises ``DocumentConflictError`` when it already exists; never overwrites.
        The document is outside the manifest, receipts and pointer, so it cannot
        change what a promotion or its idempotent retry compares.
        """
        parts = name.split("/")
        if (
            not _safe_name(generation)
            or not parts
            or any(not _safe_name(part, _DOCUMENT_PART) for part in parts)
        ):
            raise ProductPublicationSafetyError("invalid generation document name")
        self._create_document(f"generations/{generation}/{name}", payload)

    def _pointer_qualified(self, snapshot: GenerationPointerSnapshot) -> bool:
        pointer = snapshot.pointer
        if pointer is None:
            return True
        if not snapshot.etag or not _safe_name(pointer.active_generation):
            return False
        owner_hash = hashlib.sha256(pointer.owner_id.encode()).hexdigest()
        try:
            receipt = self._documents.read_snapshot(
                f"generations/{pointer.active_generation}/promotion-receipts/"
                f"{pointer.fence}-{owner_hash}.json"
            )
        except (TypeError, ValueError):
            return False
        if not receipt.exists:
            return False
        payload = receipt.payload
        digest = payload.get("product_hash")
        if (
            payload.get("event") != "product_qualified"
            or payload.get("pointer") != pointer.to_payload()
            or payload.get("etag") != snapshot.etag
            or not isinstance(digest, str)
            or not _HASH.fullmatch(digest)
        ):
            return False
        try:
            manifest_snapshot = self._documents.read_snapshot(
                f"generations/{pointer.active_generation}/manifest.json"
            )
        except (TypeError, ValueError):
            return False
        if not manifest_snapshot.exists:
            return False
        try:
            manifest = _manifest_from_payload(manifest_snapshot.payload)
            self._validate_manifest(manifest)
        except (KeyError, TypeError, ValueError, ProductPublicationSafetyError):
            return False
        return (
            manifest.product_generation_id == pointer.active_generation
            and manifest.source_generation == pointer.source_generation
            and manifest.product_hash == digest
        )

    def read_pointer(self) -> GenerationPointerSnapshot:
        """Return the active pointer only after its exact transition qualifies."""
        try:
            snapshot = self._read_raw_pointer()
            if not self._pointer_qualified(snapshot):
                raise ProductPublicationSafetyError("product pointer is unqualified")
            return snapshot
        except ProductPublicationSafetyError:
            raise
        except _DATA_ERRORS as exc:
            raise ProductPublicationSafetyError(
                "product pointer qualification is unavailable"
            ) from exc

    def retry_unqualified_promotion(
        self,
        *,
        qualification_check: Callable[[DomainProduct], None] | None = None,
        lease_guard: Callable[[], None] | None = None,
        rollback_fence_allocator: Callable[[], int] | None = None,
    ) -> GenerationPointerSnapshot:
        """Complete the receipt for a fully staged but unqualified promotion."""
        try:
            current = self._read_raw_pointer()
            pointer = current.pointer
            if pointer is None or self._pointer_qualified(current):
                raise ProductPublicationSafetyError(
                    "product pointer does not require promotion recovery"
                )
            manifest = self._load_manifest(pointer.active_generation)
            if manifest.source_generation != pointer.source_generation:
                raise ProductPublicationSafetyError(
                    "unqualified pointer does not match its manifest"
                )
            tables = tuple(
                self._read_table(entry, pointer.active_generation)
                for entry in manifest.tables
            )
            product = DomainProduct(manifest=manifest, tables=tables)

            prefix = "publication-audits"
            audit_prefix = f"{prefix}/promotion-{pointer.fence}-"
            continuation = None
            matches: list[tuple[str, dict[str, Any], GenerationPointerConditions]] = []
            while True:
                names, continuation = self._documents.list_names(
                    prefix, limit=100, continuation=continuation
                )
                for name in names:
                    if not name.startswith(audit_prefix):
                        continue
                    snapshot = self._documents.read_snapshot(name)
                    audit = snapshot.payload
                    predecessor = audit.get("predecessor")
                    if not snapshot.exists or not isinstance(predecessor, dict):
                        continue
                    if (
                        audit.get("event") != "promotion"
                        or audit.get("target_generation") != pointer.active_generation
                        or audit.get("source_generation") != pointer.source_generation
                        or audit.get("product_hash") != manifest.product_hash
                        or audit.get("owner_id") != pointer.owner_id
                        or audit.get("fence") != pointer.fence
                        or audit.get("post_check_required") is not False
                    ):
                        continue
                    try:
                        conditions = GenerationPointerConditions(**predecessor)
                    except (TypeError, ValueError):
                        continue
                    if (
                        conditions.active_generation != pointer.prior_generation
                        or conditions.fence >= pointer.fence
                    ):
                        continue
                    expected_name, expected_audit = self._audit_details(
                        "promotion",
                        manifest,
                        pointer.owner_id,
                        pointer.fence,
                        conditions,
                    )
                    if name == expected_name and audit == expected_audit:
                        matches.append((name, audit, conditions))
                if continuation is None:
                    break
            if len(matches) != 1:
                raise ProductPublicationSafetyError(
                    "unqualified promotion audit is missing or ambiguous"
                )
            if qualification_check is not None:
                qualification_check(product)
            return self.publish(
                product,
                pointer_conditions=matches[0][2],
                owner_id=pointer.owner_id,
                fence=pointer.fence,
                lease_guard=lease_guard,
                rollback_fence_allocator=rollback_fence_allocator,
            )
        except ProductPublicationSafetyError:
            raise
        except _DATA_ERRORS as exc:
            raise ProductPublicationSafetyError(
                "unqualified product recovery failed"
            ) from exc

    def read_manifest(self, generation: str) -> DomainProductManifest:
        """Return a staged manifest only after persisted tables verify exactly."""
        return self._load_manifest(generation)

    def _assert_conditions(self, conditions: GenerationPointerConditions) -> None:
        try:
            self._pointer.assert_pointer_conditions(conditions)
        except _DATA_ERRORS as exc:
            raise ProductPublicationSafetyError(
                "product pointer conditions changed"
            ) from exc

    def _guard(
        self,
        cancellation_check: Callable[[], bool] | None,
        lease_guard: Callable[[], None] | None,
    ) -> None:
        try:
            state = self._pointer_lease.get()
            if self._remote and state is not None and state[2] is not None:
                state[2].assert_held()
            if cancellation_check is not None and cancellation_check():
                raise ProductPublicationSafetyError("publication cancelled")
            if lease_guard is not None:
                lease_guard()
        except ProductPublicationSafetyError:
            raise
        except _CALLBACK_ERRORS as exc:
            raise ProductPublicationSafetyError("publication guard failed") from exc

    def _validate_manifest(
        self,
        manifest: DomainProductManifest,
        consumer_compatibility: Mapping[str, bool] | None = None,
    ) -> None:
        if (
            manifest.product_name != self.product_name
            or not _safe_name(manifest.product_generation_id)
            or not isinstance(manifest.source_generation, str)
            or not manifest.source_generation.strip()
            or not isinstance(manifest.schema_version, str)
            or not manifest.schema_version.strip()
            or not isinstance(manifest.atomic_group, str)
            or not manifest.atomic_group.strip()
            or not manifest.tables
            or not manifest.lineage
            or not manifest.compatibility
            or any(not isinstance(x, str) or not x.strip() for x in manifest.lineage)
            or any(
                not isinstance(x, str) or not x.strip() for x in manifest.compatibility
            )
            or len(set(manifest.compatibility)) != len(manifest.compatibility)
            or not _HASH.fullmatch(manifest.product_hash)
            or manifest.computed_hash() != manifest.product_hash
        ):
            raise ProductPublicationSafetyError("invalid product manifest")
        if consumer_compatibility is not None and (
            set(consumer_compatibility) != set(manifest.compatibility)
            or any(value is not True for value in consumer_compatibility.values())
        ):
            raise ProductPublicationSafetyError("consumer compatibility failed")
        logical: set[str] = set()
        physical: set[str] = set()
        for table in manifest.tables:
            quality = table.quality
            if (
                not isinstance(table.logical_name, str)
                or not table.logical_name.strip()
                or not _safe_name(table.physical_name, _TABLE)
                or table.logical_name in logical
                or table.physical_name.casefold() in physical
                or not isinstance(table.schema_version, str)
                or not table.schema_version.strip()
                or type(table.row_count) is not int
                or table.row_count < 0
                or not _HASH.fullmatch(table.content_hash)
                or not _HASH.fullmatch(table.schema_hash)
                or quality.passed is not True
                or type(quality.failed_records) is not int
                or quality.failed_records != 0
                or any(
                    not isinstance(rule, str)
                    or not rule.strip()
                    or type(count) is not int
                    or count != 0
                    for rule, count in quality.rules
                )
                or len({rule for rule, _ in quality.rules}) != len(quality.rules)
            ):
                raise ProductPublicationSafetyError("invalid table declaration")
            logical.add(table.logical_name)
            physical.add(table.physical_name.casefold())
        declared_contracts = frozenset(
            ProductTableContract(
                table.logical_name,
                table.physical_name,
                table.schema_version,
                table.schema_hash,
            )
            for table in manifest.tables
        )
        if declared_contracts != self._table_contracts:
            raise ProductPublicationSafetyError("authoritative table contract mismatch")

    def _validate_product(
        self, product: DomainProduct, consumer_compatibility: Mapping[str, bool] | None
    ) -> None:
        self._validate_manifest(product.manifest, consumer_compatibility)
        declared = {item.logical_name: item for item in product.manifest.tables}
        if len(product.tables) != len(declared):
            raise ProductPublicationSafetyError("product table set mismatch")
        seen: set[str] = set()
        for table in product.tables:
            entry = declared.get(table.logical_name)
            if entry is None or table.logical_name in seen:
                raise ProductPublicationSafetyError("product table set mismatch")
            seen.add(table.logical_name)
            if (
                table.physical_name != entry.physical_name
                or schema_hash(table.schema) != entry.schema_hash
                or table.content_hash != entry.content_hash
                or len(table.canonical_rows) != entry.row_count
                or _GENERATION not in table.schema.names
                or table.schema.field(_GENERATION).nullable
                or not pa.types.is_string(table.schema.field(_GENERATION).type)
            ):
                raise ProductPublicationSafetyError("table integrity mismatch")
            delta_schema = pa.schema(Schema.from_arrow(table.schema).to_arrow())
            if not _schema_equal(table.schema, delta_schema):
                raise ProductPublicationSafetyError(
                    "table schema is not representable in Delta"
                )
            rows = table.rows()
            if any(
                row.get(_GENERATION) != product.manifest.product_generation_id
                for row in rows
            ):
                raise ProductPublicationSafetyError("table generation mismatch")
            if any(
                row.get(field.name) is None
                for row in rows
                for field in table.schema
                if not field.nullable
            ):
                raise ProductPublicationSafetyError(
                    "table contains null required values"
                )
            # Ensure canonical rows are actually normalized, not hand-crafted.
            if (
                ProductTable.from_rows(
                    logical_name=table.logical_name,
                    physical_name=table.physical_name,
                    schema=table.schema,
                    rows=rows,
                ).canonical_rows
                != table.canonical_rows
            ):
                raise ProductPublicationSafetyError("table rows are not canonical")

    def _table_path(self, name: str) -> Path | str:
        if self._remote:
            return f"{self._tables_root}/{name}"
        return self._tables_root / name

    def _options(self) -> dict[str, str]:
        if not self._remote:
            return {}
        self._writer._refresh_storage_options()
        options = self._writer.storage_options
        if not options.get("azure_storage_token") or (
            options.get("azure_use_fabric_endpoint", "").lower() != "true"
        ):
            raise ProductPublicationSafetyError("invalid OneLake storage options")
        return dict(options)

    def _read_schema(self, entry: ProductTableManifest, generation: str) -> pa.Schema:
        snapshot = self._documents.read_snapshot(
            f"generations/{generation}/schemas/{entry.physical_name}.json"
        )
        if not snapshot.exists or set(snapshot.payload) != {"arrow_schema"}:
            raise ProductPublicationSafetyError("staged schema is missing")
        encoded = base64.b64decode(snapshot.payload["arrow_schema"], validate=True)
        schema = pa.ipc.read_schema(pa.BufferReader(encoded))
        if schema_hash(schema) != entry.schema_hash:
            raise ProductPublicationSafetyError("staged schema hash mismatch")
        return schema

    def _read_table(self, entry: ProductTableManifest, generation: str) -> ProductTable:
        path = self._table_path(entry.physical_name)
        if self._remote:
            delta = DeltaTable(str(path), storage_options=self._options())
        else:
            if not self._writer.exists(path):
                raise ProductPublicationSafetyError("staged table is missing")
            delta = DeltaTable(str(path))
        schema = self._read_schema(entry, generation)
        physical_schema = pa.schema(delta.schema().to_arrow())
        if (
            not _schema_equal(schema, physical_schema)
            or schema_hash(physical_schema) != entry.schema_hash
        ):
            raise ProductPublicationSafetyError("persisted table schema mismatch")
        rows = (
            delta.to_pyarrow_table(filters=[(_GENERATION, "=", generation)]).to_pylist()
            if self._remote
            else [
                row for row in self._writer.read(path)
                if row.get(_GENERATION) == generation
            ]
        )
        result = ProductTable.from_rows(
            logical_name=entry.logical_name,
            physical_name=entry.physical_name,
            schema=schema,
            rows=rows,
        )
        if len(rows) != entry.row_count or result.content_hash != entry.content_hash:
            raise ProductPublicationSafetyError("persisted table integrity mismatch")
        return result

    def _product_phase(self, phase: str):
        return (
            self._inventory_metrics.inventory_product_phase(phase)
            if self._inventory_metrics is not None
            else nullcontext()
        )

    def _verify(self, manifest: DomainProductManifest) -> None:
        with self._product_phase("verification"):
            self._validate_manifest(manifest)
            for entry in manifest.tables:
                self._read_table(entry, manifest.product_generation_id)

    def _load_manifest(self, generation: str) -> DomainProductManifest:
        if not _safe_name(generation):
            raise ProductPublicationSafetyError("invalid product generation")
        try:
            snapshot = self._documents.read_snapshot(
                f"generations/{generation}/manifest.json"
            )
            if not snapshot.exists:
                raise ValueError("missing")
            manifest = _manifest_from_payload(snapshot.payload)
            if manifest.product_generation_id != generation:
                raise ValueError("identity")
            intent = self._documents.read_snapshot(
                f"generations/{generation}/stage-intent.json"
            )
            if not intent.exists or intent.payload != {
                "product_hash": manifest.product_hash
            }:
                raise ValueError("stage identity")
            self._verify(manifest)
            return manifest
        except ProductPublicationSafetyError:
            raise
        except _DATA_ERRORS as exc:
            raise ProductPublicationSafetyError(
                "product generation is incomplete or invalid"
            ) from exc

    def _stage(self, product: DomainProduct) -> ProductStageResult:
        with self._product_phase("stage"):
            result = self._stage_product(product)
            if self._inventory_metrics is not None:
                self._inventory_metrics.record_inventory_product_tables(
                    kind="verified", count=len(product.manifest.tables)
                )
            return result

    def _stage_product(self, product: DomainProduct) -> ProductStageResult:
        manifest = product.manifest
        path = f"generations/{manifest.product_generation_id}/manifest.json"
        snapshot = self._documents.read_snapshot(path)
        expected = json.loads(json.dumps({**asdict(manifest), "complete": True}))
        intent_path = f"generations/{manifest.product_generation_id}/stage-intent.json"
        intent = {"product_hash": manifest.product_hash}
        prior_intent = self._documents.read_snapshot(intent_path)
        if prior_intent.exists:
            if prior_intent.payload != intent:
                raise ProductPublicationSafetyError("product generation is immutable")
            if self._remote and not snapshot.exists:
                raise ProductPublicationSafetyError(
                    "incomplete remote generation cannot be reused"
                )
        elif snapshot.exists:
            raise ProductPublicationSafetyError("product stage identity is missing")
        else:
            self._create_document(intent_path, intent)
        if snapshot.exists:
            if snapshot.payload != expected:
                raise ProductPublicationSafetyError("product generation is immutable")
            self._load_manifest(manifest.product_generation_id)
            return ProductStageResult(
                manifest.product_generation_id, manifest.product_hash
            )

        for table in product.tables:
            entry = next(
                item
                for item in manifest.tables
                if item.logical_name == table.logical_name
            )
            table_path = self._table_path(table.physical_name)
            schema_path = f"generations/{manifest.product_generation_id}/schemas/{entry.physical_name}.json"
            schema_document = {
                "arrow_schema": base64.b64encode(
                    table.schema.serialize().to_pybytes()
                ).decode("ascii")
            }
            existing_schema = self._documents.read_snapshot(schema_path)
            if existing_schema.exists:
                if existing_schema.payload != schema_document:
                    raise ProductPublicationSafetyError("product schema is immutable")
            else:
                self._create_document(schema_path, schema_document)
            if self._remote:
                # Exactly one invocation per generation/table. An exception,
                # including a lost response, permanently abandons the stage.
                write_deltalake(
                    str(table_path),
                    pa.Table.from_pylist(table.rows(), schema=table.schema),
                    mode="append",
                    storage_options=self._options(),
                )
                self._read_table(entry, manifest.product_generation_id)
                continue
            if self._writer.exists(table_path):
                delta = DeltaTable(str(table_path))
                physical_schema = pa.schema(delta.schema().to_arrow())
                if (
                    not _schema_equal(table.schema, physical_schema)
                    or schema_hash(physical_schema) != entry.schema_hash
                ):
                    raise ProductPublicationSafetyError(
                        "persisted table schema mismatch"
                    )
                existing = [
                    row
                    for row in self._writer.read(table_path)
                    if row.get(_GENERATION) == manifest.product_generation_id
                ]
                if existing:
                    self._read_table(entry, manifest.product_generation_id)
                    continue
                if table.canonical_rows:
                    write_deltalake(
                        str(table_path),
                        pa.Table.from_pylist(table.rows(), schema=table.schema),
                        mode="append",
                    )
            else:
                self._writer.write(
                    table_path,
                    table.rows(),
                    mode=DeltaWriteMode.CREATE_IF_ABSENT,
                    schema=table.schema,
                    required_columns=None,
                )
            self._read_table(entry, manifest.product_generation_id)
        self._verify(manifest)
        self._create_document(path, expected)
        self._load_manifest(manifest.product_generation_id)
        return ProductStageResult(manifest.product_generation_id, manifest.product_hash)

    def stage(
        self,
        product: DomainProduct,
        *,
        consumer_compatibility: Mapping[str, bool] | None = None,
        cancellation_check: Callable[[], bool] | None = None,
        lease_guard: Callable[[], None] | None = None,
    ) -> ProductStageResult:
        """Stage and verify a product without making it visible."""
        try:
            with self._lock(stage_only=True):
                self._guard(cancellation_check, lease_guard)
                try:
                    self._validate_product(product, consumer_compatibility)
                    return self._stage(product)
                except _DATA_ERRORS as exc:
                    raise ProductPublicationSafetyError(
                        "product staging failed"
                    ) from exc
        except ProductPublicationSafetyError:
            raise
        except RuntimeError as exc:
            raise ProductPublicationUncertainError("product staging outcome is uncertain") from exc
        except _STORAGE_ERRORS as exc:
            raise ProductPublicationSafetyError("product staging failed") from exc

    @staticmethod
    def _audit_details(
        event: str,
        target: DomainProductManifest,
        owner: str,
        fence: int,
        conditions: GenerationPointerConditions,
        *,
        post_check_required: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        audit = {
            "event": event,
            "target_generation": target.product_generation_id,
            "source_generation": target.source_generation,
            "product_hash": target.product_hash,
            "owner_id": owner,
            "fence": fence,
            "predecessor": asdict(conditions),
            "post_check_required": post_check_required,
        }
        digest = hashlib.sha256(
            json.dumps(audit, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return f"publication-audits/{event}-{fence}-{digest}.json", audit

    def _audit(
        self,
        event: str,
        target: DomainProductManifest,
        owner: str,
        fence: int,
        conditions: GenerationPointerConditions,
        *,
        post_check_required: bool = False,
    ) -> None:
        name, audit = self._audit_details(
            event,
            target,
            owner,
            fence,
            conditions,
            post_check_required=post_check_required,
        )
        existing = self._documents.read_snapshot(name)
        if existing.exists:
            if existing.payload != audit:
                raise ProductPublicationSafetyError("publication audit mismatch")
        else:
            self._create_document(name, audit)

    def _receipt(
        self, target: DomainProductManifest, promoted: GenerationPointerSnapshot
    ) -> None:
        pointer = promoted.pointer
        if pointer is None:
            raise ProductPublicationSafetyError("publication receipt lacks pointer")
        owner_hash = hashlib.sha256(pointer.owner_id.encode()).hexdigest()
        path = (
            f"generations/{target.product_generation_id}/promotion-receipts/"
            f"{pointer.fence}-{owner_hash}.json"
        )
        receipt = {
            "event": "product_qualified",
            "product_hash": target.product_hash,
            "pointer": pointer.to_payload(),
            "etag": promoted.etag,
        }
        existing = self._documents.read_snapshot(path)
        if existing.exists:
            if existing.payload != receipt:
                raise ProductPublicationSafetyError("publication receipt mismatch")
        else:
            self._create_document(path, receipt)

    def _require_receipt(self, target: DomainProductManifest) -> None:
        prefix = f"generations/{target.product_generation_id}/promotion-receipts"
        continuation = None
        while True:
            names, continuation = self._documents.list_names(
                prefix, limit=100, continuation=continuation
            )
            for name in names:
                receipt = self._documents.read_snapshot(name).payload
                pointer = receipt.get("pointer")
                if (
                    receipt.get("event") == "product_qualified"
                    and receipt.get("product_hash") == target.product_hash
                    and isinstance(pointer, dict)
                    and pointer.get("active_generation") == target.product_generation_id
                    and pointer.get("source_generation") == target.source_generation
                    and receipt.get("etag")
                ):
                    return
            if continuation is None:
                break
        raise ProductPublicationSafetyError("rollback target was not promoted")

    @staticmethod
    def _identity(
        owner_id: str, fence: int, conditions: GenerationPointerConditions
    ) -> None:
        if (
            not isinstance(owner_id, str)
            or not owner_id.strip()
            or owner_id != owner_id.strip()
            or type(fence) is not int
            or not isinstance(conditions, GenerationPointerConditions)
            or type(conditions.fence) is not int
            or fence <= conditions.fence
        ):
            raise ProductPublicationSafetyError("invalid publication owner or fence")

    def _promote(
        self,
        manifest: DomainProductManifest,
        conditions: GenerationPointerConditions,
        owner_id: str,
        fence: int,
    ) -> GenerationPointerSnapshot:
        with self._product_phase("pointer"):
            return self._promote_pointer(manifest, conditions, owner_id, fence)

    def _promote_pointer(
        self,
        manifest: DomainProductManifest,
        conditions: GenerationPointerConditions,
        owner_id: str,
        fence: int,
    ) -> GenerationPointerSnapshot:
        try:
            lease_id = (
                self._destination_lease_id()
                if self._remote and conditions.etag is not None else None
            )
            promoted = self._pointer.conditional_promote(
                generation_id=manifest.product_generation_id,
                source_generation=manifest.source_generation,
                owner_id=owner_id,
                fence=fence,
                conditions=conditions,
                **({"destination_lease_id": lease_id} if lease_id else {}),
            )
            if self._remote and conditions.etag is None:
                self._acquire_pointer_lease()
                self._assert_conditions(GenerationPointerConditions.from_snapshot(promoted))
            return promoted
        except DocumentConflictError as exc:
            raise ProductPublicationSafetyError("product pointer CAS failed") from exc
        except RuntimeError as exc:
            if isinstance(exc, ProductPublicationSafetyError):
                raise
            raise ProductPublicationUncertainError(
                "product pointer transition outcome is uncertain"
            ) from exc
        except _STORAGE_ERRORS as exc:
            raise ProductPublicationUncertainError(
                "product pointer transition outcome is uncertain"
            ) from exc

    def publish(
        self,
        product: DomainProduct,
        *,
        pointer_conditions: GenerationPointerConditions,
        owner_id: str,
        fence: int,
        consumer_compatibility: Mapping[str, bool] | None = None,
        cancellation_check: Callable[[], bool] | None = None,
        lease_guard: Callable[[], None] | None = None,
        pre_cas_hook: Callable[[], None] | None = None,
        post_check: Callable[[str], bool] | None = None,
        rollback_fence_allocator: Callable[[], int] | None = None,
    ) -> GenerationPointerSnapshot:
        """Verify and audit a complete stage before conditioned pointer promotion."""
        try:
            with self._lock():
                self._identity(owner_id, fence, pointer_conditions)
                self._guard(cancellation_check, lease_guard)
                try:
                    self._validate_product(product, consumer_compatibility)
                except _DATA_ERRORS as exc:
                    raise ProductPublicationSafetyError(
                        "product validation failed"
                    ) from exc
                current = self._read_raw_pointer()
                pointer = current.pointer
                retry = (
                    pointer is not None
                    and pointer.active_generation
                    == product.manifest.product_generation_id
                    and pointer.prior_generation == pointer_conditions.active_generation
                    and pointer.source_generation == product.manifest.source_generation
                    and pointer.owner_id == owner_id
                    and pointer.fence == fence
                )
                if retry:
                    name, audit = self._audit_details(
                        "promotion",
                        product.manifest,
                        owner_id,
                        fence,
                        pointer_conditions,
                        post_check_required=post_check is not None,
                    )
                    recorded = self._documents.read_snapshot(name)
                    if not recorded.exists or recorded.payload != audit:
                        raise ProductPublicationSafetyError(
                            "publication retry is unaudited"
                        )
                    persisted = self._load_manifest(
                        product.manifest.product_generation_id
                    )
                    if persisted != product.manifest:
                        raise ProductPublicationSafetyError(
                            "product generation is immutable"
                        )
                    promoted = current
                else:
                    if not self._pointer_qualified(current):
                        raise ProductPublicationSafetyError(
                            "product pointer requires explicit recovery"
                        )
                    self._assert_conditions(pointer_conditions)
                    try:
                        self._stage(product)
                        self._audit(
                            "promotion",
                            product.manifest,
                            owner_id,
                            fence,
                            pointer_conditions,
                            post_check_required=post_check is not None,
                        )
                    except _DATA_ERRORS as exc:
                        raise ProductPublicationSafetyError(
                            "product stage or audit failed"
                        ) from exc
                    if pre_cas_hook is not None:
                        try:
                            pre_cas_hook()
                        except _CALLBACK_ERRORS as exc:
                            raise ProductPublicationSafetyError(
                                "publication callback failed"
                            ) from exc
                    self._guard(cancellation_check, lease_guard)
                    self._assert_conditions(pointer_conditions)
                    self._load_manifest(product.manifest.product_generation_id)
                    promoted = self._promote(
                        product.manifest, pointer_conditions, owner_id, fence
                    )
                try:
                    self._guard(cancellation_check, lease_guard)
                    self._load_manifest(product.manifest.product_generation_id)
                    self._assert_conditions(
                        GenerationPointerConditions.from_snapshot(promoted)
                    )
                    if (
                        post_check is not None
                        and post_check(product.manifest.product_generation_id)
                        is not True
                    ):
                        raise ValueError("post-check failed")
                    self._guard(cancellation_check, lease_guard)
                    self._load_manifest(product.manifest.product_generation_id)
                    self._assert_conditions(
                        GenerationPointerConditions.from_snapshot(promoted)
                    )
                    self._guard(cancellation_check, lease_guard)
                    try:
                        self._receipt(product.manifest, promoted)
                    except _DATA_ERRORS as exc:
                        raise ProductPublicationSafetyError(
                            "publication receipt failed"
                        ) from exc
                    self._guard(cancellation_check, lease_guard)
                    self._assert_conditions(
                        GenerationPointerConditions.from_snapshot(promoted)
                    )
                except (
                    ProductPublicationSafetyError,
                    *_STORAGE_ERRORS,
                    *_CALLBACK_ERRORS,
                ) as post_exc:
                    try:
                        if (
                            pointer_conditions.active_generation is None
                            or rollback_fence_allocator is None
                        ):
                            raise ProductPublicationSafetyError(
                                "automatic rollback unavailable"
                            )
                        rollback_fence = rollback_fence_allocator()
                        self._rollback(
                            pointer_conditions.active_generation,
                            GenerationPointerConditions.from_snapshot(promoted),
                            owner_id,
                            rollback_fence,
                            cancellation_check,
                            lease_guard,
                        )
                    except (
                        ProductPublicationSafetyError,
                        *_STORAGE_ERRORS,
                        *_CALLBACK_ERRORS,
                    ) as rollback_exc:
                        raise ProductPublicationSafetyError(
                            "post-check failed; rollback failed"
                        ) from rollback_exc
                    raise ProductPublicationSafetyError(
                        "post-check failed; rollback succeeded"
                    ) from post_exc
                return promoted
        except ProductPublicationSafetyError:
            raise
        except RuntimeError as exc:
            raise ProductPublicationUncertainError(
                "product publication outcome is uncertain"
            ) from exc
        except _STORAGE_ERRORS as exc:
            raise ProductPublicationSafetyError("product publication failed") from exc

    def _rollback(
        self,
        target_generation: str,
        conditions: GenerationPointerConditions,
        owner_id: str,
        fence: int,
        cancellation_check: Callable[[], bool] | None,
        lease_guard: Callable[[], None] | None,
    ) -> GenerationPointerSnapshot:
        self._identity(owner_id, fence, conditions)
        self._guard(cancellation_check, lease_guard)
        self._assert_conditions(conditions)
        target = self._load_manifest(target_generation)
        if self._rollback_target_check is not None:
            try:
                self._rollback_target_check(target_generation)
            except (RuntimeError, *_DATA_ERRORS) as exc:
                raise ProductPublicationSafetyError(
                    "rollback target is not admissible to the product reader"
                ) from exc
        try:
            self._require_receipt(target)
            self._audit("rollback", target, owner_id, fence, conditions)
        except _DATA_ERRORS as exc:
            raise ProductPublicationSafetyError("rollback audit failed") from exc
        self._guard(cancellation_check, lease_guard)
        self._assert_conditions(conditions)
        self._load_manifest(target_generation)
        promoted = self._promote(target, conditions, owner_id, fence)
        try:
            self._receipt(target, promoted)
        except (ProductPublicationSafetyError, *_DATA_ERRORS) as exc:
            raise ProductPublicationSafetyError(
                "pointer changed but rollback receipt failed"
            ) from exc
        return promoted

    def rollback(
        self,
        *,
        target_generation: str,
        pointer_conditions: GenerationPointerConditions,
        owner_id: str,
        fence: int,
        cancellation_check: Callable[[], bool] | None = None,
        lease_guard: Callable[[], None] | None = None,
    ) -> GenerationPointerSnapshot:
        """Audit and conditionally restore a verified retained product generation."""
        try:
            with self._lock():
                if not self._pointer_qualified(self._read_raw_pointer()):
                    raise ProductPublicationSafetyError(
                        "product pointer requires explicit recovery"
                    )
                return self._rollback(
                    target_generation,
                    pointer_conditions,
                    owner_id,
                    fence,
                    cancellation_check,
                    lease_guard,
                )
        except ProductPublicationSafetyError:
            raise
        except RuntimeError as exc:
            raise ProductPublicationUncertainError(
                "product rollback outcome is uncertain"
            ) from exc
        except _STORAGE_ERRORS as exc:
            raise ProductPublicationSafetyError("product rollback failed") from exc

    def recover_unqualified(
        self,
        *,
        target_generation: str,
        owner_id: str,
        fence: int,
        cancellation_check: Callable[[], bool] | None = None,
        lease_guard: Callable[[], None] | None = None,
    ) -> GenerationPointerSnapshot:
        """Restore a qualified retained target from an unqualified pointer.

        The supplied fence must exceed the failed pointer's fence. Recovery
        captures that pointer internally under the publisher lock and performs
        the usual audit, target verification, and predecessor-conditioned CAS.
        """
        try:
            with self._lock():
                current = self._read_raw_pointer()
                if current.pointer is None or self._pointer_qualified(current):
                    raise ProductPublicationSafetyError(
                        "product pointer does not require recovery"
                    )
                return self._rollback(
                    target_generation,
                    GenerationPointerConditions.from_snapshot(current),
                    owner_id,
                    fence,
                    cancellation_check,
                    lease_guard,
                )
        except ProductPublicationSafetyError:
            raise
        except RuntimeError as exc:
            raise ProductPublicationUncertainError(
                "product recovery outcome is uncertain"
            ) from exc
        except _STORAGE_ERRORS as exc:
            raise ProductPublicationSafetyError("product recovery failed") from exc
