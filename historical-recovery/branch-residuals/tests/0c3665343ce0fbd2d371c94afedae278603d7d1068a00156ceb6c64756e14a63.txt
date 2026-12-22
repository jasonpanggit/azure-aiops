from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from deltalake import DeltaTable

from intelligence.inventory.models import SOURCE_STATES

EXPECTED_CONTRACTS = {
    "inventory/os_observations": "inventory_os_observations",
    "inventory/source_status": "inventory_source_status",
    "inventory/software_observations": "inventory_software_observations",
    "inventory/software_source_status": "inventory_software_source_status",
}

MACHINE_KEYS = {
    "computer_name",
    "days_remaining",
    "environment",
    "evidence",
    "image_offer",
    "image_publisher",
    "image_sku",
    "image_version",
    "lifecycle_evidence",
    "lifecycle_status",
    "machine_name",
    "machine_status",
    "observed_at",
    "os_name",
    "os_type",
    "os_version",
    "query_version",
    "resource_group",
    "resource_id",
    "review_required",
    "source_status",
    "source_type",
    "subscription_id",
    "support_channel",
    "support_end",
}

OS_STATUS_KEYS = {
    "error",
    "observed_at",
    "query_version",
    "requested_scope",
    "row_count",
    "run_id",
    "source_type",
    "state",
}

SOFTWARE_STATUS_KEYS = {
    "error",
    "observed_at",
    "query_version",
    "requested_scope",
    "row_count",
    "source_type",
    "state",
    "workspace_count",
}

SOFTWARE_KEYS = {
    "canonical_identity",
    "canonical_name",
    "canonical_version",
    "computer",
    "environment",
    "evidence",
    "join_status",
    "machine_name",
    "mapping_confidence",
    "mapping_id",
    "mapping_method",
    "mapping_provenance",
    "mapping_revision",
    "mapping_source_timestamp",
    "mapping_status",
    "observed_at",
    "publisher",
    "raw_identity",
    "raw_software_name",
    "raw_software_version",
    "resource_group",
    "resource_id",
    "resource_join_status",
    "software_name",
    "software_type",
    "software_version",
    "source_computer_id",
    "source_type",
    "subscription_id",
    "time_generated",
}


def test_inventory_contract_maps_every_logical_dataset_to_fabric_table() -> None:
    from intelligence.inventory.fabric_contracts import INVENTORY_FABRIC_CONTRACTS

    assert EXPECTED_CONTRACTS.items() <= {
        logical_name: contract.table_name
        for logical_name, contract in INVENTORY_FABRIC_CONTRACTS.items()
    }.items()


@pytest.mark.parametrize(
    ("logical_name", "expected_fields"),
    [
        ("inventory/os_observations", MACHINE_KEYS),
        ("inventory/source_status", OS_STATUS_KEYS),
        ("inventory/software_observations", SOFTWARE_KEYS),
        ("inventory/software_source_status", SOFTWARE_STATUS_KEYS),
    ],
)
def test_inventory_contract_schemas_cover_characterized_row_keys(
    logical_name: str, expected_fields: set[str]
) -> None:
    from fabric.schema_registry import schema_for
    from intelligence.inventory.fabric_contracts import contract_for_logical_name

    contract = contract_for_logical_name(logical_name)

    assert expected_fields <= set(schema_for(contract.table_name).names)


def test_inventory_contract_quality_rejects_invalid_required_and_status_rows() -> None:
    from intelligence.inventory.fabric_contracts import (
        validate_inventory_dataset,
    )

    missing = validate_inventory_dataset(
        "inventory/os_observations",
        [
            {
                "machine_name": "vm-1",
                "source_type": "azure_vm",
                "source_status": "ready",
            }
        ],
    )
    invalid_state = validate_inventory_dataset(
        "inventory/source_status",
        [
            {
                "source_type": "azure_vm",
                "state": "invented",
                "observed_at": "2026-08-25T12:00:00+00:00",
                "query_version": "inventory-native-vm-os-v1",
                "row_count": 1,
                "error": "",
                "run_id": "run-1",
                "requested_scope": {"subscription": ["sub-a"]},
            }
        ],
    )

    assert any(failure["rule"] == "required_fields" for failure in missing.failures)
    assert any(failure["rule"] == "source_state" for failure in invalid_state.failures)


