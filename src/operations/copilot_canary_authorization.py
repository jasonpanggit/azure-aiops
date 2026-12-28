"""Compatibility shims for the retired Operations Copilot authorization gate."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from operations.foundry_candidate_catalog import (
    CANDIDATE_BINDING_ALGORITHM,
    CANDIDATE_BINDING_DIGEST_ENV,
)
from operations.reviewed_tree import REVIEWED_TREE_EXCLUDED_PATHS, REVIEWED_TREE_ROOTS

AUTHORIZATION_MANIFEST_PATH = Path(__file__).with_name(
    "copilot_canary_authorization.v1.json"
)
DEFAULT_AUTHORIZATION_MANIFEST_PATH = Path(__file__).with_name(
    "copilot_default_authorization.v1.json"
)
BUILD_METADATA_PATH = Path("/app/build-metadata.json")
PACKAGED_REVIEWED_TREE_ROOT = Path("/app")
ENV_ROLLOUT_MODE = "AIOPS_COPILOT_ROLLOUT_MODE"
ENV_CANARY_PERCENTAGE = "AIOPS_COPILOT_CANARY_PERCENTAGE"
ENV_SOURCE_REVISION = "AIOPS_SOURCE_REVISION"
ENV_AUTHORIZATION_MANIFEST_SHA256 = "AIOPS_CANARY_AUTHORIZATION_MANIFEST_SHA256"
ENV_DEFAULT_AUTHORIZATION_MANIFEST_SHA256 = (
    "AIOPS_DEFAULT_AUTHORIZATION_MANIFEST_SHA256"
)

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_REVISION_PATTERN = r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$"
DEFAULT_PROMOTION_TRANSFORMATION_POLICY = (
    "replace-default-authorization-and-bind-lineage-v1"
)
DEFAULT_PROMOTION_EQUIVALENCE_ALGORITHM = (
    "sha256-canonical-json-default-promotion-lineage-v1"
)
DEFAULT_PROMOTION_ALLOWED_MUTATIONS = (
    "src/operations/copilot_default_authorization.v1.json",
    "build-metadata.json:default_authorization_manifest_sha256",
    "build-metadata.json:default_promotion",
)
_CANONICAL_UTC_PATTERN = re.compile(
    r"^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
    r"T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\dZ$"
)
_EXPECTED_AGENTS = {
    "change": ("aiops-change-agent", "17"),
    "executive_summary": ("aiops-executive-summary-agent", "16"),
    "finops": ("aiops-finops-agent", "1"),
    "governance": ("aiops-governance-agent", "17"),
    "identity_access": ("aiops-identity-access-agent", "1"),
    "incident": ("aiops-incident-agent", "16"),
    "inventory_data_health": ("aiops-inventory-data-health-agent", "1"),
    "network": ("aiops-network-agent", "16"),
    "patch": ("aiops-patch-agent", "17"),
    "remediation": ("aiops-remediation-agent", "17"),
    "resource_health_observability": (
        "aiops-resource-health-observability-agent",
        "1",
    ),
    "vulnerability": ("aiops-vulnerability-agent", "17"),
}
_EXPECTED_ENVIRONMENT = {
    "AIOPS_DEPLOYMENT_RESOURCE_GROUP": "aiops-dev-rg",
    "AIOPS_DEPLOYMENT_APP": "aiops-dev-api",
    "AIOPS_DEPLOYMENT_ENVIRONMENT": "dev",
    "AIOPS_DEPLOYMENT_REGION": "australiaeast",
    "AIOPS_FOUNDRY_PROJECT_RESOURCE_ID": (
        "/subscriptions/<SUBSCRIPTION_ID>/"
        "resourceGroups/aiops-dev-rg/providers/Microsoft.CognitiveServices/"
        "accounts/aiops-dev-foundry/projects/aiops-dev-ops"
    ),
    "AIOPS_FOUNDRY_PROJECT_NAME": "aiops-dev-ops",
    "AIOPS_FOUNDRY_ACCOUNT_ENDPOINT": (
        "https://aiops-dev-ai-g6ludc.services.ai.azure.com"
    ),
    "FOUNDRY_PROJECT_ENDPOINT": (
        "https://aiops-dev-ai-g6ludc.services.ai.azure.com/api/projects/aiops-dev-ops"
    ),
    "AIOPS_SPECIALIST_ACTIVATION_SOURCE": "validated_promotion",
    "AIOPS_AGENT_ORCHESTRATION_MODE": "maf",
    "AIOPS_COPILOT_ROLLBACK_MODE": "compatibility",
    "AIOPS_COPILOT_CANDIDATE_RELEASE": ("p11-noazmcp-20260920T093238Z-c562f00e33d7"),
    "AIOPS_COPILOT_CANDIDATE_CONTRACT_VERSION": ("foundry-specialist-candidates.v1"),
    "AIOPS_COPILOT_CANDIDATE_MANIFEST_SHA256": (
        "fbfc29fe93006c1a5d3bd035519bd04fd0bbd31e7086405b25b3db4f5dae3571"
    ),
    CANDIDATE_BINDING_DIGEST_ENV: (
        "c3b08c9dfdd6716476675c90457b6289f815fa8166baa29b7e92950fd217a4c4"
    ),
    "AIOPS_COPILOT_PARSER_PROOF_SHA256": (
        "929c0e067f3dd39c1a1edfe249d30c39cf9cff4102d777f8a9eab8383ec84132"
    ),
    "AIOPS_COPILOT_SERIALIZATION_PROOF_SHA256": (
        "cd92422b4d2d4c29913f32a103c6d3ae300d084de46fc00079c24063f801ea60"
    ),
    "AIOPS_COPILOT_SHADOW_REVISION": "aiops-dev-api--shadow-10af2ff5-r1",
    "AIOPS_COPILOT_SHADOW_IMAGE_DIGEST": (
        "sha256:b58399d0c41c7dbbf995dfb13fbc76380c2c90e91a21a9f37afe1c0ace406aa2"
    ),
    "AIOPS_COPILOT_SHADOW_REPORT_SHA256": (
        "8c9adc6377219adcf69401177eda11e7a718484d9137e27832502bd15f4810a2"
    ),
    "AIOPS_COPILOT_SHADOW_REPORT_INTEGRITY_SIGNATURE": (
        "9da29b506520c8724f12cdfeb04738ae255733dec395c1c3520ca4aa613886dc"
    ),
    "AIOPS_COPILOT_SHADOW_MATRIX_SHA256": (
        "1a8dbd72cdb30acd922c7ff01de45d7c2c2cca5b1c1a0f324fe53de429a2e896"
    ),
    "AIOPS_COPILOT_SHADOW_STATUS": "PASS",
}


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class Issuer(_StrictModel):
    """Reviewed identity that issued the authorization."""

    name: Literal["azure-aiops-release-review"]
    role: Literal[
        "canary-authorization-reviewer",
        "default-authorization-reviewer",
    ]


class ReviewProvenance(_StrictModel):
    """Immutable repository evidence reviewed before authorization."""

    repository: Literal["https://github.com/jasonpanggit/azure-aiops"]
    evidence_commit: str = Field(pattern=_REVISION_PATTERN)


class ReviewedTree(_StrictModel):
    """Deterministic source/build file set approved by the reviewer."""

    algorithm: Literal["sha256-path-length-content-v1"]
    include_roots: tuple[str, ...]
    exclude_paths: tuple[str, ...]
    sha256: str = Field(pattern=_SHA256_PATTERN)

    @model_validator(mode="after")
    def validate_file_set(self) -> ReviewedTree:
        if (
            self.include_roots != REVIEWED_TREE_ROOTS
            or self.exclude_paths != REVIEWED_TREE_EXCLUDED_PATHS
        ):
            raise ValueError("reviewed tree definition differs from the fixed set")
        return self


class AuthorizationScope(_StrictModel):
    """Only rollout state that the reviewed record may authorize."""

    allowed_modes: tuple[str, ...]
    minimum_percentage: int = Field(strict=True)
    maximum_percentage: int = Field(strict=True)
    default_authorized: bool = Field(strict=True)
    activation_source: str
    orchestration: str
    rollback_mode: str

    @model_validator(mode="after")
    def validate_exact_scope(self) -> AuthorizationScope:
        if self.allowed_modes != ("canary",):
            raise ValueError("allowed_modes must be exactly ['canary']")
        if (
            self.minimum_percentage != 1
            or self.maximum_percentage != 10
            or self.default_authorized is not False
            or self.activation_source != "validated_promotion"
            or self.orchestration != "maf"
            or self.rollback_mode != "compatibility"
        ):
            raise ValueError("authorization scope differs from the reviewed boundary")
        return self


class DefaultAuthorizationScope(_StrictModel):
    """Only full canonical rollout state covered by default authority."""

    allowed_modes: tuple[str, ...]
    percentage: int = Field(strict=True)
    default_authorized: bool = Field(strict=True)
    activation_source: str
    orchestration: str
    rollback_mode: str

    @model_validator(mode="after")
    def validate_exact_scope(self) -> DefaultAuthorizationScope:
        if self.allowed_modes != ("default",):
            raise ValueError("allowed_modes must be exactly ['default']")
        if (
            self.percentage != 100
            or self.default_authorized is not True
            or self.activation_source != "validated_promotion"
            or self.orchestration != "maf"
            or self.rollback_mode != "compatibility"
        ):
            raise ValueError(
                "default authorization scope differs from the reviewed boundary"
            )
        return self


TENANT_PLACEHOLDER = "<TENANT_ID>"
SUBSCRIPTION_PLACEHOLDER = "<SUBSCRIPTION_ID>"


def _deployment_identity(
    environment: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Return the configured tenant and subscription; unset or invalid fails closed."""

    values = os.environ if environment is None else environment
    identifiers: list[str] = []
    for name in ("AIOPS_DEPLOYMENT_TENANT_ID", "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID"):
        try:
            identifier = UUID(str(values.get(name) or "").strip())
        except ValueError:
            raise ValueError(f"{name} must be configured as a UUID") from None
        if not identifier.int:
            raise ValueError(f"{name} must be configured as a nonzero UUID")
        identifiers.append(str(identifier))
    return identifiers[0], identifiers[1]


