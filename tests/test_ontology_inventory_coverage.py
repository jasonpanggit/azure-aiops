from __future__ import annotations

import asyncio
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from intelligence.vulnerability.acquisition import (
    AcquisitionFailure,
    AcquisitionFailureCode,
    AcquisitionSuccess,
    PagingProof,
    safe_error_summary,
)
from onboarding.arg_partitioning import HASH_PARTITION_ALGORITHM, hash_partition_index
from onboarding.azure_clients import AzureCostManagementClient
from onboarding.config import ConnectorConfig
from onboarding.discovery_source import CostActualsSource
from onboarding.ingestion_service import IngestionService
from onboarding.inventory_coverage import (
    InventoryCoverageError,
    _dns_zone_vnets,
    _validate_attack_path_graph,
    validate_inventory_coverage,
)
from onboarding.registry import ConnectionRegistry
from ontology.subscription_connection import SubscriptionConnection
from ontology_discovery.dispatch_store import DispatchConflict, PublisherDispatchStore
from ontology_discovery.evidence_projection import (
    project_application_dependency_evidence,
)
from ontology_discovery.incremental import graph_row_hashes, normalize_graph_state
from ontology_discovery.runtime import (
    _INVENTORY_GRAPH_DATASETS,
    EligibleConnectionScheduler,
    ProductionConnectionProcessor,
)
from ontology_discovery.store import OntologyRunStore, RunClaimConflict, RunLeaseLost
from tests.ontology_inventory_fixtures import simulate_publisher_completion

NOW = datetime(2026, 9, 7, 6, 30, tzinfo=UTC)
CONNECTION = SubscriptionConnection(
    connection_id="connection-a",
    name="connection-a",
    tenant_id="tenant-1",
    subscription_id="sub-1",
    is_active=True,
)
FIXTURE = Path(__file__).parent / "fixtures" / "mock_arg_responses.json"


class TypedSource:
    def __init__(self, clock, *, failure: str = "", missing: str = ""):
        self.clock = clock
        self.failure = failure
        self.missing = missing
        self.payload = json.loads(FIXTURE.read_text())

    def fetch(self, specs, subscriptions):
        result = {}
        for spec in specs:
            if spec.name == self.missing:
                continue
            now = self.clock()
            common = {
                "connection_id": CONNECTION.connection_id,
                "query_name": spec.name,
                "source_family": spec.source_family or spec.name,
                "scope": tuple(subscriptions),
                "attempted_at": now,
                "completed_at": now,
            }
            if spec.name == self.failure:
                code = AcquisitionFailureCode.PROVIDER_UNAVAILABLE
                result[spec.name] = AcquisitionFailure(
                    **common, error_code=code, error_summary=safe_error_summary(code)
                )
                continue
            rows = tuple(copy.deepcopy(self.payload.get(spec.name, [])))
            result[spec.name] = AcquisitionSuccess(
                **common,
                paging=PagingProof(1, 1000, 1000, len(rows), True, True),
                watermark=None,
                sequence=f"{spec.version}:1:{len(rows)}",
                rows=rows,
            )
        return result


def _service(root: Path, source: TypedSource, clock) -> IngestionService:
    return IngestionService(
        ConnectorConfig(
            output_dir=root,
            subscriptions=(CONNECTION.subscription_id,),
            tenant_id=CONNECTION.tenant_id,
            connection_context={"connection_id": CONNECTION.connection_id},
            cost_management_enabled=False,
        ),
        source=source,
        clock=clock,
    )


def _validate(manifest, datasets, *, now=NOW):
    return validate_inventory_coverage(
        manifest=manifest,
        source_datasets=datasets,
        connection_id=CONNECTION.connection_id,
        tenant_id=CONNECTION.tenant_id,
        subscription_id=CONNECTION.subscription_id,
        observed_at=NOW,
        now=now,
    )


