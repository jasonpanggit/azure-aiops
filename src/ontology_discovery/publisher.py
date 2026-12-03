"""Fenced, deterministic publication of immutable ontology generations."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, NoReturn

from ontology.ontology_validator import (
    OntologyPublicationValidationReport,
    OntologyValidator,
    is_model_derived_relationship,
)
from storage.datasets import (
    AuthoritativeDatasetPublisher,
    GenerationPointerConditions,
    GenerationPointerSnapshot,
)
from storage.onelake_documents import DocumentConflictError

APPROVED_PUBLICATION_CHECKPOINTS = frozenset(
    {"approve-pointer-cutover", "approve-publisher-rbac"}
)
CONSUMER_FAMILIES = ("api", "fabric", "agent", "export", "semantic")


def _authorized_model_rows(
    authorizer: Any, candidate: Any, rows: list[dict[str, Any]]
) -> bool:
    authorization = authorizer.authorize(candidate)
    if not isinstance(authorization, Mapping):
        return False
    count = authorization.get("model_rows")
    digest = authorization.get("authorization_digest")
    return (
        type(count) is int
        and count == len(rows)
        and isinstance(digest, str)
        and re.fullmatch(r"[a-f0-9]{64}", digest) is not None
    )


class PublicationSafetyError(RuntimeError):
    """Fail-closed refusal to make a candidate reader-visible."""


class PostCheckRollbackError(PublicationSafetyError):
    """Post-CAS verification failed and rollback was attempted."""

    def __init__(self, *, rollback_succeeded: bool) -> None:
        self.rollback_succeeded = rollback_succeeded
        self.failure_details: dict[str, str] = {}
        reason = (
            "post_check_failed_rolled_back"
            if rollback_succeeded
            else "critical_rollback_failed"
        )
        super().__init__(reason)


@dataclass(frozen=True)
class OntologyGenerationCandidate:
    """Complete deterministic candidate and its immutable lineage."""

    generation_id: str
    source_generation: str
    entities: tuple[dict[str, Any], ...]
    relationships: tuple[dict[str, Any], ...]
    proposal_lineage: tuple[str, ...]
    decision_lineage: tuple[str, ...]
    policy_version: str
    schema_version: str
    source_binding: Mapping[str, str] | None = None


def _preflight_source_materializer(
    materializer: Any, candidate: OntologyGenerationCandidate
) -> None:
    if not (
        getattr(materializer, "maintenance_candidate_bound", False)
        and callable(getattr(materializer, "bind", None))
        and callable(getattr(materializer, "preflight", None))
    ):
        raise PublicationSafetyError("source_bound_candidate_materializer_required")
    materializer.preflight(candidate)


class OntologyGenerationPublisher:
    """Stage, audit, promote, and roll back through one fenced pointer."""

    def __init__(
        self,
        storage: AuthoritativeDatasetPublisher,
        *,
        validator: OntologyValidator,
        approved_publisher_identity: str,
    ) -> None:
        self._storage = storage
        self._validator = validator
        self._approved_publisher_identity = str(
            approved_publisher_identity
        ).strip()
        if (
            not self._approved_publisher_identity
            or storage.publisher_identity != self._approved_publisher_identity
        ):
            raise PermissionError("publisher adapter identity is not approved")

    def publish(
        self,
        candidate: OntologyGenerationCandidate,
        *,
        publisher_identity: str,
        checkpoint_ids: Iterable[str],
        pointer_conditions: GenerationPointerConditions,
        owner_id: str,
        fence: int,
        consumer_compatibility: Mapping[str, bool],
        cancellation_check: Callable[[], bool],
        lease_guard: Callable[[], None],
        materialize_generation: Callable[
            [OntologyGenerationCandidate], Mapping[str, Any]
        ]
        | None = None,
        staged_consumer_check: Callable[
            [str], Mapping[str, bool]
        ]
        | None = None,
        post_consumer_check: Callable[
            [str], Mapping[str, bool]
        ]
        | None = None,
        step_recorder: Callable[[str, Mapping[str, Any]], None] | None = None,
        pre_cas_hook: Callable[[], None] | None = None,
        rollback_fence_allocator: Callable[[], int] | None = None,
        maintenance_authorizer: Any | None = None,
    ) -> GenerationPointerSnapshot:
        self._authorize(publisher_identity, checkpoint_ids)
        self._guard_runtime(cancellation_check, lease_guard)
        self._assert_pointer(pointer_conditions)
        authorization: dict[str, Any] = {}

        def reauthorize(stage: str) -> None:
            # Fresh release/attestation/kill/base read for every consequential
            # step; nothing is trusted from the coordinator or an earlier read.
            nonlocal authorization
            if maintenance_authorizer is None:
                return
            try:
                authorization = dict(maintenance_authorizer.authorize(candidate))
            except PublicationSafetyError:
                raise
            except Exception as exc:
                reason = getattr(exc, "reason", "maintenance_authorization_failed")
                raise PublicationSafetyError(
                    f"maintenance authorization denied at {stage}: {reason}"
                ) from exc

        has_model_rows = any(
            is_model_derived_relationship(row) for row in candidate.relationships
        )
        if has_model_rows and maintenance_authorizer is None:
            raise PublicationSafetyError(
                "model-derived relationships are forbidden in Phase 13 shadow publication"
            )
        candidate_materializer = (
            getattr(materialize_generation, "maintenance_candidate_bound", False)
            and callable(getattr(materialize_generation, "bind", None))
        )
        if candidate.source_binding is not None:
            _preflight_source_materializer(materialize_generation, candidate)
        reauthorize("pre_stage")
        validation = self._validate(
            candidate, consumer_compatibility, maintenance_authorizer
        )
        if (
            not validation.consumers_complete
            or not validation.consumers_compatible
        ):
            raise PublicationSafetyError(
                "complete consumer compatibility evidence is required"
            )
        if not validation.passed:
            raise PublicationSafetyError("complete generation validation failed")

        staged = self._stage_payload(
            candidate,
            validation=validation,
            owner_id=owner_id,
            fence=fence,
            consumer_compatibility=consumer_compatibility,
            authorization_digest=str(authorization.get("authorization_digest") or ""),
        )
        try:
            self._storage.stage_generation(
                candidate.generation_id,
                manifest=staged["manifest"],
                entities=staged["entities"],
                relationships=staged["relationships"],
                lineage=staged["lineage"],
                validation=staged["validation"],
                compatibility=staged["compatibility"],
            )
        except DocumentConflictError:
            # Crash recovery may revisit an already-complete immutable stage,
            # but only byte-for-byte identical content is admissible.
            try:
                self._verify_staged(
                    candidate.generation_id, staged, require_audit=False
                )
            except PublicationSafetyError as mismatch:
                raise PublicationSafetyError(
                    f"generation {candidate.generation_id} is immutable"
                ) from mismatch
        _record(step_recorder, "immutable_stage", {
            "generation_id": candidate.generation_id,
            "content_hash": staged["manifest"]["content_hash"],
            "owner_id": owner_id,
            "fence": fence,
        })
        self._verify_staged(candidate.generation_id, staged, require_audit=False)
        persisted_validation = self._validate_staged(
            candidate.generation_id, maintenance_authorizer
        )
        if not persisted_validation.passed:
            raise PublicationSafetyError("persisted generation validation failed")
        _record(step_recorder, "persisted_validation", {
            "generation_id": candidate.generation_id,
            "passed": True,
        })
        if maintenance_authorizer is not None and has_model_rows:
            reauthorize("post_stage")
            # Separate create-only immutable stage-authorization audit, written
            # through the publisher-authority storage API after validation and
            # before any materializer or later step.  A duplicate/conflicting
            # record denies; nothing is overwritten.
            stage_audit = {
                "event": "maintenance_stage_authorization",
                "generation_id": candidate.generation_id,
                "source_generation": candidate.source_generation,
                "content_hash": staged["manifest"]["content_hash"],
                "authorization_digest": authorization["authorization_digest"],
                "attestation_digest": str(authorization.get("attestation_digest") or ""),
                "release_id": str(authorization.get("release_id") or ""),
                "model_rows": int(authorization.get("model_rows") or 0),
                "publisher_identity": self._approved_publisher_identity,
                "owner_id": owner_id,
                "fence": fence,
            }
            try:
                try:
                    self._storage.persist_stage_authorization(
                        target_generation_id=candidate.generation_id,
                        owner_id=owner_id,
                        fence=fence,
                        audit=stage_audit,
                    )
                except DocumentConflictError:
                    # Crash recovery reuses the recorded fence; the existing
                    # immutable record must be byte-for-byte the same decision.
                    existing = self._storage.read_stage_authorization(
                        target_generation_id=candidate.generation_id,
                        owner_id=owner_id,
                        fence=fence,
                    )
                    if existing != stage_audit:
                        raise
            except Exception as exc:
                raise PublicationSafetyError(
                    "maintenance stage authorization audit could not be persisted"
                ) from exc
            _record(step_recorder, "maintenance_stage_authorization", {
                "generation_id": candidate.generation_id,
                "authorization_digest": authorization["authorization_digest"],
                "attestation_digest": str(authorization.get("attestation_digest") or ""),
                "model_rows": int(authorization.get("model_rows") or 0),
            })
        staged_checks = _consumer_results(
            staged_consumer_check(candidate.generation_id)
            if staged_consumer_check is not None
            else consumer_compatibility
        )
        _record(step_recorder, "staged_compatibility", {
            "generation_id": candidate.generation_id,
            "families": staged_checks,
        })
        if not all(staged_checks.values()):
            raise PublicationSafetyError("staged consumer compatibility failed")
        if has_model_rows and not candidate_materializer:
            # Plan 06 supplies the candidate-bound product materializer; the
            # existing service.sync callback and pointer-only rollback never
            # qualify maintenance publication.
            raise PublicationSafetyError("materializer_unqualified")
        materializer = materialize_generation if candidate_materializer else None
        if materializer is not None:
            materializer.bind(
                owner_id=owner_id,
                fence=fence,
                predecessor=pointer_conditions.active_generation,
                pointer_etag=pointer_conditions.etag,
                runtime_guard=lambda: self._guard_runtime(cancellation_check, lease_guard),
            )
        try:
            reauthorize("pre_materialization")
            materialization = (
                dict(materialize_generation(candidate))
                if materialize_generation is not None
                else {"status": "not_required"}
            )
            if (
                materialization.get("status") not in {"completed", "not_required"}
                or (
                    materializer is not None
                    and materialization.get("status") != "completed"
                )
            ):
                raise PublicationSafetyError("Fabric materialization failed")
            reauthorize("post_materialization")
            _record(step_recorder, "fabric_materialization", {
                "generation_id": candidate.generation_id,
                "status": materialization["status"],
                **(
                    {
                        "receipt_digest": str(materialization.get("receipt_digest") or ""),
                        "content_hash": str(materialization.get("content_hash") or ""),
                        "attestation_digest": str(
                            materialization.get("attestation_digest") or ""
                        ),
                    }
                    if materializer is not None
                    else {}
                ),
            })

            audit_intent = {
                "event": "ontology_generation_promotion",
                "outcome": "promotion_authorized",
                "generation_id": candidate.generation_id,
                "source_generation": candidate.source_generation,
                "publisher_identity": self._approved_publisher_identity,
                "owner_id": owner_id,
                "fence": fence,
                "checkpoint_ids": sorted(APPROVED_PUBLICATION_CHECKPOINTS),
                "content_hash": staged["manifest"]["content_hash"],
            }
            try:
                self._storage.persist_generation_audit(
                    candidate.generation_id,
                    audit_intent,
                )
            except DocumentConflictError as exc:
                if self._storage.read_generation(candidate.generation_id)["audit"] != audit_intent:
                    raise PublicationSafetyError(
                        "publication audit conflicts with persisted authorization"
                    ) from exc
            except Exception as exc:
                raise PublicationSafetyError(
                    "publication audit could not be persisted"
                ) from exc

            # Recheck every mutable safety fact after staging/audit and immediately
            # before the one consequential storage CAS.
            self._guard_runtime(cancellation_check, lease_guard)
            self._assert_pointer(pointer_conditions)
            reauthorize("pre_cas")
            second_validation = self._validate(
                candidate, consumer_compatibility, maintenance_authorizer
            )
            if not second_validation.passed:
                raise PublicationSafetyError(
                    "complete validation changed before promotion"
                )
            self._verify_staged(candidate.generation_id, staged)
            if materializer is not None:
                # Candidate, stage, authorization and observed product hashes and
                # versions must agree, under live target ownership, before the CAS.
                materializer.verify_before_cas(candidate)
                materializer.assert_owned()
            if pre_cas_hook is not None:
                pre_cas_hook()
            _record(step_recorder, "final_preconditions", {
                "generation_id": candidate.generation_id,
                "expected_etag": pointer_conditions.etag or "",
                "fence": fence,
            })
            self._guard_runtime(cancellation_check, lease_guard)
            self._assert_pointer(pointer_conditions)
            if materializer is not None:
                materializer.verify_before_cas(candidate)
                materializer.assert_owned()
            reauthorize("final_cas")
            try:
                promoted = self._storage.conditional_promote(
                    generation_id=candidate.generation_id,
                    source_generation=candidate.source_generation,
                    owner_id=owner_id,
                    fence=fence,
                    conditions=pointer_conditions,
                )
            except DocumentConflictError as exc:
                raise PublicationSafetyError(
                    "stale writer lost the active pointer CAS"
                ) from exc
            if materializer is not None:
                materializer.record_pointer_committed(promoted.etag or "")
            _record(step_recorder, "pointer_cas", {
                "generation_id": candidate.generation_id,
                "pointer_etag": promoted.etag or "",
                "fence": fence,
            })
            post_checks = _consumer_results(
                post_consumer_check(candidate.generation_id)
                if post_consumer_check is not None
                else consumer_compatibility
            )
            post_check_receipt_error = _record_post_check(
                step_recorder, candidate.generation_id, post_checks
            )
            if not all(post_checks.values()):
                self._automatic_rollback(
                    promoted=promoted,
                    predecessor=pointer_conditions.active_generation,
                    publisher_identity=publisher_identity,
                    owner_id=owner_id,
                    rollback_fence_allocator=rollback_fence_allocator,
                    post_consumer_check=post_consumer_check,
                    step_recorder=step_recorder,
                    failed_checks=post_checks,
                    cancellation_check=cancellation_check,
                    lease_guard=lease_guard,
                    materializer=materializer,
                    candidate_generation=candidate.generation_id,
                    post_check_receipt_error=post_check_receipt_error,
                )
            self._storage.persist_generation_receipt(
                candidate.generation_id,
                {
                    **audit_intent,
                    "outcome": "promoted",
                    "pointer_etag": promoted.etag,
                },
            )
            if materializer is not None:
                materializer.complete()
        except PostCheckRollbackError:
            raise
        except Exception as failure:
            if materializer is not None:
                self._recover_maintenance(
                    materializer,
                    candidate.generation_id,
                    failure,
                    post_consumer_check,
                )
            raise
        return promoted

    def _automatic_rollback(
        self,
        *,
        promoted: GenerationPointerSnapshot,
        predecessor: str | None,
        publisher_identity: str,
        owner_id: str,
        rollback_fence_allocator: Callable[[], int] | None,
        post_consumer_check: Callable[[str], Mapping[str, bool]] | None,
        step_recorder: Callable[[str, Mapping[str, Any]], None] | None,
        failed_checks: Mapping[str, bool],
        cancellation_check: Callable[[], bool],
        lease_guard: Callable[[], None],
        materializer: Any | None = None,
        candidate_generation: str = "",
        post_check_receipt_error: Exception | None = None,
    ) -> None:
        if predecessor is None or rollback_fence_allocator is None:
            quarantine_error = None
            cleanup_error = None
            if materializer is not None:
                quarantine_error, cleanup_error = _quarantine_and_release(materializer)
            _raise_critical_rollback(
                step_recorder,
                {
                    "status": "critical_rollback_failed",
                    "failed_consumer_hash": _content_hash(failed_checks),
                },
                recovery_error=quarantine_error or cleanup_error,
                quarantine_error=quarantine_error,
                cleanup_error=cleanup_error,
                post_check_receipt_error=post_check_receipt_error,
            )
        try:
            target = self._storage.read_generation(predecessor)
            rollback_fence = int(rollback_fence_allocator())
            if materializer is not None:
                # Physical products first (new fence-protected ownership); the
                # pointer is restored only afterwards and never implies it.
                materializer.recover_physical(
                    reason="post_check_failed",
                    target=predecessor,
                    expected_active=candidate_generation,
                )
            restored = self.rollback(
                target_generation_id=predecessor,
                source_generation=str(target["manifest"]["source_generation"]),
                publisher_identity=publisher_identity,
                checkpoint_ids=APPROVED_PUBLICATION_CHECKPOINTS,
                pointer_conditions=GenerationPointerConditions.from_snapshot(
                    promoted
                ),
                owner_id=owner_id,
                fence=rollback_fence,
                cancellation_check=cancellation_check,
                lease_guard=lease_guard,
                # Only a fresh authenticated restore guard can replace the
                # admission runtime guard; no successful boolean is authority.
                restore_guard=(
                    materializer.assert_restore_authorized if materializer is not None else None
                ),
            )
            if materializer is not None:
                materializer.record_restore_pointer()
            restored_checks = _consumer_results(
                post_consumer_check(predecessor)
                if post_consumer_check is not None
                else {family: True for family in CONSUMER_FAMILIES}
            )
            if materializer is not None:
                materializer.mark_recovery(
                    pointer=True, consumer=all(restored_checks.values())
                )
            if not all(restored_checks.values()):
                raise PublicationSafetyError(
                    "restored generation consumer verification failed"
                )
            _record(
                step_recorder,
                "automatic_rollback",
                {
                    "status": "post_check_failed_rolled_back",
                    "failed_generation": promoted.pointer.active_generation
                    if promoted.pointer
                    else "",
                    "restored_generation": predecessor,
                    "original_fence": promoted.pointer.fence
                    if promoted.pointer
                    else 0,
                    "rollback_fence": rollback_fence,
                    "pointer_etag": restored.etag or "",
                    "failed_consumer_hash": _content_hash(failed_checks),
                    "restored_consumer_hash": _content_hash(restored_checks),
                },
            )
        except PostCheckRollbackError:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as rollback_error:
            recovery_error = None
            quarantine_error = None
            cleanup_error = None
            if materializer is not None:
                # Attempt to converge to the pointer's authorized generation,
                # then quarantine even if recovery failed.
                try:
                    try:
                        materializer.recover_physical(reason="rollback_failed")
                    except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
                        recovery_error = exc
                finally:
                    quarantine_error, cleanup_error = _quarantine_and_release(materializer)
            _raise_critical_rollback(
                step_recorder,
                {
                    "status": "critical_rollback_failed",
                    "failed_generation": promoted.pointer.active_generation
                    if promoted.pointer
                    else "",
                    "restored_generation": predecessor,
                    "failed_consumer_hash": _content_hash(failed_checks),
                },
                recovery_error=recovery_error or quarantine_error or cleanup_error,
                rollback_error=rollback_error,
                quarantine_error=quarantine_error,
                cleanup_error=cleanup_error,
                post_check_receipt_error=post_check_receipt_error,
            )
        error = PostCheckRollbackError(rollback_succeeded=True)
        if post_check_receipt_error is not None:
            error.failure_details["post_check_receipt_error_class"] = type(
                post_check_receipt_error
            ).__name__
        if materializer is not None:
            try:
                materializer.release()
            except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
                error.failure_details.update(
                    cleanup_state="unconfirmed",
                    cleanup_error_class=type(exc).__name__,
                )
                raise error from exc
        raise error from post_check_receipt_error

    def resume_recovery(
        self, *, materializer: Any, publisher_identity: str, owner_id: str,
        rollback_fence_allocator: Callable[[], int],
        post_consumer_check: Callable[[str], Mapping[str, bool]],
    ) -> None:
        """Resume the durable restore decision, never re-admit its rejected candidate."""
        journal = materializer.journal.read() or {}
        intent = journal["recovery_intent"]
        target = str(intent["target_generation"])
        candidate = str((journal.get("operation") or {})["generation_id"])
        current = self._storage.read_pointer()
        active = current.pointer.active_generation if current.pointer else None
        if active == candidate:
            self._automatic_rollback(
                promoted=current, predecessor=target,
                publisher_identity=publisher_identity, owner_id=owner_id,
                rollback_fence_allocator=rollback_fence_allocator,
                post_consumer_check=post_consumer_check, step_recorder=None,
                failed_checks=dict.fromkeys(CONSUMER_FAMILIES, False),
                cancellation_check=lambda: False, lease_guard=materializer.assert_owned,
                materializer=materializer, candidate_generation=candidate,
            )
        with _release_after_recovery(materializer):
            materializer.recover_physical(reason="resume_restore", target=target, expected_active=target)
            if active != target:
                materializer.quarantine("restore_superseded_by_newer_winner")
                raise PostCheckRollbackError(rollback_succeeded=False)
            checks = _consumer_results(post_consumer_check(target))
            materializer.mark_recovery(pointer=True, consumer=all(checks.values()))
            raise PostCheckRollbackError(rollback_succeeded=all(checks.values()))

    def _recover_maintenance(
        self,
        materializer: Any,
        generation_id: str,
        failure: BaseException,
        post_consumer_check: Callable[[str], Mapping[str, bool]] | None,
    ) -> None:
        """Rematerialize authoritative products after any pre/post-CAS failure."""
        try:
            outcome = materializer.recover_after_failure(
                f"publish_failed:{type(failure).__name__}",
                candidate_generation=generation_id,
            )
            target = outcome.get("target_generation")
            if target is not None and post_consumer_check is not None:
                checks = _consumer_results(post_consumer_check(target))
                materializer.mark_recovery(
                    pointer=True, consumer=all(checks.values())
                )
                if not all(checks.values()):
                    raise PublicationSafetyError(
                        "restored products failed consumer verification"
                    )
        finally:
            materializer.release()

    def resume_committed(
        self,
        *,
        generation_id: str,
        source_generation: str,
        content_hash: str,
        materializer: Any,
        post_consumer_check: Callable[[str], Mapping[str, bool]],
        publisher_identity: str,
        owner_id: str,
        rollback_fence_allocator: Callable[[], int] | None,
        cancellation_check: Callable[[], bool],
        lease_guard: Callable[[], None],
        step_recorder: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> GenerationPointerSnapshot:
        """Finish a publication whose pointer CAS survived a process death."""
        promoted = self._storage.read_pointer()
        if (
            promoted.pointer is None
            or promoted.pointer.active_generation != generation_id
        ):
            raise PublicationSafetyError("generation is not the committed active generation")
        checks = _consumer_results(post_consumer_check(generation_id))
        post_check_receipt_error = _record_post_check(
            step_recorder, generation_id, checks
        )
        if not all(checks.values()):
            self._automatic_rollback(
                promoted=promoted,
                predecessor=promoted.pointer.prior_generation,
                publisher_identity=publisher_identity,
                owner_id=owner_id,
                rollback_fence_allocator=rollback_fence_allocator,
                post_consumer_check=post_consumer_check,
                step_recorder=step_recorder,
                failed_checks=checks,
                cancellation_check=cancellation_check,
                lease_guard=lease_guard,
                materializer=materializer,
                candidate_generation=generation_id,
                post_check_receipt_error=post_check_receipt_error,
            )
        try:
            self._storage.persist_generation_receipt(
                generation_id,
                {
                    "event": "ontology_generation_promotion",
                    "outcome": "promoted",
                    "generation_id": generation_id,
                    "source_generation": source_generation,
                    "publisher_identity": self._approved_publisher_identity,
                    "owner_id": owner_id,
                    "content_hash": content_hash,
                    "pointer_etag": promoted.etag,
                    "resumed": True,
                },
            )
        except DocumentConflictError:
            pass  # receipt already durable before the interruption
        materializer.complete()
        return promoted

    def rollback(
        self,
        *,
        target_generation_id: str,
        source_generation: str,
        publisher_identity: str,
        checkpoint_ids: Iterable[str],
        pointer_conditions: GenerationPointerConditions,
        owner_id: str,
        fence: int,
        cancellation_check: Callable[[], bool],
        lease_guard: Callable[[], None],
        restore_guard: Callable[[], None] | None = None,
    ) -> GenerationPointerSnapshot:
        self._authorize(publisher_identity, checkpoint_ids)
        if restore_guard is not None:
            restore_guard()
        else:
            self._guard_runtime(cancellation_check, lease_guard)
        self._assert_pointer(pointer_conditions)
        try:
            target = self._storage.read_generation(target_generation_id)
        except (FileNotFoundError, TypeError, ValueError) as exc:
            raise PublicationSafetyError(
                "rollback target is not a complete immutable generation"
            ) from exc
        manifest = target["manifest"]
        if (
            manifest.get("complete") is not True
            or manifest.get("source_generation") != source_generation
            or target["validation"].get("passed") is not True
            or target["compatibility"].get("all_consumers_compatible") is not True
            or not target.get("audit")
        ):
            raise PublicationSafetyError(
                "rollback target failed validation, audit, or compatibility checks"
            )
        audit = {
            "event": "ontology_generation_rollback",
            "outcome": "rollback_authorized",
            "target_generation_id": target_generation_id,
            "source_generation": source_generation,
            "publisher_identity": self._approved_publisher_identity,
            "owner_id": owner_id,
            "fence": fence,
            "checkpoint_ids": sorted(APPROVED_PUBLICATION_CHECKPOINTS),
        }
        try:
            self._storage.persist_rollback_audit(
                target_generation_id=target_generation_id,
                owner_id=owner_id,
                fence=fence,
                audit=audit,
            )
        except Exception as exc:
            raise PublicationSafetyError("rollback audit could not be persisted") from exc
        if restore_guard is not None:
            restore_guard()
        else:
            self._guard_runtime(cancellation_check, lease_guard)
        self._assert_pointer(pointer_conditions)
        try:
            return self._storage.conditional_promote(
                generation_id=target_generation_id,
                source_generation=source_generation,
                owner_id=owner_id,
                fence=fence,
                conditions=pointer_conditions,
            )
        except DocumentConflictError as exc:
            raise PublicationSafetyError(
                "stale writer lost the rollback pointer CAS"
            ) from exc

    def _authorize(
        self,
        publisher_identity: str,
        checkpoint_ids: Iterable[str],
    ) -> None:
        if str(publisher_identity).strip() != self._approved_publisher_identity:
            raise PublicationSafetyError("publisher identity is not approved")
        supplied = frozenset(str(value).strip() for value in checkpoint_ids)
        if not APPROVED_PUBLICATION_CHECKPOINTS.issubset(supplied):
            raise PublicationSafetyError(
                "approved pointer and publisher checkpoints are required"
            )

    @staticmethod
    def _guard_runtime(
        cancellation_check: Callable[[], bool],
        lease_guard: Callable[[], None],
    ) -> None:
        if cancellation_check():
            raise PublicationSafetyError("publication was cancelled")
        try:
            lease_guard()
        except Exception as exc:
            raise PublicationSafetyError("publisher lease was lost") from exc

    def _assert_pointer(
        self,
        conditions: GenerationPointerConditions,
    ) -> None:
        try:
            self._storage.assert_pointer_conditions(conditions)
        except DocumentConflictError as exc:
            raise PublicationSafetyError(
                "stale writer no longer matches the active pointer"
            ) from exc

    def _validate(
        self,
        candidate: OntologyGenerationCandidate,
        consumer_compatibility: Mapping[str, bool],
        maintenance_authorizer: Any | None = None,
    ) -> OntologyPublicationValidationReport:
        return self._validator.validate_publication(
            entities=candidate.entities,
            relationships=candidate.relationships,
            source_generation=candidate.source_generation,
            proposal_lineage=candidate.proposal_lineage,
            decision_lineage=candidate.decision_lineage,
            consumer_compatibility=consumer_compatibility,
            model_authorizer=(
                None
                if maintenance_authorizer is None
                else lambda rows: _authorized_model_rows(
                    maintenance_authorizer, candidate, rows
                )
            ),
        )

    @staticmethod
    def _stage_payload(
        candidate: OntologyGenerationCandidate,
        *,
        validation: OntologyPublicationValidationReport,
        owner_id: str,
        fence: int,
        consumer_compatibility: Mapping[str, bool],
        authorization_digest: str = "",
    ) -> dict[str, Any]:
        entities = [dict(row) for row in candidate.entities]
        relationships = [dict(row) for row in candidate.relationships]
        entity_hash = _content_hash(entities)
        relationship_hash = _content_hash(relationships)
        lineage = {
            "proposal_ids": list(candidate.proposal_lineage),
            "decision_ids": list(candidate.decision_lineage),
            **(
                {"source_binding": dict(candidate.source_binding)}
                if candidate.source_binding is not None
                else {}
            ),
            **(
                {"maintenance_authorization_digest": authorization_digest}
                if authorization_digest
                else {}
            ),
        }
        compatibility = {
            "families": dict(sorted(consumer_compatibility.items())),
            "all_consumers_compatible": all(consumer_compatibility.values()),
            "alias_version": "ontology-generation-alias/v1",
        }
        identity = {
            "generation_id": candidate.generation_id,
            "source_generation": candidate.source_generation,
            "entity_hash": entity_hash,
            "relationship_hash": relationship_hash,
            "lineage": lineage,
            "validation": validation.to_dict(),
            "compatibility": compatibility,
            "owner_id": owner_id,
            "fence": fence,
            "policy_version": candidate.policy_version,
            "schema_version": candidate.schema_version,
        }
        manifest = {
            **identity,
            "content_hash": _content_hash(identity),
            "complete": True,
        }
        return {
            "manifest": manifest,
            "entities": entities,
            "relationships": relationships,
            "lineage": lineage,
            "validation": validation.to_dict(),
            "compatibility": compatibility,
        }

    def _validate_staged(
        self,
        generation_id: str,
        maintenance_authorizer: Any | None = None,
    ) -> OntologyPublicationValidationReport:
        staged = self._storage.read_generation(generation_id)

        def authorize_staged(rows: list[dict[str, Any]]) -> bool:
            persisted = type(
                "_StagedCandidate",
                (),
                {
                    "relationships": tuple(staged["relationships"]),
                    "entities": tuple(staged["entities"]),
                    "proposal_lineage": tuple(staged["lineage"]["proposal_ids"]),
                    "source_generation": str(staged["manifest"]["source_generation"]),
                },
            )()
            return _authorized_model_rows(maintenance_authorizer, persisted, rows)

        return self._validator.validate_publication(
            entities=staged["entities"],
            relationships=staged["relationships"],
            source_generation=str(staged["manifest"]["source_generation"]),
            proposal_lineage=tuple(staged["lineage"]["proposal_ids"]),
            decision_lineage=tuple(staged["lineage"]["decision_ids"]),
            consumer_compatibility=staged["compatibility"]["families"],
            model_authorizer=(
                None if maintenance_authorizer is None else authorize_staged
            ),
        )

    def _verify_staged(
        self,
        generation_id: str,
        expected: Mapping[str, Any],
        *,
        require_audit: bool = True,
    ) -> None:
        try:
            staged = self._storage.read_generation(generation_id)
        except (FileNotFoundError, TypeError, ValueError) as exc:
            raise PublicationSafetyError("staged generation is partial") from exc
        for key in (
            "manifest",
            "entities",
            "relationships",
            "lineage",
            "validation",
            "compatibility",
        ):
            if staged.get(key) != expected[key]:
                raise PublicationSafetyError(
                    f"staged generation {key} changed before promotion"
                )
        if require_audit and not staged.get("audit"):
            raise PublicationSafetyError(
                "staged generation is unaudited and cannot be promoted"
            )


def _content_hash(value: object) -> str:
    body = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()
    return hashlib.sha256(body).hexdigest()


def _consumer_results(values: Mapping[str, bool]) -> dict[str, bool]:
    if set(values) != set(CONSUMER_FAMILIES):
        raise PublicationSafetyError(
            "complete API/Fabric/agent/export/semantic compatibility is required"
        )
    return {family: values[family] is True for family in CONSUMER_FAMILIES}


def _record(
    recorder: Callable[[str, Mapping[str, Any]], None] | None,
    step: str,
    receipt: Mapping[str, Any],
) -> None:
    if recorder is not None:
        recorder(step, receipt)


@contextmanager
def _release_after_recovery(materializer: Any) -> Iterator[None]:
    failure = None
    try:
        yield
    except PostCheckRollbackError as exc:
        failure = exc
        raise
    finally:
        try:
            materializer.release()
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
            if failure is None:
                raise
            failure.failure_details.update(
                cleanup_state="unconfirmed",
                cleanup_error_class=type(exc).__name__,
            )
            raise failure from exc


def _record_post_check(
    recorder: Callable[[str, Mapping[str, Any]], None] | None,
    generation_id: str,
    checks: Mapping[str, bool],
) -> Exception | None:
    try:
        _record(recorder, "post_check", {
            "generation_id": generation_id,
            "families": checks,
        })
    except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
        if all(checks.values()):
            raise
        return exc
    return None


def _quarantine_and_release(materializer: Any) -> tuple[Exception | None, Exception | None]:
    quarantine_error = None
    cleanup_error = None
    try:
        try:
            materializer.quarantine("rollback_pointer_or_consumer_uncertain")
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
            quarantine_error = exc
    finally:
        try:
            materializer.release()
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
            cleanup_error = exc
    return quarantine_error, cleanup_error


def _raise_critical_rollback(
    recorder: Callable[[str, Mapping[str, Any]], None] | None,
    receipt: Mapping[str, Any],
    *,
    recovery_error: Exception | None = None,
    rollback_error: Exception | None = None,
    quarantine_error: Exception | None = None,
    cleanup_error: Exception | None = None,
    post_check_receipt_error: Exception | None = None,
) -> NoReturn:
    error = PostCheckRollbackError(rollback_succeeded=False)
    if recovery_error is not None:
        error.failure_details.update(
            recovery_state="unconfirmed",
            recovery_error_class=type(recovery_error).__name__,
        )
    if rollback_error is not None:
        error.failure_details["rollback_error_class"] = type(rollback_error).__name__
    if quarantine_error is not None:
        error.failure_details["quarantine_error_class"] = type(quarantine_error).__name__
    if cleanup_error is not None:
        error.failure_details.update(
            cleanup_state="unconfirmed",
            cleanup_error_class=type(cleanup_error).__name__,
        )
    if post_check_receipt_error is not None:
        error.failure_details["post_check_receipt_error_class"] = type(
            post_check_receipt_error
        ).__name__
    try:
        _record(recorder, "automatic_rollback", {**receipt, **error.failure_details})
    except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
        error.failure_details["rollback_receipt_error_class"] = type(exc).__name__
        raise error from exc
    raise error from (recovery_error or rollback_error or post_check_receipt_error)


__all__ = [
    "APPROVED_PUBLICATION_CHECKPOINTS",
    "CONSUMER_FAMILIES",
    "OntologyGenerationCandidate",
    "OntologyGenerationPublisher",
    "PostCheckRollbackError",
    "PublicationSafetyError",
]
