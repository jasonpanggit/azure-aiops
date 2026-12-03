"""Contracts for restart-safe, proposal-only ontology discovery.

The coordinator intentionally depends on a single ``RunProcessor`` protocol.
The narrower protocols below describe future evidence, curator, policy,
validation, publication-status, and evaluation seams without granting the
coordinator a Fabric stage or active-pointer mutation primitive.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_CHANGED_ENTITIES = 50
MAX_CANDIDATE_PAIRS = 200
MAX_EVIDENCE_RECORDS = 40
COORDINATOR_STATE_SCHEMA_VERSION = "1.4.0"
COORDINATOR_FIXTURE_FENCE_SCHEMA_VERSION = "2.0.0"
COORDINATOR_STATE_SCHEMA_VERSIONS = frozenset(
    {
        "1.0.0", "1.1.0", "1.2.0", "1.3.0", COORDINATOR_STATE_SCHEMA_VERSION,
        COORDINATOR_FIXTURE_FENCE_SCHEMA_VERSION,
    }
)
_COORDINATOR_STATE_FIELDS = frozenset(
    {
        "schema_version", "revision", "next_fencing_token", "runs",
        "pending_relationships", "evidence_batches", "proposals",
        "proposal_reviews", "admission_releases", "eligible_epochs",
        "reconciliation_controls", "reconciliation_baselines",
        "reconciliation_results", "reconciliation_audits",
        "fixture_retirements", "updated_at",
    }
)
_COORDINATOR_COLLECTIONS = {
    "runs": "Ontology discovery runs",
    "pending_relationships": "Pending relationships",
    "evidence_batches": "Evidence batches",
    "proposals": "Ontology proposals",
    "proposal_reviews": "Proposal reviews",
    "admission_releases": "Admission releases",
    "eligible_epochs": "Eligible-set epochs",
    "reconciliation_controls": "Reconciliation controls",
    "reconciliation_baselines": "Reconciliation baselines",
    "reconciliation_results": "Reconciliation results",
    "reconciliation_audits": "Reconciliation audits",
    "fixture_retirements": "Fixture retirements",
}
ELIGIBLE_EPOCH_STATUSES = frozenset({"active", "drained"})
ELIGIBLE_TERMINAL_OUTCOMES = frozenset(
    {"succeeded", "duplicate", "exhausted_failure", "excluded"}
)
ELIGIBLE_OUTCOMES = ELIGIBLE_TERMINAL_OUTCOMES | {"pending"}
_ELIGIBLE_EPOCH_FIELDS = frozenset(
    {
        "epoch_id", "epoch_discriminator", "registry_revision", "registry_hash",
        "member_order", "members", "cursor", "status", "revision",
        "created_at", "updated_at", "selection_history",
    }
)
_ELIGIBLE_MEMBER_FIELDS = frozenset(
    {
        "connection_id", "outcome", "reason_code", "attempt_count",
        "next_attempt_at", "updated_at", "selection_cursor_before",
        "selection_cursor_after",
    }
)
FIXTURE_SOURCE_MIRROR_MODE = "generated-prefix-source-mirror-v2"
FIXTURE_ROLES = ("head-change", "retry-rotation", "later-restart")
FIXTURE_TERMINAL_STATUSES = frozenset({"cleaned", "recovered", "swept"})
FIXTURE_CONTROL_STATUSES = FIXTURE_TERMINAL_STATUSES | {
    "preparing", "aborting", "prepared", "cleaning",
}
_FIXTURE_CONTROL_FIELDS = frozenset({"revision", "last_fence", "drills"})
_FIXTURE_DRILL_FIELDS = frozenset(
    {
        "drill_id", "drill_hash", "owner_hash", "fence", "status",
        "connection_ids", "connection_set_hash", "source_connection_hash",
        "source_mirror_mode", "epoch_id", "prepared_at", "expires_at",
        "template_hash", "receipts", "prepare_intent", "cleanup_intent",
    }
)
_FIXTURE_PREPARE_INTENT_FIELDS = frozenset(
    {"registry_revision", "connection_hashes", "epoch_hash"}
)
_FIXTURE_CLEANUP_INTENT_FIELDS = frozenset(
    {
        "drill_hash", "owner_hash", "fence", "connection_set_hash",
        "source_connection_hash", "source_mirror_mode", "epoch_id",
        "template_hash", "connection_hashes", "epoch_hash",
    }
)
_FIXTURE_RECEIPT_FIELDS = frozenset(
    {"event", "at", "previous_expires_at", "expires_at"}
)
_FIXTURE_RECEIPT_EVENTS = frozenset(
    {"prepared", "renewed", "cleaned", "recovered", "swept"}
)


def validate_coordinator_state_header(payload: Mapping[str, Any]) -> None:
    """Reject coordinator schemas or root counters this version cannot preserve."""
    if not isinstance(payload, Mapping):
        raise TypeError("Ontology discovery run state must be an object")
    if "schema_version" in payload:
        version = payload["schema_version"]
        if not isinstance(version, str) or version not in COORDINATOR_STATE_SCHEMA_VERSIONS:
            raise ValueError("Ontology discovery run state has an unsupported schema version")
    else:
        version = None
    if version == COORDINATOR_FIXTURE_FENCE_SCHEMA_VERSION:
        if (
            not isinstance(payload.get("fixture_retirements"), list)
            or not payload["fixture_retirements"]
        ):
            raise ValueError("Ontology discovery run state has an unsupported schema version shape")
    elif "fixture_retirements" in payload:
        raise ValueError("Ontology discovery run state contains unsupported fields")
    if payload.keys() - _COORDINATOR_STATE_FIELDS:
        raise ValueError("Ontology discovery run state contains unsupported fields")
    for counter_name in ("revision", "next_fencing_token"):
        value = payload.get(counter_name, 0)
        if type(value) is not int or value < 0:
            raise ValueError(
                f"Ontology discovery run state {counter_name} must be a non-negative integer"
            )


def coordinator_state_collections(
    payload: Mapping[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """Reject malformed collections rather than silently dropping their records."""
    collections: dict[str, list[dict[str, Any]]] = {}
    for name, description in _COORDINATOR_COLLECTIONS.items():
        rows = payload.get(name, [])
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) for row in rows
        ):
            raise TypeError(f"{description} must be a list of objects")
        if name == "fixture_retirements":
            validate_fixture_retirements(rows)
        collections[name] = rows
    return collections


def normalize_eligible_epoch(
    row: Mapping[str, Any], *, require_known_state: bool = True
) -> dict[str, Any]:
    """Validate exact epoch membership without concealing nonterminal states."""
    if not isinstance(row, Mapping) or row.keys() - _ELIGIBLE_EPOCH_FIELDS:
        raise ValueError("Eligible-set epoch contains unsupported fields")
    record = copy.deepcopy(dict(row))
    record.setdefault("epoch_id", "")
    record.setdefault("epoch_discriminator", "")
    record.setdefault("registry_revision", 0)
    record.setdefault("registry_hash", "")
    record.setdefault("selection_history", [])
    if not isinstance(record["selection_history"], list):
        raise TypeError("Eligible-set selection history must be an array")
    order = record.get("member_order", [])
    if not isinstance(order, list) or any(
        not isinstance(value, str) or not value or value != value.strip()
        for value in order
    ):
        raise ValueError("Eligible-set member order must contain nonempty IDs")
    normalized_order = [value.casefold() for value in order]
    if len(set(normalized_order)) != len(normalized_order):
        raise ValueError("Eligible-set member order contains duplicate IDs")
    members = record.get("members", {})
    if not isinstance(members, Mapping):
        raise TypeError("Eligible-set epoch members must be an object")
    normalized: dict[str, dict[str, Any]] = {}
    for raw_id, value in members.items():
        if not isinstance(raw_id, str) or not raw_id or raw_id != raw_id.strip():
            raise ValueError("Eligible-set member ID is invalid")
        connection_id = raw_id.casefold()
        if connection_id in normalized:
            raise ValueError("Eligible-set epoch member IDs are ambiguous")
        if not isinstance(value, Mapping) or value.keys() - _ELIGIBLE_MEMBER_FIELDS:
            raise ValueError("Eligible-set epoch member contains unsupported fields")
        member = copy.deepcopy(dict(value))
        member_id = member.get("connection_id", connection_id)
        if (
            not isinstance(member_id, str)
            or not member_id
            or member_id != member_id.strip()
            or member_id.casefold() != connection_id
        ):
            raise ValueError("Eligible-set epoch member identity changed")
        member["connection_id"] = connection_id
        member.setdefault("outcome", "pending")
        member.setdefault("reason_code", "")
        member.setdefault("attempt_count", 0)
        member.setdefault("next_attempt_at", record.get("created_at") or "")
        member.setdefault("updated_at", record.get("updated_at") or "")
        if (
            not isinstance(member["outcome"], str)
            or not member["outcome"]
            or member["outcome"] != member["outcome"].strip()
        ):
            raise ValueError("Eligible-set epoch member outcome is invalid")
        if type(member["attempt_count"]) is not int or member["attempt_count"] < 0:
            raise ValueError("Eligible-set epoch member attempt count is invalid")
        normalized[connection_id] = member
    if set(normalized_order) != set(normalized):
        raise ValueError("Eligible-set epoch membership does not match member order")
    record["member_order"] = normalized_order
    record["members"] = {connection_id: normalized[connection_id] for connection_id in normalized_order}
    record.setdefault("cursor", 0)
    record.setdefault("status", "active")
    record.setdefault("revision", 0)
    record.setdefault("created_at", "")
    record.setdefault("updated_at", "")
    for counter_name in ("cursor", "revision", "registry_revision"):
        if type(record[counter_name]) is not int or record[counter_name] < 0:
            raise ValueError(
                f"Eligible-set epoch {counter_name} must be a non-negative integer"
            )
    if record["cursor"] >= max(len(normalized_order), 1):
        raise ValueError("Eligible-set epoch cursor is outside member order")
    status = record["status"]
    if not isinstance(status, str) or not status or status != status.strip():
        raise ValueError("Eligible-set epoch status is invalid")
    if require_known_state and (
        status not in ELIGIBLE_EPOCH_STATUSES
        or any(member["outcome"] not in ELIGIBLE_OUTCOMES for member in normalized.values())
        or (
            status == "drained"
            and any(member["outcome"] not in ELIGIBLE_TERMINAL_OUTCOMES for member in normalized.values())
        )
    ):
        raise ValueError("Eligible-set epoch contains an unsupported or nonterminal state")
    return record


def fixture_control_records(control: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Validate the known fixture-control shape without hiding unknown statuses."""
    if not isinstance(control, Mapping):
        raise TypeError("fixture control must be an object")
    if control.keys() - _FIXTURE_CONTROL_FIELDS:
        raise ValueError("fixture control contains unsupported fields")
    for counter_name in ("revision", "last_fence"):
        value = control.get(counter_name, 0)
        if type(value) is not int or value < 0:
            raise ValueError(f"fixture control {counter_name} must be a non-negative integer")
    if control and "drills" not in control:
        raise ValueError("fixture control drills must be a list")
    drills = control.get("drills", [])
    if not isinstance(drills, list):
        raise TypeError("fixture control drills must be a list")
    for drill in drills:
        if not isinstance(drill, Mapping) or drill.keys() - _FIXTURE_DRILL_FIELDS:
            raise ValueError("fixture control contains an unsupported drill")
        status = drill.get("status")
        if not isinstance(status, str) or not status or status != status.strip():
            raise ValueError("fixture control drill status is invalid")
        if "fence" in drill:
            fence = drill["fence"]
            if type(fence) is not int or fence < 0:
                raise ValueError("fixture control drill fence is invalid")
        if "cleanup_intent" in drill:
            intent = drill["cleanup_intent"]
            if (
                not isinstance(intent, Mapping)
                or intent.keys() - _FIXTURE_CLEANUP_INTENT_FIELDS
            ):
                raise ValueError("fixture control cleanup intent is unsupported")
        if "prepare_intent" in drill:
            intent = drill["prepare_intent"]
            if (
                not isinstance(intent, Mapping)
                or set(intent) != _FIXTURE_PREPARE_INTENT_FIELDS
            ):
                raise ValueError("fixture control prepare intent is unsupported")
        if "receipts" in drill:
            receipts = drill["receipts"]
            if not isinstance(receipts, list) or any(
                not isinstance(receipt, Mapping)
                or receipt.keys() - _FIXTURE_RECEIPT_FIELDS
                or not isinstance(receipt.get("event"), str)
                or receipt.get("event") not in _FIXTURE_RECEIPT_EVENTS
                for receipt in receipts
            ):
                raise ValueError("fixture control receipts are unsupported")
        if status in {"preparing", "aborting"} and (
            "prepare_intent" not in drill
            or drill.get("receipts") != []
            or not {
                "drill_id", "drill_hash", "owner_hash", "fence", "connection_ids",
                "connection_set_hash", "source_connection_hash", "source_mirror_mode",
                "epoch_id", "prepared_at", "expires_at", "template_hash",
            }.issubset(drill)
        ):
            raise ValueError("fixture control preparation is incomplete")
    return list(drills)


