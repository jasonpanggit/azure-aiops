"""Tests for subscription-scoped AppDependencies acquisition and identity binding."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ontology.subscription_connection import SubscriptionConnection
from ontology_discovery.evidence_projection import (
    project_application_dependency_evidence,
)
from ontology_discovery.monitor_evidence import (
    build_monitor_identity_bindings,
    read_application_dependency_rows,
)

SUBSCRIPTION_ID = "sub-1"
TENANT_ID = "tenant-1"
SCOPE = f"{TENANT_ID}:{SUBSCRIPTION_ID}:connection-1"


def _connection() -> SubscriptionConnection:
    return SubscriptionConnection(
        connection_id="connection-1",
        name="connection-1",
        tenant_id=TENANT_ID,
        subscription_id=SUBSCRIPTION_ID,
    )


def _resource(
    resource_id: str,
    resource_type: str,
    properties: dict[str, object],
    *,
    subscription_id: str = SUBSCRIPTION_ID,
    tags: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "resource_id": resource_id,
        "subscription_id": subscription_id,
        "payload_json": json.dumps(
            {
                "id": resource_id,
                "type": resource_type,
                "properties": properties,
                "tags": tags or {},
            }
        ),
    }


def _legacy_bindings(
    separate: dict[str, dict[str, list[str]]],
) -> dict[str, list[str]]:
    legacy: dict[str, set[str]] = {}
    for channel in separate.values():
        for label, resource_ids in channel.items():
            legacy.setdefault(label, set()).update(resource_ids)
    return {label: sorted(ids) for label, ids in legacy.items()}


def test_reader_queries_only_linked_in_subscription_workspaces() -> None:
    workspace_id = "/subscriptions/sub-1/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-1"
    other_workspace_id = "/subscriptions/sub-1/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-2"
    foreign_workspace_id = "/subscriptions/sub-2/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-3"
    misreported_workspace_id = "/subscriptions/sub-2/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-4"
    inventory = [
        _resource(
            "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-1",
            "Microsoft.Insights/components",
            {"WorkspaceResourceId": workspace_id},
        ),
        _resource(
            "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-2",
            "Microsoft.Insights/components",
            {"WorkspaceResourceId": foreign_workspace_id},
        ),
        _resource(
            workspace_id,
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "workspace-guid-1"},
        ),
        _resource(
            other_workspace_id,
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "workspace-guid-2"},
        ),
        _resource(
            foreign_workspace_id,
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "workspace-guid-3"},
            subscription_id="sub-2",
        ),
        _resource(
            "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-3",
            "Microsoft.Insights/components",
            {"WorkspaceResourceId": misreported_workspace_id},
        ),
        _resource(
            misreported_workspace_id,
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "workspace-guid-4"},
        ),
    ]

    class LogsClient:
        def __init__(self) -> None:
            self.workspace_ids: list[str] = []

        def query_application_dependencies(self, workspace_id: str):
            self.workspace_ids.append(workspace_id)
            return [{"Target": "api.example.test"}]

    client = LogsClient()
    rows = read_application_dependency_rows(
        _connection(),
        logs_client=client,
        inventory_records=inventory,
    )

    assert client.workspace_ids == ["workspace-guid-1"]
    assert rows == [{"Target": "api.example.test"}]


def test_reader_returns_unavailable_without_linked_workspace() -> None:
    class LogsClient:
        def query_application_dependencies(self, _workspace_id: str):
            raise AssertionError("must not query unlinked workspaces")

    inventory = [
        _resource(
            "/subscriptions/sub-1/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-1",
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "workspace-guid-1"},
        )
    ]

    assert (
        read_application_dependency_rows(
            _connection(),
            logs_client=LogsClient(),
            inventory_records=inventory,
        )
        is None
    )


@pytest.mark.parametrize(
    "unresolved_properties",
    [None, {}, {"customerId": " "}, {"customerId": "bad/id"}, {"customerId": 123}],
    ids=["missing-resource", "missing-id", "blank-id", "malformed-id", "non-string-id"],
)
def test_reader_rejects_unresolved_linked_in_scope_workspace(
    unresolved_properties: dict[str, object] | None,
) -> None:
    workspace_id = "/subscriptions/sub-1/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-1"
    unresolved_id = "/subscriptions/sub-1/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-2"
    inventory = [
        _resource(
            "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-1",
            "Microsoft.Insights/components",
            {"WorkspaceResourceId": workspace_id},
        ),
        _resource(
            "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-2",
            "Microsoft.Insights/components",
            {"WorkspaceResourceId": unresolved_id},
        ),
        _resource(
            workspace_id,
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "workspace-guid-1"},
        ),
    ]
    if unresolved_properties is not None:
        inventory.append(
            _resource(
                unresolved_id,
                "Microsoft.OperationalInsights/workspaces",
                unresolved_properties,
            )
        )

    class LogsClient:
        def __init__(self) -> None:
            self.workspace_ids: list[str] = []

        def query_application_dependencies(self, workspace_id: str):
            self.workspace_ids.append(workspace_id)
            return [{"Target": "api.example.test"}]

    client = LogsClient()
    with pytest.raises(RuntimeError, match="monitor_dependency_linked_workspace_"):
        read_application_dependency_rows(
            _connection(),
            logs_client=client,
            inventory_records=inventory,
        )
    assert client.workspace_ids == []


def test_reader_ignores_invalid_unlinked_workspace() -> None:
    workspace_id = "/subscriptions/sub-1/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/law-1"
    inventory = [
        _resource(
            "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-1",
            "Microsoft.Insights/components",
            {"WorkspaceResourceId": workspace_id},
        ),
        _resource(
            workspace_id,
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "workspace-guid-1"},
        ),
        _resource(
            "/subscriptions/sub-1/resourceGroups/ops/providers/Microsoft.OperationalInsights/workspaces/unlinked",
            "Microsoft.OperationalInsights/workspaces",
            {"customerId": "invalid/id"},
        ),
    ]

    class LogsClient:
        def query_application_dependencies(self, workspace_id: str):
            assert workspace_id == "workspace-guid-1"
            return [{"Target": "api.example.test"}]

    assert read_application_dependency_rows(
        _connection(), logs_client=LogsClient(), inventory_records=inventory
    ) == [{"Target": "api.example.test"}]


@pytest.mark.parametrize("linked_id", [123, "not-an-arm-id"])
def test_reader_rejects_unscoped_linked_workspace_reference(linked_id: object) -> None:
    inventory = [
        _resource(
            "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-1",
            "Microsoft.Insights/components",
            {"WorkspaceResourceId": linked_id},
        )
    ]

    with pytest.raises(RuntimeError, match="monitor_dependency_linked_workspace_invalid"):
        read_application_dependency_rows(
            _connection(), logs_client=object(), inventory_records=inventory
        )


def test_app_role_requires_explicit_application_insights_inventory_tag() -> None:
    emitter_id = "/subscriptions/sub-1/resourceGroups/apps/providers/Microsoft.Insights/components/app-1"
    row = {
        "_ResourceId": emitter_id,
        "_SubscriptionId": SUBSCRIPTION_ID,
        "AppRoleName": "frontend-role",
        "Target": "unmapped.example.test",
    }

    assert build_monitor_identity_bindings(
        _connection(),
        [row],
        [_resource(emitter_id, "Microsoft.Insights/components", {})],
    ) == {"roles": {}, "targets": {}}


@pytest.mark.parametrize(
    ("role", "target", "expected_roles", "expected_targets"),
    [
        ("", "backend.example.test", set(), {"backend.example.test"}),
        ("frontend-role", "unmapped-target", {"frontend-role"}, set()),
        ("", "unmapped-target", set(), set()),
    ],
    ids=["missing-role", "unbound-target", "both-missing"],
)
def test_missing_monitor_identity_cannot_create_application_dependency(
    role: str, target: str, expected_roles: set[str], expected_targets: set[str]
) -> None:
    insights_id = (
        "/subscriptions/sub-1/resourceGroups/monitor/providers/"
        "Microsoft.Insights/components/app-1"
    )
    backend_id = (
        "/subscriptions/sub-1/resourceGroups/apps/providers/"
        "example/apps/backend"
    )
    inventory = [
        _resource(
            insights_id,
            "Microsoft.Insights/components",
            {},
            tags={"AppName": "frontend", "aiops.monitorAppRoleNames": '["frontend-role"]'},
        ),
        _resource(
            backend_id,
            "example/apps",
            {"defaultHostName": "backend.example.test"},
            tags={"AppName": "backend"},
        ),
    ]
    row = {
        "TimeGenerated": "2026-11-05T12:00:00+00:00",
        "_ResourceId": insights_id,
        "_SubscriptionId": SUBSCRIPTION_ID,
        "AppRoleName": role,
        "Target": target,
        "DependencyType": "GenAI",
        "SyntheticSource": "",
    }

    bindings = build_monitor_identity_bindings(_connection(), [row], inventory)
    projection = project_application_dependency_evidence(
        scope=SCOPE,
        batch_source_generation_id="batch-1",
        observed_at=datetime(2026, 11, 5, 12, tzinfo=UTC),
        application_entities=[
            {
                "resource_id": "application://frontend",
                "entity_type": "Application",
                "name": "frontend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
            {
                "resource_id": "application://backend",
                "entity_type": "Application",
                "name": "backend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
        ],
        deterministic_relationships=[
            {
                "subject_id": insights_id,
                "predicate": "member_of",
                "object_id": "application://frontend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
            {
                "subject_id": backend_id,
                "predicate": "member_of",
                "object_id": "application://backend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
        ],
        inventory_records=inventory,
        app_dependency_rows=[row],
        monitor_identity_bindings=bindings,
        inventory_generation_id="inventory-1",
        monitor_generation_id="monitor-1",
        generation_binding_verified=True,
    )

    assert set(bindings["roles"]) == expected_roles
    assert set(bindings["targets"]) == expected_targets
    assert projection["candidate_pairs"] == []
    assert projection["evidence_records"] == []
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]


@pytest.mark.parametrize("legacy_bindings", [False, True])
def test_identity_binding_is_exact_and_ambiguous_targets_abstain(
    legacy_bindings: bool,
) -> None:
    frontend_id = "/subscriptions/sub-1/resourceGroups/apps/providers/example/apps/frontend"
    backend_id = "/subscriptions/sub-1/resourceGroups/apps/providers/example/apps/backend"
    duplicate_backend_id = "/subscriptions/sub-1/resourceGroups/other/providers/example/apps/backend"
    foreign_id = "/subscriptions/sub-2/resourceGroups/apps/providers/example/apps/foreign"
    misreported_foreign_id = "/subscriptions/sub-2/resourceGroups/apps/providers/example/apps/misreported"
    insights_id = "/subscriptions/sub-1/resourceGroups/monitor/providers/Microsoft.Insights/components/app-1"
    inventory = [
        _resource(frontend_id, "example/apps", {}),
        _resource(
            insights_id,
            "Microsoft.Insights/components",
            {},
            tags={"aiops.monitorAppRoleNames": '["frontend-role"]'},
        ),
        _resource(
            backend_id,
            "example/apps",
            {"defaultHostName": "api.example.test"},
        ),
        _resource(
            duplicate_backend_id,
            "example/apps",
            {"defaultHostName": "api.example.test"},
        ),
        _resource(foreign_id, "example/apps", {}, subscription_id="sub-2"),
        _resource(
            misreported_foreign_id,
            "example/apps",
            {"defaultHostName": "foreign.example.test"},
            subscription_id=SUBSCRIPTION_ID,
        ),
    ]
    monitor_rows = [
        {
            "TimeGenerated": "2026-10-19T12:00:00+00:00",
            "_ResourceId": insights_id,
            "_SubscriptionId": SUBSCRIPTION_ID,
            "AppRoleName": "frontend-role",
            "Target": "https://api.example.test:443/v1",
            "SyntheticSource": "",
        },
        {
            "_ResourceId": foreign_id,
            "_SubscriptionId": "sub-2",
            "AppRoleName": "foreign-role",
            "Target": "api.example.test",
        },
        {
            "_ResourceId": insights_id,
            "_SubscriptionId": SUBSCRIPTION_ID,
            "AppRoleName": "frontend-role",
            "Target": "foreign.example.test",
        },
    ]

    bindings = build_monitor_identity_bindings(
        _connection(),
        monitor_rows,
        inventory,
    )

    assert bindings == {
        "roles": {"frontend-role": [insights_id.casefold()]},
        "targets": {
            "api.example.test": sorted([backend_id.casefold(), duplicate_backend_id.casefold()])
        },
    }
    projection = project_application_dependency_evidence(
        scope=SCOPE,
        batch_source_generation_id="batch-1",
        observed_at=datetime(2026, 10, 19, 12, tzinfo=UTC),
        application_entities=[
            {
                "resource_id": "application://frontend",
                "entity_type": "Application",
                "name": "frontend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
            {
                "resource_id": "application://backend",
                "entity_type": "Application",
                "name": "backend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
        ],
        deterministic_relationships=[
            {
                "subject_id": insights_id,
                "predicate": "member_of",
                "object_id": "application://frontend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
            {
                "subject_id": backend_id,
                "predicate": "member_of",
                "object_id": "application://backend",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            },
        ],
        inventory_records=inventory,
        app_dependency_rows=[monitor_rows[0]],
        monitor_identity_bindings=_legacy_bindings(bindings) if legacy_bindings else bindings,
        inventory_generation_id="inventory-1",
        monitor_generation_id="monitor-1",
        generation_binding_verified=True,
    )
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]
    assert "inventory_resource_out_of_scope" in projection["uncertainties"]
    assert projection["candidate_pairs"] == []


def _project_monitor_case(
    target: object,
    *,
    backend_properties: dict[str, object] | None = None,
    backend_tags: dict[str, object] | None = None,
    legacy_bindings: bool = False,
    legacy_overrides: dict[str, list[str]] | None = None,
    legacy_omit: set[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    emitter_id = (
        "/subscriptions/sub-1/resourceGroups/apps/providers/"
        "Microsoft.Insights/components/frontend"
    )
    backend_id = (
        "/subscriptions/sub-1/resourceGroups/apps/providers/"
        "Microsoft.Insights/components/backend"
    )
    inventory = [
        _resource(
            emitter_id,
            "Microsoft.Insights/components",
            {},
            tags={"AppName": "frontend", "aiops.monitorAppRoleNames": "frontend-role"},
        ),
        _resource(
            backend_id,
            "Microsoft.Insights/components",
            backend_properties if backend_properties is not None
            else {"defaultHostName": "backend.example.test"},
            tags={
                "AppName": "backend",
                "aiops.monitorAppRoleNames": "backend-role",
                **(backend_tags or {}),
            },
        ),
    ]
    rows = [
        {
            "TimeGenerated": "2026-11-05T12:00:00+00:00",
            "Id": "frontend-observation",
            "_ResourceId": emitter_id,
            "_SubscriptionId": SUBSCRIPTION_ID,
            "AppRoleName": "frontend-role",
            "Target": target,
            "SyntheticSource": "",
        },
        {
            "TimeGenerated": "2026-11-05T12:00:00+00:00",
            "Id": "backend-observation",
            "_ResourceId": backend_id,
            "_SubscriptionId": SUBSCRIPTION_ID,
            "AppRoleName": "backend-role",
            "Target": "",
            "SyntheticSource": "",
        },
    ]
    separate = build_monitor_identity_bindings(_connection(), rows, inventory)
    bindings: dict[str, Any] = separate
    if legacy_bindings:
        bindings = _legacy_bindings(separate)
        bindings.update(legacy_overrides or {})
        for label in legacy_omit or ():
            bindings.pop(label, None)
    before = json.dumps(bindings, sort_keys=True)
    projection = project_application_dependency_evidence(
        scope=SCOPE,
        batch_source_generation_id="batch-1",
        observed_at=datetime(2026, 11, 5, 12, tzinfo=UTC),
        application_entities=[
            {
                "resource_id": f"application://{name}",
                "entity_type": "Application",
                "name": name,
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            }
            for name in ("frontend", "backend")
        ],
        deterministic_relationships=[
            {
                "subject_id": resource_id,
                "predicate": "member_of",
                "object_id": f"application://{name}",
                "scope": SCOPE,
                "lifecycle_status": "active",
                "retired_at": "",
            }
            for resource_id, name in ((emitter_id, "frontend"), (backend_id, "backend"))
        ],
        inventory_records=inventory,
        app_dependency_rows=rows,
        monitor_identity_bindings=bindings,
        inventory_generation_id="inventory-1",
        monitor_generation_id="monitor-1",
        generation_binding_verified=True,
    )
    assert json.dumps(bindings, sort_keys=True) == before
    return bindings, projection


@pytest.mark.parametrize(
    "target",
    [
        "backend.example.test",
        "BACKEND.EXAMPLE.TEST.",
        "backend.example.test:443",
        "https://Backend.Example.Test:443/v1",
        (
            "/subscriptions/sub-1/resourceGroups/apps/providers/"
            "Microsoft.Insights/components/backend/"
        ),
    ],
)
@pytest.mark.parametrize("legacy_bindings", [False, True])
def test_monitor_target_normalization_is_consistent_through_projection(
    target: str, legacy_bindings: bool
) -> None:
    _, projection = _project_monitor_case(target, legacy_bindings=legacy_bindings)

    assert len(projection["candidate_pairs"]) == 1
    assert any(
        row["source"] == "azure-monitor:AppDependencies" and row["supports"]
        for row in projection["evidence_records"]
    )


@pytest.mark.parametrize("legacy_bindings", [False, True])
def test_monitor_role_binding_cannot_authorize_an_unbound_target(
    legacy_bindings: bool,
) -> None:
    _, projection = _project_monitor_case("backend-role", legacy_bindings=legacy_bindings)

    assert projection["candidate_pairs"] == []
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]


@pytest.mark.parametrize("legacy_bindings", [False, True])
def test_monitor_target_does_not_bind_from_a_resource_tag(legacy_bindings: bool) -> None:
    obsolete_tag_binding = {
        "tag-only.example.test": [
            (
                "/subscriptions/sub-1/resourcegroups/apps/providers/"
                "microsoft.insights/components/backend"
            )
        ]
    }
    _, projection = _project_monitor_case(
        "tag-only.example.test",
        backend_properties={},
        backend_tags={"hostname": "tag-only.example.test"},
        legacy_bindings=legacy_bindings,
        legacy_overrides=obsolete_tag_binding if legacy_bindings else None,
    )

    assert projection["candidate_pairs"] == []
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]


@pytest.mark.parametrize("defect", ["missing", "conflicting", "extra_candidate"])
def test_legacy_snapshot_cannot_add_or_replace_a_binding(defect: str) -> None:
    frontend = (
        "/subscriptions/sub-1/resourcegroups/apps/providers/"
        "microsoft.insights/components/frontend"
    )
    backend = (
        "/subscriptions/sub-1/resourcegroups/apps/providers/"
        "microsoft.insights/components/backend"
    )
    _, projection = _project_monitor_case(
        "backend.example.test",
        legacy_bindings=True,
        legacy_omit={"backend.example.test"} if defect == "missing" else None,
        legacy_overrides={
            "backend.example.test": [frontend, *([backend] if defect == "extra_candidate" else [])]
        } if defect in {"conflicting", "extra_candidate"} else None,
    )

    assert projection["candidate_pairs"] == []
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]


@pytest.mark.parametrize("legacy_bindings", [False, True])
def test_same_label_can_bind_a_role_and_different_target(legacy_bindings: bool) -> None:
    bindings, projection = _project_monitor_case(
        "frontend-role",
        backend_properties={"defaultHostName": "frontend-role"},
        legacy_bindings=legacy_bindings,
    )

    if legacy_bindings:
        assert len(bindings["frontend-role"]) == 2
    else:
        assert bindings["roles"]["frontend-role"] != bindings["targets"]["frontend-role"]
    assert len(projection["candidate_pairs"]) == 1
    assert any(
        row["source"] == "azure-monitor:AppDependencies" and row["supports"]
        for row in projection["evidence_records"]
    )


@pytest.mark.parametrize("target", [None, True, 123, {"host": "123"}])
def test_non_string_monitor_target_cannot_bind(target: object) -> None:
    _, projection = _project_monitor_case(
        target,
        backend_properties={"defaultHostName": str(target)},
    )

    assert projection["candidate_pairs"] == []
    assert "dependency_monitor_identity_binding_missing" in projection["uncertainties"]


@pytest.mark.parametrize("role", [None, True, 123, ["frontend-role"]])
def test_non_string_monitor_role_cannot_bind(role: object) -> None:
    emitter_id = (
        "/subscriptions/sub-1/resourceGroups/apps/providers/"
        "Microsoft.Insights/components/frontend"
    )
    bindings = build_monitor_identity_bindings(
        _connection(),
        [{"_ResourceId": emitter_id, "AppRoleName": role}],
        [
            _resource(
                emitter_id,
                "Microsoft.Insights/components",
                {},
                tags={"aiops.monitorAppRoleNames": str(role)},
            )
        ],
    )
    assert bindings["roles"] == {}
