"""RED contract for the strict native result envelope and its admission.

Interfaces under test (``operations.native_result``) are delivered by Plans
05-06.  Until then every test fails with a "production interface missing"
message from the ``native_result`` fixture; collection itself must succeed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

NOW = datetime(2026, 9, 24, 8, 5, tzinfo=UTC)


def _admit(native_result: Any, fakes: Any, raw: Any, **overrides: Any) -> Any:
    kwargs: dict[str, Any] = {
        "expected_source": fakes.NATIVE_SOURCE,
        "operation": "topology",
        "scope": object(),
        "scope_fingerprint": fakes.SCOPE_FINGERPRINT,
        "inventory": fakes.FakeInventory(),
        "now": NOW,
        "max_age_seconds": 3600,
    }
    kwargs.update(overrides)
    return native_result.admit_native_result(raw, **kwargs)


def test_native_envelope_is_strict_and_never_identity_authority(native_result, fakes) -> None:
    result = native_result.NativeResult.model_validate(fakes.native_topology_payload())

    assert result.source == "fabric-iq"
    assert result.query_surface == fakes.NATIVE_SURFACE
    assert result.identity_authority is False
    assert result.scope_checked is True
    assert [fact.predicate for fact in result.facts] == ["peeredWith"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"identity_authority": True},
        {"scope_checked": False},
        {"access_token": "must-not-exist"},
        {"authorization": "Bearer must-not-exist"},
        {"observed_at": "2026-09-24T08:00:00"},  # naive timestamp
        {"ontology_id": ""},  # native source requires an ontology id
        {"query_surface": "in-process-onelake-projection"},  # projection relabelled native
        {"facts": [], "status": "ok"},  # ok requires evidence
    ],
)
def test_envelope_rejects_unsafe_or_mislabelled_payloads(native_result, fakes, overrides) -> None:
    with pytest.raises(ValueError):
        native_result.NativeResult.model_validate(fakes.native_topology_payload(**overrides))


def test_projection_cannot_claim_native_surface_or_source(native_result, fakes) -> None:
    accepted = native_result.NativeResult.model_validate(fakes.projection_topology_payload())
    assert accepted.source == "onelake-ontology-projection"

    relabelled = fakes.projection_topology_payload()
    relabelled["query_surface"] = fakes.NATIVE_SURFACE
    with pytest.raises(ValueError):
        native_result.NativeResult.model_validate(relabelled)


def test_every_fact_citation_must_close_locally(native_result, fakes) -> None:
    payload = fakes.native_topology_payload()
    payload["facts"][0]["citation_ids"] = ["cite-missing"]
    with pytest.raises(ValueError):
        native_result.NativeResult.model_validate(payload)


def test_envelope_bounds_are_enforced(native_result, fakes) -> None:
    payload = fakes.native_topology_payload()
    payload["facts"] = [
        {**payload["facts"][0], "fact_id": f"fact-{index}"} for index in range(101)
    ]
    with pytest.raises(ValueError):
        native_result.NativeResult.model_validate(payload)


def test_admission_accepts_one_fully_scoped_cited_fresh_result(native_result, fakes) -> None:
    inventory = fakes.FakeInventory()
    outcome = _admit(native_result, fakes, fakes.native_topology_payload(), inventory=inventory)

    assert outcome.outcome == "ok"
    assert outcome.result is not None
    assert outcome.result.source == "fabric-iq"
    # Inventory is consulted for every subject/object endpoint.
    assert {item.casefold() for item in inventory.calls} >= {
        fakes.SEED_ID.casefold(),
        fakes.PEER_ID.casefold(),
    }


def test_admission_is_atomic_for_any_out_of_scope_endpoint(native_result, fakes) -> None:
    payload = fakes.native_topology_payload()
    payload["facts"].append(
        {
            **payload["facts"][0],
            "fact_id": "fact-2",
            "object_id": fakes.OUT_OF_SCOPE_ID,
        }
    )
    outcome = _admit(native_result, fakes, payload)

    assert outcome.outcome == "denied"
    assert outcome.result is None  # nothing is retained, not even the in-scope fact


def test_admission_rejects_scope_fingerprint_mismatch(native_result, fakes) -> None:
    outcome = _admit(
        native_result, fakes, fakes.native_topology_payload(), scope_fingerprint="other-fingerprint-0123"
    )
    assert outcome.outcome == "denied"
    assert outcome.result is None


def test_admission_rejects_wrong_provenance_for_expected_source(native_result, fakes) -> None:
    outcome = _admit(native_result, fakes, fakes.projection_topology_payload())
    assert outcome.outcome == "malformed"
    assert outcome.result is None


def test_freshness_comes_from_observation_time_not_retrieval_time(native_result, fakes) -> None:
    stale = fakes.native_topology_payload(observed_at=(NOW - timedelta(days=2)).isoformat())
    stale["citations"][0]["observed_at"] = (NOW - timedelta(days=2)).isoformat()
    outcome = _admit(native_result, fakes, stale)
    assert outcome.outcome == "stale"
    assert outcome.result is None


@pytest.mark.parametrize("raw", ["free text from a model", None, [], {"unexpected": True}])
def test_malformed_provider_output_is_never_repaired(native_result, fakes, raw) -> None:
    outcome = _admit(native_result, fakes, raw)
    assert outcome.outcome == "malformed"
    assert outcome.result is None
    assert outcome.outcome in fakes.PROVIDER_OUTCOMES


def test_outcome_reason_is_a_closed_code_without_provider_text(native_result, fakes) -> None:
    secret_text = "Bearer super-secret-token raw provider body"
    outcome = _admit(native_result, fakes, {"schema_version": secret_text})

    assert outcome.outcome == "malformed"
    assert secret_text not in repr(outcome)
    assert "Bearer" not in repr(outcome)