def is_canonical_fixture_identity(drill_id: object, connection_ids: object) -> bool:
    """Verify that fixture IDs are derived from the drill and its fixed roles."""
    if (
        not isinstance(drill_id, str)
        or len(drill_id) != 32
        or any(character not in "0123456789abcdef" for character in drill_id)
    ):
        return False
    return connection_ids == [
        f"ontology-fixture-{drill_id[:12]}-{role}" for role in FIXTURE_ROLES
    ]


def validate_fixture_retirements(rows: list[dict[str, Any]]) -> None:
    """Reject malformed or overlapping permanent fixture retirement fences."""
    expected_fields = {
        "drill_id", "drill_hash", "owner_hash", "fence", "connection_ids",
        "connection_hashes", "epoch_id", "epoch_hash", "retired_at",
    }
    drill_ids: set[str] = set()
    connection_ids: set[str] = set()

    def digest(value: object) -> bool:
        return (
            isinstance(value, str)
            and len(value) == 64
            and all(character in "0123456789abcdef" for character in value)
        )

    for row in rows:
        if not isinstance(row, dict) or set(row) != expected_fields:
            raise ValueError("fixture retirement contains unsupported fields")
        drill_id = row["drill_id"]
        ids = row["connection_ids"]
        hashes = row["connection_hashes"]
        if (
            not is_canonical_fixture_identity(drill_id, ids)
            or row["drill_hash"] != hashlib.sha256(drill_id.encode()).hexdigest()
            or not digest(row["owner_hash"])
            or type(row["fence"]) is not int
            or row["fence"] < 1
            or not isinstance(hashes, list)
            or len(hashes) != len(FIXTURE_ROLES)
            or not all(digest(value) for value in hashes)
            or not isinstance(row["epoch_id"], str)
            or not row["epoch_id"]
            or row["epoch_id"] != row["epoch_id"].strip()
            or not digest(row["epoch_hash"])
            or not isinstance(row["retired_at"], str)
        ):
            raise ValueError("fixture retirement binding is invalid")
        try:
            timestamp = datetime.fromisoformat(row["retired_at"])
        except ValueError as exc:
            raise ValueError("fixture retirement timestamp is invalid") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("fixture retirement timestamp is invalid")
        if drill_id in drill_ids or connection_ids.intersection(ids):
            raise ValueError("fixture retirement identity is ambiguous")
        drill_ids.add(drill_id)
        connection_ids.update(ids)