def test_inventory_publisher_validates_every_dataset_before_writing(
    tmp_path: Path,
) -> None:
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.datasets import DatasetStore

    onelake = Mock(spec=InventoryOneLakePublisher)
    publisher = InventoryFabricPublisher(DatasetStore(tmp_path), onelake=onelake)
    valid_status = {
        "source_type": "azure_vm",
        "state": "ready",
        "observed_at": "2026-08-25T12:00:00+00:00",
        "query_version": "inventory-native-vm-os-v1",
        "row_count": 1,
        "error": "",
        "run_id": "run-1",
        "requested_scope": {"subscription": ["sub-a"]},
    }

    with pytest.raises(ValueError, match="quality validation failed"):
        publisher.publish(
            {
                "inventory/source_status": [valid_status],
                "inventory/software_source_status": [{**valid_status, "state": "invented"}],
            },
            persist_compatibility=False,
        )

    onelake.publish_table.assert_not_called()
    assert publisher.fabric_tables == {}


def test_software_source_status_round_trips_through_delta(tmp_path: Path) -> None:
    from api.scope import Scope
    from intelligence.inventory.fabric_contracts import contract_for_logical_name
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from intelligence.inventory.service import InventoryService
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    delta = DeltaWriter()
    publisher = InventoryOneLakePublisher(onelake, delta_writer=delta)
    publisher.publish_table(
        contract_for_logical_name("inventory/software_source_status"),
        [
            {
                "source_type": "logs",
                "state": "partial",
                "observed_at": "2026-11-02T14:32:23Z",
                "query_version": "inventory-software-v1",
                "row_count": 1,
                "error": "workspace query incomplete",
                "workspace_count": 2,
                "requested_scope": {"subscription": ["sub-a"]},
            }
        ],
    )
    rows = delta.read(onelake.table_uri("inventory", "software_source_status"))
    result = InventoryService({"software_source_status": rows}).software_collection(
        Scope.unrestricted()
    )

    status = result["data"]["source_status"]["logs"]
    assert status["state"] == "partial"
    assert status["error"] == "workspace query incomplete"
    assert status["workspace_count"] == 2
    assert any("partial" in warning for warning in result["warnings"])


def test_inventory_onelake_detects_existing_primary_rows(tmp_path: Path) -> None:
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.datasets import DatasetStore
    from storage.delta_writer import DeltaWriteMode, DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    delta = DeltaWriter()
    publisher = InventoryOneLakePublisher(onelake, delta_writer=delta)

    assert publisher.has_primary_rows() is False
    delta.write(
        onelake.table_uri("inventory", "software_observations"),
        [{"resource_id": "vm-1", "canonical_identity": "package-1"}],
        mode=DeltaWriteMode.OVERWRITE,
        required_columns=(),
    )
    assert publisher.has_primary_rows() is True
    target_uri = onelake.table_uri("inventory", "software_observations")
    before_version = delta.version(target_uri)
    fabric_publisher = InventoryFabricPublisher(
        DatasetStore(tmp_path / "source"), onelake=publisher
    )
    with pytest.raises(RuntimeError, match="all-empty"):
        fabric_publisher.publish(
            {
                "inventory/os_observations": [],
                "inventory/resource_observations": [],
            },
            persist_compatibility=False,
        )
    assert delta.version(target_uri) == before_version
    assert delta.read(target_uri) == [
        {"resource_id": "vm-1", "canonical_identity": "package-1"}
    ]


def test_unreadable_primary_inventory_is_not_treated_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    log_dir = Path(onelake.table_uri("inventory", "os_observations")) / "_delta_log"
    log_dir.mkdir(parents=True)
    delta = DeltaWriter()
    monkeypatch.setattr(delta, "exists", lambda _uri: False)

    with pytest.raises(RuntimeError, match="Delta log is unreadable"):
        InventoryOneLakePublisher(onelake, delta_writer=delta).has_primary_rows()