def _resolve_identity(value: str, tenant: str, subscription: str) -> str:
    return value.replace(TENANT_PLACEHOLDER, tenant).replace(
        SUBSCRIPTION_PLACEHOLDER, subscription
    )


def _expected_target_and_project() -> tuple[DeploymentTarget, FoundryProject]:
    tenant, subscription = _deployment_identity()
    target = DeploymentTarget(
        tenant_id=tenant,
        subscription_id=subscription,
        resource_group=_EXPECTED_ENVIRONMENT["AIOPS_DEPLOYMENT_RESOURCE_GROUP"],
        app=_EXPECTED_ENVIRONMENT["AIOPS_DEPLOYMENT_APP"],
        environment=_EXPECTED_ENVIRONMENT["AIOPS_DEPLOYMENT_ENVIRONMENT"],
        region=_EXPECTED_ENVIRONMENT["AIOPS_DEPLOYMENT_REGION"],
    )
    project = FoundryProject(
        resource_id=_resolve_identity(
            _EXPECTED_ENVIRONMENT["AIOPS_FOUNDRY_PROJECT_RESOURCE_ID"],
            tenant,
            subscription,
        ),
        name=_EXPECTED_ENVIRONMENT["AIOPS_FOUNDRY_PROJECT_NAME"],
        endpoint=_EXPECTED_ENVIRONMENT["AIOPS_FOUNDRY_ACCOUNT_ENDPOINT"],
    )
    return target, project