@pytest.fixture
def inventory(tmp_path):
    service = _service(tmp_path / "inventory", TypedSource(lambda: NOW), lambda: NOW)
    manifest = service.run()
    verified, datasets = service.store.read_verified_generation(
        manifest["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    assert verified == manifest
    return manifest, datasets


def test_complete_typed_inventory_includes_verified_empty_queries(inventory):
    manifest, datasets = inventory
    result = _validate(manifest, datasets)
    queries = {item["query_name"]: item for item in manifest["ontologyInventory"]["queries"]}

    assert result["coverage"] == "complete"
    assert result["freshness"] == "current"
    assert queries["network_firewalls"]["status"] == "healthy-empty"
    assert queries["resources"]["status"] == "complete"
    assert queries["network_firewalls"]["paging"]["provider_verified"] is True
    assert manifest["ontologyInventory"]["previous_generation_id"] == ""


@pytest.mark.parametrize("dataset", ["exposure/source_partition_rows", "situations/source_status"])
def test_failed_source_does_not_carry_tampered_prior_partition(tmp_path, dataset):
    source = TypedSource(lambda: NOW)
    service = _service(tmp_path, source, lambda: NOW)
    prior = service.run()
    generation_path = service.store.generation_path(prior["runId"])
    assert generation_path is not None
    generation = Path(generation_path)
    path = generation / f"{dataset}.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if dataset == "exposure/source_partition_rows":
        row = next(item for item in rows if item["query_name"] == "resources")
        payload = json.loads(row["payload_json"])
        payload["name"] = "tampered"
        row["payload_json"] = json.dumps(payload)
    else:
        row = next(item for item in rows if item["source_family"] == "resources")
        row["last_success_at"] = "2000-01-01T00:00:00Z"
    path.write_text("".join(json.dumps(item) + "\n" for item in rows))

    source.failure = "resources"
    with pytest.raises(ValueError, match="integrity hash mismatch"):
        service.run()

    assert str(service.store.current_generation()) == str(generation)


@pytest.mark.parametrize("pointer", ["malformed", "missing-generation"])
def test_failed_source_does_not_replace_an_unresolvable_previous_generation(tmp_path, pointer):
    source = TypedSource(lambda: NOW)
    service = _service(tmp_path, source, lambda: NOW)
    service.run()
    before_state = service.state.load()
    before_generations = set(Path(service.store.generations).iterdir())
    pointer_path = Path(service.store.pointer_path)
    pointer_path.write_text(
        "invalid JSON" if pointer == "malformed" else '{"generation": "missing"}'
    )
    before_pointer = pointer_path.read_text()

    source.failure = "resources"
    with pytest.raises(ValueError, match="previous discovery generation"):
        service.run()

    assert pointer_path.read_text() == before_pointer
    assert service.state.load() == before_state
    assert set(Path(service.store.generations).iterdir()) == before_generations


@pytest.mark.parametrize("has_last_known_good", [False, True])
def test_discovery_count_conflict_retains_previous_source_partition(tmp_path, has_last_known_good):
    source = TypedSource(lambda: NOW)
    service = _service(tmp_path, source, lambda: NOW)
    resources_before = []
    if has_last_known_good:
        service.run()
        before = service.store.read_dataset("exposure/source_partition_rows")
        resources_before = [row for row in before if row["query_name"] == "resources"]
        assert len(resources_before) > 1
    fetch = source.fetch

    def incomplete_fetch(specs, subscriptions):
        outcomes = fetch(specs, subscriptions)
        outcome = outcomes["resources"]
        assert isinstance(outcome, AcquisitionSuccess)
        rows = outcome.rows[:1]
        outcomes["resources"] = replace(
            outcome,
            rows=rows,
            paging=replace(
                outcome.paging,
                row_count=len(rows),
                provider_verified=False,
                provider_count_conflict=True,
            ),
        )
        return outcomes

    source.fetch = incomplete_fetch
    service.run()
    statuses = service.store.read_dataset("situations/source_status")
    status = next(row for row in statuses if row["source_family"] == "resources")
    after = service.store.read_dataset("exposure/source_partition_rows")

    assert status["completeness"] == ("stale" if has_last_known_good else "unavailable")
    assert status["safe_error_code"] == AcquisitionFailureCode.PAGING_INCOMPLETE
    assert [row for row in after if row["query_name"] == "resources"] == resources_before

    source.fetch = fetch
    service.run()
    recovered = service.store.read_dataset("situations/source_status")
    assert next(row for row in recovered if row["source_family"] == "resources")[
        "completeness"
    ] == "complete"


def _add_dns_source_rows(source):
    zone_id = (
        "/subscriptions/sub-1/resourceGroups/rg/providers/"
        "Microsoft.Network/privateDnsZones/zone"
    )
    vnet_id = (
        "/subscriptions/sub-1/resourceGroups/rg/providers/"
        "Microsoft.Network/virtualNetworks/vnet"
    )
    common = {"tenantId": "tenant-1", "subscriptionId": "sub-1"}
    zone = {
        **common, "id": zone_id, "name": "zone",
        "type": "microsoft.network/privatednszones", "properties": {},
    }
    link = {
        **common, "id": f"{zone_id}/virtualNetworkLinks/link", "name": "link",
        "type": "microsoft.network/privatednszones/virtualnetworklinks",
        "properties": {"virtualNetwork": {"id": vnet_id}},
    }
    source.payload["network_private_dns_zones"] = [zone, link]
    source.payload["network_vnets"] = [{
        **common, "id": vnet_id, "name": "vnet",
        "type": "microsoft.network/virtualnetworks", "properties": {},
    }]
    return zone, link, vnet_id


@pytest.mark.parametrize(
    "damage", ["parent", "target", "vnet", "embedded_vnet", "embedded_malformed"]
)
def test_unresolved_dns_link_cannot_retire_a_previous_relationship(tmp_path, damage):
    source = TypedSource(lambda: NOW)
    zone, link, vnet_id = _add_dns_source_rows(source)
    service = _service(tmp_path / "inventory", source, lambda: NOW)
    previous = service.run()
    _, previous_datasets = service.store.read_verified_generation(
        previous["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    assert _validate(previous, previous_datasets)["coverage"] == "complete"
    assert any(
        row["predicate"] == "resolvesFor"
        for row in previous_datasets["relationships/relationships"]
    )

    if damage == "parent":
        source.payload["network_private_dns_zones"] = [link]
    elif damage == "target":
        link["properties"] = {"virtualNetwork": {}}
    elif damage == "vnet":
        source.payload["network_vnets"] = []
    elif damage == "embedded_vnet":
        zone["linkedVnetIds"] = [vnet_id]
        source.payload["network_private_dns_zones"] = [zone]
        source.payload["network_vnets"] = []
    else:
        zone["linkedVnetIds"] = [{"id": ""}]
        source.payload["network_private_dns_zones"] = [zone]
    current = service.run()
    _, current_datasets = service.store.read_verified_generation(
        current["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    assert not any(
        row["predicate"] == "resolvesFor"
        for row in current_datasets["relationships/relationships"]
    )
    with pytest.raises(InventoryCoverageError, match="inventory_dns_link_unresolved"):
        _validate(current, current_datasets)


def _add_attack_path_source_row(source):
    graph = {
        "entities": [{"entityInternalId": "entry"}, {"entityInternalId": "target"}],
        "connections": [{
            "sourceEntityInternalId": "entry",
            "targetEntityInternalId": "target",
        }],
    }
    path = {
        "id": "/subscriptions/sub-1/providers/Microsoft.Security/attackPaths/path",
        "name": "path",
        "type": "microsoft.security/attackpaths",
        "tenantId": "tenant-1",
        "subscriptionId": "sub-1",
        "properties": {"graphComponent": graph},
    }
    source.payload["defender_attack_paths"] = [path]
    return path, graph


@pytest.mark.parametrize(
    "damage",
    [
        "missing_graph", "malformed_graph", "entities", "connections", "node_id",
        "duplicate_node", "dangling_endpoint", "conflicting_alias",
    ],
)
def test_incomplete_attack_path_cannot_retire_previous_components(tmp_path, damage):
    source = TypedSource(lambda: NOW)
    path, graph = _add_attack_path_source_row(source)
    service = _service(tmp_path / "inventory", source, lambda: NOW)
    previous = service.run()
    _, previous_datasets = service.store.read_verified_generation(
        previous["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    assert _validate(previous, previous_datasets)["coverage"] == "complete"
    assert len(previous_datasets["entities/AttackPathNode"]) == 2
    assert len(previous_datasets["entities/AttackPathConnection"]) == 1

    if damage == "missing_graph":
        path["properties"].pop("graphComponent")
    elif damage == "malformed_graph":
        path["properties"]["graphComponent"] = "invalid"
    elif damage == "entities":
        graph["entities"] = "invalid"
    elif damage == "connections":
        graph["connections"] = "invalid"
    elif damage == "node_id":
        graph["entities"][0] = {}
    elif damage == "duplicate_node":
        graph["entities"][1] = {"entityInternalId": "ENTRY"}
    elif damage == "dangling_endpoint":
        graph["connections"][0]["targetEntityInternalId"] = "unknown"
    else:
        path["properties"]["graphComponents"] = {"entities": [], "connections": []}
    current = service.run()
    _, current_datasets = service.store.read_verified_generation(
        current["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    with pytest.raises(
        InventoryCoverageError, match="inventory_attack_path_graph_unproved"
    ):
        _validate(current, current_datasets)


@pytest.mark.parametrize("graph_key", ["graphComponent", "graphComponents"])
def test_attack_path_graph_proof_accepts_both_supported_aliases(graph_key):
    _validate_attack_path_graph({
        "properties": {
            graph_key: {
                "entities": [{"entityInternalId": "entry"}],
                "connections": [],
            }
        }
    })


def test_dns_zone_proof_accepts_embedded_vnet_references():
    assert _dns_zone_vnets({
        "linkedVnetIds": [{"id": "/subscriptions/sub-1/vnets/one"}],
        "properties": {"linkedVnetIds": ["/subscriptions/sub-1/vnets/two"]},
    }) == ["/subscriptions/sub-1/vnets/one", "/subscriptions/sub-1/vnets/two"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "failed"),
        ("source_family", "other"),
        ("connection_id", "other"),
        ("scope", ["other"]),
        ("outcome_name", "other"),
    ],
)
def test_query_failure_or_scope_conflict_refuses_coverage(inventory, field, value):
    manifest, datasets = copy.deepcopy(inventory)
    query = next(
        row for row in manifest["ontologyInventory"]["queries"] if row["query_name"] == "resources"
    )
    query[field] = value
    with pytest.raises(InventoryCoverageError, match="inventory_query_unavailable"):
        _validate(manifest, datasets)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("complete", False),
        ("provider_verified", False),
        ("pages_fetched", 0),
        ("max_pages", 0),
        ("row_count", 1001),
    ],
)
def test_unproved_or_truncated_paging_refuses_coverage(inventory, field, value):
    manifest, datasets = copy.deepcopy(inventory)
    query = next(
        row for row in manifest["ontologyInventory"]["queries"] if row["query_name"] == "resources"
    )
    query["paging"][field] = value
    with pytest.raises(InventoryCoverageError, match="inventory_query_paging"):
        _validate(manifest, datasets)


def test_exhausted_multi_page_query_does_not_prove_a_stable_snapshot(inventory):
    manifest, datasets = copy.deepcopy(inventory)
    query = next(
        row for row in manifest["ontologyInventory"]["queries"]
        if row["query_name"] == "resources"
    )
    query["paging"]["pages_fetched"] = 2
    version, _, count = query["sequence"].rsplit(":", 2)
    query["sequence"] = f"{version}:2:{count}"
    with pytest.raises(InventoryCoverageError, match="inventory_query_snapshot_unproved:resources"):
        _validate(manifest, datasets)


def _partition_resource_proof(manifest, datasets):
    query = next(
        row for row in manifest["ontologyInventory"]["queries"]
        if row["query_name"] == "resources"
    )
    paging = query["paging"]
    counts = [0] * 4
    for row in datasets["exposure/source_partition_rows"]:
        if row["query_name"] == "resources":
            payload = json.loads(row["payload_json"])
            counts[hash_partition_index(payload["id"], 4)] += 1
    paging["pages_fetched"] = 4
    paging["hash_partitioning"] = {
        "algorithm": HASH_PARTITION_ALGORITHM,
        "row_counts": counts,
        "initial_total": paging["row_count"],
        "final_total": paging["row_count"],
    }
    version, _, count = query["sequence"].rsplit(":", 2)
    query["sequence"] = f"{version}:4:{count}"
    return query


def test_exhaustive_single_page_hash_partitions_prove_source_coverage(inventory):
    manifest, datasets = copy.deepcopy(inventory)
    _partition_resource_proof(manifest, datasets)
    assert _validate(manifest, datasets)["coverage"] == "complete"


@pytest.mark.parametrize(
    "damage", ["algorithm", "missing_bucket", "count", "initial_total", "final_total", "row"]
)
def test_hash_partition_proof_rejects_missing_or_misbound_coverage(inventory, damage):
    manifest, datasets = copy.deepcopy(inventory)
    query = _partition_resource_proof(manifest, datasets)
    partitioning = query["paging"]["hash_partitioning"]
    if damage == "algorithm":
        partitioning["algorithm"] = "other"
    elif damage == "missing_bucket":
        partitioning["row_counts"].pop()
    elif damage == "count":
        partitioning["row_counts"][0] += 1
    elif damage in {"initial_total", "final_total"}:
        partitioning[damage] += 1
    else:
        row = next(
            row for row in datasets["exposure/source_partition_rows"]
            if row["query_name"] == "resources"
        )
        payload = json.loads(row["payload_json"])
        original = payload["id"]
        original_bucket = hash_partition_index(original, 4)
        payload["id"] = next(
            f"{original}-{suffix}" for suffix in range(100)
            if hash_partition_index(f"{original}-{suffix}", 4) != original_bucket
        )
        row["payload_json"] = json.dumps(payload)
    with pytest.raises(InventoryCoverageError, match="inventory_query_(snapshot|partition_row)"):
        _validate(manifest, datasets)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("completeness", "stale"),
        ("effective_generation", "old"),
        ("attempted_generation", "other"),
        ("freshness", "unknown"),
        ("requested_scope", {"subscription": ["other"]}),
        ("row_count", -1),
    ],
)
def test_stale_or_unbound_partition_refuses_coverage(inventory, field, value):
    manifest, datasets = copy.deepcopy(inventory)
    status = next(
        row for row in datasets["situations/source_status"] if row.get("source_family") == "resources"
    )
    status[field] = value
    with pytest.raises(InventoryCoverageError, match="inventory_partition"):
        _validate(manifest, datasets)


def test_missing_shared_family_query_is_not_hidden_by_sibling(tmp_path):
    source = TypedSource(lambda: NOW, missing="defender_secure_score_controls")
    service = _service(tmp_path, source, lambda: NOW)
    manifest = service.run()
    _, datasets = service.store.read_verified_generation(
        manifest["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    with pytest.raises(InventoryCoverageError, match="defender_secure_score_controls"):
        _validate(manifest, datasets)


def test_unavailable_inventory_never_becomes_a_healthy_empty_partition(tmp_path):
    source = TypedSource(lambda: NOW, failure="resources")
    service = _service(tmp_path, source, lambda: NOW)
    manifest = service.run()
    _, datasets = service.store.read_verified_generation(
        manifest["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    with pytest.raises(InventoryCoverageError, match="resources"):
        _validate(manifest, datasets)


def test_missing_partition_rows_and_stale_snapshots_are_refused(inventory):
    manifest, datasets = copy.deepcopy(inventory)
    datasets["exposure/source_partition_rows"].pop()
    with pytest.raises(InventoryCoverageError, match="inventory_query_row_count_mismatch"):
        _validate(manifest, datasets)

    manifest, datasets = inventory
    with pytest.raises(InventoryCoverageError, match="inventory_query_stale"):
        _validate(manifest, datasets, now=NOW + timedelta(hours=25))


@pytest.mark.parametrize("change", ["duplicate", "wrong_query", "wrong_generation"])
def test_duplicate_or_misbound_partition_rows_are_refused(inventory, change):
    manifest, datasets = copy.deepcopy(inventory)
    rows = datasets["exposure/source_partition_rows"]
    row = copy.deepcopy(rows[0])
    if change == "duplicate":
        rows.append(row)
        reason = "inventory_partition_row_duplicate"
    else:
        rows[0]["query_name" if change == "wrong_query" else "effective_generation"] = "other"
        reason = "inventory_partition_row_unbound"
    with pytest.raises(InventoryCoverageError, match=reason):
        _validate(manifest, datasets)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("subscriptionId", "other"),
        ("subscriptionId", 0),
        ("tenantId", "other"),
        ("id", "/subscriptions/other/providers/example/resources/r1"),
        ("resourceId", "/subscriptions/other/providers/example/resources/r1"),
    ],
)
def test_source_rows_with_conflicting_scope_are_refused(inventory, field, value):
    manifest, datasets = copy.deepcopy(inventory)
    row = datasets["exposure/source_partition_rows"][0]
    payload = json.loads(row["payload_json"])
    payload[field] = value
    row["payload_json"] = json.dumps(payload)
    with pytest.raises(InventoryCoverageError, match="inventory_partition_payload_scope_conflict"):
        _validate(manifest, datasets)


@pytest.mark.parametrize(
    ("name", "change", "reason"),
    [
        ("resources", "missing_id", "inventory_row_identity_unproved"),
        ("defender_assessments", "missing_target", "inventory_row_normalization_unproved"),
        ("defender_subassessments", "missing_target", "inventory_row_normalization_unproved"),
        ("defender_subassessments", "missing_cve", "inventory_row_normalization_unproved"),
        ("defender_assessments", "foreign_target", "inventory_partition_payload_scope_conflict"),
        ("patch_installations", "missing_weakness", "inventory_row_normalization_unproved"),
    ],
)
def test_unusable_source_rows_cannot_prove_normalization(inventory, name, change, reason):
    manifest, datasets = copy.deepcopy(inventory)
    row = next(
        row for row in datasets["exposure/source_partition_rows"] if row["query_name"] == name
    )
    payload = json.loads(row["payload_json"])
    if change == "missing_id":
        payload["id"] = ""
    elif change == "missing_target":
        payload["properties"]["resourceDetails"] = {}
    elif change == "foreign_target":
        payload["properties"]["resourceDetails"]["id"] = (
            "/subscriptions/other/providers/example/resources/r1"
        )
    elif change == "missing_cve":
        payload["properties"]["additionalData"].pop("cve", None)
        payload["properties"]["additionalData"].pop("cveId", None)
        payload["properties"].pop("cveId", None)
    else:
        payload["name"] = ""
        payload["properties"]["kbId"] = ""
    row["payload_json"] = json.dumps(payload)
    with pytest.raises(InventoryCoverageError, match=reason):
        _validate(manifest, datasets)


def test_healthy_defender_subassessment_may_be_excluded(inventory):
    manifest, datasets = copy.deepcopy(inventory)
    row = next(
        row for row in datasets["exposure/source_partition_rows"]
        if row["query_name"] == "defender_subassessments"
    )
    payload = json.loads(row["payload_json"])
    payload["properties"]["status"] = {"code": "Healthy"}
    payload["properties"]["additionalData"].pop("cve", None)
    payload["properties"]["additionalData"].pop("cveId", None)
    row["payload_json"] = json.dumps(payload)
    assert _validate(manifest, datasets)["coverage"] == "complete"


def test_legacy_list_only_source_cannot_prove_inventory(tmp_path, monkeypatch):
    clock, source, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    monkeypatch.setattr(
        source, "fetch",
        lambda specs, _subscriptions: {
            spec.name: copy.deepcopy(source.payload.get(spec.name, [])) for spec in specs
        },
    )
    run = _claimed_run(store, "source-1", clock[0])
    with pytest.raises(InventoryCoverageError, match="inventory_query_unavailable"):
        asyncio.run(processor(CONNECTION, run))
    assert dispatches.coordinator().list_publish() == []
    assert _baseline(store) is None
    assert not service.state.load().get("resourceChangesWatermark")


def test_cost_failure_is_not_an_empty_success(inventory):
    manifest, datasets = copy.deepcopy(inventory)
    manifest["ontologyInventory"]["cost"]["status"] = "partial"
    with pytest.raises(InventoryCoverageError, match="cost_coverage_incomplete"):
        _validate(manifest, datasets)


def test_generation_reader_refuses_missing_and_tampered_graph_files(tmp_path):
    service = _service(tmp_path, TypedSource(lambda: NOW), lambda: NOW)
    manifest = service.run()
    generation = service.store.generation_path(manifest["runId"])
    assert isinstance(generation, Path)
    path = generation / "entities/VirtualMachine.jsonl"
    original = path.read_text()
    path.write_text("")
    with pytest.raises(ValueError, match="row count mismatch"):
        service.store.read_verified_generation(
            manifest["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
        )
    path.write_text(original)
    path.unlink()
    with pytest.raises(FileNotFoundError, match="artifact is missing"):
        service.store.read_verified_generation(
            manifest["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
        )


class AbstainingCurator:
    async def propose(self, _run, batch):
        return {
            "batch_id": batch["batch_id"],
            "status": "insufficient_evidence",
            "proposals": [],
            "missing_evidence": ["No supported proposal"],
        }


def _processor_environment(tmp_path, monkeypatch, monitor):
    clock = [NOW]
    source = TypedSource(lambda: clock[0])
    service = _service(tmp_path / "inventory", source, lambda: clock[0])
    store = OntologyRunStore(tmp_path / "runs.json")
    dispatches = PublisherDispatchStore(str(tmp_path / "dispatch"))
    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion",
        lambda *_args, **_kwargs: service,
    )
    processor = ProductionConnectionProcessor(
        store=store,
        dispatch=dispatches.coordinator(),
        connector_config=service.config,
        curator=AbstainingCurator(),
        resolver=object(),
        monitor_dependency_reader=lambda _connection: monitor,
        now=lambda: clock[0],
    )
    return clock, source, service, store, dispatches, processor


def _claimed_run(store, name, now):
    run, _ = store.get_or_create_run(
        connection_id=CONNECTION.connection_id,
        source_generation_id=name,
        trigger="scheduled",
        requested_by="worker",
        now=now,
    )
    return store.claim(
        run["run_id"],
        expected_revision=run["revision"],
        owner="worker",
        lease_seconds=600,
        now=now,
    )


def _baseline(store):
    return store.get_committed_baseline(
        connection_id=CONNECTION.connection_id,
        scope=CONNECTION.scope_key.casefold(),
        lineage_key="inventory+appdependencies:v1",
    )


def test_unresolved_monitor_link_is_retained_as_unavailable_source(
    tmp_path, monkeypatch, caplog
):
    _, source, service, _, _, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    processor.monitor_dependency_reader = None
    workspace = (
        "/subscriptions/sub-1/resourceGroups/rg/providers/"
        "Microsoft.OperationalInsights/workspaces/law-1"
    )
    missing_workspace = workspace.replace("law-1", "law-2")
    for index, workspace_ref in enumerate((workspace, missing_workspace), start=1):
        source.payload["resources"].append({
            "id": (
                "/subscriptions/sub-1/resourceGroups/rg/providers/"
                f"Microsoft.Insights/components/app-{index}"
            ),
            "name": f"app-{index}",
            "type": "microsoft.insights/components",
            "subscriptionId": "sub-1",
            "tenantId": "tenant-1",
            "properties": {"WorkspaceResourceId": workspace_ref},
        })
    source.payload["resources"].append({
        "id": workspace,
        "name": "law-1",
        "type": "microsoft.operationalinsights/workspaces",
        "subscriptionId": "sub-1",
        "tenantId": "tenant-1",
        "properties": {"customerId": "workspace-guid-1"},
    })
    source.payload["inventory_log_analytics_workspaces"] = [{
        "id": workspace,
        "name": "law-1",
        "workspaceId": "workspace-guid-1",
        "subscriptionId": "sub-1",
    }]

    class LogsClient:
        def query_configuration_data(self, _workspace_id):
            return []

        query_kube_pod_inventory = query_configuration_data
        query_container_inventory = query_configuration_data
        query_container_image_inventory = query_configuration_data

        def query_application_dependencies(self, _workspace_id):
            raise AssertionError("an incomplete workspace set must not be queried")

    service.logs_client = LogsClient()
    manifest = service.run()
    snapshot = processor._source_inputs(CONNECTION, service, manifest)

    assert snapshot["monitor_rows"] is None
    assert "monitor_dependency_linked_workspace_unresolved" in caplog.text
    projection = project_application_dependency_evidence(
        scope=CONNECTION.scope_key,
        batch_source_generation_id="batch-1",
        observed_at=NOW,
        application_entities=snapshot["datasets"]["ontology_entities"],
        deterministic_relationships=snapshot["datasets"]["ontology_relationships"],
        inventory_records=snapshot["datasets"]["bronze_resources"],
        app_dependency_rows=snapshot["monitor_rows"],
        monitor_identity_bindings=snapshot["identity_bindings"],
        inventory_generation_id=manifest["runId"],
        monitor_generation_id="monitor-window-1",
        generation_binding_verified=True,
    )
    assert projection["coverage"] == "degraded"
    assert "azure_monitor_dependencies_unavailable" in projection["uncertainties"]


@pytest.mark.parametrize(
    ("delayed_checkpoint", "delay", "expected_checkpoint"),
    [(1, 601, "source_snapshot_captured"), (2, 61, "source_snapshot_bound")],
)
def test_producer_does_not_checkpoint_after_lock_wait_outlives_lease(
    tmp_path, monkeypatch, delayed_checkpoint, delay, expected_checkpoint
):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    run = _claimed_run(store, "source-1", clock[0])
    original_checkpoint = store.checkpoint
    original_lock = store._claim_lock
    calls = 0

    @contextmanager
    def delayed_lock():
        with original_lock():
            clock[0] += timedelta(seconds=delay)
            yield

    def checkpoint_with_delay(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls != delayed_checkpoint:
            return original_checkpoint(*args, **kwargs)
        with monkeypatch.context() as context:
            context.setattr(store, "_claim_lock", delayed_lock)
            return original_checkpoint(*args, **kwargs)

    monkeypatch.setattr(store, "checkpoint", checkpoint_with_delay)
    with pytest.raises(RunLeaseLost):
        asyncio.run(processor(CONNECTION, run))

    assert store.get(run["run_id"])["checkpoint"]["name"] == expected_checkpoint
    assert _baseline(store) is None
    assert dispatches.coordinator().list_publish() == []


def _firewall_policy_rows():
    policy_id = (
        "/subscriptions/sub-1/resourceGroups/rg/providers/"
        "Microsoft.Network/firewallPolicies/policy"
    )
    common = {"tenantId": "tenant-1", "subscriptionId": "sub-1"}
    policy = {
        **common, "id": policy_id, "name": "policy",
        "type": "microsoft.network/firewallpolicies", "properties": {},
    }
    group = {
        **common, "id": f"{policy_id}/ruleCollectionGroups/default",
        "name": "default",
        "type": "microsoft.network/firewallpolicies/rulecollectiongroups",
        "properties": {
            "ruleCollections": [{
                "name": "allow",
                "rules": [{"name": "web", "ruleType": "NetworkRule"}],
            }]
        },
    }
    return policy, group


@pytest.mark.parametrize(
    ("variant", "valid"),
    [
        ("parent_only", True),
        ("empty_group", True),
        ("case_insensitive", True),
        ("multiple_parents", True),
        ("declared_group", True),
        ("declared_group_case_insensitive", True),
        ("empty_declared_groups", True),
        ("null_declared_groups", True),
        ("missing_declared_group", False),
        ("malformed_declared_groups", False),
        ("malformed_declared_group", False),
        ("foreign_declared_group", False),
        ("nested_declared_group", False),
        ("missing_parent", False),
        ("invalid_group_id", False),
        ("nested_group_id", False),
        ("repeated_group_marker", False),
        ("empty_group_id", False),
        ("non_arm_parent", False),
        ("wrong_provider", False),
        ("casefold_only_match", False),
        ("unexpected_type", False),
    ],
)
def test_firewall_policy_groups_require_matching_parents(tmp_path, variant, valid):
    source = TypedSource(lambda: NOW)
    policy, group = _firewall_policy_rows()
    rows = [policy, group]
    if variant == "parent_only":
        rows = [policy]
    elif variant == "empty_group":
        group["properties"]["ruleCollections"] = []
    elif variant == "case_insensitive":
        group["id"] = group["id"].swapcase()
        group["type"] = group["type"].swapcase()
    elif variant == "multiple_parents":
        other_policy, other_group = _firewall_policy_rows()
        other_policy["id"] = other_policy["id"].replace("/policy", "/other")
        other_group["id"] = other_group["id"].replace("/policy", "/other")
        rows.extend([other_group, other_policy])
    elif variant == "declared_group":
        policy["properties"]["ruleCollectionGroups"] = [{"id": group["id"]}]
    elif variant == "declared_group_case_insensitive":
        policy["properties"]["ruleCollectionGroups"] = [{"id": group["id"].swapcase()}]
    elif variant == "empty_declared_groups":
        policy["properties"]["ruleCollectionGroups"] = []
        rows = [policy]
    elif variant == "null_declared_groups":
        policy["properties"]["ruleCollectionGroups"] = None
        rows = [policy]
    elif variant == "missing_declared_group":
        policy["properties"]["ruleCollectionGroups"] = [{"id": group["id"]}]
        rows = [policy]
    elif variant == "malformed_declared_groups":
        policy["properties"]["ruleCollectionGroups"] = {"id": group["id"]}
    elif variant == "malformed_declared_group":
        policy["properties"]["ruleCollectionGroups"] = [{"id": None}]
    elif variant == "foreign_declared_group":
        other_policy, other_group = _firewall_policy_rows()
        other_policy["id"] = other_policy["id"].replace("/policy", "/other")
        other_group["id"] = other_group["id"].replace("/policy", "/other")
        policy["properties"]["ruleCollectionGroups"] = [{"id": other_group["id"]}]
        rows.extend([other_policy, other_group])
    elif variant == "nested_declared_group":
        policy["properties"]["ruleCollectionGroups"] = [{"id": group["id"] + "/nested"}]
    elif variant == "missing_parent":
        rows = [group]
    elif variant == "invalid_group_id":
        group["id"] = policy["id"] + "/unrecognized/default"
    elif variant == "nested_group_id":
        group["id"] += "/nested"
    elif variant == "repeated_group_marker":
        policy["id"] += "/ruleCollectionGroups/other"
        group["id"] = policy["id"] + "/ruleCollectionGroups/default"
    elif variant == "empty_group_id":
        group["id"] = policy["id"] + "/ruleCollectionGroups/"
    elif variant == "non_arm_parent":
        policy["id"] = "policy"
        group["id"] = "policy/ruleCollectionGroups/default"
    elif variant == "wrong_provider":
        policy["id"] = policy["id"].replace("Microsoft.Network", "Microsoft.Other")
        group["id"] = group["id"].replace("Microsoft.Network", "Microsoft.Other")
    elif variant == "casefold_only_match":
        policy["id"] = policy["id"].replace(
            "/policy", "/stra\N{LATIN SMALL LETTER SHARP S}e"
        )
        group["id"] = group["id"].replace("/policy", "/strasse")
    elif variant == "unexpected_type":
        group["type"] = "microsoft.network/firewallpolicies/unknown"
    source.payload["network_firewall_policies"] = rows
    service = _service(tmp_path / "inventory", source, lambda: NOW)
    manifest = service.run()
    _, datasets = service.store.read_verified_generation(
        manifest["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
    )
    if valid:
        assert _validate(manifest, datasets)["coverage"] == "complete"
    else:
        with pytest.raises(InventoryCoverageError, match="inventory_firewall_policy_unresolved"):
            _validate(manifest, datasets)


@pytest.mark.parametrize("missing", ["parent", "declared_group"])
def test_missing_firewall_policy_parts_cannot_replace_the_committed_graph(
    tmp_path, monkeypatch, caplog, missing
):
    clock, source, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    policy, group = _firewall_policy_rows()
    policy["properties"]["ruleCollectionGroups"] = [{"id": group["id"]}]
    source.payload["network_firewall_policies"] = [policy, group]
    expected_edge = (
        policy["id"].lower(),
        f"{group['id'].lower()}/rulecollections/allow",
    )
    first = _claimed_run(store, "firewall-source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    first_dispatch = dispatches.coordinator().list_publish()[0]
    assert any(
        row["predicate"] == "hasRuleCollection"
        and (row["subject_id"], row["object_id"]) == expected_edge
        for row in first_dispatch["candidate"]["relationships"]
    )
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    baseline = copy.deepcopy(_baseline(store))
    control = copy.deepcopy(store.get_reconciliation_control(CONNECTION.connection_id))
    watermark = service.state.load()["resourceChangesWatermark"]

    source.payload["network_firewall_policies"] = (
        [group] if missing == "parent" else [policy]
    )
    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "firewall-source-2", clock[0])
    with (
        caplog.at_level("INFO", logger="ontology_discovery.runtime"),
        pytest.raises(InventoryCoverageError, match="inventory_firewall_policy_unresolved"),
    ):
        asyncio.run(processor(CONNECTION, second))
    assert "failure_reason=inventory_firewall_policy_unresolved" in caplog.text
    assert policy["id"] not in caplog.text
    assert len(dispatches.coordinator().list_publish()) == 1
    assert _baseline(store) == baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == control
    assert service.state.load()["resourceChangesWatermark"] == watermark

    source.payload["network_firewall_policies"] = [group, policy]
    clock[0] += timedelta(minutes=1)
    recovered = _claimed_run(store, "firewall-source-3", clock[0])
    asyncio.run(processor(CONNECTION, recovered))
    records = dispatches.coordinator().list_publish()
    assert len(records) == 2
    candidate = next(row["candidate"] for row in records if row["run_id"] == recovered["run_id"])
    assert any(
        row["predicate"] == "hasRuleCollection"
        and (row["subject_id"], row["object_id"]) == expected_edge
        for row in candidate["relationships"]
    )
    assert _baseline(store)["graph"]["relationships"] == candidate["relationships"]
    assert (
        store.get_reconciliation_control(CONNECTION.connection_id)["committed_watermark"]
        == "firewall-source-3"
    )


@pytest.mark.parametrize("monitor", [None, []])
def test_real_producer_full_then_incremental_preserves_replacement_graph(
    tmp_path, monkeypatch, monitor
):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, monitor
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    first_baseline = _baseline(store)
    first_dispatch = dispatches.coordinator().list_publish()[0]
    assert first_baseline["coverage"] == "complete"
    assert first_dispatch["candidate"]["entities"]
    assert first_dispatch["candidate"]["relationships"]
    projection = store.get(first["run_id"])["checkpoint"]["payload"]["source_projection"]
    assert projection["inventory_coverage"] == "complete"
    if monitor is None:
        assert projection["coverage"] != "complete"

    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    records = dispatches.coordinator().list_publish()
    second_dispatch = next(row for row in records if row["run_id"] == second["run_id"])
    second_baseline = _baseline(store)
    assert store.get_reconciliation_control(CONNECTION.connection_id)["selected_mode"] == "incremental"
    assert {row["resource_id"] for row in second_dispatch["candidate"]["entities"]} == {
        row["resource_id"] for row in first_dispatch["candidate"]["entities"]
    }
    assert {row["resource_id"] for row in second_dispatch["candidate"]["relationships"]} == {
        row["resource_id"] for row in first_dispatch["candidate"]["relationships"]
    }
    assert second_baseline["graph"]["entities"] == second_dispatch["candidate"]["entities"]
    assert second_baseline["graph"]["relationships"] == second_dispatch["candidate"]["relationships"]
    snapshot = store.get_source_snapshot(second["run_id"])
    assert first_baseline["inventory_generation_id"] in snapshot["manifest"]["ontologyInventory"]["history_ancestors"]


def test_partitioned_source_proof_survives_full_and_incremental_publication(
    tmp_path, monkeypatch
):
    clock, source, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    ordinary_fetch = source.fetch

    def sharded_fetch(specs, subscriptions):
        outcomes = ordinary_fetch(specs, subscriptions)
        outcome = outcomes["resources"]
        counts = [0] * 4
        for row in outcome.rows:
            counts[hash_partition_index(row["id"], 4)] += 1
        paging = replace(
            outcome.paging,
            pages_fetched=4,
            hash_partition_counts=tuple(counts),
            hash_partition_initial_total=len(outcome.rows),
            hash_partition_final_total=len(outcome.rows),
        )
        version = next(spec.version for spec in specs if spec.name == "resources")
        outcomes["resources"] = replace(
            outcome, paging=paging, sequence=f"{version}:4:{len(outcome.rows)}"
        )
        return outcomes

    monkeypatch.setattr(source, "fetch", sharded_fetch)
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    snapshot = store.get_source_snapshot(first["run_id"])
    resource_query = next(
        row for row in snapshot["manifest"]["ontologyInventory"]["queries"]
        if row["query_name"] == "resources"
    )
    assert resource_query["paging"]["hash_partitioning"]["row_counts"] == [1, 0, 1, 1]
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    dispatch = next(
        row for row in dispatches.coordinator().list_publish() if row["run_id"] == second["run_id"]
    )
    assert store.get_reconciliation_control(CONNECTION.connection_id)["selected_mode"] == "incremental"
    assert _baseline(store)["graph"]["entities"] == dispatch["candidate"]["entities"]
    assert _baseline(store)["graph"]["relationships"] == dispatch["candidate"]["relationships"]


@pytest.mark.parametrize("resolve", [False, True])
def test_incremental_reconciliation_keeps_pending_history(
    tmp_path, monkeypatch, resolve
):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    pending = store.defer_pending_relationship(
        {
            "resource_id": "pending-edge",
            "subject_id": "source",
            "object_id": "missing-target",
            "predicate": "depends_on",
            "scope": CONNECTION.scope_key.casefold(),
            "source_generation_id": "source-1",
            "missing_endpoint_ids": ["missing-target"],
        },
        now=clock[0],
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    assert [row["pending_id"] for row in _baseline(store)["graph"]["pending"]] == [
        pending["pending_id"].casefold()
    ]
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    clock[0] += timedelta(minutes=1)
    if resolve:
        store.transition_pending_relationship(
            pending["pending_id"],
            expected_revision=pending["revision"],
            terminal_state="resolved",
            missing_endpoint_ids=[],
            now=clock[0],
        )
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    baseline = _baseline(store)
    dispatch = next(
        row for row in dispatches.coordinator().list_publish() if row["run_id"] == second["run_id"]
    )
    assert store.get_reconciliation_control(CONNECTION.connection_id)["selected_mode"] == "incremental"
    assert baseline["graph"]["pending"] == ([] if resolve else [
        {**pending, "pending_id": pending["pending_id"].casefold()}
    ])
    assert baseline["graph"]["entities"] == dispatch["candidate"]["entities"]
    assert baseline["graph"]["relationships"] == dispatch["candidate"]["relationships"]
    assert store.list_pending_relationships(include_terminal=True)[0]["terminal_state"] == (
        "resolved" if resolve else "pending"
    )


@pytest.mark.parametrize("damage", ["dns", "attack_path"])
def test_unresolved_source_never_dispatches_or_advances_reconciliation(
    tmp_path, monkeypatch, damage
):
    clock, source, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    if damage == "dns":
        _, link, _ = _add_dns_source_rows(source)
    else:
        path, _ = _add_attack_path_source_row(source)
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    baseline = _baseline(store)
    watermark = service.state.load()["resourceChangesWatermark"]
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])

    clock[0] += timedelta(minutes=1)
    if damage == "dns":
        source.payload["network_private_dns_zones"] = [link]
    else:
        path["properties"]["graphComponent"] = "invalid"
    second = _claimed_run(store, "source-2", clock[0])
    reason = (
        "inventory_dns_link_unresolved"
        if damage == "dns" else "inventory_attack_path_graph_unproved"
    )
    with pytest.raises(InventoryCoverageError, match=reason):
        asyncio.run(processor(CONNECTION, second))
    assert _baseline(store) == baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id)["committed_watermark"] == "source-1"
    assert service.state.load()["resourceChangesWatermark"] == watermark
    assert len(dispatches.coordinator().list_publish()) == 1


def test_failed_inventory_keeps_reconciliation_and_recovers_on_a_later_scan(
    tmp_path, monkeypatch
):
    clock, source, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    baseline = _baseline(store)
    control = store.get_reconciliation_control(CONNECTION.connection_id)
    watermark = service.state.load()["resourceChangesWatermark"]

    clock[0] += timedelta(minutes=1)
    source.failure = "resources"
    failed = _claimed_run(store, "source-2", clock[0])
    with pytest.raises(InventoryCoverageError, match="resources"):
        asyncio.run(processor(CONNECTION, failed))
    assert _baseline(store) == baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == control
    assert service.state.load()["resourceChangesWatermark"] == watermark
    assert len(dispatches.coordinator().list_publish()) == 1

    clock[0] += timedelta(minutes=1)
    source.failure = ""
    recovered = _claimed_run(store, "source-3", clock[0])
    asyncio.run(processor(CONNECTION, recovered))
    assert len(dispatches.coordinator().list_publish()) == 2
    assert store.get_reconciliation_control(CONNECTION.connection_id)["committed_watermark"] == "source-3"
    ancestors = store.get_source_snapshot(recovered["run_id"])["manifest"]["ontologyInventory"]["history_ancestors"]
    assert baseline["inventory_generation_id"] in ancestors
    assert len(ancestors) == 2


@pytest.mark.parametrize("failure", ["multi_page", "unnormalizable"])
def test_unproved_source_never_replaces_prior_graph_or_watermark(
    tmp_path, monkeypatch, failure
):
    clock, source, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    baseline = _baseline(store)
    control = store.get_reconciliation_control(CONNECTION.connection_id)
    watermark = service.state.load()["resourceChangesWatermark"]

    if failure == "multi_page":
        fetch = source.fetch

        def paged_fetch(specs, subscriptions):
            outcomes = fetch(specs, subscriptions)
            outcome = outcomes["resources"]
            version, _, count = outcome.sequence.rsplit(":", 2)
            outcomes["resources"] = replace(
                outcome,
                paging=replace(outcome.paging, pages_fetched=2),
                sequence=f"{version}:2:{count}",
            )
            return outcomes

        monkeypatch.setattr(source, "fetch", paged_fetch)
        reason = "inventory_query_snapshot_unproved"
    else:
        source.payload["defender_assessments"][0]["properties"]["resourceDetails"] = {}
        reason = "inventory_row_normalization_unproved"

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    with pytest.raises(InventoryCoverageError, match=reason):
        asyncio.run(processor(CONNECTION, second))
    assert _baseline(store) == baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == control
    assert service.state.load()["resourceChangesWatermark"] == watermark
    assert len(dispatches.coordinator().list_publish()) == 1


def test_rolled_back_inventory_history_cannot_replace_newer_baseline(tmp_path, monkeypatch):
    clock, _, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    first_state = service.state.load()
    first_generation = service.store.generation_path(first_state["lastRunId"])

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    simulate_publisher_completion(dispatches, second["run_id"], clock[0])
    baseline = _baseline(store)
    control = store.get_reconciliation_control(CONNECTION.connection_id)

    service.store._activate_generation(first_generation)
    service.state.save(first_state)
    clock[0] += timedelta(minutes=1)
    third = _claimed_run(store, "source-3", clock[0])
    with pytest.raises(InventoryCoverageError, match="inventory_predecessor_generation_conflict"):
        asyncio.run(processor(CONNECTION, third))
    assert _baseline(store) == baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == control
    assert len(dispatches.coordinator().list_publish()) == 2


def test_next_generation_waits_for_predecessor_publication(tmp_path, monkeypatch):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    baseline = _baseline(store)
    control = store.get_reconciliation_control(CONNECTION.connection_id)

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    with pytest.raises(InventoryCoverageError, match="previous_publication_not_completed"):
        asyncio.run(processor(CONNECTION, second))
    assert _baseline(store) == baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == control
    assert len(dispatches.coordinator().list_publish()) == 1

    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    result = asyncio.run(processor(CONNECTION, store.get(second["run_id"])))
    assert result["status"] == "dispatch_created"
    assert len(dispatches.coordinator().list_publish()) == 2
    assert _baseline(store)["run_id"] == second["run_id"]


def test_scheduler_waits_without_exhausting_run_attempts(tmp_path, monkeypatch):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    registry = ConnectionRegistry(str(tmp_path / "connections"))
    registry.add(CONNECTION)
    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=processor,
        source_generation=lambda _connection: "source-2",
        owner="worker",
        now=lambda: clock[0],
    )

    for _ in range(4):
        clock[0] += timedelta(seconds=30)
        assert asyncio.run(scheduler.run_once())["retrying"] == 1
        waiting = next(row for row in store.list_runs() if row["source_generation_id"] == "source-2")
        assert waiting["status"] == "retrying"
        assert waiting["failure_class"] == "previous_publication_pending"
        assert waiting["attempt_count"] == 0
        assert len(dispatches.coordinator().list_publish()) == 1

    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    clock[0] += timedelta(seconds=30)
    assert asyncio.run(scheduler.run_once())["processed"] == 1
    completed = next(row for row in store.list_runs() if row["source_generation_id"] == "source-2")
    assert completed["status"] == "succeeded"
    assert completed["attempt_count"] == 1
    assert len(dispatches.coordinator().list_publish()) == 2


def test_scheduler_expires_publication_wait_at_run_deadline(tmp_path, monkeypatch):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    registry = ConnectionRegistry(str(tmp_path / "connections"))
    registry.add(CONNECTION)
    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=processor,
        source_generation=lambda _connection: "source-2",
        owner="worker",
        now=lambda: clock[0],
    )
    clock[0] += timedelta(seconds=30)
    assert asyncio.run(scheduler.run_once())["retrying"] == 1
    waiting = next(row for row in store.list_runs() if row["source_generation_id"] == "source-2")
    clock[0] = datetime.fromisoformat(waiting["deadline_at"])
    assert asyncio.run(scheduler.run_once())["failed"] == 1
    expired = store.get(waiting["run_id"])
    assert expired["failure_class"] == "deadline_exceeded"
    assert len(dispatches.coordinator().list_publish()) == 1


@pytest.mark.parametrize("interrupt", ["before_commit", "before_activation", "after_activation"])
def test_dispatch_recovers_after_interruption_at_each_commit_boundary(
    tmp_path, monkeypatch, interrupt
):
    clock, _, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    run = _claimed_run(store, "source-1", clock[0])
    original_commit = store.commit_reconciliation
    original_activate = processor.dispatch.activate_publish

    def fail_commit(**_kwargs):
        raise RuntimeError("simulated_commit_interruption")

    def fail_activate(*args, **kwargs):
        if interrupt == "after_activation":
            original_activate(*args, **kwargs)
        raise RuntimeError("simulated_activation_interruption")

    if interrupt == "before_commit":
        monkeypatch.setattr(store, "commit_reconciliation", fail_commit)
    else:
        monkeypatch.setattr(processor.dispatch, "activate_publish", fail_activate)
    with pytest.raises(RuntimeError, match="simulated_.*_interruption"):
        asyncio.run(processor(CONNECTION, run))

    recorded = dispatches.coordinator().list_publish()
    assert len(recorded) == 1
    original_dispatch = recorded[0]
    assert original_dispatch["status"] == (
        "pending" if interrupt == "after_activation" else "staged"
    )
    due = dispatches.publisher().list_due_publish(now=clock[0], limit=10)
    assert len(due) == (1 if interrupt == "after_activation" else 0)
    assert (_baseline(store) is None) is (interrupt == "before_commit")
    inventory_run = service.state.load()["lastRunId"]

    monkeypatch.setattr(store, "commit_reconciliation", original_commit)
    monkeypatch.setattr(processor.dispatch, "activate_publish", original_activate)
    result = asyncio.run(processor(CONNECTION, store.get(run["run_id"])))
    assert result["dispatch_id"] == original_dispatch["dispatch_id"]
    assert service.state.load()["lastRunId"] == inventory_run
    assert _baseline(store)["run_id"] == run["run_id"]
    recorded = dispatches.coordinator().list_publish()
    assert len(recorded) == 1
    assert recorded[0]["status"] == "pending"
    assert recorded[0]["content_hash"] == original_dispatch["content_hash"]


def test_cancelled_worker_cannot_commit_or_activate_staged_dispatch(tmp_path, monkeypatch):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    run = _claimed_run(store, "source-1", clock[0])
    original_commit = store.commit_reconciliation

    def cancel_before_commit(**kwargs):
        current = store.get(run["run_id"])
        store.request_cancel(
            run["run_id"], expected_revision=current["revision"],
            actor="offline-test", now=clock[0],
        )
        return original_commit(**kwargs)

    monkeypatch.setattr(store, "commit_reconciliation", cancel_before_commit)
    with pytest.raises(RunLeaseLost):
        asyncio.run(processor(CONNECTION, run))
    records = dispatches.coordinator().list_publish()
    assert len(records) == 1 and records[0]["status"] == "staged"
    assert dispatches.publisher().list_due_publish(now=clock[0], limit=10) == []
    with pytest.raises(DispatchConflict, match="dispatch_claim_conflict"):
        dispatches.publisher().claim_publish(
            records[0]["dispatch_id"], expected_revision=records[0]["revision"],
            owner="offline-publisher", now=clock[0],
        )
    assert _baseline(store) is None
    assert store.get_reconciliation_control(CONNECTION.connection_id)["committed_watermark"] == ""


def test_concurrent_reconciliation_exposes_only_the_winning_dispatch(tmp_path):
    store = OntologyRunStore(tmp_path / "runs.json")
    dispatches = PublisherDispatchStore(str(tmp_path / "dispatch"))
    coordinator = dispatches.coordinator()
    scope = CONNECTION.scope_key.casefold()
    lineage = "inventory+appdependencies:v1"
    store.select_reconciliation_mode(
        connection_id=CONNECTION.connection_id, now=NOW,
        baseline_scope=scope, baseline_lineage_key=lineage,
    )
    runs = [_claimed_run(store, name, NOW) for name in ("source-1", "source-2")]
    barrier = threading.Barrier(2)

    def commit(run):
        entities = [{"resource_id": run["source_generation_id"]}]
        graph = normalize_graph_state(
            entities=entities, relationships=[], pending_relationships=[]
        )
        candidate = {
            "generation_id": "candidate-" + run["source_generation_id"],
            "entities": entities, "relationships": [], "proposal_lineage": [],
            "decision_lineage": [], "policy_version": "proposal-policy-v1",
            "schema_version": "ontology-generation/v1",
        }
        dispatch, _ = coordinator.create_publish(
            run_id=run["run_id"], connection_id=CONNECTION.connection_id,
            source_generation_id=run["source_generation_id"], candidate=candidate,
            now=NOW, staged=True,
        )
        barrier.wait(timeout=10)
        try:
            store.commit_reconciliation(
                connection_id=CONNECTION.connection_id, predecessor_watermark="",
                committed_watermark=run["source_generation_id"],
                full_graph=graph, incremental_graph=graph,
                dispatch_id=dispatch["dispatch_id"], baseline={
                    "scope": scope, "lineage_key": lineage,
                    "schema_version": "ontology-graph-v1", "coverage": "complete",
                    "row_hashes": graph_row_hashes(graph), "graph": graph,
                    "source_fingerprint": "offline-fingerprint",
                    "inventory_generation_id": run["source_generation_id"],
                    "inventory_history_lineage_id": run["source_generation_id"],
                    "dispatch_content_hash": dispatch["content_hash"],
                },
                baseline_expected_revision=None, run_id=run["run_id"],
                owner=run["lease_owner"], fencing_token=run["fencing_token"], now=NOW,
            )
        except RunClaimConflict:
            return dispatch["dispatch_id"], False
        coordinator.activate_publish(
            dispatch["dispatch_id"], content_hash=dispatch["content_hash"], now=NOW
        )
        return dispatch["dispatch_id"], True

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(commit, runs))
    assert sum(won for _, won in outcomes) == 1
    winning_id = next(dispatch_id for dispatch_id, won in outcomes if won)
    losing_id = next(dispatch_id for dispatch_id, won in outcomes if not won)
    due = dispatches.publisher().list_due_publish(now=NOW, limit=10)
    assert [row["dispatch_id"] for row in due] == [winning_id]
    assert coordinator.get_publish(losing_id)["status"] == "staged"
    assert _baseline(store)["dispatch_id"] == winning_id


def test_legacy_and_gated_dispatches_cannot_be_reused_interchangeably(tmp_path):
    coordinator = PublisherDispatchStore(str(tmp_path / "dispatch")).coordinator()
    args = {
        "run_id": "run-1", "connection_id": CONNECTION.connection_id,
        "source_generation_id": "source-1", "candidate": {}, "now": NOW,
    }
    coordinator.create_publish(**args)
    with pytest.raises(DispatchConflict, match="dispatch_gate_conflict"):
        coordinator.create_publish(**args, staged=True)


def test_fresh_isolated_lineage_does_not_rewrite_legacy_predecessor(
    tmp_path, monkeypatch
):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path / "legacy", monkeypatch, None
    )
    scope = CONNECTION.scope_key.casefold()
    lineage = "inventory+appdependencies:v1"
    graph = normalize_graph_state(entities=[], relationships=[], pending_relationships=[])
    legacy_dispatch, _ = dispatches.coordinator().create_publish(
        run_id="legacy-run",
        connection_id=CONNECTION.connection_id,
        source_generation_id="legacy-source",
        candidate={},
        now=clock[0],
    )
    store.select_reconciliation_mode(
        connection_id=CONNECTION.connection_id,
        now=clock[0],
        baseline_scope=scope,
        baseline_lineage_key=lineage,
    )
    store.commit_reconciliation(
        connection_id=CONNECTION.connection_id,
        predecessor_watermark="",
        committed_watermark="legacy-source",
        full_graph=graph,
        incremental_graph=graph,
        dispatch_id=legacy_dispatch["dispatch_id"],
        now=clock[0],
        baseline={
            "scope": scope,
            "lineage_key": lineage,
            "schema_version": "ontology-graph-v1",
            "coverage": "complete",
            "row_hashes": graph_row_hashes(graph),
            "graph": graph,
            "source_fingerprint": "legacy-fingerprint",
        },
    )
    legacy_baseline = _baseline(store)
    legacy_control = store.get_reconciliation_control(CONNECTION.connection_id)
    legacy_queue = dispatches.coordinator().list_publish()
    run = _claimed_run(store, "new-source", clock[0])

    with pytest.raises(
        InventoryCoverageError, match="inventory_predecessor_proof_missing_or_legacy"
    ):
        asyncio.run(processor(CONNECTION, run))
    assert _baseline(store) == legacy_baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == legacy_control
    assert dispatches.coordinator().list_publish() == legacy_queue

    fresh_clock, _, _, fresh_store, fresh_dispatches, fresh_processor = (
        _processor_environment(tmp_path / "isolated", monkeypatch, None)
    )
    fresh_run = _claimed_run(fresh_store, "fresh-source", fresh_clock[0])
    result = asyncio.run(fresh_processor(CONNECTION, fresh_run))
    fresh_baseline = _baseline(fresh_store)
    fresh_queue = fresh_dispatches.coordinator().list_publish()
    assert result["status"] == "dispatch_created"
    assert len(fresh_queue) == 1
    assert fresh_queue[0]["status"] == "pending"
    assert fresh_queue[0]["candidate"]["source_binding"]
    assert fresh_baseline["inventory_generation_id"]
    assert fresh_baseline["inventory_history_lineage_id"]
    assert fresh_baseline["dispatch_id"] == fresh_queue[0]["dispatch_id"]
    assert _baseline(store) == legacy_baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == legacy_control
    assert dispatches.coordinator().list_publish() == legacy_queue


@pytest.mark.parametrize("damage", ["state-generation", "state-watermark", "missing-state"])
def test_inconsistent_predecessor_cannot_recover_by_propagating_a_new_lineage(
    tmp_path, damage
):
    clock = [NOW]
    service = _service(tmp_path, TypedSource(lambda: clock[0]), lambda: clock[0])
    service.run()
    state = service.state.load()
    if damage == "missing-state":
        Path(service.state.path).unlink()
    else:
        state["lastRunId" if damage == "state-generation" else "resourceChangesWatermark"] = (
            "wrong" if damage == "state-generation" else "2026-09-06T00:00:00Z"
        )
        service.state.save(state)
    for _ in range(2):
        clock[0] += timedelta(minutes=1)
        manifest = service.run()
        _, datasets = service.store.read_verified_generation(
            manifest["runId"], required_datasets=_INVENTORY_GRAPH_DATASETS
        )
        with pytest.raises(InventoryCoverageError, match="inventory_coverage_predecessor_unproved"):
            _validate(manifest, datasets, now=clock[0])


def test_retry_revalidates_immutable_snapshot_freshness(tmp_path, monkeypatch):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    run = _claimed_run(store, "source-1", clock[0])
    _, bound = asyncio.run(processor._source_snapshot(CONNECTION, run))
    clock[0] += timedelta(hours=25)
    with pytest.raises(InventoryCoverageError, match="inventory_query_stale"):
        asyncio.run(processor(CONNECTION, bound))
    assert dispatches.coordinator().list_publish() == []
    assert _baseline(store) is None


def test_reconciliation_checks_lease_after_acquiring_the_store_lock(tmp_path, monkeypatch):
    clock, _, _, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    run = _claimed_run(store, "source-1", clock[0])
    original_commit = store.commit_reconciliation
    original_lock = store._claim_lock

    @contextmanager
    def delayed_lock():
        clock[0] += timedelta(seconds=61)
        with original_lock():
            yield

    def delayed_commit(*args, **kwargs):
        with monkeypatch.context() as patch:
            patch.setattr(store, "_claim_lock", delayed_lock)
            return original_commit(*args, **kwargs)

    monkeypatch.setattr(store, "commit_reconciliation", delayed_commit)
    with pytest.raises(RunLeaseLost):
        asyncio.run(processor(CONNECTION, run))
    records = dispatches.coordinator().list_publish()
    assert len(records) == 1 and records[0]["status"] == "staged"
    assert dispatches.publisher().list_due_publish(now=clock[0], limit=10) == []
    assert _baseline(store) is None


_COST_COLUMNS = [
    {"name": name}
    for name in (
        "PreTaxCost", "UsageDate", "Currency", "ResourceId",
        "ResourceGroupName", "ServiceName",
    )
]
_COST_RESOURCE = (
    "/subscriptions/sub-1/resourceGroups/rg-prod/providers/"
    "Microsoft.Compute/virtualMachines/vm-prod-01"
)


def _cost_environment(tmp_path, monkeypatch, responses):
    clock, source, service, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )

    class Credential:
        def get_token(self, _scope):
            return type("Token", (), {"token": "test-token"})()

    client = AzureCostManagementClient(
        Credential(), requester=lambda *_args, **_kwargs: responses.pop(0),
        max_retries=0,
    )
    service = IngestionService(
        replace(service.config, cost_management_enabled=True, cost_management_lookback_days=1),
        source=source,
        cost_source=CostActualsSource(cost=client),
        clock=lambda: clock[0],
    )
    monkeypatch.setattr(
        "ontology_discovery.runtime.build_connection_ingestion", lambda *_args, **_kwargs: service
    )
    return clock, source, service, store, dispatches, processor


