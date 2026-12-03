"""Offline tests for source-grounded ontology evidence projection."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from onboarding.monitor_logs import APP_DEPENDENCIES_QUERY, AzureMonitorLogsClient
from ontology.entity_builder import EntityBuilder
from ontology.ontology_sync import OntologyGraphSynchronizer
from ontology.ontology_validator import OntologyValidator
from ontology.relationship_builder import RelationshipBuilder
from ontology.subscription_connection import SubscriptionConnection
from ontology_discovery.dispatch_store import PublisherDispatchStore
from ontology_discovery.evidence_projection import (
    project_application_dependency_evidence,
)
from ontology_discovery.incremental import split_evidence_batches
from ontology_discovery.monitor_evidence import build_monitor_identity_bindings
from ontology_discovery.runtime import ProductionConnectionProcessor
from ontology_discovery.store import OntologyRunStore
from tests.ontology_inventory_fixtures import empty_inventory_proof

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)
SCOPE = "tenant-1/sub-1"
GENERATION = "inventory-snapshot-7"
FRONTEND_ASSET = "/subscriptions/sub-1/resourcegroups/apps/providers/example/apps/front"
BACKEND_ASSET = "/subscriptions/sub-1/resourcegroups/apps/providers/example/apps/back"
FRONTEND_APP = "application://tenant-1/front"
BACKEND_APP = "application://tenant-1/back"


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _membership(asset_id: str, application_id: str) -> dict[str, object]:
    return {
        "subject_id": asset_id,
        "predicate": "member_of",
        "object_id": application_id,
        "subject_type": "Resource",
        "object_type": "Application",
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "scope": SCOPE,
        "lifecycle_status": "active",
        "retired_at": "",
    }


def _application(application_id: str) -> dict[str, object]:
    return {
        "resource_id": application_id,
        "entity_type": "Application",
        "name": application_id.rsplit("/", 1)[-1],
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "scope": SCOPE,
        "lifecycle_status": "active",
        "retired_at": "",
    }


def _inventory() -> list[dict[str, object]]:
    return [
        {
            "resource_id": FRONTEND_ASSET,
            "payload_json": json.dumps(
                {
                    "id": FRONTEND_ASSET,
                    "tags": {
                        "AppName": "front",
                        "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])
                    },
                }
            ),
            "source_generation_id": GENERATION,
        },
        {
            "resource_id": BACKEND_ASSET,
            "payload_json": json.dumps({"id": BACKEND_ASSET, "tags": {"AppName": "back"}}),
            "source_generation_id": GENERATION,
        },
    ]


def _test_monitor_bindings(
    bindings: dict[str, str | list[str]],
) -> dict[str, dict[str, str | list[str]]]:
    return {
        "roles": {
            label: resource_ids
            for label, resource_ids in bindings.items()
            if label.strip().casefold() == "frontend-role"
        },
        "targets": {
            label: resource_ids
            for label, resource_ids in bindings.items()
            if label.strip().casefold() != "frontend-role"
        },
    }


def _fixture(
    *,
    monitor_rows: list[dict[str, object]] | None = None,
    inventory_records: list[dict[str, object]] | None = None,
    bindings: dict[str, str | list[str]] | None = None,
    observed_at: datetime = NOW,
    memberships: list[dict[str, object]] | None = None,
    applications: list[dict[str, object]] | None = None,
    scope: str = SCOPE,
) -> dict[str, object]:
    rows = inventory_records if inventory_records is not None else _inventory()
    return project_application_dependency_evidence(
        scope=scope,
        batch_source_generation_id=GENERATION,
        observed_at=observed_at,
        application_entities=applications if applications is not None else [
            _application(FRONTEND_APP),
            _application(BACKEND_APP),
        ],
        deterministic_relationships=memberships if memberships is not None else [
            _membership(FRONTEND_ASSET, FRONTEND_APP),
            _membership(BACKEND_ASSET, BACKEND_APP),
        ],
        inventory_records=rows,
        app_dependency_rows=monitor_rows or [],
        monitor_identity_bindings=_test_monitor_bindings(bindings or {}),
        inventory_generation_id=GENERATION,
        monitor_generation_id="monitor-window-2026-10-19T12:00Z",
        generation_binding_verified=True,
        max_age=timedelta(hours=24),
    )


def _monitor(
    *,
    when: datetime = NOW,
    synthetic: bool = False,
    target: str = "backend-role",
    success: bool = True,
) -> dict[str, object]:
    return {
        "TimeGenerated": when.isoformat(),
        "Id": "call-001",
        "OperationId": "operation-001",
        "_ResourceId": FRONTEND_ASSET,
        "_SubscriptionId": "sub-1",
        "AppRoleName": "frontend-role",
        "Target": target,
        "DependencyType": "HTTP",
        "Success": success,
        "SyntheticSource": "true" if synthetic else "",
        # User-supplied claims must not be treated as origin identity.
        "source": "independent",
        "source_system": "independent",
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"lifecycle_status": "retired", "retired_at": NOW.isoformat()},
        {"lifecycle_status": "unknown"},
        {"lifecycle_status": None},
        {"retired_at": NOW.isoformat()},
        {"scope": "tenant-2:sub-2:other"},
        {"tenant_id": "tenant-2"},
        {"subscription_id": "sub-2"},
    ],
)
def test_invalid_memberships_cannot_support_dependency_evidence(changes) -> None:
    front = _membership(FRONTEND_ASSET, FRONTEND_APP)
    front.update(changes)
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        memberships=[front, _membership(BACKEND_ASSET, BACKEND_APP)],
    )

    assert projection["candidate_pairs"] == []
    assert not any(row["supports"] for row in projection["evidence_records"])
    assert projection["uncertainties"]


def test_membership_without_lifecycle_or_scope_evidence_fails_closed() -> None:
    front = _membership(FRONTEND_ASSET, FRONTEND_APP)
    del front["lifecycle_status"]
    back = _membership(BACKEND_ASSET, BACKEND_APP)
    del back["scope"]
    del back["tenant_id"]
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        memberships=[front, back],
    )

    assert projection["candidate_pairs"] == []
    assert not any(row["supports"] for row in projection["evidence_records"])
    assert projection["uncertainties"]


def test_unknown_membership_cannot_hide_behind_a_valid_membership() -> None:
    unresolved = _membership(FRONTEND_ASSET, FRONTEND_APP)
    unresolved["lifecycle_status"] = None
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        memberships=[
            _membership(FRONTEND_ASSET, FRONTEND_APP),
            unresolved,
            _membership(BACKEND_ASSET, BACKEND_APP),
        ],
    )

    assert projection["candidate_pairs"] == []
    assert "application_membership_lifecycle_unverified" in projection["uncertainties"]


def test_current_membership_survives_retired_and_foreign_history() -> None:
    retired = _membership(FRONTEND_ASSET, FRONTEND_APP)
    retired.update(lifecycle_status="retired", retired_at=NOW.isoformat())
    foreign = _membership(FRONTEND_ASSET, FRONTEND_APP)
    foreign.update(scope="tenant-2:sub-2:other", tenant_id="tenant-2", subscription_id="sub-2")
    front = _membership(FRONTEND_ASSET, FRONTEND_APP)
    del front["scope"]
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        memberships=[front, retired, foreign, _membership(BACKEND_ASSET, BACKEND_APP)],
    )

    assert len(projection["candidate_pairs"]) == 1
    assert {row["source"] for row in projection["evidence_records"] if row["supports"]} == {
        "azure-resource-graph:dependency-tag",
        "azure-monitor:AppDependencies",
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"lifecycle_status": None},
        {"lifecycle_status": "unknown"},
        {"retired_at": NOW.isoformat()},
        {"tenant_id": "tenant-2"},
        {"subscription_id": "sub-2"},
    ],
)
def test_invalid_application_metadata_cannot_support_dependency_evidence(changes) -> None:
    front = _application(FRONTEND_APP)
    front.update(changes)
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        applications=[front, _application(BACKEND_APP)],
    )

    assert projection["candidate_pairs"] == []
    assert not any(row["supports"] for row in projection["evidence_records"])
    assert projection["uncertainties"]


def test_unknown_application_cannot_hide_behind_a_valid_duplicate() -> None:
    unresolved = _application(FRONTEND_APP)
    unresolved["lifecycle_status"] = None
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        applications=[
            _application(FRONTEND_APP),
            unresolved,
            _application(BACKEND_APP),
        ],
    )

    assert projection["candidate_pairs"] == []
    assert "application_entity_lifecycle_unverified" in projection["uncertainties"]
    assert all(
        row["entity_id"] != FRONTEND_APP for row in projection["changed_entities"]
    )


@pytest.mark.parametrize("record_type", ["membership", "application"])
def test_conflicting_scope_metadata_cannot_hide_behind_valid_records(record_type) -> None:
    front_membership = _membership(FRONTEND_ASSET, FRONTEND_APP)
    front_application = _application(FRONTEND_APP)
    conflicting = dict(
        front_membership if record_type == "membership" else front_application
    )
    conflicting["tenant_id"] = "tenant-2"
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        memberships=[
            front_membership,
            *([conflicting] if record_type == "membership" else []),
            _membership(BACKEND_ASSET, BACKEND_APP),
        ],
        applications=[
            front_application,
            *([conflicting] if record_type == "application" else []),
            _application(BACKEND_APP),
        ],
    )

    assert projection["candidate_pairs"] == []
    expected_reason = (
        "application_membership_scope_unverified"
        if record_type == "membership"
        else "application_entity_scope_unverified"
    )
    assert expected_reason in projection["uncertainties"]


@pytest.mark.parametrize("record_type", ["membership", "application"])
@pytest.mark.parametrize(
    "malformed_scope",
    [
        "tenant-1:sub-1:",
        "tenant-1::sub-1:connection-1",
        "tenant-1:sub-1",
        "tenant-1/sub-1/connection-1",
        "tenant-1/sub-1/other-connection",
        "tenant-1:sub-1:connection-1:extra",
    ],
)
def test_malformed_scope_cannot_hide_behind_valid_records(
    record_type: str, malformed_scope: str
) -> None:
    scope = "tenant-1:sub-1:connection-1"
    front_membership = {**_membership(FRONTEND_ASSET, FRONTEND_APP), "scope": scope}
    back_membership = {**_membership(BACKEND_ASSET, BACKEND_APP), "scope": scope}
    front_application = {**_application(FRONTEND_APP), "scope": scope}
    back_application = {**_application(BACKEND_APP), "scope": scope}
    unresolved = dict(
        front_membership if record_type == "membership" else front_application
    )
    unresolved["scope"] = malformed_scope

    projection = _fixture(
        scope=scope,
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        memberships=[
            front_membership,
            *([unresolved] if record_type == "membership" else []),
            back_membership,
        ],
        applications=[
            front_application,
            *([unresolved] if record_type == "application" else []),
            back_application,
        ],
    )

    assert projection["candidate_pairs"] == []
    expected_reason = (
        "application_membership_scope_unverified"
        if record_type == "membership"
        else "application_entity_scope_unverified"
    )
    assert expected_reason in projection["uncertainties"]


@pytest.mark.parametrize("record_type", ["membership", "application"])
def test_other_connection_history_does_not_hide_valid_records(record_type: str) -> None:
    scope = "tenant-1:sub-1:connection-1"
    front_membership = {**_membership(FRONTEND_ASSET, FRONTEND_APP), "scope": scope}
    back_membership = {**_membership(BACKEND_ASSET, BACKEND_APP), "scope": scope}
    front_application = {**_application(FRONTEND_APP), "scope": scope}
    back_application = {**_application(BACKEND_APP), "scope": scope}
    foreign = dict(
        front_membership if record_type == "membership" else front_application
    )
    foreign["scope"] = "tenant-1:sub-1:other-connection"

    projection = _fixture(
        scope=scope,
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
        memberships=[
            front_membership,
            *([foreign] if record_type == "membership" else []),
            back_membership,
        ],
        applications=[
            front_application,
            *([foreign] if record_type == "application" else []),
            back_application,
        ],
    )

    assert len(projection["candidate_pairs"]) == 1
    assert {row["source"] for row in projection["evidence_records"] if row["supports"]} == {
        "azure-resource-graph:dependency-tag",
        "azure-monitor:AppDependencies",
    }


def test_validated_builder_memberships_without_explicit_scope_support_evidence() -> None:
    source_rows = []
    for resource_id, name, tags in (
        (
            FRONTEND_ASSET,
            "frontend",
            {
                "AppName": "frontend",
                "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET]),
            },
        ),
        (BACKEND_ASSET, "backend", {"AppName": "backend"}),
    ):
        source_rows.append({
            "resource_id": resource_id,
            "tenant_id": "tenant-1",
            "subscription_id": "sub-1",
            "entity_type": "Resource",
            "name": name,
            "resource_type": "example/apps",
            "timestamp": NOW.isoformat(),
            "source_generation_id": GENERATION,
            "payload_json": json.dumps({"id": resource_id, "tags": tags}),
        })
    entities = EntityBuilder().build(source_rows, GENERATION, NOW.isoformat())
    relationships = RelationshipBuilder().build(entities, GENERATION)
    graph = OntologyGraphSynchronizer(OntologyValidator()).build(entities, relationships)
    members = [row for row in graph.relationships if row["predicate"] == "member_of"]
    assert len(members) == 2
    assert all("scope" not in row for row in members)

    projection = project_application_dependency_evidence(
        scope="tenant-1:sub-1:connection-1",
        batch_source_generation_id=GENERATION,
        observed_at=NOW,
        application_entities=graph.entities,
        deterministic_relationships=graph.relationships,
        inventory_records=[row for row in source_rows if row["entity_type"] == "Resource"],
        app_dependency_rows=[_monitor()],
        monitor_identity_bindings=_test_monitor_bindings({
            "frontend-role": FRONTEND_ASSET,
            "backend-role": BACKEND_ASSET,
        }),
        inventory_generation_id=GENERATION,
        monitor_generation_id="monitor-window-1",
        generation_binding_verified=True,
    )

    assert len(projection["candidate_pairs"]) == 1
    assert {row["source"] for row in projection["evidence_records"] if row["supports"]} == {
        "azure-resource-graph:dependency-tag",
        "azure-monitor:AppDependencies",
    }
    assert projection["coverage"] == "complete"


@pytest.mark.parametrize("emitter_group", ["apps", "outside"])
def test_inferred_sibling_memberships_cannot_support_dependency_evidence(
    emitter_group: str,
) -> None:
    emitter_id = (
        f"/subscriptions/sub-1/resourcegroups/{emitter_group}/providers/"
        "microsoft.insights/components/observer"
    )
    backend_group_id = "/subscriptions/sub-1/resourcegroups/backend"
    backend_id = (
        f"{backend_group_id}/providers/microsoft.web/sites/backend"
    )
    source_rows = []
    for resource_id, entity_type, resource_type, tags, properties in (
        (
            FRONTEND_ASSET,
            "Resource",
            "example/apps",
            {"AppName": "frontend"},
            {},
        ),
        (
            emitter_id,
            "Resource",
            "microsoft.insights/components",
            {
                "aiops.monitorAppRoleNames": "observer-role",
                "aiops.dependencyResourceIds": json.dumps([backend_id]),
            },
            {},
        ),
        (
            backend_group_id,
            "ResourceGroup",
            "microsoft.resources/subscriptions/resourcegroups",
            {"AppName": "backend"},
            {},
        ),
        (
            backend_id,
            "Resource",
            "microsoft.web/sites",
            {},
            {"defaultHostName": "backend.example.test"},
        ),
    ):
        source_rows.append({
            "resource_id": resource_id,
            "tenant_id": "tenant-1",
            "subscription_id": "sub-1",
            "entity_type": entity_type,
            "name": resource_id.rsplit("/", 1)[-1],
            "resource_type": resource_type,
            "timestamp": NOW.isoformat(),
            "source_generation_id": GENERATION,
            "payload_json": json.dumps({
                "id": resource_id,
                "type": resource_type,
                "tags": tags,
                "properties": properties,
            }),
        })
    entities = EntityBuilder().build(source_rows, GENERATION, NOW.isoformat())
    relationships = RelationshipBuilder().build(entities, GENERATION)
    graph = OntologyGraphSynchronizer(OntologyValidator()).build(entities, relationships)
    assert any(
        row["predicate"] == "member_of" and row["subject_id"] == emitter_id
        for row in graph.relationships
    )
    observation = {
        **_monitor(target="backend.example.test"),
        "_ResourceId": emitter_id,
        "AppRoleName": "observer-role",
    }
    bindings = build_monitor_identity_bindings(
        SubscriptionConnection(
            connection_id="connection-1",
            name="connection-1",
            tenant_id="tenant-1",
            subscription_id="sub-1",
        ),
        [observation],
        source_rows,
    )
    assert bindings == {
        "roles": {"observer-role": [emitter_id]},
        "targets": {"backend.example.test": [backend_id]},
    }

    projection = project_application_dependency_evidence(
        scope="tenant-1:sub-1:connection-1",
        batch_source_generation_id=GENERATION,
        observed_at=NOW,
        application_entities=graph.entities,
        deterministic_relationships=graph.relationships,
        inventory_records=source_rows,
        app_dependency_rows=[observation],
        monitor_identity_bindings=bindings,
        inventory_generation_id=GENERATION,
        monitor_generation_id="monitor-window-1",
        generation_binding_verified=True,
    )

    assert projection["candidate_pairs"] == []
    assert "application_membership_provenance_unverified" in projection["uncertainties"]


@pytest.mark.parametrize("parent_type", ["ResourceGroup", "Subscription"])
def test_explicit_parent_application_tags_support_dependency_evidence(parent_type: str) -> None:
    group_id = "/subscriptions/sub-1/resourcegroups/apps"
    subscription_id = "/subscriptions/sub-1"
    target_asset = "/subscriptions/sub-1/resourcegroups/backend/providers/example/apps/back"
    source_rows = []
    for resource_id, entity_type, name, tags in (
        (
            FRONTEND_ASSET,
            "Resource",
            "front",
            {"aiops.dependencyResourceIds": json.dumps([target_asset])},
        ),
        (target_asset, "Resource", "back", {"AppName": "back"}),
        (
            group_id,
            "ResourceGroup",
            "apps",
            {"AppName": "front"} if parent_type == "ResourceGroup" else {},
        ),
        (
            subscription_id,
            "Subscription",
            "sub-1",
            {"AppName": "front"} if parent_type == "Subscription" else {},
        ),
    ):
        source_rows.append({
            "resource_id": resource_id,
            "tenant_id": "tenant-1",
            "subscription_id": "sub-1",
            "entity_type": entity_type,
            "name": name,
            "timestamp": NOW.isoformat(),
            "source_generation_id": GENERATION,
            "payload_json": json.dumps({"id": resource_id, "tags": tags}),
        })
    entities = EntityBuilder().build(source_rows, GENERATION, NOW.isoformat())
    relationships = RelationshipBuilder().build(entities, GENERATION)
    graph = OntologyGraphSynchronizer(OntologyValidator()).build(entities, relationships)

    projection = project_application_dependency_evidence(
        scope="tenant-1:sub-1:connection-1",
        batch_source_generation_id=GENERATION,
        observed_at=NOW,
        application_entities=graph.entities,
        deterministic_relationships=graph.relationships,
        inventory_records=[row for row in source_rows if row["entity_type"] == "Resource"],
        app_dependency_rows=[_monitor()],
        monitor_identity_bindings=_test_monitor_bindings({
            "frontend-role": FRONTEND_ASSET,
            "backend-role": target_asset,
        }),
        inventory_generation_id=GENERATION,
        monitor_generation_id="monitor-window-1",
        generation_binding_verified=True,
    )

    assert len(projection["candidate_pairs"]) == 1
    assert {row["source"] for row in projection["evidence_records"] if row["supports"]} == {
        "azure-resource-graph:dependency-tag",
        "azure-monitor:AppDependencies",
    }
    assert projection["coverage"] == "complete"


def test_unrelated_inferred_membership_does_not_degrade_verified_evidence() -> None:
    target_asset = "/subscriptions/sub-1/resourcegroups/backend/providers/example/apps/back"
    unrelated_asset = "/subscriptions/sub-1/resourcegroups/apps/providers/example/apps/other"
    source_rows = []
    for resource_id, name, tags in (
        (
            FRONTEND_ASSET,
            "front",
            {
                "AppName": "front",
                "aiops.dependencyResourceIds": json.dumps([target_asset]),
            },
        ),
        (target_asset, "back", {"AppName": "back"}),
        (unrelated_asset, "other", {}),
    ):
        source_rows.append({
            "resource_id": resource_id,
            "tenant_id": "tenant-1",
            "subscription_id": "sub-1",
            "entity_type": "Resource",
            "name": name,
            "timestamp": NOW.isoformat(),
            "source_generation_id": GENERATION,
            "payload_json": json.dumps({"id": resource_id, "tags": tags}),
        })
    entities = EntityBuilder().build(source_rows, GENERATION, NOW.isoformat())
    relationships = RelationshipBuilder().build(entities, GENERATION)
    graph = OntologyGraphSynchronizer(OntologyValidator()).build(entities, relationships)
    assert any(
        row["predicate"] == "member_of" and row["subject_id"] == unrelated_asset
        for row in graph.relationships
    )
    projection = project_application_dependency_evidence(
        scope="tenant-1:sub-1:connection-1",
        batch_source_generation_id=GENERATION,
        observed_at=NOW,
        application_entities=graph.entities,
        deterministic_relationships=graph.relationships,
        inventory_records=source_rows,
        app_dependency_rows=[_monitor()],
        monitor_identity_bindings=_test_monitor_bindings({
            "frontend-role": FRONTEND_ASSET,
            "backend-role": target_asset,
        }),
        inventory_generation_id=GENERATION,
        monitor_generation_id="monitor-window-1",
        generation_binding_verified=True,
    )

    assert len(projection["candidate_pairs"]) == 1
    assert projection["coverage"] == "complete"


@pytest.mark.parametrize("asset_index", [0, 1])
@pytest.mark.parametrize(
    "tags",
    [
        {},
        {"AppName": None},
        {"AppName": "front", "application": "different"},
        {"AppName": "front", "APPNAME": "different"},
    ],
)
def test_missing_or_conflicting_resource_tags_cannot_prove_membership(
    asset_index: int, tags: dict[str, object]
) -> None:
    records = _inventory()
    payload = json.loads(str(records[asset_index]["payload_json"]))
    payload["tags"] = {
        **tags,
        **(
            {"aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])}
            if asset_index == 0
            else {}
        ),
    }
    records[asset_index]["payload_json"] = json.dumps(payload)
    projection = _fixture(
        inventory_records=records,
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert projection["candidate_pairs"] == []
    assert not any(row["supports"] for row in projection["evidence_records"])
    assert "application_membership_provenance_unverified" in projection["uncertainties"]


@pytest.mark.parametrize(
    "payload",
    [
        '{"tags":{"AppName":"front","AppName":"other"}}',
        '{"tags":{"AppName":"front"},"Tags":{"AppName":"other"}}',
        '{"tags":"not-a-mapping"}',
        '{"tags":',
    ],
)
def test_malformed_application_tag_payload_cannot_prove_membership(payload: str) -> None:
    records = _inventory()
    records[0]["payload_json"] = payload
    projection = _fixture(
        inventory_records=records,
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert projection["candidate_pairs"] == []
    assert "application_membership_provenance_unverified" in projection["uncertainties"]


@pytest.mark.parametrize(
    "conflict", ["tag", "tenant", "subscription", "malformed_scope", "scope_alias"]
)
def test_conflicting_inventory_duplicate_blocks_both_evidence_sources(conflict: str) -> None:
    records = _inventory()
    duplicate = dict(records[0])
    if conflict == "tag":
        payload = json.loads(str(duplicate["payload_json"]))
        payload["tags"]["AppName"] = "other"
        duplicate["payload_json"] = json.dumps(payload)
    elif conflict == "tenant":
        duplicate["tenant_id"] = "tenant-2"
    elif conflict == "subscription":
        duplicate["subscription_id"] = "sub-2"
    elif conflict == "malformed_scope":
        duplicate["subscription_id"] = None
    else:
        duplicate["subscription_id"] = "sub-1"
        duplicate["subscriptionId"] = "sub-2"
    records.append(duplicate)
    projection = _fixture(
        inventory_records=records,
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert projection["candidate_pairs"] == []
    assert not any(row["supports"] for row in projection["evidence_records"])
    assert "application_membership_provenance_unverified" in projection["uncertainties"]


def test_identical_inventory_duplicate_and_legacy_edges_remain_usable() -> None:
    records = _inventory()
    records.append(dict(records[0]))
    projection = _fixture(
        inventory_records=records,
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert len(projection["candidate_pairs"]) == 1
    assert projection["coverage"] == "complete"


def test_ambiguous_application_names_cannot_prove_membership() -> None:
    duplicate = _application("application://other")
    duplicate["name"] = "FRONT"
    projection = _fixture(
        applications=[
            _application(FRONTEND_APP),
            duplicate,
            _application(BACKEND_APP),
        ],
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert projection["candidate_pairs"] == []
    assert "application_entity_name_ambiguous" in projection["uncertainties"]


def _parent_group() -> dict[str, object]:
    group_id = "/subscriptions/sub-1/resourcegroups/apps"
    return {
        "resource_id": group_id,
        "entity_type": "ResourceGroup",
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "scope": SCOPE,
        "lifecycle_status": "active",
        "retired_at": "",
        "payload_json": json.dumps({"id": group_id, "tags": {"AppName": "front"}}),
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"lifecycle_status": None},
        {"retired_at": NOW.isoformat()},
        {"scope": "tenant-1:sub-1:"},
        {"payload_json": "{}"},
        {"payload_json": '{"id":"/subscriptions/sub-1/resourcegroups/apps","tags":{"AppName":"other"}}'},
        {"payload_json": '{"id":"/subscriptions/sub-1/resourcegroups/apps","tags":{"AppName":"front","application":"other"}}'},
        {"payload_json": '{"id":"/subscriptions/sub-1/resourcegroups/apps","tags":"invalid"}'},
    ],
)
def test_unverified_parent_cannot_hide_behind_valid_duplicate(
    changes: dict[str, object],
) -> None:
    records = _inventory()
    front_payload = json.loads(str(records[0]["payload_json"]))
    del front_payload["tags"]["AppName"]
    records[0]["payload_json"] = json.dumps(front_payload)
    conflicting = {**_parent_group(), **changes}
    projection = _fixture(
        inventory_records=records,
        applications=[
            _application(FRONTEND_APP),
            _application(BACKEND_APP),
            _parent_group(),
            conflicting,
        ],
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert projection["candidate_pairs"] == []
    assert "application_membership_provenance_unverified" in projection["uncertainties"]


def test_parent_history_does_not_invalidate_current_explicit_tag() -> None:
    records = _inventory()
    front_payload = json.loads(str(records[0]["payload_json"]))
    del front_payload["tags"]["AppName"]
    records[0]["payload_json"] = json.dumps(front_payload)
    retired = {
        **_parent_group(),
        "lifecycle_status": "retired",
        "retired_at": NOW.isoformat(),
    }
    foreign = {
        **_parent_group(),
        "scope": "tenant-2:sub-2:other",
        "tenant_id": "tenant-2",
        "subscription_id": "sub-2",
    }
    projection = _fixture(
        inventory_records=records,
        applications=[
            _application(FRONTEND_APP),
            _application(BACKEND_APP),
            _parent_group(),
            retired,
            foreign,
        ],
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert len(projection["candidate_pairs"]) == 1
    assert projection["coverage"] == "complete"


def test_unknown_group_does_not_fall_through_to_subscription_tag() -> None:
    records = _inventory()
    front_payload = json.loads(str(records[0]["payload_json"]))
    del front_payload["tags"]["AppName"]
    records[0]["payload_json"] = json.dumps(front_payload)
    subscription = {
        **_parent_group(),
        "resource_id": "/subscriptions/sub-1",
        "entity_type": "Subscription",
        "payload_json": json.dumps({
            "id": "/subscriptions/sub-1",
            "tags": {"AppName": "front"},
        }),
    }
    projection = _fixture(
        inventory_records=records,
        applications=[_application(FRONTEND_APP), _application(BACKEND_APP), subscription],
        monitor_rows=[_monitor()],
        bindings={"frontend-role": FRONTEND_ASSET, "backend-role": BACKEND_ASSET},
    )

    assert projection["candidate_pairs"] == []
    assert "application_membership_provenance_unverified" in projection["uncertainties"]


def test_source_only_pair_reaches_review_with_independent_support() -> None:
    # The pair is novel: only physical-asset membership edges are deterministic.
    projection = _fixture(
        monitor_rows=[_monitor(), _monitor()],
        bindings={
            "frontend-role": FRONTEND_ASSET,
            "backend-role": BACKEND_ASSET,
        },
    )

    assert projection["candidate_pairs"] == [
        {
            "pair_id": f"{FRONTEND_APP}|depends_on|{BACKEND_APP}",
            "scope": SCOPE,
            "subject_id": FRONTEND_APP,
            "subject_type": "Application",
            "predicate": "depends_on",
            "object_id": BACKEND_APP,
            "object_type": "Application",
            "evidence_ids": sorted(
                row["evidence_id"] for row in projection["evidence_records"]
            ),
        }
    ]
    records = projection["evidence_records"]
    assert {record["source"] for record in records} == {
        "azure-resource-graph:dependency-tag",
        "azure-monitor:AppDependencies",
    }
    assert len(records) == 2
    assert len({record["origin_fingerprint"] for record in records}) == 2
    assert all(record["supports"] is True for record in records)
    assert {record["source_generation_id"] for record in records} == {GENERATION}
    assert all(record["original_source_generation_id"] for record in records)
    assert projection["uncertainties"] == []


def test_wrappers_duplicate_events_and_caller_source_labels_do_not_corroborate() -> None:
    first = _monitor()
    duplicate = {**first, "source": "different", "source_system": "another"}
    projection = _fixture(
        monitor_rows=[first, duplicate],
        bindings={
            "frontend-role": FRONTEND_ASSET,
            "backend-role": BACKEND_ASSET,
        },
    )

    assert len(projection["evidence_records"]) == 2
    monitor_facts = [
        row
        for row in projection["evidence_records"]
        if row["source"] == "azure-monitor:AppDependencies"
    ]
    assert len(monitor_facts) == 1
    assert monitor_facts[0]["source_system"] == "AppDependencies"


def test_absent_ambiguous_out_of_scope_synthetic_and_stale_facts_abstain() -> None:
    cases = [
        _fixture(),
        _fixture(
            monitor_rows=[_monitor()],
            bindings={"frontend-role": FRONTEND_ASSET},
        ),
        _fixture(
            monitor_rows=[_monitor(target="backend-role")],
            bindings={
                "frontend-role": FRONTEND_ASSET,
                "backend-role": "/subscriptions/sub-2/resourceGroups/g/providers/x/y/z",
            },
        ),
        _fixture(
            monitor_rows=[_monitor(synthetic=True)],
            bindings={
                "frontend-role": FRONTEND_ASSET,
                "backend-role": BACKEND_ASSET,
            },
        ),
        _fixture(
            monitor_rows=[_monitor(when=NOW - timedelta(days=5))],
            bindings={
                "frontend-role": FRONTEND_ASSET,
                "backend-role": BACKEND_ASSET,
            },
        ),
    ]
    for projection in cases:
        assert not any(
            row["supports"] is True
            and row["source"] == "azure-monitor:AppDependencies"
            for row in projection["evidence_records"]
        )
        assert projection["uncertainties"]


def test_named_monitor_synthetic_sources_are_excluded() -> None:
    for source in (
        "Application Insights Availability Monitoring",
        "web crawler",
        "false",
    ):
        projection = _fixture(
            monitor_rows=[{**_monitor(), "SyntheticSource": source}],
            bindings={
                "frontend-role": FRONTEND_ASSET,
                "backend-role": BACKEND_ASSET,
            },
        )
        assert not any(
            row["source"] == "azure-monitor:AppDependencies"
            for row in projection["evidence_records"]
        )
        assert "synthetic_dependency_observation_excluded" in projection["uncertainties"]


def test_missing_or_invalid_monitor_synthetic_source_abstains() -> None:
    missing = {key: value for key, value in _monitor().items() if key != "SyntheticSource"}
    for row, uncertainty in (
        (missing, "dependency_observation_synthetic_source_missing"),
        ({**_monitor(), "SyntheticSource": False}, "dependency_observation_synthetic_source_invalid"),
        ({**_monitor(), "SyntheticSource": True}, "dependency_observation_synthetic_source_invalid"),
        ({**_monitor(), "SyntheticSource": 0}, "dependency_observation_synthetic_source_invalid"),
    ):
        projection = _fixture(
            monitor_rows=[row],
            bindings={
                "frontend-role": FRONTEND_ASSET,
                "backend-role": BACKEND_ASSET,
            },
        )
        assert not any(
            record["source"] == "azure-monitor:AppDependencies"
            for record in projection["evidence_records"]
        )
        assert uncertainty in projection["uncertainties"]


def test_empty_monitor_synthetic_source_allows_real_evidence() -> None:
    for source in (None, "", " \t"):
        projection = _fixture(
            monitor_rows=[{**_monitor(), "SyntheticSource": source}],
            bindings={
                "frontend-role": FRONTEND_ASSET,
                "backend-role": BACKEND_ASSET,
            },
        )
        assert any(
            row["source"] == "azure-monitor:AppDependencies" and row["supports"]
            for row in projection["evidence_records"]
        )


def test_source_generation_mismatch_and_conflicting_inventory_records_abstain() -> None:
    records = [
        {
            "resource_id": FRONTEND_ASSET,
            "payload_json": json.dumps(
                {
                    "id": FRONTEND_ASSET,
                    "tags": {
                        "AppName": "front",
                        "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])
                    },
                }
            ),
            "source_generation_id": "older-inventory-generation",
        },
        {
            "resource_id": BACKEND_ASSET,
            "payload_json": json.dumps({"id": BACKEND_ASSET, "tags": {"AppName": "back"}}),
            "source_generation_id": GENERATION,
        },
    ]
    generation_mismatch = _fixture(
        inventory_records=records,
        monitor_rows=None,
    )
    declaration = next(
        row for row in generation_mismatch["evidence_records"]
        if row["source"] == "azure-resource-graph:dependency-tag"
    )
    assert declaration["supports"] is False
    assert declaration["original_source_generation_id"] == "older-inventory-generation"
    assert "source_generation_mismatch" in generation_mismatch["uncertainties"]

    conflicting = [
        records[0],
        {
            **records[0],
            "payload_json": json.dumps(
                {
                    "id": FRONTEND_ASSET,
                    "tags": {"AppName": "front", "aiops.dependencyResourceIds": "[]"},
                }
            ),
        },
        records[1],
    ]
    projection = _fixture(inventory_records=conflicting, monitor_rows=None)
    assert not projection["candidate_pairs"]
    assert "inventory_duplicate_resource_conflict" in projection["uncertainties"]


def test_duplicate_inventory_with_conflicting_provenance_abstains() -> None:
    payload = json.dumps(
        {"tags": {"AppName": "front", "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])}}
    )
    records = [
        {
            "resource_id": FRONTEND_ASSET,
            "payload_json": payload,
            "source_generation_id": GENERATION,
        },
        {
            "resource_id": FRONTEND_ASSET,
            "payload_json": payload,
            "source_generation_id": "older-generation",
        },
        {"resource_id": BACKEND_ASSET, "payload_json": json.dumps({"tags": {"AppName": "back"}})},
    ]

    projection = _fixture(inventory_records=records)

    assert not projection["candidate_pairs"]
    assert "inventory_duplicate_resource_conflict" in projection["uncertainties"]


def test_conflicting_case_insensitive_dependency_tags_abstain() -> None:
    records = [
        {
            "resource_id": FRONTEND_ASSET,
            "payload_json": json.dumps(
                {
                    "tags": {
                        "AppName": "front",
                        "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET]),
                        "AIOPS.DEPENDENCYRESOURCEIDS": "[]",
                    }
                }
            ),
        },
        {"resource_id": BACKEND_ASSET, "payload_json": json.dumps({"tags": {"AppName": "back"}})},
    ]

    projection = _fixture(inventory_records=records)

    assert not projection["candidate_pairs"]
    assert "dependency_declaration_conflict" in projection["uncertainties"]


def test_invalid_or_overflowing_inventory_timestamps_abstain() -> None:
    payload = json.dumps(
        {"tags": {"AppName": "front", "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])}}
    )
    for observed_at in (False, 0, "not-a-timestamp", "9999-12-31T23:59:59+00:00"):
        projection = _fixture(
            inventory_records=[
                {
                    "resource_id": FRONTEND_ASSET,
                    "payload_json": payload,
                    "observed_at": observed_at,
                },
                {"resource_id": BACKEND_ASSET, "payload_json": json.dumps({"tags": {"AppName": "back"}})},
            ]
        )
        assert not projection["candidate_pairs"]
        assert "source_observation_stale_or_timestamp_invalid" in projection["uncertainties"]


def test_case_insensitive_binding_conflicts_abstain() -> None:
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={
            "frontend-role": FRONTEND_ASSET,
            "FRONTEND-ROLE": BACKEND_ASSET,
            "backend-role": BACKEND_ASSET,
        },
    )

    assert not any(
        row["source"] == "azure-monitor:AppDependencies"
        for row in projection["evidence_records"]
    )
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]


def test_application_entity_iterators_are_reused_for_changed_entities() -> None:
    projection = project_application_dependency_evidence(
        scope=SCOPE,
        batch_source_generation_id=GENERATION,
        observed_at=NOW,
        application_entities=iter(
            [_application(FRONTEND_APP)]
        ),
        deterministic_relationships=[],
        inventory_records=[],
        app_dependency_rows=[],
        monitor_identity_bindings={},
        inventory_generation_id=GENERATION,
        monitor_generation_id="monitor-window-empty",
    )

    assert len(projection["changed_entities"]) == 1
    assert projection["changed_entities"][0]["entity_id"] == FRONTEND_APP


def test_ambiguous_monitor_binding_is_not_resolved_by_label() -> None:
    projection = _fixture(
        monitor_rows=[_monitor()],
        bindings={
            "frontend-role": [FRONTEND_ASSET, BACKEND_ASSET],
            "backend-role": BACKEND_ASSET,
        },
    )

    assert not any(
        row["source"] == "azure-monitor:AppDependencies" and row["supports"]
        for row in projection["evidence_records"]
    )
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]


def test_ambiguous_inventory_identity_does_not_choose_an_application() -> None:
    projection = project_application_dependency_evidence(
        scope=SCOPE,
        batch_source_generation_id=GENERATION,
        observed_at=NOW,
        application_entities=[
            _application(FRONTEND_APP),
            _application(BACKEND_APP),
            _application("application://other"),
        ],
        deterministic_relationships=[
            _membership(FRONTEND_ASSET, FRONTEND_APP),
            _membership(FRONTEND_ASSET, "application://other"),
            _membership(BACKEND_ASSET, BACKEND_APP),
        ],
        inventory_records=[
            {
                "resource_id": FRONTEND_ASSET,
                "payload_json": json.dumps(
                    {"tags": {"AppName": "front", "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])}}
                ),
                "source_generation_id": GENERATION,
            }
        ],
        app_dependency_rows=[],
        monitor_identity_bindings={},
        inventory_generation_id=GENERATION,
        monitor_generation_id="monitor-window-empty",
        max_age=timedelta(hours=24),
    )

    assert not projection["candidate_pairs"]
    assert not any(record["supports"] for record in projection["evidence_records"])
    assert "application_membership_provenance_unverified" in projection["uncertainties"]


def test_linked_source_facts_are_kept_with_pairs_across_batch_caps() -> None:
    pairs = []
    evidence = []
    for index in range(21):
        target = f"application://tenant-1/target-{index:02}"
        pair_id = f"{FRONTEND_APP}|depends_on|{target}"
        evidence_ids = [f"E-{index:02}-inventory", f"E-{index:02}-monitor"]
        pairs.append(
            {
                "pair_id": pair_id,
                "scope": SCOPE,
                "subject_id": FRONTEND_APP,
                "subject_type": "Application",
                "predicate": "depends_on",
                "object_id": target,
                "object_type": "Application",
                "evidence_ids": evidence_ids,
            }
        )
        evidence.extend(
            {
                "evidence_id": evidence_id,
                "scope": SCOPE,
                "entity_ids": [FRONTEND_APP, target],
                "source": source,
            }
            for evidence_id, source in zip(
                evidence_ids,
                (
                    "azure-resource-graph:dependency-tag",
                    "azure-monitor:AppDependencies",
                ),
                strict=True,
            )
        )

    batches = split_evidence_batches(
        changed_entities=[],
        candidate_pairs=pairs,
        evidence_records=evidence,
        source_generation_id=GENERATION,
        observed_at=NOW,
        freshness="fresh",
        coverage="complete",
    )

    assert len(batches) == 2
    assert all(len(batch.evidence_records) <= 40 for batch in batches)
    assert all(
        {
            row["evidence_id"] for row in batch.evidence_records
        }
        >= set(pair["evidence_ids"])
        for batch in batches
        for pair in batch.candidate_pairs
    )
    assert {
        pair["pair_id"] for batch in batches for pair in batch.candidate_pairs
    } == {pair["pair_id"] for pair in pairs}


def test_fixed_monitor_query_is_narrow_bounded_and_uses_workspace_scope() -> None:
    class Credential:
        @staticmethod
        def get_token(scope):
            assert scope == "https://api.loganalytics.io/.default"
            return SimpleNamespace(token="fixture-token")

    requests = []
    payload = {
        "tables": [
            {
                "columns": [{"name": "TimeGenerated", "type": "datetime"}],
                "rows": [[NOW.isoformat()]],
            }
        ]
    }

    def requester(method, url, **kwargs):
        requests.append((method, url, kwargs))
        return httpx.Response(200, json=payload)

    rows = AzureMonitorLogsClient(
        Credential(), requester=requester
    ).query_application_dependencies("workspace-1")

    assert rows == [{"TimeGenerated": NOW.isoformat()}]
    assert len(requests) == 1
    method, url, kwargs = requests[0]
    assert method == "POST"
    assert "/workspaces/workspace-1/query" in url
    query = kwargs["json"]["query"]
    assert query == APP_DEPENDENCIES_QUERY
    for field in (
        "TimeGenerated",
        "Id",
        "OperationId",
        "_ResourceId",
        "_SubscriptionId",
        "AppRoleName",
        "Target",
        "DependencyType",
        "Success",
        "SyntheticSource",
    ):
        assert field in query
    assert "take 5000" in query
    projected_fields = {
        field.strip().strip(",")
        for field in query.split("| project", 1)[1].split("|", 1)[0].split(",")
    }
    assert not projected_fields.intersection({"Data", "Name", "Properties"})
    assert "TenantId" not in query


def test_runtime_source_projection_reaches_parser_policy_and_durable_dispatch(
    tmp_path: Path, monkeypatch
) -> None:
    import ontology_discovery.runtime as runtime_module
    from ontology_discovery.policy import ProposalPolicy

    monkeypatch.setattr(
        runtime_module, "ProposalPolicy",
        lambda **kwargs: ProposalPolicy(**kwargs, now=lambda: NOW),
    )

    inventory_generation = "inventory-generation-7"
    runtime_scope = "tenant-1:sub-1:offline-connection"
    application_entities = [
        {
            "resource_id": FRONTEND_APP,
            "entity_id": FRONTEND_APP,
            "entity_type": "Application",
            "name": "frontend",
            "scope": runtime_scope,
            "lifecycle_status": "active",
            "retired_at": "",
        },
        {
            "resource_id": BACKEND_APP,
            "entity_id": BACKEND_APP,
            "entity_type": "Application",
            "name": "backend",
            "scope": runtime_scope,
            "lifecycle_status": "active",
            "retired_at": "",
        },
    ]
    deterministic = [
        {
            "resource_id": "membership-front",
            "subject_id": FRONTEND_ASSET,
            "subject_type": "Resource",
            "predicate": "member_of",
            "object_id": FRONTEND_APP,
            "object_type": "Application",
            "scope": runtime_scope,
            "lifecycle_status": "active",
            "retired_at": "",
        },
        {
            "resource_id": "membership-back",
            "subject_id": BACKEND_ASSET,
            "subject_type": "Resource",
            "predicate": "member_of",
            "object_id": BACKEND_APP,
            "object_type": "Application",
            "scope": runtime_scope,
            "lifecycle_status": "active",
            "retired_at": "",
        },
    ]
    bronze_resources = [
        {
            "resource_id": FRONTEND_ASSET,
            "source_generation_id": inventory_generation,
            "payload_json": json.dumps(
                {
                    "id": FRONTEND_ASSET,
                    "tags": {
                        "AppName": "frontend",
                        "aiops.dependencyResourceIds": json.dumps([BACKEND_ASSET])
                    },
                }
            ),
        },
        {
            "resource_id": BACKEND_ASSET,
            "source_generation_id": inventory_generation,
            "payload_json": json.dumps({"id": BACKEND_ASSET, "tags": {"AppName": "backend"}}),
        },
    ]
    datasets = {
        "ontology_entities": application_entities,
        "ontology_relationships": deterministic,
        "bronze_resources": bronze_resources,
    }
    manifest, proof_datasets = empty_inventory_proof(
        connection_id="offline-connection", tenant_id="tenant-1",
        subscription_id="sub-1", generation_id=inventory_generation, now=NOW,
    )

    class FakeDatasetStore:
        fs = None
        is_remote = False
        document_root = str(tmp_path / "source")

        @staticmethod
        def generation_path(generation_id):
            assert generation_id == inventory_generation
            return "offline-snapshot"

        @staticmethod
        def read_verified_generation(generation_id, *, required_datasets):
            assert generation_id == inventory_generation
            return manifest, proof_datasets

    class FakePipeline:
        store = FakeDatasetStore()

        @staticmethod
        def run():
            return manifest

    monkeypatch.setattr(
        runtime_module,
        "build_connection_ingestion",
        lambda *_args, **_kwargs: FakePipeline(),
    )
    monkeypatch.setattr(
        runtime_module.InventoryDatasetMapper,
        "load",
        lambda *_args, **_kwargs: datasets,
    )

    class ValidationReport:
        passed = True

        @staticmethod
        def to_dict():
            return {"passed": True, "errors": []}

    class Validator:
        @staticmethod
        def validate(_entities, _relationships):
            return ValidationReport()

    monkeypatch.setattr(runtime_module, "OntologyValidator", Validator)

    class SourceGroundedCurator:
        async def propose(self, run, evidence):
            pair = next(
                row
                for row in evidence["candidate_pairs"]
                if row.get("subject_id") == FRONTEND_APP
                and row.get("predicate") == "depends_on"
            )
            return {
                "batch_id": evidence["batch_id"],
                "status": "proposals",
                "missing_evidence": [],
                "proposals": [
                    {
                        "subject_id": pair["subject_id"],
                        "subject_type": pair["subject_type"],
                        "predicate": pair["predicate"],
                        "object_id": pair["object_id"],
                        "object_type": pair["object_type"],
                        "evidence_refs": list(pair["evidence_ids"]),
                        "observed_at": NOW.isoformat(),
                        "rationale": "Two exact independent source facts.",
                        "confidence": 0.95,
                        "uncertainty": [],
                        "disposition": "propose",
                    }
                ],
            }

    connection = SubscriptionConnection(
        connection_id="offline-connection",
        name="offline",
        tenant_id="tenant-1",
        subscription_id="sub-1",
        is_active=True,
    )
    store = OntologyRunStore(tmp_path / "runs.json")
    queued, _ = store.get_or_create_run(
        connection_id=connection.connection_id,
        source_generation_id="logical-generation-7",
        trigger="manual",
        requested_by="offline-test",
        now=NOW,
    )
    run = store.claim(
        queued["run_id"],
        expected_revision=queued["revision"],
        owner="offline-worker",
        lease_seconds=600,
        now=NOW,
    )
    dispatch = PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator()
    processor = ProductionConnectionProcessor(
        store=store,
        dispatch=dispatch,
        connector_config=object(),
        curator=SourceGroundedCurator(),
        resolver=object(),
        monitor_dependency_reader=lambda _connection: [_monitor()],
        monitor_identity_bindings=lambda _connection: _test_monitor_bindings({
            "frontend-role": FRONTEND_ASSET,
            "backend-role": BACKEND_ASSET,
        }),
        now=lambda: NOW,
    )

    result = asyncio.run(processor(connection, run))
    durable_batches = store.list_evidence_batches(run_id=run["run_id"])
    assert result["status"] == "dispatch_created"
    assert len(durable_batches) == 1
    assert durable_batches[0]["status"] == "dispatched"
    evidence_rows = durable_batches[0]["batch"]["evidence_records"]
    assert {row["source"] for row in evidence_rows} == {
        "azure-resource-graph:dependency-tag",
        "azure-monitor:AppDependencies",
    }
    proposal = durable_batches[0]["result"]["proposals"][0]
    record, _ = store.save_proposal(
        proposal=proposal,
        scope=runtime_scope,
        source_generation_id=run["source_generation_id"],
        schema_version="proposal-schema-v1",
        policy_version="proposal-policy-v1",
        now=NOW,
    )
    decision = processor.policy_coordinator.build_candidate(
        proposals=[record],
        deterministic_edges=deterministic,
        entities={row["resource_id"]: row for row in application_entities},
        evidence_records={row["evidence_id"]: row for row in evidence_rows},
        scope=runtime_scope,
        source_generation_id=run["source_generation_id"],
    )["decisions"][0]
    assert decision.policy_eligible is True
    assert decision.admitted is False
    assert store.get(run["run_id"])["checkpoint"]["payload"]["source_binding"][
        "inventory_generation_id"
    ] == inventory_generation
    baseline = store.get_committed_baseline(
        connection_id=connection.connection_id,
        scope=runtime_scope,
        lineage_key="inventory+appdependencies:v1",
    )
    assert baseline["coverage"] == "complete"
    assert baseline["source_fingerprint"]
