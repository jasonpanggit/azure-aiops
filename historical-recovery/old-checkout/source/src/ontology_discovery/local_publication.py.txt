"""Isolated local publication of source-bound candidates."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from ontology.ontology_validator import is_model_derived_relationship
from storage.onelake_documents import OneLakeDocumentStore
from storage.root_identity import capability_roots_overlap

from .maintenance_materialization import CandidateGenerationMaterializer
from .publisher import OntologyGenerationCandidate, PublicationSafetyError
from .source_binding import (
    source_root_digest,
    validate_source_binding,
    verify_bound_source,
)


def _digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


class _LocalSourceBoundMaterializer(CandidateGenerationMaterializer):
    """Share local source verification and sink exclusion across publishers."""

    def __init__(
        self,
        *,
        storage: Any,
        documents: OneLakeDocumentStore,
        service: Any,
        authorizer: Any | None,
        target_id: str,
        connection_id: str,
        source_root: str | Path,
        clock: Callable[[], datetime],
        expected_target: Mapping[str, str] | None = None,
        definition_fingerprint: Callable[[], str] | None = None,
        fault: Callable[[str], None] | None = None,
    ) -> None:
        if not connection_id or connection_id != connection_id.strip():
            raise PublicationSafetyError("local_validation_connection_missing")
        if (
            "://" in str(source_root)
            or documents.is_remote
            or "://" in str(storage.document_root)
        ):
            raise PublicationSafetyError("local_validation_source_must_be_local")
        if source_root_digest(storage.document_root) != source_root_digest(documents.root):
            raise PublicationSafetyError("publication_control_root_mismatch")
        sink_root = getattr(getattr(service, "onelake", None), "local_root", None)
        if sink_root is None:
            raise PublicationSafetyError("remote_mutation_lock_unqualified")
        if capability_roots_overlap(str(source_root), str(storage.document_root)):
            raise PublicationSafetyError("local_validation_source_control_overlap")
        if capability_roots_overlap(str(storage.document_root), str(sink_root)):
            raise PublicationSafetyError("local_validation_control_sink_overlap")
        if capability_roots_overlap(str(source_root), str(sink_root)):
            raise PublicationSafetyError("local_validation_source_sink_overlap")
        super().__init__(
            storage=storage,
            documents=documents,
            service=service,
            authorizer=authorizer,
            target_id=target_id,
            clock=clock,
            expected_target=expected_target,
            definition_fingerprint=definition_fingerprint,
            fault=fault,
        )
        self._connection_id = connection_id
        self._source_root = Path(source_root).expanduser().resolve()
        self._physical_target = self._current_physical_target()
        if any(not item for item in self._physical_target.values()):
            raise PublicationSafetyError("local_validation_target_missing")
        self._verified_binding: str | None = None
        self._sync_context: Any | None = None

    def _current_physical_target(self) -> dict[str, str]:
        onelake = self._service.onelake
        if onelake.local_root is None:
            raise PublicationSafetyError("remote_mutation_lock_unqualified")
        return {
            "workspace_id": str(onelake.workspace_id or ""),
            "item_id": str(onelake.lakehouse_id or ""),
            "sink_root_digest": source_root_digest(onelake.local_root),
            "target_id": self._target,
        }

    def preflight(self, candidate: OntologyGenerationCandidate) -> None:
        """Verify the source before claiming or changing its dispatch."""
        self._verify_source(candidate.source_binding, candidate.source_generation)

    def _verify_source(self, binding: object, logical_source: str) -> dict[str, str]:
        verified = verify_bound_source(
            binding,
            connection_id=self._connection_id,
            logical_source_generation=logical_source,
            source_root=self._source_root,
            now=self._clock(),
        )
        self._verified_binding = _digest(verified)
        return verified

    def _acquire(self) -> None:
        super()._acquire()
        if self._sync_context is None:
            context = self._service.onelake.sync_lock()
            try:
                context.__enter__()
            except BaseException:
                self.lease.release()
                raise
            self._sync_context = context

    def release(self) -> None:
        try:
            super().release()
        finally:
            context, self._sync_context = self._sync_context, None
            if context is not None:
                context.__exit__(None, None, None)

    def __call__(self, candidate: OntologyGenerationCandidate) -> Mapping[str, Any]:
        self._verified_binding = None
        return super().__call__(candidate)

    def verify_before_cas(
        self, candidate: OntologyGenerationCandidate
    ) -> dict[str, Any]:
        self._verified_binding = None
        return super().verify_before_cas(candidate)


class LocalDeterministicMaterializer(_LocalSourceBoundMaterializer):
    """Materialize one connection's deterministic candidate on an isolated local sink.

    The inherited journal, pinned receipts, and physical recovery are reused,
    but Phase 14 maintenance authority is neither supplied nor bypassed.
    """

    def __init__(
        self,
        *,
        storage: Any,
        documents: OneLakeDocumentStore,
        service: Any,
        target_id: str,
        connection_id: str,
        source_root: str | Path,
        clock: Callable[[], datetime],
        fault: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(
            storage=storage,
            documents=documents,
            service=service,
            authorizer=None,
            target_id=target_id,
            connection_id=connection_id,
            source_root=source_root,
            clock=clock,
            fault=fault,
        )

    def _authorization(
        self, generation_id: str, staged: Mapping[str, Any], *, mode: str
    ) -> dict[str, str]:
        manifest = staged["manifest"]
        if self._current_physical_target() != self._physical_target:
            raise PublicationSafetyError("local_validation_target_changed")
        binding = validate_source_binding(
            staged["lineage"].get("source_binding"),
            connection_id=self._connection_id,
            logical_source_generation=str(manifest["source_generation"]),
        )
        if any(
            is_model_derived_relationship(row) for row in staged["relationships"]
        ):
            raise PublicationSafetyError("model_derived_relationship")
        if source_root_digest(self._source_root) != binding["source_root_digest"]:
            raise PublicationSafetyError("ingestion_source_root_conflict")
        digest = _digest(binding)
        if mode == "admit" and self._verified_binding != digest:
            self._verify_source(binding, str(manifest["source_generation"]))
        authorization = {
            "authorization_digest": _digest(
                {
                    "contract": "local-deterministic-publication/v1",
                    "target": self._physical_target,
                    "generation_id": generation_id,
                    "content_hash": manifest["content_hash"],
                    "source_binding": binding,
                }
            ),
            "attestation_digest": _digest(
                {"contract": "verified-ingestion/v1", "source_binding": binding}
            ),
            "release_id": "local-deterministic-publication/v1",
        }
        if mode == "restore":
            retained = self.receipts.latest(generation_id)
            if (
                retained is None
                or retained.get("target") != self._target
                or retained.get("content_hash") != manifest["content_hash"]
                or retained.get("authorization_digest")
                != authorization["authorization_digest"]
                or retained.get("attestation_digest")
                != authorization["attestation_digest"]
            ):
                raise PublicationSafetyError("restore_content_authority_missing")
            self._restore_expected = {
                "generation_id": generation_id,
                "content_hash": str(manifest["content_hash"]),
                "authorization_digest": authorization["authorization_digest"],
            }
        elif mode != "admit":
            raise PublicationSafetyError("local_publication_mode_invalid")
        return authorization

    def _reauthorize_restore(self) -> None:
        expected = self._restore_expected
        if expected is None:
            raise PublicationSafetyError("restore_content_authority_missing")
        staged = self._staged(expected["generation_id"])
        authorization = self._authorization(
            expected["generation_id"], staged, mode="restore"
        )
        if (
            staged["manifest"]["content_hash"] != expected["content_hash"]
            or authorization["authorization_digest"] != expected["authorization_digest"]
        ):
            raise PublicationSafetyError("restore_content_authority_changed")

    def _verify_restore_target(self, generation_id: str, *, check_heads: bool) -> None:
        staged = self._staged(generation_id)
        authorization = self._authorization(generation_id, staged, mode="restore")
        receipt = self.receipts.latest(generation_id)
        if receipt is None:
            raise PublicationSafetyError("restore_content_authority_missing")
        self._verify_receipt_projection(receipt, staged, authorization)
        self.reader.verify(receipt)
        if check_heads:
            for table, product in receipt["products"].items():
                layer, logical = table.split("_", 1)
                uri = self._service.onelake.table_uri(layer, logical)
                if self._service.delta.version(uri) != product["version"]:
                    raise PublicationSafetyError(f"product_head_moved:{table}")
            if _digest(self._catalog_read()) != receipt["catalog_hash"]:
                raise PublicationSafetyError("product_catalog_mismatch")

    def reconcile(self) -> dict[str, Any]:
        """Recover interrupted writes before allowing another local publication."""
        outcome = super().reconcile()
        pointer = self._storage.read_pointer().pointer
        active = pointer.active_generation if pointer else None
        predecessor = self._context().predecessor
        if active is not None:
            self._verify_restore_target(
                active, check_heads=outcome.get("state") != "materialized"
            )
        elif outcome.get("state") != "materialized":
            table_root = Path(
                self._service.onelake.table_uri("ontology", "entities")
            ).parent
            if (
                table_root.is_dir()
                and any(path.name.startswith("ontology_") for path in table_root.iterdir())
            ) or self._catalog_read():
                raise PublicationSafetyError("local_target_has_unowned_ontology_products")
        if predecessor is not None and predecessor != active:
            self._verify_restore_target(predecessor, check_heads=False)
        return outcome


class LocalMaintenanceMaterializer(_LocalSourceBoundMaterializer):
    """Materialize source-bound maintenance candidates on an isolated local sink."""

    def __init__(
        self,
        *,
        storage: Any,
        documents: OneLakeDocumentStore,
        service: Any,
        authorizer: Any,
        target_id: str,
        connection_id: str,
        source_root: str | Path,
        clock: Callable[[], datetime],
        expected_target: Mapping[str, str],
        definition_fingerprint: Callable[[], str],
        fault: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(
            storage=storage,
            documents=documents,
            service=service,
            authorizer=authorizer,
            target_id=target_id,
            connection_id=connection_id,
            source_root=source_root,
            clock=clock,
            expected_target=expected_target,
            definition_fingerprint=definition_fingerprint,
            fault=fault,
        )
        if (
            self._physical_target["workspace_id"] != expected_target.get("workspace_id")
            or self._physical_target["item_id"] != expected_target.get("item_id")
        ):
            raise PublicationSafetyError("physical_target_mismatch")

    def preflight(self, candidate: OntologyGenerationCandidate) -> None:
        """Verify bound sources while retaining the legacy unbound path."""
        if candidate.source_binding is not None:
            super().preflight(candidate)

    def _verify_source(self, binding: object, logical_source: str) -> dict[str, str]:
        verified = validate_source_binding(
            binding,
            connection_id=self._connection_id,
            logical_source_generation=logical_source,
        )
        target = self._expected_target
        if target is None:
            raise PublicationSafetyError("maintenance_target_binding_unqualified")
        if any(
            verified[key].casefold() != str(target.get(key) or "").strip().casefold()
            for key in ("tenant_id", "subscription_id", "connection_id")
        ):
            self._verified_binding = None
            raise PublicationSafetyError("ingestion_source_target_conflict")
        return super()._verify_source(verified, logical_source)

    def _authorization(
        self, generation_id: str, staged: Mapping[str, Any], *, mode: str
    ) -> dict[str, str]:
        if self._current_physical_target() != self._physical_target:
            raise PublicationSafetyError("local_validation_target_changed")
        if mode not in {"admit", "restore"}:
            raise PublicationSafetyError("local_publication_mode_invalid")
        # Legacy unbound dispatches retain the existing maintenance authorization.
        if mode == "admit" and staged["lineage"].get("source_binding") is not None:
            binding = validate_source_binding(
                staged["lineage"].get("source_binding"),
                connection_id=self._connection_id,
                logical_source_generation=str(staged["manifest"]["source_generation"]),
            )
            if source_root_digest(self._source_root) != binding["source_root_digest"]:
                raise PublicationSafetyError("ingestion_source_root_conflict")
            if self._verified_binding != _digest(binding):
                self._verify_source(binding, str(staged["manifest"]["source_generation"]))
        return super()._authorization(generation_id, staged, mode=mode)
