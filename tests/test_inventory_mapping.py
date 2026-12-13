from __future__ import annotations

from api.scope import Scope
from intelligence.inventory.mapping_repository import (
    MappingRevisionConflict,
    SoftwareMappingRepository,
)
from intelligence.inventory.service import InventoryService


def _payload() -> dict:
    return {
        "observed_at": "2026-08-26T00:00:00Z",
        "software_observations": [
            {
                "software_name": "Widget",
                "software_version": "1.0",
                "raw_software_name": "Widget Suite",
                "raw_software_version": "v1.0",
                "canonical_identity": "Widget|1.0",
                "resource_id": "vm-a",
                "machine_name": "vm-a",
                "source_computer_id": "agent-a",
                "source_type": "azure_vm",
                "join_status": "linked",
                "subscription_id": "sub-a",
                "resource_group": "rg-a",
                "environment": "prod",
                "publisher": "Acme",
                "software_type": "Package",
                "observed_at": "2026-08-26T00:00:00Z",
            }
        ],
    }


def _seeded_repository() -> SoftwareMappingRepository:
    repository = SoftwareMappingRepository()
    repository.suggest(
        raw_name="Widget Suite",
        raw_version="v1.0",
        publisher="Acme",
        canonical_name="Widget",
        canonical_version="1.0",
        method="ai",
        confidence=0.91,
        provenance={"source": "ai", "model": "approved-normalizer"},
        source_timestamp="2026-08-26T00:00:00Z",
        scope_predicate={"subscription": ["sub-a"]},
    )
    return repository


def test_suggestions_are_server_owned_and_approved_mapping_changes_grouping() -> None:
    repository = _seeded_repository()
    service = InventoryService(_payload(), mapping_repository=repository)

    pending = service.mapping_collection(Scope.from_mapping({"subscription": ["sub-a"]}))
    assert len(pending["data"]["mappings"]) == 1
    mapping = pending["data"]["mappings"][0]
    assert mapping["status"] == "suggested"
    assert mapping["raw_identity"] == {
        "name": "Widget Suite",
        "version": "v1.0",
        "publisher": "Acme",
    }
    assert service.software_collection(
        Scope.from_mapping({"subscription": ["sub-a"]})
    )["data"]["groups"] == []

    approved = repository.decide(
        mapping["mapping_id"],
        decision="approved",
        expected_revision=mapping["revision"],
        actor="operator@example.com",
        scope_snapshot={"subscription": ["sub-a"]},
        timestamp="2026-08-26T00:01:00Z",
    )
    assert approved.revision == 1
    groups = service.software_collection(
        Scope.from_mapping({"subscription": ["sub-a"]})
    )["data"]["groups"]
    assert groups[0]["key"] == "Widget|1.0"
    assert groups[0]["install_count"] == 1
    assert repository.read().audit_events[-1]["action"] == "software_mapping.approved"
    assert repository.read().audit_events[-1]["actor"] == "operator@example.com"
    assert repository.read().audit_events[-1]["scope_snapshot"] == {
        "subscription": ["sub-a"]
    }
    assert repository.read().audit_events[-1]["mapping_provenance"]["raw_identity"]["publisher"] == "Acme"


def test_rejection_and_stale_revision_do_not_change_counts() -> None:
    repository = _seeded_repository()
    service = InventoryService(_payload(), mapping_repository=repository)
    mapping = service.mapping_collection(Scope.from_mapping({"subscription": ["sub-a"]}))[
        "data"
    ]["mappings"][0]

    rejected = repository.decide(
        mapping["mapping_id"],
        decision="rejected",
        expected_revision=0,
        actor="operator@example.com",
        scope_snapshot={"subscription": ["sub-a"]},
    )
    assert rejected.status == "rejected"
    assert service.software_collection(
        Scope.from_mapping({"subscription": ["sub-a"]})
    )["data"]["groups"] == []
    try:
        repository.decide(
            mapping["mapping_id"],
            decision="approved",
            expected_revision=0,
            actor="stale@example.com",
            scope_snapshot={"subscription": ["sub-a"]},
        )
    except MappingRevisionConflict as exc:
        assert exc.current == 1
    else:
        raise AssertionError("stale mapping revision was accepted")