def _cost_response(rows):
    return httpx.Response(200, json={"properties": {"columns": _COST_COLUMNS, "rows": rows}})


def test_cost_window_preserves_prior_rows_and_disabled_source_preserves_them_again(
    tmp_path, monkeypatch
):
    responses = [
        _cost_response([[12.0, "20260907", "AUD", _COST_RESOURCE, "rg-prod", "Compute"]]),
        _cost_response([]),
    ]
    clock, _, service, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, responses
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    first_candidate = dispatches.coordinator().list_publish()[0]["candidate"]
    first_cost = [row for row in first_candidate["entities"] if row["entity_type"] == "CostActual"]
    assert len(first_cost) == 1
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])
    assert first_cost[0]["tenant_id"] == CONNECTION.tenant_id

    clock[0] += timedelta(days=1, minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    second_candidate = next(
        row["candidate"] for row in dispatches.coordinator().list_publish()
        if row["run_id"] == second["run_id"]
    )
    simulate_publisher_completion(dispatches, second["run_id"], clock[0])
    assert first_cost[0] in second_candidate["entities"]
    cost_id = first_cost[0]["resource_id"]
    original_edges = {
        row["resource_id"] for row in first_candidate["relationships"]
        if cost_id in (row["subject_id"], row["object_id"])
    }
    assert original_edges
    assert original_edges <= {row["resource_id"] for row in second_candidate["relationships"]}

    service.config = replace(service.config, cost_management_enabled=False)
    clock[0] += timedelta(minutes=1)
    third = _claimed_run(store, "source-3", clock[0])
    asyncio.run(processor(CONNECTION, third))
    third_candidate = next(
        row["candidate"] for row in dispatches.coordinator().list_publish()
        if row["run_id"] == third["run_id"]
    )
    assert first_cost[0] in third_candidate["entities"]
    assert original_edges <= {row["resource_id"] for row in third_candidate["relationships"]}


def test_healthy_empty_cost_window_retires_rows_within_that_window(tmp_path, monkeypatch):
    responses = [
        _cost_response([[12.0, "20260907", "AUD", _COST_RESOURCE, "rg-prod", "Compute"]]),
        _cost_response([]),
    ]
    clock, _, _, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, responses
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    first_candidate = dispatches.coordinator().list_publish()[0]["candidate"]
    cost_id = next(
        row["resource_id"] for row in first_candidate["entities"]
        if row["entity_type"] == "CostActual"
    )
    simulate_publisher_completion(dispatches, first["run_id"], clock[0])

    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    asyncio.run(processor(CONNECTION, second))
    candidate = next(
        row["candidate"] for row in dispatches.coordinator().list_publish()
        if row["run_id"] == second["run_id"]
    )
    assert cost_id not in {row["resource_id"] for row in candidate["entities"]}
    assert all(
        cost_id not in (row["subject_id"], row["object_id"])
        for row in candidate["relationships"]
    )


@pytest.mark.parametrize("status", [409, 429, 503])
def test_cost_provider_failures_block_graph_replacement_without_failing_ingestion(
    tmp_path, monkeypatch, status
):
    responses = [
        _cost_response([[12.0, "20260907", "AUD", _COST_RESOURCE, "rg-prod", "Compute"]]),
        httpx.Response(status, json={"error": {"code": str(status)}}),
    ]
    clock, _, service, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, responses
    )
    first = _claimed_run(store, "source-1", clock[0])
    asyncio.run(processor(CONNECTION, first))
    baseline = _baseline(store)
    control = store.get_reconciliation_control(CONNECTION.connection_id)
    clock[0] += timedelta(minutes=1)
    second = _claimed_run(store, "source-2", clock[0])
    with pytest.raises(InventoryCoverageError, match="cost_coverage_incomplete"):
        asyncio.run(processor(CONNECTION, second))
    assert service.state.load()["lastRunId"] != baseline["inventory_generation_id"]
    assert _baseline(store) == baseline
    assert store.get_reconciliation_control(CONNECTION.connection_id) == control
    assert len(dispatches.coordinator().list_publish()) == 1