class RelationshipProposal(BaseModel):
    """One untrusted relationship proposal returned by the prompt agent."""

    model_config = ConfigDict(extra="forbid", strict=True)

    subject_id: str = Field(min_length=1, max_length=512)
    subject_type: str = Field(min_length=1, max_length=128)
    predicate: str = Field(min_length=1, max_length=128)
    object_id: str = Field(min_length=1, max_length=512)
    object_type: str = Field(min_length=1, max_length=128)
    evidence_refs: list[str] = Field(min_length=1, max_length=20)
    observed_at: datetime
    rationale: str = Field(min_length=1, max_length=1_000)
    confidence: float = Field(ge=0.0, le=1.0)
    uncertainty: list[str] = Field(max_length=10)
    disposition: Literal["propose", "needs_review"]


class ProposalBatch(BaseModel):
    """Strict whole-document contract for proposal-only curator output."""

    model_config = ConfigDict(extra="forbid", strict=True)

    batch_id: str = Field(min_length=1, max_length=128)
    status: Literal["proposals", "insufficient_evidence"]
    proposals: list[RelationshipProposal] = Field(max_length=100)
    missing_evidence: list[str] = Field(max_length=20)

    @model_validator(mode="after")
    def status_matches_content(self) -> Self:
        if self.status == "insufficient_evidence" and self.proposals:
            raise ValueError("insufficient_evidence cannot contain proposals")
        if self.status == "proposals" and not self.proposals:
            raise ValueError("proposals status requires at least one proposal")
        return self