def test_inaccessible_primary_inventory_is_not_treated_as_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from azure.core.exceptions import HttpResponseError

    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    client = Mock()
    directory = client.get_file_system_client.return_value.get_directory_client.return_value
    directory.get_directory_properties.side_effect = HttpResponseError("access denied")
    onelake = OneLakeWriter("workspace", "lakehouse", service_client=client)
    delta = DeltaWriter()
    monkeypatch.setattr(delta, "exists", lambda _uri: False)

    with pytest.raises(HttpResponseError, match="access denied"):
        InventoryOneLakePublisher(onelake, delta_writer=delta).has_primary_rows()


def test_empty_inventory_can_bootstrap_real_delta_tables(tmp_path: Path) -> None:
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.datasets import DatasetStore
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    delta = DeltaWriter()
    publisher = InventoryFabricPublisher(
        DatasetStore(tmp_path / "source"),
        onelake=InventoryOneLakePublisher(onelake, delta_writer=delta),
    )
    datasets = {
        "inventory/os_observations": [],
        "inventory/source_status": [],
        "inventory/software_observations": [],
        "inventory/software_source_status": [],
        "inventory/resource_observations": [],
    }

    result = publisher.publish(datasets, persist_compatibility=False)

    assert result["status"] == "completed"
    for name in datasets:
        uri = onelake.table_uri("inventory", name.removeprefix("inventory/"))
        assert delta.exists(uri)
        rows = delta.read(uri)
        if name == "inventory/software_source_status":
            assert rows[0]["state"] == "unavailable"
            assert "missing" in rows[0]["error"].lower()
        else:
            assert rows == []


@pytest.mark.parametrize("existing", [False, True])
def test_inventory_delta_commit_rechecks_lease_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.datasets import DatasetStore
    from storage.delta_writer import DeltaWriter
    from storage.locking import LeaseLostError
    from storage.onelake_writer import OneLakeWriter

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    delta = DeltaWriter()
    publisher = InventoryFabricPublisher(
        DatasetStore(tmp_path / "source"),
        onelake=InventoryOneLakePublisher(onelake, delta_writer=delta),
    )
    datasets = {"inventory/source_status": []}
    uri = onelake.table_uri("inventory", "source_status")
    if existing:
        publisher.publish(datasets, persist_compatibility=False)
        version = delta.version(uri)

    original_exists = delta.exists
    expired = False

    def exists_after_expiry(table_uri):
        nonlocal expired
        result = original_exists(table_uri)
        expired = True
        return result

    def assert_held():
        if expired:
            raise LeaseLostError("test lease expired during Delta preflight")

    monkeypatch.setattr(delta, "exists", exists_after_expiry)
    with pytest.raises(LeaseLostError, match="expired during Delta preflight"):
        publisher.publish(
            datasets,
            persist_compatibility=False,
            assert_lock_held=assert_held,
        )

    assert original_exists(uri) is existing
    if existing:
        assert delta.version(uri) == version


@pytest.mark.parametrize("existing", [False, True])
def test_inventory_publication_rejects_delayed_older_snapshot(
    tmp_path: Path, existing: bool,
) -> None:
    from deltalake.exceptions import DeltaError

    from intelligence.inventory.fabric_contracts import INVENTORY_FABRIC_CONTRACTS
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from storage.delta_writer import DeltaWriter
    from storage.onelake_writer import OneLakeWriter

    onelake = OneLakeWriter("workspace", "lakehouse", local_root=tmp_path)
    delta = DeltaWriter(max_attempts=1)
    publisher = InventoryOneLakePublisher(onelake, delta_writer=delta)
    contract = INVENTORY_FABRIC_CONTRACTS["inventory/source_status"]
    newer = {
        "source_type": "arg",
        "state": "ready",
        "observed_at": "2026-01-01",
        "query_version": "1",
        "row_count": 1,
        "error": "",
        "run_id": "newer",
        "requested_scope": "",
    }
    if existing:
        publisher.publish_table(contract, [newer])

    def publish_newer() -> None:
        publisher.publish_table(
            contract,
            [newer],
            before_commit=lambda: None,
            preserve_existing=existing,
        )

    with pytest.raises(DeltaError):
        publisher.publish_table(
            contract,
            [{**newer, "run_id": "older"}],
            before_commit=publish_newer,
        )

    uri = onelake.table_uri("inventory", "source_status")
    assert delta.read(uri)[0]["run_id"] == "newer"