def _resolved_manifest_values(
    target: DeploymentTarget, project: FoundryProject
) -> tuple[DeploymentTarget, FoundryProject]:
    tenant, subscription = _deployment_identity()
    return (
        target.model_copy(
            update={
                "tenant_id": _resolve_identity(target.tenant_id, tenant, subscription),
                "subscription_id": _resolve_identity(
                    target.subscription_id, tenant, subscription
                ),
            }
        ),
        project.model_copy(
            update={
                "resource_id": _resolve_identity(
                    project.resource_id, tenant, subscription
                )
            }
        ),
    )


class DeploymentTarget(_StrictModel):
    """Exact Azure deployment boundary covered by the authorization."""

    tenant_id: str
    subscription_id: str
    resource_group: str
    app: str
    environment: str
    region: str


class FoundryProject(_StrictModel):
    """Exact Microsoft Foundry project boundary covered by the authorization."""

    resource_id: str
    name: str
    endpoint: str


class CandidateAgent(_StrictModel):
    """One immutable specialist provider identity."""

    id: str
    agent_name: str
    provider_version: str


class Coordinator(_StrictModel):
    """Immutable shared coordinator provider identity."""

    agent_name: str
    provider_version: str


class CandidateBinding(_StrictModel):
    """Exact candidate and proof digests reviewed for activation."""

    release: str
    contract_version: str
    manifest_sha256: str = Field(pattern=_SHA256_PATTERN)
    semantic_algorithm: Literal["sha256-canonical-json-candidate-v1"]
    semantic_sha256: str = Field(pattern=_SHA256_PATTERN)
    parser_proof_sha256: str = Field(pattern=_SHA256_PATTERN)
    serialization_proof_sha256: str = Field(pattern=_SHA256_PATTERN)
    agents: tuple[CandidateAgent, ...]
    coordinator: Coordinator

    @model_validator(mode="after")
    def validate_exact_identities(self) -> CandidateBinding:
        counts = Counter(agent.id for agent in self.agents)
        duplicates = sorted(key for key, count in counts.items() if count != 1)
        if duplicates:
            raise ValueError(f"candidate agent ids must be unique: {duplicates}")
        actual = {
            agent.id: (agent.agent_name, agent.provider_version)
            for agent in self.agents
        }
        if actual != _EXPECTED_AGENTS:
            raise ValueError("candidate agents must exactly match reviewed identities")
        if self.coordinator != Coordinator(
            agent_name="operations-copilot",
            provider_version="6",
        ):
            raise ValueError("coordinator must exactly match reviewed identity")
        return self