def test_cost_throttle_delays_durable_scheduler_retry_until_provider_time(
    tmp_path, monkeypatch
):
    responses = [
        httpx.Response(
            429,
            headers={"x-ms-ratelimit-microsoft.costmanagement-clienttype-retry-after": "120"},
        ),
        _cost_response([]),
    ]
    clock, _, service, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, responses
    )
    client = service.cost_source.cost
    client.now = lambda: clock[0]
    request_times = []

    def request(*_args, **_kwargs):
        request_times.append(clock[0])
        if len(request_times) == 1:
            clock[0] += timedelta(seconds=10)
        return responses.pop(0)

    client.requester = request
    registry = ConnectionRegistry(str(tmp_path / "connections"))
    registry.add(CONNECTION)

    def scheduler(run_store):
        return EligibleConnectionScheduler(
            registry=registry,
            run_store=run_store,
            processor=processor,
            source_generation=lambda _connection: "source-1",
            owner="worker",
            now=lambda: clock[0],
        )

    assert asyncio.run(scheduler(store).run_once())["retrying"] == 1
    retry_at = NOW + timedelta(seconds=130)
    run = store.list_runs()[0]
    assert run["next_attempt_at"] == retry_at.isoformat()
    assert store.active_or_latest_epoch()["members"][CONNECTION.connection_id][
        "next_attempt_at"
    ] == retry_at.isoformat()
    assert dispatches.coordinator().list_publish() == []
    assert not service.state.load().get("resourceChangesWatermark")
    with pytest.raises(RunClaimConflict):
        store.claim(
            run["run_id"],
            expected_revision=run["revision"],
            owner="early-worker",
            lease_seconds=60,
            now=clock[0],
        )

    original_epoch = store.active_or_latest_epoch()
    store.record_epoch_outcome(
        original_epoch["epoch_id"],
        CONNECTION.connection_id,
        outcome="excluded",
        reason_code="test_epoch_replacement",
        now=clock[0],
    )
    _, revision = registry.get_with_revision(CONNECTION.connection_id)
    registry.save(
        replace(CONNECTION, metadata={"owner": "updated"}),
        expected_revision=revision,
    )
    assert asyncio.run(scheduler(store).run_once())["retrying"] == 1
    assert store.active_or_latest_epoch()["members"][CONNECTION.connection_id][
        "next_attempt_at"
    ] == retry_at.isoformat()
    assert len(request_times) == 1

    clock[0] = retry_at - timedelta(seconds=1)
    restarted = scheduler(OntologyRunStore(store.path))
    assert asyncio.run(restarted.run_once())["selected"] == 0
    assert len(request_times) == 1
    clock[0] = retry_at
    assert asyncio.run(restarted.run_once())["processed"] == 1
    assert request_times == [NOW, retry_at]
    assert len(dispatches.coordinator().list_publish()) == 1