def test_inventory_contract_rejects_duplicate_identity_and_assessment_fields() -> None:
    from intelligence.inventory.fabric_contracts import (
        validate_inventory_dataset,
    )

    base = {
        "resource_id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-1",
        "machine_name": "vm-1",
        "source_type": "azure_vm",
        "os_name": "Windows",
        "os_version": "Unknown",
        "subscription_id": "sub-a",
        "resource_group": "rg",
        "environment": "prod",
        "observed_at": "2026-08-25T12:00:00+00:00",
        "evidence": [],
        "source_status": "ready",
        "lifecycle_status": "Unknown",
        "support_end": None,
        "days_remaining": None,
        "review_required": False,
        "query_version": "inventory-native-vm-os-v1",
        "os_type": "Windows",
        "image_publisher": "",
        "image_offer": "",
        "image_sku": "",
        "image_version": "",
        "computer_name": "",
        "machine_status": "",
        "support_channel": "",
        "lifecycle_evidence": [],
    }

    duplicate = validate_inventory_dataset("inventory/os_observations", [base, dict(base)])
    assessment = validate_inventory_dataset(
        "inventory/os_observations",
        [{**base, "vulnerability_count": 3}],
    )

    assert any(failure["rule"] == "duplicates" for failure in duplicate.failures)
    assert any(failure["rule"] == "assessment_fields" for failure in assessment.failures)
    assert SOURCE_STATES == {"ready", "partial", "stale", "degraded", "unavailable"}


def test_standalone_inventory_refresh_publishes_os_rows_without_aiops_sync(tmp_path) -> None:
    from inventory_harness import refresh_inventory

    from intelligence.inventory.fabric_contracts import fabric_table_for_logical_name
    from intelligence.inventory.service import InventoryService
    from onboarding.ingestion_storage import DatasetStore

    manifest = refresh_inventory(tmp_path)
    store = DatasetStore(tmp_path)
    service = InventoryService.from_store(store)

    assert service is not None
    assert store.read_dataset("inventory/os_observations")
    assert manifest["fabricTables"]["inventory/os_observations"] == fabric_table_for_logical_name(
        "inventory/os_observations"
    )


def test_inventory_refresh_writes_arg_and_law_rows_to_onelake_delta_tables(tmp_path) -> None:
    from inventory_harness import _InventorySource, _LogsSource

    from intelligence.inventory.fabric_publication import InventoryFabricPublisher
    from intelligence.inventory.onelake_publication import InventoryOneLakePublisher
    from intelligence.inventory.pipeline import InventoryPipeline
    from onboarding.config import ConnectorConfig
    from storage.datasets import DatasetStore
    from storage.onelake_writer import OneLakeWriter

    fixture = json.loads((Path(__file__).parent / "fixtures" / "mock_inventory_arg.json").read_text())
    fixture.setdefault("inventory_log_analytics_workspaces", [{"workspaceId": "workspace-1"}])
    software_rows = json.loads(
        (Path(__file__).parent / "fixtures" / "mock_configurationdata.json").read_text()
    )
    lakehouse_root = tmp_path / "lakehouse"
    config = ConnectorConfig(
        output_dir=tmp_path / "compat",
        subscriptions=("sub-a", "sub-b"),
        connection_context={"connection_id": "connection-1"},
        cost_management_enabled=False,
    )
    publisher = InventoryFabricPublisher(
        DatasetStore(config.output_dir),
        onelake=InventoryOneLakePublisher(
            OneLakeWriter("workspace", "lakehouse", local_root=lakehouse_root)
        ),
    )

    result = InventoryPipeline(
        config,
        source=_InventorySource(fixture),
        logs_client=_LogsSource(software_rows),
        publisher=publisher,
    ).refresh()

    assert set(result.manifest["fabricTableWrites"]) >= {
        "inventory_os_observations",
        "inventory_software_observations",
        "inventory_resource_observations",
        "inventory_software_source_status",
    }
    assert (
        DeltaTable(str(lakehouse_root / "Tables" / "inventory_os_observations"))
        .to_pyarrow_table()
        .num_rows
        > 0
    )
    assert (
        DeltaTable(str(lakehouse_root / "Tables" / "inventory_software_observations"))
        .to_pyarrow_table()
        .num_rows
        > 0
    )