class ShadowEvidence(_StrictModel):
    """Immutable passing shadow-run evidence required by the canary."""

    revision: str
    image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    report_sha256: str = Field(pattern=_SHA256_PATTERN)
    report_integrity_signature: str = Field(pattern=_SHA256_PATTERN)
    matrix_sha256: str = Field(pattern=_SHA256_PATTERN)
    shadow_status: str


class CleanCanaryEvidence(_StrictModel):
    """Passing, cleaned canary evidence required before default rollout."""

    status: Literal["PASS_CLEAN"]
    tested_percentage: Literal[10]
    source_revision: str = Field(pattern=_REVISION_PATTERN)
    image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    reviewed_tree_sha256: str = Field(pattern=_SHA256_PATTERN)
    cleanup_status: Literal["PASS_COMPLETE"]


class DefaultPromotionEquivalenceProof(_StrictModel):
    """Digest of every immutable input to the allowed promotion transform."""

    algorithm: Literal["sha256-canonical-json-default-promotion-lineage-v1"]
    sha256: str = Field(pattern=_SHA256_PATTERN)


class DefaultPromotionLineage(_StrictModel):
    """Exact base image and filesystem transformation for default promotion."""

    base_source_revision: str = Field(pattern=_REVISION_PATTERN)
    base_image_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    transformation_policy: Literal["replace-default-authorization-and-bind-lineage-v1"]
    allowed_mutations: tuple[str, ...]
    equivalent_reviewed_tree_sha256: str = Field(pattern=_SHA256_PATTERN)
    equivalence_proof: DefaultPromotionEquivalenceProof

    @model_validator(mode="after")
    def validate_exact_transformation(self) -> DefaultPromotionLineage:
        if self.allowed_mutations != DEFAULT_PROMOTION_ALLOWED_MUTATIONS:
            raise ValueError("default promotion mutations differ from fixed policy")
        if self.equivalence_proof.algorithm != DEFAULT_PROMOTION_EQUIVALENCE_ALGORITHM:
            raise ValueError("default promotion equivalence algorithm is unsupported")
        return self


