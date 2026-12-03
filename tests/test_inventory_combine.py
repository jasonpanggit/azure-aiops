"""Regression tests for the inventory connection-merge step.

Covers the identity-collision guard and the observed_at freshness tiebreak
that protects a combined snapshot from being silently overwritten by a
stale/partial refresh landing after a fresher one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from intelligence.inventory.combine import publish_combined_inventory_snapshot
from storage.datasets import DatasetStore


def _publish_connection_rows(
    root: Path,
    rows: list[dict],
    *,
    observed_at: str = "2026-08-31T10:00:00Z",
    statuses: list[dict] | None = None,
    software_statuses: list[dict] | None = None,
    software_rows: list[dict] | None = None,
) -> dict:
    store = DatasetStore(root)
    return store.publish(
        {
            "inventory/os_observations": rows,
            "inventory/source_status": statuses or [],
            "inventory/software_observations": software_rows or [],
            "inventory/software_source_status": software_statuses or [],
            "inventory/resource_observations": [],
        },
        {},
        {
            "runId": f"run-{observed_at.replace(':', '')}",
            "status": "completed",
            "startedAt": observed_at,
        },
        ontology={},
    )


def _os_row(
    *,
    resource_id: str,
    machine_name: str,
    observed_at: str,
    connection_id: str = "conn-a",
) -> dict:
    return {
        "resource_id": resource_id,
        "machine_name": machine_name,
        "subscription_id": "sub-1",
        "resource_group": "rg-1",
        "os_name": "Ubuntu",
        "os_version": "22.04",
        "observed_at": observed_at,
        "connection_id": connection_id,
        "source_type": "azure_vm",
        "source_engine": "arg",
        "source_table": "Resources",
        "source_id": resource_id,
        "query_version": "inventory-os-v1",
    }


def _status_rows(subscription: str, state: str, error: str, workspaces: int):
    base = {
        "state": state,
        "observed_at": "2026-08-31T10:00:00Z",
        "query_version": "inventory-v1",
        "row_count": 1,
        "error": error,
        "requested_scope": {"subscription": [subscription]},
    }
    return (
        {**base, "source_type": "azure_vm", "run_id": f"run-{subscription}"},
        {**base, "source_type": "logs", "workspace_count": workspaces},
    )


def _combined_with_statuses(
    tmp_path: Path,
    *,
    same_subscription: bool = False,
    failure_error: str = "private-workspace-a",
    unknown_scope: bool = False,
) -> Path:
    roots = {}
    for connection, subscription, state, error, workspaces in (
        ("conn-a", "sub-a", "partial", failure_error, 7),
        ("conn-b", "sub-a" if same_subscription else "sub-b", "ready", "", 2),
    ):
        root = tmp_path / connection
        os_status, software_status = _status_rows(subscription, state, error, workspaces)
        if unknown_scope:
            os_status["requested_scope"] = {}
            software_status["requested_scope"] = {}
        _publish_connection_rows(
            root,
            [
                {
                    **_os_row(
                        resource_id=f"/subscriptions/{subscription}/resourcegroups/rg/vm-{connection}",
                        machine_name=f"vm-{subscription}",
                        observed_at="2026-08-31T10:00:00Z",
                        connection_id=connection,
                    ),
                    "subscription_id": subscription,
                }
            ],
            statuses=[os_status],
            software_statuses=[software_status],
        )
        roots[connection] = root
    combined_root = tmp_path / "combined"
    publish_combined_inventory_snapshot(roots, combined_root)
    return combined_root


def test_combined_read_does_not_let_later_ready_status_hide_failure(tmp_path: Path) -> None:
    from api.scope import Scope
    from intelligence.inventory.service import InventoryService

    root = _combined_with_statuses(tmp_path, failure_error="")
    store = DatasetStore(root)
    assert [row["state"] for row in store.read_dataset("inventory/software_source_status")] == [
        "partial", "ready"
    ]
    service = InventoryService.from_store(store)
    assert service is not None
    status = service.software_collection(Scope.unrestricted())["data"]["source_status"]["logs"]
    assert status["state"] == "partial"


def test_missing_connection_software_status_cannot_be_hidden_by_ready_source(
    tmp_path: Path,
) -> None:
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriteMode, DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    roots = {"conn-a": tmp_path / "conn-a", "conn-b": tmp_path / "conn-b"}
    for connection, subscription in (("conn-a", "sub-a"), ("conn-b", "sub-b")):
        os_status, software_status = _status_rows(subscription, "ready", "", 1)
        _publish_connection_rows(
            roots[connection],
            [
                _os_row(
                    resource_id=f"/subscriptions/{subscription}/vm",
                    machine_name=connection,
                    observed_at="2026-08-31T10:00:00Z",
                    connection_id=connection,
                )
            ],
            statuses=[os_status],
            software_statuses=[software_status] if connection == "conn-b" else [],
        )
    combined_root = tmp_path / "combined"
    publish_combined_inventory_snapshot(roots, combined_root)
    store = DatasetStore(combined_root)
    statuses = store.read_dataset("inventory/software_source_status")
    by_connection = {
        row["requested_scope"]["subscription_connection"][0]: row["state"]
        for row in statuses
    }
    assert by_connection == {"conn-a": "unavailable", "conn-b": "ready"}

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    delta = DeltaWriter()
    software_uri = onelake.table_uri("inventory", "software_observations")
    previous = [{"resource_id": "vm-1", "canonical_identity": "package-1"}]
    delta.write(software_uri, previous, mode=DeltaWriteMode.OVERWRITE, required_columns=())
    version = delta.version(software_uri)
    publisher = InventoryFabricPublisher(
        store, onelake=InventoryOneLakePublisher(onelake, delta_writer=delta)
    )
    publisher.publish(
        {
            "inventory/software_observations": [],
            "inventory/software_source_status": statuses,
        },
        persist_compatibility=False,
    )

    assert delta.read(software_uri) == previous
    assert delta.version(software_uri) == version
    written_statuses = delta.read(onelake.table_uri("inventory", "software_source_status"))
    assert {
        json.loads(row["requested_scope"])["subscription_connection"][0]: row["state"]
        for row in written_statuses
    } == {"conn-a": "unavailable", "conn-b": "stale"}


def test_combined_status_identity_distinguishes_connections(tmp_path: Path) -> None:
    from intelligence.inventory.fabric_contracts import validate_inventory_dataset

    root = _combined_with_statuses(tmp_path, same_subscription=True)
    for name in ("inventory/source_status", "inventory/software_source_status"):
        statuses = DatasetStore(root).read_dataset(name)
        assert validate_inventory_dataset(name, statuses).passed
        assert not validate_inventory_dataset(name, [statuses[0], statuses[0]]).passed


def test_combined_unknown_scope_retains_distinct_redacted_statuses(tmp_path: Path) -> None:
    from api.scope import Scope
    from intelligence.inventory.fabric_contracts import validate_inventory_dataset
    from intelligence.inventory.service import InventoryService

    root = _combined_with_statuses(tmp_path, unknown_scope=True)
    store = DatasetStore(root)
    statuses = store.read_dataset("inventory/software_source_status")
    assert validate_inventory_dataset("inventory/software_source_status", statuses).passed
    assert {
        row["requested_scope"]["subscription_connection"][0] for row in statuses
    } == {"conn-a", "conn-b"}
    service = InventoryService.from_store(store)
    assert service is not None
    status = service.software_collection(Scope.from_mapping({"subscription": ["sub-a"]}))[
        "data"
    ]["source_status"]["logs"]
    assert status["state"] == "partial"
    assert status["error"] == "Inventory source may be incomplete within the requested scope"
    assert status["workspace_count"] is None


def test_single_connection_preserves_unbound_status_scope(tmp_path: Path) -> None:
    os_status, software_status = _status_rows("sub-a", "ready", "", 1)
    root = tmp_path / "source"
    _publish_connection_rows(
        root,
        [_os_row(resource_id="/subscriptions/sub-a/vm", machine_name="vm", observed_at="2026-08-31T10:00:00Z")],
        statuses=[os_status],
        software_statuses=[software_status],
    )
    combined = tmp_path / "combined"
    publish_combined_inventory_snapshot({"conn-a": root}, combined)
    status = DatasetStore(combined).read_dataset("inventory/software_source_status")[0]
    assert status["requested_scope"] == {"subscription": ["sub-a"]}


@pytest.mark.parametrize("has_subscription", [False, True])
@pytest.mark.parametrize("multiple_connections", [False, True])
def test_combine_rejects_status_bound_to_another_connection(
    tmp_path: Path, has_subscription: bool, multiple_connections: bool
) -> None:
    os_status, software_status = _status_rows("sub-a", "ready", "", 1)
    software_status["requested_scope"] = {
        **(software_status["requested_scope"] if has_subscription else {}),
        "subscription_connection": ["conn-b"],
    }
    roots = {"conn-a": tmp_path / "conn-a", "conn-b": tmp_path / "conn-b"}
    _publish_connection_rows(
        roots["conn-a"],
        [
            _os_row(
                resource_id="/subscriptions/sub-a/vm-a",
                machine_name="vm-a",
                observed_at="2026-08-31T10:00:00Z",
            )
        ],
        statuses=[os_status],
        software_statuses=[software_status],
    )
    _publish_connection_rows(
        roots["conn-b"],
        [
            _os_row(
                resource_id="/subscriptions/sub-b/vm-b",
                machine_name="vm-b",
                observed_at="2026-08-31T10:00:00Z",
                connection_id="conn-b",
            )
        ],
    )

    selected_roots = roots if multiple_connections else {"conn-a": roots["conn-a"]}
    with pytest.raises(ValueError, match="bound to another connection"):
        publish_combined_inventory_snapshot(selected_roots, tmp_path / "combined")
    assert DatasetStore(tmp_path / "combined").current_generation() is None


@pytest.mark.parametrize("serialized", [False, True])
def test_status_scope_identity_is_normalized(serialized: bool) -> None:
    from intelligence.inventory.fabric_contracts import validate_inventory_dataset

    status, _ = _status_rows("SUB-A", "ready", "", 1)
    status["requested_scope"] = {
        "subscription": ["SUB-B", "SUB-A"],
        "subscription_connection": ["CONN-A"],
    }
    scope = {
        "subscription_connection": ["conn-a"],
        "subscription": ["sub-a", "sub-b"],
    }
    duplicate = {**status, "requested_scope": json.dumps(scope) if serialized else scope}

    report = validate_inventory_dataset("inventory/source_status", [status, duplicate])
    assert report.rule_counts["duplicates"] == 1


def test_combined_statuses_are_scoped_in_store_and_delta(tmp_path: Path) -> None:
    from api.scope import Scope
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from intelligence.inventory.service import InventoryService
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    combined_root = _combined_with_statuses(tmp_path)
    store = DatasetStore(combined_root)
    os_statuses = store.read_dataset("inventory/source_status")
    software_statuses = store.read_dataset("inventory/software_source_status")
    local_service = InventoryService.from_store(store)
    assert local_service is not None

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path / "lakehouse")
    delta = DeltaWriter()
    InventoryFabricPublisher(
        store, onelake=InventoryOneLakePublisher(onelake, delta_writer=delta)
    ).publish(
        {
            "inventory/source_status": os_statuses,
            "inventory/software_source_status": software_statuses,
        },
        persist_compatibility=False,
    )
    delta_service = InventoryService(
        {
            "source_status": delta.read(onelake.table_uri("inventory", "source_status")),
            "software_source_status": delta.read(
                onelake.table_uri("inventory", "software_source_status")
            ),
        }
    )

    for service in (local_service, delta_service):
        a = service.software_collection(Scope.from_mapping({"subscription": ["sub-a"]}))
        b = service.software_collection(Scope.from_mapping({"subscription": ["sub-b"]}))
        all_sources = service.software_collection(Scope.unrestricted())
        assert a["data"]["source_status"]["logs"]["state"] == "partial"
        assert a["data"]["source_status"]["logs"]["error"] == "private-workspace-a"
        assert a["data"]["source_status"]["logs"]["workspace_count"] == 7
        assert b["data"]["source_status"]["logs"]["state"] == "ready"
        assert b["data"]["source_status"]["logs"]["workspace_count"] == 2
        assert "private-workspace-a" not in str(b)
        assert all_sources["data"]["source_status"]["logs"]["state"] == "partial"
        assert all_sources["data"]["source_status"]["logs"]["workspace_count"] is None
        os_a = service.collection(Scope.from_mapping({"subscription": ["sub-a"]}))
        os_b = service.collection(Scope.from_mapping({"subscription": ["sub-b"]}))
        assert os_a["data"]["source_status"]["azure_vm"]["state"] == "partial"
        assert os_b["data"]["source_status"]["azure_vm"]["state"] == "ready"
        assert "private-workspace-a" not in str(os_b)

    b_scope = Scope.from_mapping({"subscription": ["sub-b"]})
    assert local_service.source_status(scope=b_scope)["azure_vm"]["row_count"] == 1
    assert local_service.resources(b_scope)["data"]["family_availability"]["os"]["row_count"] == 1


@pytest.mark.parametrize(
    ("source_scope", "requested_scope"),
    [
        ({"subscription": ["sub-a", "sub-b"]}, {"subscription": ["sub-a"]}),
        ({"subscription": ["sub-a"]}, {"subscription": ["sub-a"], "environment": ["prod"]}),
        ({}, {"subscription": ["sub-a"]}),
        ("invalid-json", {"subscription": ["sub-a"]}),
    ],
)
def test_partially_authorized_source_status_redacts_scope_details(
    source_scope, requested_scope
) -> None:
    from api.scope import Scope
    from intelligence.inventory.service import InventoryService

    _, status = _status_rows("sub-a", "partial", "private-workspace-b", 7)
    status["requested_scope"] = source_scope
    service = InventoryService({"software_source_status": [status]})

    result = service.software_collection(Scope.from_mapping(requested_scope))
    source = result["data"]["source_status"]["logs"]
    assert source["state"] == "partial"
    assert source["workspace_count"] is None
    assert "private-workspace-b" not in str(result)


def test_unrelated_scope_does_not_inherit_source_status() -> None:
    from api.scope import Scope
    from intelligence.inventory.service import InventoryService

    _, status = _status_rows("sub-a", "partial", "private-workspace-a", 7)
    service = InventoryService({"software_source_status": [status]})

    result = service.software_source_status(
        scope=Scope.from_mapping({"subscription": ["sub-b"]})
    )["logs"]
    assert result["state"] == "unavailable"
    assert result["workspace_count"] is None
    assert "private-workspace-a" not in str(result)


def test_unknown_workspace_count_survives_status_round_trip() -> None:
    from intelligence.inventory.service import InventoryService

    service = InventoryService(
        {"software_source_status": {"logs": {"state": "partial", "workspace_count": None}}}
    )
    assert service.software_source_status()["logs"]["workspace_count"] is None


def test_aggregated_status_is_independent_of_row_order() -> None:
    from intelligence.inventory.service import InventoryService

    _, first = _status_rows("sub-a", "partial", "z-error", 1)
    _, second = _status_rows("sub-b", "partial", "a-error", 2)
    second["observed_at"] = "2026-08-31T10:00:00+00:00"
    forward = InventoryService({"software_source_status": [first, second]})
    reverse = InventoryService({"software_source_status": [second, first]})
    assert forward.software_source_status() == reverse.software_source_status()


def test_merge_keeps_freshest_observed_at_for_same_identity(tmp_path: Path) -> None:
    """Two rows for the same identity from the same connection's dataset
    (e.g. a duplicate/stale row alongside a fresher one within one generation)
    must resolve to the freshest observed_at, not whichever happened to be
    read/merged last."""
    conn_root = tmp_path / "conn-a"
    resource_id = "/subscriptions/sub-1/resourcegroups/rg-1/vm-1"
    _publish_connection_rows(
        conn_root,
        [
            _os_row(
                resource_id=resource_id,
                machine_name="vm-1-stale",
                observed_at="2026-08-31T09:00:00Z",
            ),
            _os_row(
                resource_id=resource_id,
                machine_name="vm-1-fresh",
                observed_at="2026-08-31T10:00:00Z",
            ),
        ],
    )

    result = publish_combined_inventory_snapshot(
        {"conn-a": conn_root}, tmp_path / "combined"
    )

    combined_store = DatasetStore(tmp_path / "combined")
    rows = combined_store.read_dataset("inventory/os_observations")
    assert len(rows) == 1
    assert rows[0]["machine_name"] == "vm-1-fresh"
    assert result["runId"].startswith("inventory-activation-")


def test_combined_inventory_records_verified_acquisition_identity(tmp_path: Path) -> None:
    root = tmp_path / "source"
    source = DatasetStore(root).publish(
        {
            "inventory/os_observations": [
                _os_row(
                    resource_id="/subscriptions/sub-1/vm-1",
                    machine_name="vm-1",
                    observed_at="2026-08-31T10:00:00Z",
                )
            ],
            "inventory/source_status": [],
            "inventory/software_observations": [],
            "inventory/software_source_status": [],
            "inventory/resource_observations": [],
        },
        {},
        {"runId": "source-run", "status": "completed", "subscriptions": ["sub-1"]},
        ontology={},
    )
    combined_root = tmp_path / "combined"
    manifest = publish_combined_inventory_snapshot(
        {"conn-a": root},
        combined_root,
        source_run_ids={"conn-a": source["runId"]},
        source_manifest_hashes={"conn-a": source["integrityHash"]},
        source_connection_identities={
            "conn-a": {"tenantId": "tenant-1", "subscriptionId": "sub-1"}
        },
    )
    verified = DatasetStore(combined_root).verify_generation(manifest["runId"])
    assert verified["inventorySourceProvenance"] == {
        "contract": "inventory-source-provenance/v1",
        "sources": [{
            "connectionId": "conn-a",
            "tenantId": "tenant-1",
            "subscriptionId": "sub-1",
            "runId": source["runId"],
            "manifestIntegrityHash": source["integrityHash"],
        }],
    }


@pytest.mark.parametrize("failure", ["missing_bindings", "wrong_hash", "wrong_subscription"])
def test_combined_inventory_rejects_unbound_acquisition_identity(
    tmp_path: Path, failure: str
) -> None:
    root = tmp_path / "source"
    source = DatasetStore(root).publish(
        {
            "inventory/os_observations": [_os_row(
                resource_id="/subscriptions/sub-1/vm-1",
                machine_name="vm-1",
                observed_at="2026-08-31T10:00:00Z",
            )],
            "inventory/source_status": [],
            "inventory/software_observations": [],
            "inventory/software_source_status": [],
            "inventory/resource_observations": [],
        },
        {},
        {"runId": "source-run", "status": "completed", "subscriptions": ["sub-1"]},
        ontology={},
    )
    kwargs = {
        "source_run_ids": {"conn-a": source["runId"]},
        "source_manifest_hashes": {"conn-a": source["integrityHash"]},
        "source_connection_identities": {
            "conn-a": {
                "tenantId": "tenant-1",
                "subscriptionId": "different" if failure == "wrong_subscription" else "sub-1",
            }
        },
    }
    if failure == "missing_bindings":
        del kwargs["source_run_ids"]
        del kwargs["source_manifest_hashes"]
    elif failure == "wrong_hash":
        kwargs["source_manifest_hashes"] = {"conn-a": "0" * 64}
    with pytest.raises(ValueError):
        publish_combined_inventory_snapshot({"conn-a": root}, tmp_path / "combined", **kwargs)
    assert DatasetStore(tmp_path / "combined").current_generation() is None


def test_merge_does_not_activate_after_source_lease_loss(tmp_path: Path) -> None:
    from storage.locking import LeaseLostError

    row = _os_row(
        resource_id="/subscriptions/sub-1/resourcegroups/rg-1/vm-1",
        machine_name="vm-1",
        observed_at="2026-08-31T10:00:00Z",
    )
    source = tmp_path / "source"
    target = tmp_path / "combined"
    _publish_connection_rows(source, [row])
    _publish_connection_rows(target, [{**row, "machine_name": "previous"}])
    store = DatasetStore(target)
    previous_generation = store.current_generation()
    checks = 0

    def assert_held() -> None:
        nonlocal checks
        checks += 1
        if checks == 2:
            raise LeaseLostError("source lease lost")

    with pytest.raises(LeaseLostError, match="source lease lost"):
        publish_combined_inventory_snapshot(
            {"conn-a": source}, target, assert_lock_held=assert_held
        )

    assert checks == 2
    assert store.current_generation() == previous_generation
    assert store.read_dataset("inventory/os_observations")[0]["machine_name"] == "previous"


def test_merge_rejects_cross_connection_identity_collision(tmp_path: Path) -> None:
    conn_a = tmp_path / "conn-a"
    conn_b = tmp_path / "conn-b"
    shared_resource_id = "/subscriptions/sub-1/resourcegroups/rg-1/vm-shared"
    _publish_connection_rows(
        conn_a,
        [
            _os_row(
                resource_id=shared_resource_id,
                machine_name="vm-a",
                observed_at="2026-08-31T10:00:00Z",
                connection_id="conn-a",
            )
        ],
    )
    _publish_connection_rows(
        conn_b,
        [
            _os_row(
                resource_id=shared_resource_id,
                machine_name="vm-b",
                observed_at="2026-08-31T11:00:00Z",
                connection_id="conn-b",
            )
        ],
    )

    with pytest.raises(ValueError, match="identity collision"):
        publish_combined_inventory_snapshot(
            {"conn-a": conn_a, "conn-b": conn_b}, tmp_path / "combined"
        )


def test_merge_rejects_missing_active_connection_generation(tmp_path: Path) -> None:
    combined_root = tmp_path / "combined"

    with pytest.raises(RuntimeError, match="generation unavailable.*conn-a"):
        publish_combined_inventory_snapshot(
            {"conn-a": tmp_path / "missing-conn-a"},
            combined_root,
        )

    assert DatasetStore(combined_root).current_generation() is None


def test_merge_rejects_all_empty_inventory_without_explicit_authorization(
    tmp_path: Path,
) -> None:
    conn_root = tmp_path / "conn-a"
    _publish_connection_rows(conn_root, [])
    combined_root = tmp_path / "combined"

    with pytest.raises(RuntimeError, match="all-empty combined inventory"):
        publish_combined_inventory_snapshot(
            {"conn-a": conn_root},
            combined_root,
        )

    assert DatasetStore(combined_root).current_generation() is None

    manifest = publish_combined_inventory_snapshot(
        {"conn-a": conn_root},
        combined_root,
        allow_empty=True,
    )
    assert manifest["sourceRunIds"] == ["run-2026-08-31T100000Z"]


def test_carried_forward_software_cannot_mask_empty_primary_combined_snapshot(
    tmp_path: Path,
) -> None:
    conn_root = tmp_path / "conn-a"
    DatasetStore(conn_root).publish(
        {
            "inventory/os_observations": [],
            "inventory/source_status": [],
            "inventory/software_observations": [
                {"resource_id": "vm-1", "canonical_identity": "old-package"}
            ],
            "inventory/software_source_status": [],
            "inventory/resource_observations": [],
        },
        {},
        {"runId": "empty-primary", "status": "completed"},
        ontology={},
    )
    combined_root = tmp_path / "combined"

    with pytest.raises(RuntimeError, match="all-empty combined inventory"):
        publish_combined_inventory_snapshot({"conn-a": conn_root}, combined_root)

    assert DatasetStore(combined_root).current_generation() is None


def test_republish_loads_exact_combined_generation_after_pointer_moves(
    tmp_path: Path,
) -> None:
    from intelligence.inventory.combine import _load_combined_inventory_generation

    conn_root = tmp_path / "conn-a"
    resource_id = "/subscriptions/sub-1/resourcegroups/rg-1/vm-1"
    _publish_connection_rows(
        conn_root,
        [
            _os_row(
                resource_id=resource_id,
                machine_name="vm-1",
                observed_at="2026-08-31T10:00:00Z",
            )
        ],
    )
    combined_root = tmp_path / "combined"
    combined_manifest = publish_combined_inventory_snapshot(
        {"conn-a": conn_root},
        combined_root,
    )

    store = DatasetStore(combined_root)
    store.publish(
        {
            "inventory/os_observations": [],
            "inventory/source_status": [],
            "inventory/software_observations": [],
            "inventory/software_source_status": [],
            "inventory/resource_observations": [],
        },
        {},
        {
            "runId": "unrelated-empty-publication",
            "status": "completed",
            "startedAt": "2026-08-31T11:00:00Z",
        },
        ontology={},
    )

    assert store.read_dataset("inventory/os_observations") == []
    datasets, manifest = _load_combined_inventory_generation(
        store,
        source_run_id=str(combined_manifest["runId"]),
    )

    assert manifest["runId"] == combined_manifest["runId"]
    assert [row["resource_id"] for row in datasets["inventory/os_observations"]] == [
        resource_id
    ]


def test_republish_rechecks_source_lease_before_delta_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fabric.auth import FabricAuthConfig
    from fabric.config import FabricRuntimeConfig
    from intelligence.inventory.combine import republish_combined_snapshot_to_fabric
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriter
    from storage.locking import LeaseLostError
    from storage.onelake_writer import OneLakeWriter

    source = tmp_path / "source"
    _publish_connection_rows(source, [])
    target = tmp_path / "combined"
    manifest = publish_combined_inventory_snapshot(
        {"conn-a": source}, target, allow_empty=True
    )
    lake_root = tmp_path / "lakehouse"
    config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=target,
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_onelake_root=lake_root,
    )
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: config)
    monkeypatch.setattr(InventoryOneLakePublisher, "has_primary_rows", lambda _self: False)
    original_exists = DeltaWriter.exists
    lost = False

    def exists_after_loss(writer, uri):
        nonlocal lost
        result = original_exists(writer, uri)
        lost = True
        return result

    def assert_held() -> None:
        if lost:
            raise LeaseLostError("source lease lost during Delta preflight")

    monkeypatch.setattr(DeltaWriter, "exists", exists_after_loss)
    with pytest.raises(LeaseLostError, match="source lease lost during Delta preflight"):
        republish_combined_snapshot_to_fabric(
            target, "fabric.yaml",
            source_run_id=manifest["runId"],
            assert_lock_held=assert_held,
        )

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=lake_root)
    uri = onelake.table_uri("inventory", "software_observations")
    assert lost
    assert not original_exists(DeltaWriter(), uri)


def test_product_sql_visibility_waits_and_keeps_source_lease(monkeypatch):
    from intelligence.inventory.combine import _wait_for_product_sql_visibility

    sleeps = []
    guards = []
    checks = iter([False, False, True])
    monkeypatch.setattr("intelligence.inventory.combine.time.sleep", sleeps.append)
    _wait_for_product_sql_visibility(
        "generation",
        lambda generation: next(checks),
        attempts=3,
        lease_guard=lambda: guards.append(True),
    )
    assert sleeps == [1, 2]
    assert len(guards) == 3


def test_inventory_sql_endpoint_uses_config_when_lakehouse_metadata_is_incomplete():
    from fabric.auth import FabricAuthConfig
    from fabric.config import FabricRuntimeConfig, SqlEndpointRuntimeConfig
    from intelligence.inventory.combine import _inventory_sql_endpoint

    config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=Path("/unused"),
        table_schema="live_schema",
        sql_endpoint=SqlEndpointRuntimeConfig(
            server="configured-server", database="configured-db", schema="configured_schema"
        ),
    )
    assert _inventory_sql_endpoint(
        {"displayName": "lakehouse", "properties": {"sqlEndpointProperties": {}}}, config
    ) == {
        "server": "configured-server", "database": "configured-db", "schema": "configured_schema"
    }
    assert _inventory_sql_endpoint(
        {"properties": {"sqlEndpointProperties": {
            "connectionString": "live-server", "id": "live-db"
        }}}, config
    ) == {"server": "live-server", "database": "live-db", "schema": "live_schema"}


def test_product_sql_visibility_exhaustion_fails_explicitly(monkeypatch):
    from fabric.product_publisher import ProductPublicationSafetyError
    from intelligence.inventory.combine import _wait_for_product_sql_visibility

    class NotVisible:
        last_failure = "row-count mismatch in inventory_os_observations_product_v1: expected=3, observed=2"

        def __call__(self, _generation):
            return False

    monkeypatch.setattr("intelligence.inventory.combine.time.sleep", lambda _seconds: None)
    with pytest.raises(
        ProductPublicationSafetyError,
        match="SQL visibility.*row-count mismatch.*expected=3, observed=2",
    ):
        _wait_for_product_sql_visibility("generation", NotVisible(), attempts=2)


def test_product_sql_visibility_stops_if_source_lease_is_lost(monkeypatch):
    from intelligence.inventory.combine import _wait_for_product_sql_visibility
    from storage.locking import LeaseLostError

    calls = []

    def guard():
        if calls:
            raise LeaseLostError("source lease lost")

    def not_visible(_generation):
        calls.append(True)
        return False

    monkeypatch.setattr("intelligence.inventory.combine.time.sleep", lambda _seconds: None)
    with pytest.raises(LeaseLostError, match="source lease lost"):
        _wait_for_product_sql_visibility(
            "generation", not_visible, attempts=3, lease_guard=guard
        )
    assert len(calls) == 1


def test_product_sql_visibility_reports_verification_errors_before_promotion():
    from fabric.product_publisher import ProductPublicationSafetyError
    from intelligence.inventory.combine import _wait_for_product_sql_visibility
    from intelligence.inventory.query_adapter import InventoryQueryUnavailableError

    def unavailable(_generation):
        raise InventoryQueryUnavailableError("manifest unavailable")

    with pytest.raises(ProductPublicationSafetyError, match="failed before promotion"):
        _wait_for_product_sql_visibility("generation", unavailable, attempts=1)


def test_combined_fabric_publication_promotes_verified_inventory_product(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import fabric.telemetry as telemetry_module
    import intelligence.inventory.fabric_publication as publication_module
    from fabric.auth import FabricAuthConfig
    from fabric.config import FabricRuntimeConfig
    from fabric.product_publisher import (
        FabricProductPublisher,
        ProductPublicationSafetyError,
    )
    from fabric.sync_service import FabricSyncService
    from fabric.telemetry import FabricMetrics
    from intelligence.inventory.combine import (
        publish_combined_inventory_product,
        republish_combined_snapshot_to_fabric,
    )
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )
    from intelligence.inventory.models import SoftwareObservation
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.datasets import AuthoritativeDatasetPublisher

    source = tmp_path / "source"
    os_status, software_status = _status_rows("sub-1", "ready", "", 0)
    _publish_connection_rows(
        source,
        [
            {
                "resource_id": "/subscriptions/sub-1/resourcegroups/rg-1/vm-1",
                "machine_name": "vm-1",
                "source_type": "azure_vm",
                "os_name": "Ubuntu",
                "os_version": "22.04",
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "environment": "prod",
                "observed_at": "2026-08-31T10:00:00Z",
                "evidence": [],
                "source_status": "ready",
                "lifecycle_status": "Unknown",
                "support_end": None,
                "days_remaining": None,
                "review_required": False,
                "query_version": "inventory-native-vm-os-v1",
                "os_type": "Linux",
                "image_publisher": "",
                "image_offer": "",
                "image_sku": "",
                "image_version": "",
                "computer_name": "vm-1",
                "machine_status": "running",
                "support_channel": "",
                "lifecycle_evidence": [],
            }
        ],
        statuses=[os_status],
        software_statuses=[software_status],
        software_rows=[
            SoftwareObservation.from_mapping({
                "software_name": "example",
                "software_version": "1",
                "canonical_identity": "example|1",
                "resource_id": "/subscriptions/sub-1/resourcegroups/rg-1/vm-1",
                "machine_name": "vm-1",
                "source_computer_id": "computer-1",
                "source_type": "azure_vm",
                "join_status": "linked",
                "subscription_id": "sub-1",
                "resource_group": "rg-1",
                "environment": "prod",
                "observed_at": "2026-08-31T10:00:00Z",
            }).to_dict()
        ],
    )
    target = tmp_path / "combined"
    manifest = publish_combined_inventory_snapshot({"conn-a": source}, target)
    lake_root = tmp_path / "lakehouse"
    config = FabricRuntimeConfig(
        auth=FabricAuthConfig(mode="managed_identity"),
        source_data_root=target,
        workspace_id="workspace",
        lakehouse_id="lakehouse",
        local_onelake_root=lake_root,
    )
    monkeypatch.setattr(FabricRuntimeConfig, "load", lambda _path: config)
    monkeypatch.setattr(
        InventoryOneLakePublisher, "has_primary_rows", lambda _self: False
    )

    class Instrument:
        def __init__(self):
            self.records = []

        def record(self, value, attributes=None):
            self.records.append((value, dict(attributes or {})))

        add = record

    class Meter:
        def __init__(self):
            self.instruments = {}

        def create_counter(self, name, **_kwargs):
            return self.instruments.setdefault(name, Instrument())

        def create_histogram(self, name, **_kwargs):
            return self.create_counter(name)

    meter = Meter()
    metrics = FabricMetrics(meter=meter)
    monkeypatch.setattr(telemetry_module, "FabricMetrics", lambda: metrics)
    events = meter.instruments["fabric.inventory.product.events"].records

    def fail_projection(*_args, **_kwargs):
        raise ValueError("projection failed")

    with monkeypatch.context() as patch:
        patch.setattr(publication_module, "build_inventory_domain_product", fail_projection)
        with pytest.raises(ValueError, match="projection failed"):
            republish_combined_snapshot_to_fabric(
                target, "fabric.yaml", source_run_id=manifest["runId"]
            )
    assert (1, {"phase": "projection", "outcome": "not_completed"}) in events
    events.clear()
    result = republish_combined_snapshot_to_fabric(
        target,
        "fabric.yaml",
        source_run_id=manifest["runId"],
    )

    publisher = FabricProductPublisher(
        DatasetStore(target),
        product_name="inventory",
        table_contracts=inventory_product_table_contracts(),
    )
    pointer = publisher.read_pointer().pointer
    assert pointer is not None
    assert pointer.active_generation == manifest["runId"]
    assert result["inventoryProduct"]["generationId"] == manifest["runId"]
    assert {
        event["phase"] for _, event in events if event["outcome"] == "completed"
    } == {"projection", "stage", "verification", "pointer", "publication"}
    assert meter.instruments["fabric.inventory.product.tables"].records == [
        (5, {"kind": "declared"}), (5, {"kind": "verified"})
    ]
    assert "sub-1" not in repr([item.records for item in meter.instruments.values()])
    product_manifest = publisher.read_manifest(manifest["runId"])
    assert product_manifest.product_hash == result["inventoryProduct"]["productHash"]
    assert len(product_manifest.tables) == 5
    staged_tables = [
        publisher._read_table(table, manifest["runId"])
        for table in product_manifest.tables
    ]
    assert all(len(table.rows()) == entry.row_count
               for table, entry in zip(staged_tables, product_manifest.tables))
    assert [
        row["product_generation_id"]
        for row in next(
            table for table in staged_tables
            if table.logical_name == "inventory/os_observations"
        ).rows()
    ] == [manifest["runId"]]

    product_only_manifest = publish_combined_inventory_snapshot({"conn-a": source}, target)
    with monkeypatch.context() as patch:
        patch.setattr(
            publication_module.InventoryFabricPublisher,
            "publish",
            lambda *_args, **_kwargs: pytest.fail("compatibility publisher was called"),
        )
        patch.setattr(
            FabricSyncService,
            "sync",
            lambda *_args, **_kwargs: pytest.fail("broad Fabric sync was called"),
        )
        product_only = publish_combined_inventory_product(
            target, "fabric.yaml", source_run_id=product_only_manifest["runId"]
        )
    product_only_pointer = publisher.read_pointer().pointer
    assert product_only_pointer is not None
    assert product_only_pointer.active_generation == product_only_manifest["runId"]
    assert product_only["status"] == "completed"
    assert product_only["sourceRunId"] == product_only_manifest["runId"]
    assert set(product_only["fabricTables"]) == {
        table.physical_name
        for table in publisher.read_manifest(product_only_manifest["runId"]).tables
    }
    assert len(product_only["fabricTables"]) == 5

    failed_manifest = publish_combined_inventory_snapshot({"conn-a": source}, target)
    original_promote = AuthoritativeDatasetPublisher.conditional_promote

    def commit_then_lose_response(pointer, **kwargs):
        promoted = original_promote(pointer, **kwargs)
        if pointer.publisher_identity == "inventory-product":
            raise OSError("simulated lost inventory promotion response")
        return promoted

    monkeypatch.setattr(
        AuthoritativeDatasetPublisher,
        "conditional_promote",
        commit_then_lose_response,
    )
    with pytest.raises(ProductPublicationSafetyError, match="outcome is uncertain"):
        republish_combined_snapshot_to_fabric(
            target, "fabric.yaml", source_run_id=failed_manifest["runId"]
        )
    assert (1, {"phase": "pointer", "outcome": "not_completed"}) in events
    assert (1, {"phase": "publication", "outcome": "not_completed"}) in events
    monkeypatch.setattr(
        AuthoritativeDatasetPublisher, "conditional_promote", original_promote
    )

    class BrokenInstrument:
        def record(self, *_args, **_kwargs):
            raise RuntimeError("sensitive metric exporter error")

    metrics.inventory_product_duration = BrokenInstrument()
    metrics.inventory_product_tables = BrokenInstrument()
    recovered_manifest = publish_combined_inventory_snapshot({"conn-a": source}, target)
    recovered_result = republish_combined_snapshot_to_fabric(
        target, "fabric.yaml", source_run_id=recovered_manifest["runId"]
    )
    recovered_pointer = publisher.read_pointer().pointer
    assert recovered_pointer is not None
    assert recovered_pointer.active_generation == recovered_manifest["runId"]
    assert recovered_pointer.prior_generation == failed_manifest["runId"]
    assert "Inventory product telemetry recording failed" in caplog.text
    assert "sensitive metric exporter error" not in caplog.text
    assert recovered_result["inventoryProduct"]["generationId"] == recovered_manifest["runId"]

def test_republish_rejects_generation_that_does_not_match_manifest(
    tmp_path: Path,
) -> None:
    from intelligence.inventory.combine import _load_combined_inventory_generation

    conn_root = tmp_path / "conn-a"
    _publish_connection_rows(
        conn_root,
        [
            _os_row(
                resource_id="/subscriptions/sub-1/resourcegroups/rg-1/vm-1",
                machine_name="vm-1",
                observed_at="2026-08-31T10:00:00Z",
            )
        ],
    )
    combined_root = tmp_path / "combined"
    manifest = publish_combined_inventory_snapshot(
        {"conn-a": conn_root},
        combined_root,
    )
    store = DatasetStore(combined_root)
    generation = Path(store.generation_path(str(manifest["runId"])) or "")
    (generation / "inventory" / "os_observations.jsonl").unlink()

    with pytest.raises(RuntimeError, match="does not match its manifest"):
        _load_combined_inventory_generation(
            store,
            source_run_id=str(manifest["runId"]),
        )


def test_combine_pins_each_connection_generation_when_pointer_moves(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import intelligence.inventory.combine as combine_module

    conn_root = tmp_path / "conn-a"
    resource_id = "/subscriptions/sub-1/resourcegroups/rg-1/vm-1"
    _publish_connection_rows(
        conn_root,
        [
            _os_row(
                resource_id=resource_id,
                machine_name="vm-1",
                observed_at="2026-08-31T10:00:00Z",
            )
        ],
    )
    original_read_manifest = combine_module._read_manifest
    pointer_moved = False

    def read_manifest_then_move_pointer(store, *, generation=None):
        nonlocal pointer_moved
        manifest = original_read_manifest(store, generation=generation)
        if not pointer_moved:
            pointer_moved = True
            store.publish(
                {
                    "inventory/os_observations": [],
                    "inventory/source_status": [],
                    "inventory/software_observations": [],
                    "inventory/software_source_status": [],
                    "inventory/resource_observations": [],
                },
                {},
                {
                    "runId": "newer-empty-connection-run",
                    "status": "completed",
                    "startedAt": "2026-08-31T11:00:00Z",
                },
                ontology={},
            )
        return manifest

    monkeypatch.setattr(
        combine_module, "_read_manifest", read_manifest_then_move_pointer
    )

    publish_combined_inventory_snapshot(
        {"conn-a": conn_root},
        tmp_path / "combined",
    )

    rows = DatasetStore(tmp_path / "combined").read_dataset("inventory/os_observations")
    assert [row["resource_id"] for row in rows] == [resource_id]


def test_combine_rejects_tampered_connection_status_with_same_row_count(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    _, software_status = _status_rows("sub-a", "partial", "workspace failed", 1)
    _publish_connection_rows(
        root,
        [_os_row(resource_id="/subscriptions/sub-a/vm", machine_name="vm", observed_at="2026-08-31T10:00:00Z")],
        software_statuses=[software_status],
    )
    generation = Path(str(DatasetStore(root).current_generation()))
    (generation / "inventory" / "software_source_status.jsonl").write_text(
        json.dumps({**software_status, "state": "ready", "error": ""}) + "\n"
    )

    with pytest.raises(ValueError, match="integrity hash mismatch"):
        publish_combined_inventory_snapshot({"conn-a": root}, tmp_path / "combined")
    assert DatasetStore(tmp_path / "combined").current_generation() is None


def test_combine_uses_explicit_inventory_run_after_pointer_moves(tmp_path: Path) -> None:
    conn_root = tmp_path / "conn-a"
    resource_id = "/subscriptions/sub-1/resourcegroups/rg-1/vm-1"
    old_row = _os_row(
        resource_id=resource_id,
        machine_name="original",
        observed_at="2026-08-31T10:00:00Z",
    )
    new_row = {**old_row, "machine_name": "concurrent"}
    _publish_connection_rows(conn_root, [old_row])
    _publish_connection_rows(
        conn_root, [new_row], observed_at="2026-08-31T11:00:00Z"
    )

    combined_root = tmp_path / "combined"
    manifest = publish_combined_inventory_snapshot(
        {"conn-a": conn_root},
        combined_root,
        source_run_ids={"conn-a": "run-2026-08-31T100000Z"},
    )

    assert manifest["sourceRunIds"] == ["run-2026-08-31T100000Z"]
    assert DatasetStore(combined_root).read_dataset("inventory/os_observations") == [
        old_row
    ]


def test_combine_rejects_reused_inventory_run_with_different_manifest(
    tmp_path: Path,
) -> None:
    conn_root = tmp_path / "conn-a"
    row = _os_row(
        resource_id="/subscriptions/sub-1/resourcegroups/rg-1/vm-1",
        machine_name="original",
        observed_at="2026-08-31T10:00:00Z",
    )
    _publish_connection_rows(conn_root, [row])
    acquired = _publish_connection_rows(conn_root, [{**row, "machine_name": "new"}])
    combined_root = tmp_path / "combined"

    with pytest.raises(ValueError, match="source run manifest"):
        publish_combined_inventory_snapshot(
            {"conn-a": conn_root},
            combined_root,
            source_run_ids={"conn-a": acquired["runId"]},
            source_manifest_hashes={"conn-a": acquired["integrityHash"]},
        )

    assert DatasetStore(combined_root).current_generation() is None


@pytest.mark.parametrize(
    "source_runs", [{}, {"conn-a": ""}, {"conn-a": "run", "extra": "run"}]
)
def test_combine_rejects_unbound_inventory_runs(
    tmp_path: Path, source_runs: dict[str, str]
) -> None:
    conn_root = tmp_path / "conn-a"
    _publish_connection_rows(conn_root, [])
    combined_root = tmp_path / "combined"

    with pytest.raises(ValueError, match="source run"):
        publish_combined_inventory_snapshot(
            {"conn-a": conn_root},
            combined_root,
            allow_empty=True,
            source_run_ids=source_runs,
        )

    assert DatasetStore(combined_root).current_generation() is None


def test_republish_rejects_same_count_tampering_of_combined_inventory(
    tmp_path: Path,
) -> None:
    import json

    from intelligence.inventory.combine import read_combined_inventory_snapshot

    conn_root = tmp_path / "conn-a"
    row = _os_row(
        resource_id="/subscriptions/sub-1/resourcegroups/rg-1/vm-1",
        machine_name="original",
        observed_at="2026-08-31T10:00:00Z",
    )
    _publish_connection_rows(conn_root, [row])
    combined_root = tmp_path / "combined"
    manifest = publish_combined_inventory_snapshot({"conn-a": conn_root}, combined_root)
    generation = DatasetStore(combined_root).generation_path(str(manifest["runId"]))
    assert generation is not None
    artifact = generation / "inventory" / "os_observations.jsonl"
    altered = json.loads(artifact.read_text())
    altered["machine_name"] = "tampered"
    artifact.write_text(json.dumps(altered) + "\n")

    with pytest.raises(RuntimeError, match="does not match its manifest") as captured:
        read_combined_inventory_snapshot(
            combined_root, source_run_id=str(manifest["runId"])
        )
    assert "integrity hash mismatch" in str(captured.value.__cause__)
