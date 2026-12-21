"""MappingReadService parity with the previous in-memory InventoryService behaviour."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from api.scope import Scope
from intelligence.inventory.mapping_repository import (
    MappingNotFound,
    MappingRevisionConflict,
    MappingStatusConflict,
    SoftwareMappingRepository,
)
from intelligence.inventory.mapping_service import MappingReadService
from intelligence.inventory.service import InventoryService
from intelligence.inventory.software_normalization import scopes_overlap

_TIMESTAMPED = {"decided_at", "updated_at", "created_at", "timestamp"}


def _reference_visible(repository: SoftwareMappingRepository, scope: Scope) -> tuple[Any, ...]:
    """The pre-extraction InventoryService._visible_mappings, kept verbatim."""
    return tuple(
        sorted(
            (
                item
                for item in repository.read().mappings
                if scopes_overlap(scope, Scope.from_mapping(item.scope_predicate))
            ),
            key=lambda item: (item.status, item.raw_name.casefold(), item.mapping_id),
        )
    )


def _reference_collection(
    repository: SoftwareMappingRepository, scope: Scope, offset: int, limit: int
) -> dict[str, Any]:
    snapshot = repository.read()
    mappings = _reference_visible(repository, scope)
    warnings = [
        "One or more mapping suggestions failed validation."
        for item in mappings
        if item.provenance.get("validation_error")
    ]
    return {
        "data": {
            "mappings": [item.to_dict() for item in mappings[offset : offset + limit]],
            "repository_revision": snapshot.repository_revision,
            "requested_scope": scope.to_dict(),
        },
        "total": len(mappings),
        "warnings": list(dict.fromkeys(warnings)),
    }


def _reference_detail(
    repository: SoftwareMappingRepository, mapping_id: str, scope: Scope
) -> dict[str, Any] | None:
    item = next(
        (c for c in _reference_visible(repository, scope) if c.mapping_id == mapping_id),
        None,
    )
    if item is None:
        return None
    return {
        "data": {"mapping": item.to_dict(), "requested_scope": scope.to_dict()},
        "total": 1,
        "warnings": (
            ["Mapping suggestion failed validation."]
            if item.provenance.get("validation_error")
            else []
        ),
    }


def _reference_decide(repository, mapping_id, scope, **kwargs):
    """The pre-extraction route flow: visibility check, then repository.decide."""
    if _reference_detail(repository, mapping_id, scope) is None:
        raise MappingNotFound(f"Software mapping {mapping_id!r} was not found")
    return repository.decide(
        mapping_id, scope_snapshot=scope.to_dict(), **kwargs
    )


def _suggest(repository, name, scope, *, version="1.0", publisher="Acme", provenance=None):
    return repository.suggest(
        raw_name=name,
        raw_version=version,
        publisher=publisher,
        canonical_name=name.title(),
        canonical_version=version,
        confidence=0.8,
        provenance=provenance or {"model": "approved-normalizer"},
        source_timestamp="2026-08-26T00:00:00Z",
        scope_predicate=scope,
    )


def _seeded() -> SoftwareMappingRepository:
    repository = SoftwareMappingRepository()
    approved = _suggest(repository, "beta", {"subscription": ["sub-a"]})
    rejected = _suggest(repository, "gamma", {"subscription": ["sub-b"]})
    _suggest(repository, "Alpha", {"subscription": ["sub-a"]})  # suggested
    _suggest(repository, "alpha", {"subscription": ["sub-a", "sub-b"]}, publisher="Other")
    _suggest(repository, "delta", {"environment": ["prod"]})
    _suggest(repository, "epsilon", {}, provenance={"validation_error": "bad model output"})
    _suggest(repository, "zeta", {"subscription": ["sub-c"]})
    repository.decide(
        approved.mapping_id, decision="approved", expected_revision=0,
        actor="seed", scope_snapshot={"subscription": ["sub-a"]},
    )
    repository.decide(
        rejected.mapping_id, decision="rejected", expected_revision=0,
        actor="seed", scope_snapshot={"subscription": ["sub-b"]},
    )
    return repository


SCOPES = [
    {"subscription": ["sub-a"]},
    {"subscription": ["sub-b"]},
    {"subscription": ["sub-a", "sub-b"]},
    {"subscription": ["sub-d"]},
    {"subscription": ["sub-a"], "environment": ["prod"]},
    {"environment": ["dev"]},
    {},
]


@pytest.mark.parametrize("scope_values", SCOPES)
@pytest.mark.parametrize("offset,limit", [(0, 100), (0, 2), (2, 2), (5, 3), (50, 10), (0, 0)])
def test_collection_matches_previous_behaviour(scope_values, offset, limit) -> None:
    repository = _seeded()
    scope = Scope.from_mapping(scope_values)

    assert MappingReadService(repository).mapping_collection(
        scope, offset=offset, limit=limit
    ) == _reference_collection(repository, scope, offset, limit)


def test_collection_orders_by_status_name_and_id_with_visible_scopes() -> None:
    repository = _seeded()
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    result = MappingReadService(repository).mapping_collection(scope)
    statuses = [item["status"] for item in result["data"]["mappings"]]
    names = [item["raw_name"] for item in result["data"]["mappings"]]

    assert statuses == sorted(statuses)
    assert {"approved", "suggested"} <= set(statuses)
    assert "gamma" not in names and "zeta" not in names  # other subscriptions never widen
    assert result["warnings"] == ["One or more mapping suggestions failed validation."]
    assert result["data"]["repository_revision"] == repository.read().repository_revision


def test_other_subscription_scope_never_widens() -> None:
    repository = _seeded()
    service = MappingReadService(repository)
    other = Scope.from_mapping({"subscription": ["sub-z"]})
    rejected_id = next(m.mapping_id for m in repository.read().mappings if m.raw_name == "gamma")

    listed = service.mapping_collection(other)

    assert [m["raw_name"] for m in listed["data"]["mappings"]] == ["delta", "epsilon"]  # no shared dimension
    assert service.mapping_detail(rejected_id, other) is None


@pytest.mark.parametrize("name", ["delta", "epsilon"])
def test_disjoint_effective_scope_cannot_read_mappings(name) -> None:
    repository = _seeded()
    before = _state(repository)
    service = MappingReadService(repository)
    scope = Scope.from_mapping({"subscription": ["sub-a"]}).intersect(
        Scope.from_mapping({"subscription": ["sub-b"]})
    )
    mapping = next(item for item in repository.read().mappings if item.raw_name == name)

    assert not scope.is_satisfiable()
    assert service.mapping_collection(scope)["data"]["mappings"] == []
    assert service.mapping_detail(mapping.mapping_id, scope) is None
    assert _state(repository) == before


@pytest.mark.parametrize("decision", ["approved", "rejected"])
@pytest.mark.parametrize("name", ["delta", "epsilon"])
def test_disjoint_effective_scope_cannot_decide_mappings(name, decision) -> None:
    repository = _seeded()
    before = _state(repository)
    service = MappingReadService(repository)
    scope = Scope.from_mapping({"subscription": ["sub-a"]}).intersect(
        Scope.from_mapping({"subscription": ["sub-b"]})
    )
    mapping = next(item for item in repository.read().mappings if item.raw_name == name)

    with pytest.raises(MappingNotFound):
        service.decide(
            mapping.mapping_id, scope, decision=decision, expected_revision=mapping.revision,
            actor="reviewer",
        )
    assert _state(repository) == before


def test_disjoint_scope_never_overlaps_even_unrestricted_scope() -> None:
    disjoint = Scope.from_mapping({"subscription": ["sub-a"]}).intersect(
        Scope.from_mapping({"subscription": ["sub-b"]})
    )
    assert not scopes_overlap(disjoint, Scope.unrestricted())
    assert not scopes_overlap(Scope.unrestricted(), disjoint)
    assert not scopes_overlap(disjoint, disjoint)


@pytest.mark.parametrize("scope_values", SCOPES)
def test_detail_matches_previous_behaviour_including_unknown_id(scope_values) -> None:
    repository = _seeded()
    scope = Scope.from_mapping(scope_values)
    service = MappingReadService(repository)

    for mapping_id in [m.mapping_id for m in repository.read().mappings] + ["missing-id", ""]:
        assert service.mapping_detail(mapping_id, scope) == _reference_detail(
            repository, mapping_id, scope
        )
    assert service.mapping_detail("missing-id", scope) is None


def _normalized(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "<time>" if key in _TIMESTAMPED else _normalized(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_normalized(item) for item in value]
    return value


def _state(repository: SoftwareMappingRepository) -> dict[str, Any]:
    snapshot = repository.read()
    return _normalized({
        "mappings": [m.to_dict() for m in snapshot.mappings],
        "revision": snapshot.repository_revision,
        "audit": [deepcopy(event) for event in snapshot.audit_events],
    })


def _suggested_id(repository: SoftwareMappingRepository) -> str:
    return next(
        m.mapping_id for m in repository.read().mappings
        if m.status == "suggested" and m.raw_name == "Alpha"
    )


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_decide_matches_previous_behaviour_and_audit_trail(decision) -> None:
    new, old = _seeded(), _seeded()
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    kwargs = {"decision": decision, "expected_revision": 0, "actor": "op@example.com",
              "reason": " Verified "}

    result = MappingReadService(new).decide(_suggested_id(new), scope, **kwargs)
    expected = _reference_decide(old, _suggested_id(old), scope, **kwargs)

    assert _normalized(result.to_dict()) == _normalized(expected.to_dict())
    assert result.status == decision and result.revision == 1
    assert result.provenance["scope_snapshot"] == {"subscription": ["sub-a"]}
    assert _state(new) == _state(old)
    assert new.read().audit_events[-1]["action"] == f"software_mapping.{decision}"


@pytest.mark.parametrize(
    "mapping_id,scope_values,expected_revision,error",
    [
        ("missing-id", {"subscription": ["sub-a"]}, 0, MappingNotFound),
        ("ALPHA", {"subscription": ["sub-a"]}, 0, MappingNotFound),
        ("SUGGESTED", {"subscription": ["sub-x"]}, 0, MappingNotFound),
        ("SUGGESTED", {"subscription": ["sub-a"]}, 7, MappingRevisionConflict),
        ("APPROVED", {"subscription": ["sub-a"]}, 1, MappingStatusConflict),
        ("APPROVED", {"subscription": ["sub-a"]}, 0, MappingRevisionConflict),
        ("REJECTED", {"subscription": ["sub-b"]}, 1, MappingStatusConflict),
    ],
)
def test_decide_errors_and_repeat_decisions_match_previous_behaviour(
    mapping_id, scope_values, expected_revision, error
) -> None:
    new, old = _seeded(), _seeded()
    scope = Scope.from_mapping(scope_values)

    def resolve(repository):
        if mapping_id in {"SUGGESTED", "APPROVED", "REJECTED"}:
            wanted = {"SUGGESTED": "suggested", "APPROVED": "approved", "REJECTED": "rejected"}
            return next(m.mapping_id for m in repository.read().mappings
                        if m.status == wanted[mapping_id] and m.raw_name in {"Alpha", "beta", "gamma"})
        return mapping_id

    kwargs = {"decision": "approved", "expected_revision": expected_revision, "actor": "op"}
    with pytest.raises(error) as new_error:
        MappingReadService(new).decide(resolve(new), scope, **kwargs)
    with pytest.raises(error) as old_error:
        _reference_decide(old, resolve(old), scope, **kwargs)

    assert str(new_error.value) == str(old_error.value)
    assert _state(new) == _state(old)  # a refused decision changes nothing


def test_repeat_decision_is_a_status_conflict_not_a_second_write() -> None:
    repository = _seeded()
    service = MappingReadService(repository)
    scope = Scope.from_mapping({"subscription": ["sub-a"]})
    mapping_id = _suggested_id(repository)
    service.decide(mapping_id, scope, decision="approved", expected_revision=0, actor="op")
    before = _state(repository)

    with pytest.raises(MappingRevisionConflict):
        service.decide(mapping_id, scope, decision="approved", expected_revision=0, actor="op")
    with pytest.raises(MappingStatusConflict):
        service.decide(mapping_id, scope, decision="rejected", expected_revision=1, actor="op")

    assert _state(repository) == before


def test_inventory_service_delegates_to_the_same_implementation() -> None:
    repository = _seeded()
    service = InventoryService({"observed_at": "2026-08-26T00:00:00Z"}, mapping_repository=repository)
    scope = Scope.from_mapping({"subscription": ["sub-a"]})

    assert service.mapping_collection(scope, offset=1, limit=2) == MappingReadService(
        repository
    ).mapping_collection(scope, offset=1, limit=2)
    mapping_id = _suggested_id(repository)
    assert service.mapping_detail(mapping_id, scope) == MappingReadService(
        repository
    ).mapping_detail(mapping_id, scope)
    assert service.mapping_service.observed_at == service.observed_at == "2026-08-26T00:00:00Z"
    assert MappingReadService(repository).observed_at == repository.read().updated_at