def default_promotion_equivalence_sha256(
    lineage: DefaultPromotionLineage,
) -> str:
    """Return the canonical digest binding all permitted promotion inputs."""

    payload = lineage.model_dump(mode="json", exclude={"equivalence_proof"})
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class CanaryAuthorizationManifest(_StrictModel):
    """Strict packaged record authorizing one bounded canary window."""

    schema_version: Literal["copilot-canary-authorization.v1"]
    authorization_id: str = Field(min_length=1, max_length=128)
    status: str
    issued_at: datetime
    not_before: datetime
    expires_at: datetime
    issuer: Issuer
    review_provenance: ReviewProvenance
    reviewed_tree: ReviewedTree
    authorization_scope: AuthorizationScope
    deployment_target: DeploymentTarget
    foundry_project: FoundryProject
    candidate_binding: CandidateBinding
    shadow_evidence: ShadowEvidence

    @field_validator("issued_at", "not_before", "expires_at", mode="before")
    @classmethod
    def validate_canonical_utc_timestamp(cls, value: Any) -> str:
        if (
            not isinstance(value, str)
            or _CANONICAL_UTC_PATTERN.fullmatch(value) is None
        ):
            raise ValueError("timestamp must be canonical RFC3339 UTC")
        return value

    @model_validator(mode="after")
    def validate_reviewed_values(self) -> CanaryAuthorizationManifest:
        if self.status != "AUTHORIZED":
            raise ValueError("authorization status is inactive")
        if self.issuer.role != "canary-authorization-reviewer":
            raise ValueError("canary authorization issuer role is invalid")
        for name, value in (
            ("issued_at", self.issued_at),
            ("not_before", self.not_before),
            ("expires_at", self.expires_at),
        ):
            if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
                raise ValueError(f"{name} must be UTC")
        if not self.issued_at <= self.not_before < self.expires_at:
            raise ValueError("authorization window is invalid")
        expected_target, expected_project = _expected_target_and_project()
        target, project = _resolved_manifest_values(
            self.deployment_target, self.foundry_project
        )
        if target != expected_target:
            raise ValueError("deployment target differs from reviewed target")
        if project != expected_project:
            raise ValueError("Foundry project differs from reviewed target")
        expected_binding = {
            "release": _EXPECTED_ENVIRONMENT["AIOPS_COPILOT_CANDIDATE_RELEASE"],
            "contract_version": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_CANDIDATE_CONTRACT_VERSION"
            ],
            "manifest_sha256": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_CANDIDATE_MANIFEST_SHA256"
            ],
            "semantic_algorithm": CANDIDATE_BINDING_ALGORITHM,
            "semantic_sha256": _EXPECTED_ENVIRONMENT[CANDIDATE_BINDING_DIGEST_ENV],
            "parser_proof_sha256": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_PARSER_PROOF_SHA256"
            ],
            "serialization_proof_sha256": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_SERIALIZATION_PROOF_SHA256"
            ],
        }
        if any(
            getattr(self.candidate_binding, key) != value
            for key, value in expected_binding.items()
        ):
            raise ValueError("candidate binding differs from reviewed evidence")
        expected_shadow = {
            "revision": _EXPECTED_ENVIRONMENT["AIOPS_COPILOT_SHADOW_REVISION"],
            "image_digest": _EXPECTED_ENVIRONMENT["AIOPS_COPILOT_SHADOW_IMAGE_DIGEST"],
            "report_sha256": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_SHADOW_REPORT_SHA256"
            ],
            "report_integrity_signature": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_SHADOW_REPORT_INTEGRITY_SIGNATURE"
            ],
            "matrix_sha256": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_SHADOW_MATRIX_SHA256"
            ],
            "shadow_status": _EXPECTED_ENVIRONMENT["AIOPS_COPILOT_SHADOW_STATUS"],
        }
        actual_shadow = self.shadow_evidence.model_dump(mode="json")
        if any(
            actual_shadow.get(key) != value for key, value in expected_shadow.items()
        ):
            raise ValueError("shadow evidence differs from reviewed evidence")
        return self