@pytest.mark.parametrize(
    ("header", "expected_status", "expected_reason"),
    [
        ("invalid", "failed", "cost_retry_delay_invalid"),
        ("3600", "retrying", "retryable_failure"),
    ],
)
def test_cost_throttle_invalid_or_beyond_deadline_never_retries_early(
    tmp_path, monkeypatch, header, expected_status, expected_reason
):
    responses = [
        httpx.Response(
            429,
            headers={"x-ms-ratelimit-microsoft.costmanagement-clienttype-retry-after": header},
        )
    ]
    clock, _, service, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, responses
    )
    service.cost_source.cost.now = lambda: clock[0]
    registry = ConnectionRegistry(str(tmp_path / "connections"))
    registry.add(CONNECTION)
    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=processor,
        source_generation=lambda _connection: "source-1",
        owner="worker",
        now=lambda: clock[0],
    )

    result = asyncio.run(scheduler.run_once())
    run = store.list_runs()[0]
    assert run["status"] == expected_status
    assert store.active_or_latest_epoch()["members"][CONNECTION.connection_id][
        "reason_code"
    ] == expected_reason
    assert result["failed" if expected_status == "failed" else "retrying"] == 1
    assert dispatches.coordinator().list_publish() == []
    assert not service.state.load().get("resourceChangesWatermark")

    deadline = datetime.fromisoformat(run["deadline_at"])
    if expected_status == "retrying":
        assert datetime.fromisoformat(run["next_attempt_at"]) == NOW + timedelta(hours=1)
        assert store.active_or_latest_epoch()["members"][CONNECTION.connection_id][
            "next_attempt_at"
        ] == deadline.isoformat()
        with pytest.raises(RunClaimConflict):
            store.claim(
                run["run_id"],
                expected_revision=run["revision"],
                owner="early-worker",
                lease_seconds=60,
                now=deadline,
            )
        clock[0] = deadline
        assert asyncio.run(scheduler.run_once())["failed"] == 1
        assert store.get(run["run_id"])["failure_class"] == "deadline_exceeded"
    else:
        clock[0] = deadline
        assert asyncio.run(scheduler.run_once())["selected"] == 0
    assert responses == []