def proposal_content_id(
    *,
    proposal: Mapping[str, Any],
    scope: str,
    source_generation_id: str,
    schema_version: str,
    policy_version: str,
) -> str:
    """Hash every governed proposal identity input, independent of list order."""

    payload = {
        "scope": _required_text(scope, "scope").casefold(),
        "source_generation_id": _required_text(
            source_generation_id, "source_generation_id"
        ),
        "edge": {
            "subject_id": _required_text(
                proposal.get("subject_id"), "subject_id"
            ).casefold(),
            "subject_type": _required_text(
                proposal.get("subject_type"), "subject_type"
            ),
            "predicate": _required_text(proposal.get("predicate"), "predicate"),
            "object_id": _required_text(
                proposal.get("object_id"), "object_id"
            ).casefold(),
            "object_type": _required_text(
                proposal.get("object_type"), "object_type"
            ),
        },
        "evidence_refs": sorted(
            {
                _required_text(value, "evidence_ref")
                for value in proposal.get("evidence_refs", ())
            }
        ),
        "schema_version": _required_text(schema_version, "schema_version"),
        "policy_version": _required_text(policy_version, "policy_version"),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return f"ODP-{digest.upper()}"


class AdmissionEvaluationSnapshot(BaseModel):
    """Immutable evidence for exactly one directional predicate/type pair."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        str_strip_whitespace=True,
    )

    snapshot_id: str = Field(pattern=r"^AES-[A-F0-9]{64}$")
    subject_type: str = Field(min_length=1, max_length=128)
    predicate: str = Field(min_length=1, max_length=128)
    object_type: str = Field(min_length=1, max_length=128)
    shadow_started_at: datetime
    evaluated_at: datetime
    expert_adjudicated_eligible_count: int = Field(ge=0)
    critical_failures: tuple[str, ...] = ()
    escalation_recall: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    recall: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    precision_true_positives: int = Field(ge=0)
    precision_total: int = Field(gt=0)
    approvals: tuple[str, ...] = ()
    ai_spec_gates_passed: bool

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        for value in (self.shadow_started_at, self.evaluated_at):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("release snapshot timestamps must be timezone-aware")
        if self.evaluated_at < self.shadow_started_at:
            raise ValueError("evaluated_at must not precede shadow_started_at")
        if self.precision_true_positives > self.precision_total:
            raise ValueError("precision true positives cannot exceed total")
        if len(self.approvals) != len(set(self.approvals)):
            raise ValueError("release approvals must be unique")
        if len(self.critical_failures) != len(set(self.critical_failures)):
            raise ValueError("critical failures must be unique")
        if self.snapshot_id != self._derived_id(self._identity_payload()):
            raise ValueError("snapshot identity does not match its content")
        return self

    @property
    def pair(self) -> tuple[str, str, str]:
        return (self.subject_type, self.predicate, self.object_type)

    @property
    def pair_key(self) -> str:
        return "|".join(self.pair)

    def _identity_payload(self) -> dict[str, object]:
        return self._canonical_identity_payload(
            self.model_dump(mode="python", exclude={"snapshot_id"})
        )

    @staticmethod
    def _derived_id(payload: Mapping[str, object]) -> str:
        digest = hashlib.sha256(
            json.dumps(
                dict(payload),
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        return f"AES-{digest.upper()}"

    @classmethod
    def create(
        cls,
        *,
        subject_type: str,
        predicate: str,
        object_type: str,
        shadow_started_at: datetime,
        evaluated_at: datetime,
        expert_adjudicated_eligible_count: int,
        critical_failures: tuple[str, ...],
        escalation_recall: float,
        recall: float,
        precision_true_positives: int,
        precision_total: int,
        approvals: tuple[str, ...],
        ai_spec_gates_passed: bool,
    ) -> Self:
        values: dict[str, object] = {
            "subject_type": subject_type,
            "predicate": predicate,
            "object_type": object_type,
            "shadow_started_at": shadow_started_at,
            "evaluated_at": evaluated_at,
            "expert_adjudicated_eligible_count": (
                expert_adjudicated_eligible_count
            ),
            "critical_failures": tuple(sorted(critical_failures)),
            "escalation_recall": escalation_recall,
            "recall": recall,
            "precision_true_positives": precision_true_positives,
            "precision_total": precision_total,
            "approvals": tuple(sorted(approvals)),
            "ai_spec_gates_passed": ai_spec_gates_passed,
        }
        identity_payload = cls._canonical_identity_payload(values)
        return cls(
            snapshot_id=cls._derived_id(identity_payload),
            **values,
        )

    @classmethod
    def _canonical_identity_payload(
        cls, values: Mapping[str, object]
    ) -> dict[str, object]:
        return {
            key: (
                value.isoformat()
                if isinstance(value, datetime)
                else list(value)
                if isinstance(value, tuple)
                else value
            )
            for key, value in values.items()
        }


def _bounded_records(
    value: tuple[Mapping[str, Any], ...] | list[Mapping[str, Any]],
    *,
    name: str,
    limit: int,
    scope: str,
) -> tuple[dict[str, Any], ...]:
    records = tuple(copy.deepcopy(dict(item)) for item in value)
    if len(records) > limit:
        raise ValueError(f"{name} exceeds hard limit {limit}")
    for record in records:
        if str(record.get("scope") or "").strip() != scope:
            raise ValueError(f"{name} contains a record outside batch scope")
    return records


def _required_text(value: object, name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{name} must not be empty")
    return normalized


@dataclass(frozen=True)
class EvidenceBatch:
    """One scope-isolated evidence package that is safe to send to a curator."""

    batch_id: str
    scope: str
    source_generation_id: str
    observed_at: datetime
    freshness: str
    coverage: str
    changed_entities: tuple[Mapping[str, Any], ...] = ()
    candidate_pairs: tuple[Mapping[str, Any], ...] = ()
    evidence_records: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self) -> None:
        for name in ("batch_id", "scope", "source_generation_id", "freshness", "coverage"):
            if not str(getattr(self, name) or "").strip():
                raise ValueError(f"{name} must not be empty")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        scope = self.scope.strip()
        object.__setattr__(self, "scope", scope)
        object.__setattr__(
            self,
            "changed_entities",
            _bounded_records(
                self.changed_entities,
                name="changed_entities",
                limit=MAX_CHANGED_ENTITIES,
                scope=scope,
            ),
        )
        object.__setattr__(
            self,
            "candidate_pairs",
            _bounded_records(
                self.candidate_pairs,
                name="candidate_pairs",
                limit=MAX_CANDIDATE_PAIRS,
                scope=scope,
            ),
        )
        object.__setattr__(
            self,
            "evidence_records",
            _bounded_records(
                self.evidence_records,
                name="evidence_records",
                limit=MAX_EVIDENCE_RECORDS,
                scope=scope,
            ),
        )

    def all_records(self) -> tuple[Mapping[str, Any], ...]:
        """Return every complete record in deterministic category order."""
        return self.changed_entities + self.candidate_pairs + self.evidence_records

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe durable checkpoint representation."""
        return {
            "batch_id": self.batch_id,
            "scope": self.scope,
            "source_generation_id": self.source_generation_id,
            "observed_at": self.observed_at.astimezone(UTC).isoformat(),
            "freshness": self.freshness,
            "coverage": self.coverage,
            "changed_entities": copy.deepcopy(list(self.changed_entities)),
            "candidate_pairs": copy.deepcopy(list(self.candidate_pairs)),
            "evidence_records": copy.deepcopy(list(self.evidence_records)),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> EvidenceBatch:
        """Rehydrate a batch previously emitted by :meth:`to_dict`."""
        observed_at = datetime.fromisoformat(str(value.get("observed_at") or ""))
        return cls(
            batch_id=str(value.get("batch_id") or ""),
            scope=str(value.get("scope") or ""),
            source_generation_id=str(value.get("source_generation_id") or ""),
            observed_at=observed_at,
            freshness=str(value.get("freshness") or ""),
            coverage=str(value.get("coverage") or ""),
            changed_entities=tuple(value.get("changed_entities") or ()),
            candidate_pairs=tuple(value.get("candidate_pairs") or ()),
            evidence_records=tuple(value.get("evidence_records") or ()),
        )


@dataclass(frozen=True)
class CheckpointResult:
    """One durable result returned by a bounded processor invocation."""

    checkpoint: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    complete: bool = False

    def __post_init__(self) -> None:
        if not self.checkpoint.strip():
            raise ValueError("checkpoint must not be empty")


class RunProcessingFailure(RuntimeError):
    """A bounded, safe failure with a durable checkpoint classification."""

    def __init__(
        self,
        *,
        failure_class: str,
        checkpoint: str,
        payload: Mapping[str, Any] | None = None,
        message: str = "",
    ) -> None:
        normalized_failure = str(failure_class or "").strip()
        normalized_checkpoint = str(checkpoint or "").strip()
        if not normalized_failure or not normalized_checkpoint:
            raise ValueError("failure_class and checkpoint must not be empty")
        super().__init__(message or normalized_failure)
        self.failure_class = normalized_failure
        self.checkpoint = normalized_checkpoint
        self.payload = copy.deepcopy(dict(payload or {}))


class RunProcessor(Protocol):
    """Advance one claimed run without owning scheduling or persistence."""

    async def advance(self, run: Mapping[str, Any]) -> CheckpointResult: ...


class EvidenceProvider(Protocol):
    """Return bounded, server-scoped evidence for a durable run."""

    async def collect(self, run: Mapping[str, Any]) -> Mapping[str, Any]: ...


class Curator(Protocol):
    """Produce advisory proposals only; no publication operation is exposed."""

    async def propose(
        self, run: Mapping[str, Any], evidence: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...


class PolicyEvaluator(Protocol):
    """Evaluate proposals under server-owned policy."""

    async def evaluate(
        self, run: Mapping[str, Any], proposals: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...


class CandidateValidator(Protocol):
    """Validate a candidate snapshot without making it visible."""

    async def validate(
        self, run: Mapping[str, Any], candidate: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...


class Publisher(Protocol):
    """Read the separately-authorized publisher's durable status only."""

    async def publication_status(self, run_id: str) -> Mapping[str, Any]: ...


class EvaluationSnapshotProvider(Protocol):
    """Capture an immutable evaluation reference for a run."""

    async def snapshot(self, run: Mapping[str, Any]) -> Mapping[str, Any]: ...


__all__ = [
    "MAX_CANDIDATE_PAIRS",
    "MAX_CHANGED_ENTITIES",
    "MAX_EVIDENCE_RECORDS",
    "AdmissionEvaluationSnapshot",
    "CandidateValidator",
    "CheckpointResult",
    "Curator",
    "EvaluationSnapshotProvider",
    "EvidenceBatch",
    "EvidenceProvider",
    "PolicyEvaluator",
    "ProposalBatch",
    "Publisher",
    "RelationshipProposal",
    "RunProcessingFailure",
    "RunProcessor",
    "proposal_content_id",
]