class DefaultAuthorizationManifest(_StrictModel):
    """Strict packaged record authorizing one full canonical rollout."""

    schema_version: Literal["copilot-default-authorization.v1"]
    authorization_id: str = Field(min_length=1, max_length=128)
    status: Literal["AUTHORIZED", "HOLD_PENDING_CANARY_REVALIDATION"]
    issued_at: datetime
    not_before: datetime
    expires_at: datetime
    issuer: Issuer
    review_provenance: ReviewProvenance
    reviewed_tree: ReviewedTree
    authorization_scope: DefaultAuthorizationScope
    deployment_target: DeploymentTarget
    foundry_project: FoundryProject
    candidate_binding: CandidateBinding
    canary_evidence: CleanCanaryEvidence
    promotion_lineage: DefaultPromotionLineage

    @field_validator("issued_at", "not_before", "expires_at", mode="before")
    @classmethod
    def validate_canonical_utc_timestamp(cls, value: Any) -> str:
        if (
            not isinstance(value, str)
            or _CANONICAL_UTC_PATTERN.fullmatch(value) is None
        ):
            raise ValueError("timestamp must be canonical RFC3339 UTC")
        return value

    @model_validator(mode="after")
    def validate_reviewed_values(self) -> DefaultAuthorizationManifest:
        if self.issuer.role != "default-authorization-reviewer":
            raise ValueError("default authorization issuer role is invalid")
        for name, value in (
            ("issued_at", self.issued_at),
            ("not_before", self.not_before),
            ("expires_at", self.expires_at),
        ):
            if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
                raise ValueError(f"{name} must be UTC")
        if not self.issued_at <= self.not_before < self.expires_at:
            raise ValueError("authorization window is invalid")
        expected_target, expected_project = _expected_target_and_project()
        target, project = _resolved_manifest_values(
            self.deployment_target, self.foundry_project
        )
        if target != expected_target:
            raise ValueError("deployment target differs from reviewed target")
        if project != expected_project:
            raise ValueError("Foundry project differs from reviewed target")
        expected_binding = {
            "release": _EXPECTED_ENVIRONMENT["AIOPS_COPILOT_CANDIDATE_RELEASE"],
            "contract_version": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_CANDIDATE_CONTRACT_VERSION"
            ],
            "manifest_sha256": _EXPECTED_ENVIRONMENT[
                "AIOPS_COPILOT_CANDIDATE_MANIFEST_SHA256"
            ],
            "semantic_algorithm": CANDIDATE_BINDING_ALGORITHM,
            "semantic_sha256": _EXPECTED_ENVIRONMENT[CANDIDATE_BINDING_DIGEST_ENV],
        }
        if any(
            getattr(self.candidate_binding, key) != value
            for key, value in expected_binding.items()
        ):
            raise ValueError("candidate binding differs from reviewed evidence")
        if (
            self.canary_evidence.source_revision
            != self.promotion_lineage.base_source_revision
            or self.canary_evidence.image_digest
            != self.promotion_lineage.base_image_digest
            or self.canary_evidence.reviewed_tree_sha256
            != self.promotion_lineage.equivalent_reviewed_tree_sha256
            or self.reviewed_tree.sha256
            != self.promotion_lineage.equivalent_reviewed_tree_sha256
        ):
            raise ValueError(
                "default promotion lineage differs from clean canary evidence"
            )
        if (
            default_promotion_equivalence_sha256(self.promotion_lineage)
            != self.promotion_lineage.equivalence_proof.sha256
        ):
            raise ValueError("default promotion equivalence proof does not match")
        return self


class BuildMetadata(_StrictModel):
    """Immutable metadata generated inside the production image build."""

    schema_version: Literal["copilot-build-metadata.v1"]
    source_revision: str = Field(pattern=_REVISION_PATTERN)
    canary_authorization_manifest_sha256: str = Field(pattern=_SHA256_PATTERN)
    default_authorization_manifest_sha256: str = Field(pattern=_SHA256_PATTERN)
    reviewed_tree_sha256: str = Field(pattern=_SHA256_PATTERN)
    default_promotion: DefaultPromotionLineage | None = None