def test_cost_retry_boundary_survives_other_incomplete_inventory(
    tmp_path, monkeypatch
):
    responses = [
        httpx.Response(
            429,
            headers={"x-ms-ratelimit-microsoft.costmanagement-clienttype-retry-after": "120"},
        )
    ]
    clock, source, service, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, responses
    )
    source.failure = "resources"
    service.cost_source.cost.now = lambda: clock[0]
    registry = ConnectionRegistry(str(tmp_path / "connections"))
    registry.add(CONNECTION)
    scheduler = EligibleConnectionScheduler(
        registry=registry,
        run_store=store,
        processor=processor,
        source_generation=lambda _connection: "source-1",
        owner="worker",
        now=lambda: clock[0],
    )

    assert asyncio.run(scheduler.run_once())["retrying"] == 1
    assert store.list_runs()[0]["next_attempt_at"] == (NOW + timedelta(seconds=120)).isoformat()
    assert dispatches.coordinator().list_publish() == []
    assert not service.state.load().get("resourceChangesWatermark")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"properties": {"columns": _COST_COLUMNS, "rows": [],
                                                 "nextLink": "https://example.invalid/next"}}),
        httpx.Response(200, json={"properties": {"columns": [], "rows": []}}),
        httpx.Response(200, json={"properties": {"columns": [{"name": "PreTaxCost"}], "rows": []}}),
        _cost_response([[12.0, "not-a-date", "AUD", _COST_RESOURCE, "rg-prod", "Compute"]]),
        _cost_response([[None, "20260907", "AUD", _COST_RESOURCE, "rg-prod", "Compute"]]),
    ],
)
def test_incomplete_cost_response_never_proves_coverage(tmp_path, monkeypatch, response):
    clock, _, _, store, dispatches, processor = _cost_environment(
        tmp_path, monkeypatch, [response]
    )
    run = _claimed_run(store, "source-1", clock[0])
    with pytest.raises(InventoryCoverageError, match="cost_coverage"):
        asyncio.run(processor(CONNECTION, run))
    assert _baseline(store) is None
    assert dispatches.coordinator().list_publish() == []
