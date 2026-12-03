"""Verify that a publication uses the exact staged candidate."""

from dataclasses import replace

import pytest

from ontology_discovery.maintenance_materialization import (
    CandidateGenerationMaterializer,
)
from ontology_discovery.publisher import (
    OntologyGenerationCandidate,
    PublicationSafetyError,
)


def _candidate_and_stage():
    candidate = OntologyGenerationCandidate(
        generation_id="generation-1",
        source_generation="source-1",
        entities=({"resource_id": "entity-1"},),
        relationships=({"resource_id": "relationship-1"},),
        proposal_lineage=("proposal-1",),
        decision_lineage=("decision-1",),
        policy_version="policy-1",
        schema_version="schema-1",
        source_binding={"manifest_digest": "original"},
    )
    staged = {
        "entities": list(candidate.entities),
        "relationships": list(candidate.relationships),
        "manifest": {
            "source_generation": candidate.source_generation,
            "policy_version": candidate.policy_version,
            "schema_version": candidate.schema_version,
        },
        "lineage": {
            "proposal_ids": list(candidate.proposal_lineage),
            "decision_ids": list(candidate.decision_lineage),
            "source_binding": candidate.source_binding,
        },
        "validation": {"passed": True},
    }
    return candidate, staged


def test_candidate_matches_all_staged_identity():
    candidate, staged = _candidate_and_stage()
    CandidateGenerationMaterializer._verify_candidate_stage(candidate, staged)


@pytest.mark.parametrize(
    ("field", "different"),
    [
        ("source_generation", "different-source"),
        ("policy_version", "different-policy"),
        ("schema_version", "different-schema"),
        ("proposal_lineage", ("different-proposal",)),
        ("decision_lineage", ("different-decision",)),
        ("source_binding", {"manifest_digest": "different"}),
    ],
)
def test_candidate_identity_cannot_differ_from_stage(field, different):
    candidate, staged = _candidate_and_stage()
    with pytest.raises(PublicationSafetyError, match="candidate_differs_from_immutable_stage"):
        CandidateGenerationMaterializer._verify_candidate_stage(
            replace(candidate, **{field: different}), staged
        )


def test_candidate_requires_passed_staged_validation():
    candidate, staged = _candidate_and_stage()
    staged["validation"]["passed"] = False
    with pytest.raises(PublicationSafetyError, match="candidate_differs_from_immutable_stage"):
        CandidateGenerationMaterializer._verify_candidate_stage(candidate, staged)