@dataclass(frozen=True)
class ValidatedCanaryAuthorization:
    """Immutable server-held authorization state returned after code checks."""

    authorization_id: str
    mode: Literal["canary", "default"]
    manifest_sha256: str
    source_revision: str
    reviewed_tree_sha256: str
    percentage: int
    expires_at: datetime


class CanaryAuthorizationError(ValueError):
    """Raised before provider or external execution when rollout authority fails."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Copilot rollout authorization denied: {reason}")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def canary_authorization_required(
    environment: Mapping[str, str] | None = None,
) -> bool:
    """Return whether requested rollout settings require reviewed authority.

    The code-bound authorization gate is retired. Unified deployment is the
    release-control boundary, so rollout mode no longer requires a packaged
    source-tree authorization manifest.
    """

    return False


def validate_canary_authorization(
    *,
    environment: Mapping[str, str] | None = None,
    manifest_path: Path | None = None,
    default_manifest_path: Path | None = None,
    build_metadata_path: Path | None = None,
    reviewed_tree_root: Path | None = None,
    now: datetime | None = None,
) -> ValidatedCanaryAuthorization:
    """Return rollout metadata without enforcing retired manifest authority."""

    values = environment if environment is not None else os.environ
    mode = values.get(ENV_ROLLOUT_MODE, "").strip().casefold()
    percentage_text = values.get(ENV_CANARY_PERCENTAGE, "").strip()
    if not percentage_text.isdecimal():
        raise CanaryAuthorizationError("rollout percentage is malformed")
    percentage = int(percentage_text)
    if mode == "canary" and not 1 <= percentage <= 10:
        raise CanaryAuthorizationError("canary percentage must be between 1 and 10")
    if mode == "default" and percentage != 100:
        raise CanaryAuthorizationError("default percentage must be exactly 100")
    if mode not in {"canary", "default"}:
        raise CanaryAuthorizationError(
            "only canary or default rollout metadata can be validated"
        )
    source_revision = values.get(ENV_SOURCE_REVISION, "").strip()
    if source_revision and not re.fullmatch(_REVISION_PATTERN, source_revision):
        raise CanaryAuthorizationError("build source revision is malformed")

    return ValidatedCanaryAuthorization(
        authorization_id="unified-deployment",
        mode=mode,
        manifest_sha256="",
        source_revision=source_revision,
        reviewed_tree_sha256="",
        percentage=percentage,
        expires_at=datetime.max.replace(tzinfo=UTC),
    )


def require_canary_authorization_if_requested() -> ValidatedCanaryAuthorization | None:
    """Return no runtime authorization requirement.

    Unified deployment owns drift prevention. Runtime no longer blocks canary or
    default mode on packaged authorization manifests.
    """

    return None


def canary_authorization_health() -> dict[str, Any]:
    """Return a secret-free readiness projection for the retired canary gate."""

    return {"required": False, "status": "retired", "reason": ""}


__all__ = [
    "AUTHORIZATION_MANIFEST_PATH",
    "BUILD_METADATA_PATH",
    "DEFAULT_AUTHORIZATION_MANIFEST_PATH",
    "DEFAULT_PROMOTION_ALLOWED_MUTATIONS",
    "DEFAULT_PROMOTION_EQUIVALENCE_ALGORITHM",
    "DEFAULT_PROMOTION_TRANSFORMATION_POLICY",
    "PACKAGED_REVIEWED_TREE_ROOT",
    "BuildMetadata",
    "CanaryAuthorizationError",
    "CanaryAuthorizationManifest",
    "DefaultAuthorizationManifest",
    "DefaultPromotionLineage",
    "ValidatedCanaryAuthorization",
    "canary_authorization_health",
    "canary_authorization_required",
    "default_promotion_equivalence_sha256",
    "require_canary_authorization_if_requested",
    "validate_canary_authorization",
]
