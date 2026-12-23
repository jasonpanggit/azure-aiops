from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from fabric.dataset_mapper import InventoryDatasetMapper
from onboarding import ingestion_service, runtime
from onboarding.arg_partitioning import HASH_PARTITION_ALGORITHM, hash_partition_index
from onboarding.azure_clients import AzureResourceGraphClient
from onboarding.config import ConnectorConfig
from onboarding.paths import connection_dataset_root
from ontology.ontology_validator import OntologyValidator
from ontology.subscription_connection import SubscriptionConnection
from storage import datasets
from storage.locking import RunLock


def test_situations_are_registered_as_ontology_entities_with_typed_links(tmp_path) -> None:
    from datetime import UTC, datetime

    from onboarding.graph_normalize import Normalizer
    from onboarding.ingestion_storage import DatasetStore

    observed = datetime(2026, 8, 25, tzinfo=UTC)
    graph = Normalizer().normalize(
        {
            "resources": [{"id": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm", "subscriptionId": "sub-a", "type": "Microsoft.Compute/virtualMachines"}],
            "resource_changes": [{"id": "change", "properties": {"targetResourceId": "/subscriptions/sub-a/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm", "changeType": "write", "changeAttributes": {"timestamp": observed.isoformat()}}}],
        },
        observed,
    )
    from situations.materializer import materialize_graph

    generated = materialize_graph(graph, "run", ingested_at=observed.isoformat())
    for name, rows in generated.items():
        setattr(graph, name, rows)
    store = DatasetStore(tmp_path)
    store.publish(graph, {}, {"runId": "run", "startedAt": observed.isoformat()})
    datasets = InventoryDatasetMapper().load(tmp_path / "current", "sync")
    report = OntologyValidator().validate(datasets["ontology_entities"], datasets["ontology_relationships"])
    assert report.passed
    assert any(row["entity_type"] == "Situation" for row in datasets["ontology_entities"])
    assert any(row["subject_type"] == "Situation" for row in datasets["ontology_relationships"])


def test_required_operational_link_families_are_retained_when_unresolved() -> None:
    from datetime import UTC, datetime

    from onboarding.graph_normalize import Normalizer

    resource_id = "/subscriptions/sub-a/resource-groups/rg/providers/microsoft.compute/virtualmachines/vm"
    related = [
        {"entity_type": entity_type, "entity_id": f"{entity_type.lower()}-1"}
        for entity_type in (
            "Incident",
            "Exposure",
            "Compliance",
            "Vulnerability",
            "Change",
            "Service",
            "OperationalTwin",
        )
    ]
    graph = Normalizer().normalize(
        {
            "resources": [{"id": resource_id, "subscriptionId": "sub-a", "type": "Microsoft.Compute/virtualMachines"}],
            "monitor": [
                {
                    "id": "monitor-1",
                    "resource_id": resource_id,
                    "observed_at": "2026-08-25T01:00:00Z",
                    "related_entities": related,
                }
            ],
        },
        datetime(2026, 8, 25, 2, tzinfo=UTC),
        run_id="links-run",
    )

    links = graph.links
    assert {
        link["entity_type"] for link in links
    } >= {"Incident", "Exposure", "Compliance", "Vulnerability", "Change", "Resource", "Service", "OperationalTwin"}
    assert all(link["quality"] == "unresolved" for link in links if link["entity_type"] != "Resource")
    assert any(link["entity_type"] == "Resource" and link["quality"] == "resolved" for link in links)


_SUB = "11111111-2222-4333-8444-555555555555"
_TENANT = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_CONNECTION = "example-monitor"
_GROUP = f"/subscriptions/{_SUB}/resourcegroups/example-group"
_RESOURCE = f"{_GROUP}/providers/microsoft.storage/storageaccounts/examplestorage"
_ALERT = f"/subscriptions/{_SUB}/providers/Microsoft.AlertsManagement/alerts/Example-Alert"
_START = datetime(2026, 12, 12, 12, tzinfo=UTC)
_CHANGE_TIME = "2026-12-12T10:00:00Z"
_ALERT_TIME = "2026-12-12T11:00:00Z"
_PRIVATE = "._aiops_monitor_lineage.json"
_DEFAULT = object()


def _raw_alert(name="Example-Alert", **essentials):
    return {
        "id": _ALERT.rsplit("/", 1)[0] + "/" + name,
        "type": "microsoft.alertsmanagement/alerts",
        "tenantId": _TENANT,
        "subscriptionId": _SUB,
        "properties": {"essentials": {
            "targetResource": _RESOURCE.upper(),
            "startDateTime": _ALERT_TIME,
            "alertState": "Acknowledged",
            "severity": "Sev2",
            **essentials,
        }},
    }


def _raw_resource(**fields):
    return {
        "id": _RESOURCE, "type": "microsoft.storage/storageaccounts",
        "resourceGroup": "example-group", "location": "westus",
        "tenantId": _TENANT, "subscriptionId": _SUB, **fields,
    }


def _raw_group(**fields):
    return {
        "id": _GROUP, "name": "example-group", "location": "westus",
        "type": "microsoft.resources/subscriptions/resourcegroups",
        "tenantId": _TENANT, "subscriptionId": _SUB, **fields,
    }


def _raw_change(name="example-change", target=_RESOURCE, timestamp=_CHANGE_TIME, **fields):
    return {
        "id": f"{target}/changes/{name}", "tenantId": _TENANT, "subscriptionId": _SUB,
        "properties": {"targetResourceId": target, "changeType": "Update",
                       "changeAttributes": {"timestamp": timestamp}},
        **fields,
    }


def _page(rows, **metadata):
    return {"data": rows, "count": len(rows), "totalRecords": len(rows),
            "resultTruncated": "false", **metadata}


def publish_monitor_fixture(
    home, monkeypatch, *, reply=_DEFAULT, resources=_DEFAULT, containers=_DEFAULT,
    changes=_DEFAULT, clock=_START, run_id="monitor-source-a", legacy=False,
):
    """Local source-shaped ARG transport → configured service → real fenced publisher."""
    monitor_requests = []
    ordinary_requests = []
    payloads = {
        "resources": [_raw_resource()] if resources is _DEFAULT else resources,
        "resourcecontainers": [_raw_group()] if containers is _DEFAULT else containers,
        "resourcechanges": [_raw_change()] if changes is _DEFAULT else changes,
    }
    if reply is _DEFAULT:
        reply = _page([_raw_alert()])

    def prohibited(*_args, **_kwargs):
        pytest.fail("A non-fixture provider port was invoked")

    class FixtureCredential:
        def get_token(self, scope):
            assert scope == "https://management.azure.com/.default"
            return SimpleNamespace(token="fixture-monitor-token")

    def requester(method, url, **kwargs):
        assert method == "POST"
        assert url == "https://management.azure.com/providers/Microsoft.ResourceGraph/resources"
        body = kwargs["json"]
        assert body["subscriptions"] == [_SUB]
        query = body["query"]
        table = query.split("|", 1)[0].strip().casefold()
        if table == "alertsmanagementresources":
            monitor_requests.append(body)
            assert len(monitor_requests) == 1
            assert body["options"] == {"$top": 21}
            return (httpx.Response(reply, json={"fixture": "denied"})
                    if isinstance(reply, int) else httpx.Response(200, json=reply))
        ordinary_requests.append(table)
        return httpx.Response(200, json=_page(payloads.get(table, [])))

    def describe(credential):
        assert credential is None
        return {"configured": False}

    monkeypatch.setattr(ingestion_service, "uuid", SimpleNamespace(uuid4=lambda: run_id))
    monkeypatch.setattr(httpx, "request", prohibited)
    monkeypatch.setattr(runtime, "build_connection_logs_client", lambda *_: None)
    monkeypatch.setattr(runtime, "build_connection_credential", lambda *_: FixtureCredential())
    service = runtime.build_onboarding_service(
        ConnectorConfig(home, retain_raw_queries=True, cost_management_enabled=False),
        resolver=SimpleNamespace(describe=describe, resolve=prohibited),
    )
    service.clock = service.health.clock = lambda: clock
    connection = SubscriptionConnection(_CONNECTION, "Example Monitor", _TENANT, _SUB)
    if not service.registry.exists(_CONNECTION):
        service.registry.add(connection)
    coordinator = service.sync_coordinator
    coordinator.clock = lambda: clock
    coordinator.transient_retry_attempts = 1
    original = coordinator.ingestion_factory

    def fixture_factory(conn):
        ingestion = original(conn)
        publisher_clocks = iter((clock,))
        ingestion.clock = lambda: next(publisher_clocks, clock + timedelta(seconds=3))
        ingestion.source.clock = lambda: clock + timedelta(seconds=2)
        assert type(ingestion.source.arg) is AzureResourceGraphClient
        ingestion.source.arg.requester = requester
        ingestion.source.arg.retry_sleep = prohibited
        if legacy:
            ingestion.source.monitor_lineage_binding = None
        return ingestion

    coordinator.ingestion_factory = fixture_factory
    report = service.sync(_CONNECTION, run_id="sync-" + run_id)
    assert {"resources", "resourcecontainers", "resourcechanges"} <= set(ordinary_requests)
    root = Path(connection_dataset_root(home.resolve(), _CONNECTION))
    store = datasets.DatasetStore(root)
    return SimpleNamespace(
        store=store, generation=root / "generations" / run_id, run_id=run_id,
        report=report, requests=monitor_requests, service=service,
    )


def _ordinary(fixture):
    assert fixture.report["status"] == "succeeded", fixture.report["message"]
    manifest, rows = fixture.store.read_verified_generation(fixture.run_id)
    assert manifest == fixture.report["manifest"]
    return manifest, rows


def _private(fixture):
    manifest, _ = _ordinary(fixture)
    reader = getattr(fixture.store, "read_monitor_lineage", None)
    assert reader is not None, "published cut has no dedicated private proof verifier"
    return reader(fixture.run_id, owner_root=fixture.store.root, ordinary_manifest=manifest)


def _body(fixture):
    assert (fixture.generation / _PRIVATE).is_file(), "source generation missing private proof"
    envelope = _private(fixture)
    assert envelope is not None, "private proof not independently verified"
    return envelope["body"]


def _assert_unavailable(fixture, sent):
    body = _body(fixture)
    assert body["coverage"] == {"state": "unavailable"}
    assert body["bundles"] == []
    assert len(fixture.requests) == sent


def test_monitor_lineage_closed_provider_bundle(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    body = _body(fixture)
    assert body["coverage"]["state"] == "positive"
    assert body["coverage"]["window_end"] == "2026-12-12T12:00:00Z"
    assert body["coverage"]["expires_at"] == "2026-12-13T12:00:00Z"
    assert (body["coverage"]["acquisition_completed_at"]
            == "2026-12-12T12:00:02Z")
    bundle, = body["bundles"]
    assert bundle["incident"]["source_id"] == _ALERT
    assert bundle["incident"]["observed_at"] == _ALERT_TIME
    assert bundle["evidence"]["observed_at"] == _ALERT_TIME
    assert bundle["evidence"]["ingested_at"] == "2026-12-12T12:00:03Z"
    assert {link["entity_type"] for link in bundle["links"]} == {"Resource", "Incident"}
    for child in (bundle["incident"], bundle["situation"], bundle["evidence"], *bundle["links"],
                  bundle["audit"], bundle["source_status"]):
        assert child["scope"] == {
            "connection_id": _CONNECTION, "tenant_id": _TENANT,
            "subscription_id": _SUB, "region": "westus",
        }
        assert child["owner_key"] == bundle["owner_key"]
    manifest, _ = _ordinary(fixture)
    declaration = _private(fixture)["declaration"]
    print(
        f"fixture generation={fixture.run_id} ordinary_integrity={manifest['integrityHash']} "
        f"private_integrity={declaration['integrity_digest']}"
    )


def test_monitor_lineage_covered_zero(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch, reply=_page([]))
    body = _body(fixture)
    assert body["coverage"]["state"] == "covered_zero"
    assert body["coverage"]["resource_id"] == _RESOURCE
    assert body["coverage"]["bundle_membership"] == []
    assert body["bundles"] == []
    assert body["fact_membership"]["changes"]
    assert len(fixture.requests) == 1


@pytest.mark.parametrize("positive", [True, False], ids=["positive", "covered-zero"])
def test_monitor_lineage_mixed_age_change_page(tmp_path, monkeypatch, positive):
    fresh = _raw_change()
    older = _raw_change("older-change", timestamp="2026-12-10T10:00:00Z")
    fixture = publish_monitor_fixture(
        tmp_path, monkeypatch, changes=[fresh, older], reply=_page([_raw_alert()] if positive else []),
    )
    _, rows = _ordinary(fixture)
    assert {row["id"] for row in rows["changes/resource_changes"]} == {fresh["id"], older["id"]}
    body = _body(fixture)
    assert body["coverage"]["state"] == ("positive" if positive else "covered_zero")
    assert body["source_bindings"]["changes"]["row_count"] == 2
    assert [member["key"] for member in body["fact_membership"]["changes"]] == [fresh["id"]]


@pytest.mark.parametrize(("arm_type", "kind"), [
    ("microsoft.compute/virtualmachines", "VirtualMachine"),
    ("microsoft.hybridcompute/machines", "ArcServer"),
])
def test_monitor_lineage_links_to_committed_inventory_type(tmp_path, monkeypatch, arm_type, kind):
    resource_id = f"{_GROUP}/providers/{arm_type}/example-machine"
    fixture = publish_monitor_fixture(
        tmp_path, monkeypatch, resources=[_raw_resource(id=resource_id, type=arm_type)],
        changes=[_raw_change(target=resource_id)], reply=_page([_raw_alert(targetResource=resource_id)]),
    )
    bundle, = _body(fixture)["bundles"]
    _, rows = _ordinary(fixture)
    assert any(row["id"] == resource_id for row in rows[f"entities/{kind}"])
    assert {(link["entity_type"], link["entity_id"]) for link in bundle["links"]} == {
        ("Incident", bundle["incident"]["id"]), (kind, resource_id),
    }


def test_monitor_lineage_preserves_subsecond_ingest_clock(tmp_path, monkeypatch):
    body = _body(publish_monitor_fixture(tmp_path, monkeypatch, clock=_START.replace(microsecond=250000)))
    bundle, = body["bundles"]
    acquired = datetime.fromisoformat(body["coverage"]["acquisition_completed_at"])
    ingested = datetime.fromisoformat(bundle["evidence"]["ingested_at"])
    assert ingested - acquired == timedelta(seconds=1)
    assert bundle["evidence"]["observed_at"] == _ALERT_TIME


def test_monitor_lineage_invalid_raw_change_type_cannot_prove_facts(tmp_path, monkeypatch):
    change = _raw_change()
    change["properties"]["changeType"] = 1
    fixture = publish_monitor_fixture(tmp_path, monkeypatch, changes=[change])
    _assert_unavailable(fixture, 0)
    assert fixture.store.read_dataset("changes/resource_changes")[0]["changeType"] == "1"


def test_monitor_lineage_denied_no_coverage(tmp_path, monkeypatch):
    _assert_unavailable(publish_monitor_fixture(tmp_path, monkeypatch, reply=403), 1)


def test_monitor_lineage_unqueried_no_coverage(tmp_path, monkeypatch):
    _assert_unavailable(publish_monitor_fixture(tmp_path, monkeypatch, changes=[]), 0)


def test_monitor_lineage_partial_no_coverage(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch, reply=_page([], resultTruncated=True))
    _assert_unavailable(fixture, 1)


@pytest.mark.parametrize("alert", [
    _raw_alert(targetResource=""),
    _raw_alert(targetResourceId=_RESOURCE + "-other"),
    _raw_alert(startDateTime="2026-12-11T11:59:59Z"),
    _raw_alert(startDateTime="2026-12-12T12:00:01Z"),
    _raw_alert(startDateTime="2026-12-12T12:00:00.0000001Z"),
    _raw_alert(startDateTime="2026-12-12T11:00:00"),
    {**_raw_alert(), "id": _RESOURCE},
    {**_raw_alert(), "tenantId": ""},
    {**_raw_alert(), "subscriptionId": "foreign"},
    {**_raw_alert(), "id": _ALERT.replace(_SUB, "00000000-0000-4000-8000-000000000000")},
], ids=["unbound", "conflict", "stale", "future", "sub-microsecond-future", "unclocked", "wrong-id", "untenanted",
        "foreign-scope", "foreign-id"])
def test_monitor_lineage_alert_admission_rejects_entire_page(tmp_path, monkeypatch, alert):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch, reply=_page([_raw_alert("Good"), alert]))
    _assert_unavailable(fixture, 1)


def test_monitor_lineage_duplicate_provider_id_refused(tmp_path, monkeypatch):
    reply = _page([_raw_alert(), _raw_alert("example-alert")])
    _assert_unavailable(publish_monitor_fixture(tmp_path, monkeypatch, reply=reply), 1)


def test_monitor_lineage_page_cap(tmp_path, monkeypatch):
    reply = _page([_raw_alert(f"Example-{i}") for i in range(21)])
    _assert_unavailable(publish_monitor_fixture(tmp_path, monkeypatch, reply=reply), 1)


def test_monitor_lineage_both_inclusive_bounds(tmp_path, monkeypatch):
    oldest = "2026-12-11T12:00:00Z"
    newest = "2026-12-12T12:00:00.0000000Z"
    fixture = publish_monitor_fixture(
        tmp_path, monkeypatch,
        reply=_page([_raw_alert("start", startDateTime=oldest), _raw_alert("end", startDateTime=newest)]),
    )
    assert {row["incident"]["observed_at"] for row in _body(fixture)["bundles"]} == {oldest, newest}


def test_monitor_lineage_maximum_page_and_serialization_budget(tmp_path, monkeypatch):
    reply = _page([_raw_alert(f"Example-{i}") for i in range(20)])
    positive = publish_monitor_fixture(tmp_path / "positive", monkeypatch, reply=reply)
    assert _body(positive)["coverage"]["row_count"] == 20
    path = positive.generation / _PRIVATE
    assert 4096 < path.stat().st_size <= 512 * 1024
    # Exercise the cap with real source bundles, without seeding a private body.
    with monkeypatch.context() as publish:
        publish.setitem(datasets._MONITOR_LIMITS, "activation_input", 4096)
        capped = publish_monitor_fixture(tmp_path / "capped", publish, reply=reply)
    _assert_unavailable(capped, 1)
    assert _ordinary(positive) == _ordinary(capped)
    assert (capped.generation / _PRIVATE).stat().st_size < 4096


@pytest.mark.parametrize("overrides", [
    {"resources": [_raw_resource(tenantId="foreign")]},
    {"resources": [_raw_resource(location="global")]},
    {"resources": [_raw_resource(), _raw_resource()]},
    {"changes": [_raw_change(timestamp="2026-12-11T11:59:59Z")]},
    {"changes": [_raw_change(), _raw_change(target=_RESOURCE + "-other")]},
    {"changes": [_raw_change(str(i)) for i in range(21)]},
], ids=["foreign-resource", "unknown-region", "duplicate-resource", "stale-change",
        "ambiguous-root", "change-cap"])
def test_monitor_lineage_root_admission_no_send(tmp_path, monkeypatch, overrides):
    _assert_unavailable(publish_monitor_fixture(tmp_path, monkeypatch, **overrides), 0)


def test_monitor_lineage_fresh_change_not_carried_history(tmp_path, monkeypatch):
    first = publish_monitor_fixture(tmp_path, monkeypatch)
    assert _body(first)["coverage"]["state"] == "positive"
    second = publish_monitor_fixture(
        tmp_path, monkeypatch, changes=[], clock=_START + timedelta(minutes=5), run_id="monitor-source-b",
    )
    _, rows = _ordinary(second)
    assert [row["changedAt"] for row in rows["changes/resource_changes"]] == [_CHANGE_TIME]
    _assert_unavailable(second, 0)
    assert _private(first)["body"]["coverage"]["state"] == "positive"


def test_monitor_lineage_actual_inventory_edge_membership(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    facts = _body(fixture)["fact_membership"]
    _, rows = _ordinary(fixture)
    change, = rows["changes/resource_changes"]
    edge, = [r for r in rows["relationships/relationships"] if r["subjectId"] == _RESOURCE]
    assert edge["objectId"] == _GROUP and edge["predicate"] == "belongsTo"
    assert edge["source"] == "arg:Resources"
    assert facts["changes"] == [
        {"type": "Change", "key": change["id"], "digest": datasets._canonical_hash(change)}
    ]
    assert facts["change_state"] == "publisher_attested_complete"
    assert facts["edges"] == [
        {"type": "Relationship", "key": edge["relationshipId"], "digest": datasets._canonical_hash(edge)}
    ]
    assert {row["key"]: row["digest"] for row in facts["endpoints"]} == {
        _RESOURCE: datasets._canonical_hash(rows["entities/Resource"][0]),
        _GROUP: datasets._canonical_hash(rows["entities/ResourceGroup"][0]),
    }


def test_monitor_lineage_unscoped_edge_endpoint_not_a_fact(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch, containers=[_raw_group(tenantId="foreign")])
    body = _body(fixture)
    assert body["coverage"]["state"] == "positive"
    assert body["fact_membership"]["edges"] == []
    assert body["fact_membership"]["edge_state"] == "partial"


def test_monitor_lineage_two_alert_owners_one_resource(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch, reply=_page([_raw_alert("A"), _raw_alert("B")]))
    body = _body(fixture)
    assert len({b["owner_key"] for b in body["bundles"]}) == 2
    assert len({b["situation"]["id"] for b in body["bundles"]}) == 2
    assert len({b["incident"]["id"] for b in body["bundles"]}) == 2
    for bundle in body["bundles"]:
        links = {link["entity_type"]: link["entity_id"] for link in bundle["links"]}
        assert links == {"Resource": _RESOURCE, "Incident": bundle["incident"]["id"]}
    assert len(_ordinary(fixture)[1]["entities/Resource"]) == 1
    assert body["coverage"]["bundle_membership"] == [
        {"key": b["owner_key"], "digest": datasets._canonical_hash(b)} for b in body["bundles"]
    ]


def test_monitor_lineage_ordinary_manifest_raw_ontology_and_sync_counts_unchanged(tmp_path, monkeypatch):
    fixtures = [
        publish_monitor_fixture(tmp_path / "legacy", monkeypatch, legacy=True),
        publish_monitor_fixture(tmp_path / "zero", monkeypatch, reply=_page([])),
        publish_monitor_fixture(tmp_path / "positive", monkeypatch),
        publish_monitor_fixture(tmp_path / "unavailable", monkeypatch, reply=403),
    ]
    for fixture, state in zip(fixtures[1:], ("covered_zero", "positive", "unavailable"), strict=True):
        assert _body(fixture)["coverage"]["state"] == state
    baseline = fixtures[0]
    assert not (baseline.generation / _PRIVATE).exists()
    assert baseline.report["record_count"] > 0
    legacy_manifest, legacy_rows = _ordinary(baseline)
    assert any(key.startswith("queries/") for key in legacy_rows)
    for fixture in fixtures:
        assert _ordinary(fixture) == (legacy_manifest, legacy_rows)
        assert (fixture.generation / "manifest.json").read_bytes() == (
            baseline.generation / "manifest.json").read_bytes()
        assert fixture.report == baseline.report
        detail = fixture.service.detail(_CONNECTION)
        baseline_detail = baseline.service.detail(_CONNECTION)
        assert Path(detail.pop("dataset_root")) == fixture.store.root
        assert Path(baseline_detail.pop("dataset_root")) == baseline.store.root
        assert detail == baseline_detail
        assert fixture.service.health_report(_CONNECTION) == baseline.service.health_report(_CONNECTION)
        assert _ALERT not in json.dumps(legacy_rows)
        assert "monitor_alert_lineage" not in json.dumps(fixture.report)


@pytest.mark.parametrize("claim", [
    f"{_PRIVATE}/data", f"{_PRIVATE.upper()}/data", f"{_PRIVATE}/nested/data",
])
def test_monitor_lineage_reserved_directory_claim(tmp_path, claim):
    store = datasets.DatasetStore(tmp_path, retain_raw_queries=True)
    assert not list(store.generations.iterdir())
    with pytest.raises(ValueError, match="reserved"):
        store.publish({claim: []}, {}, {"runId": "example", "status": "completed"})
    assert not list(store.generations.iterdir())
    with pytest.raises(ValueError, match="reserved"):
        store.read_dataset(claim)


def test_monitor_lineage_nearby_ordinary_mappings_remain_valid(tmp_path):
    store = datasets.DatasetStore(tmp_path, retain_raw_queries=True)
    row = {"id": "example"}
    store.publish({_PRIVATE: [row], f"{_PRIVATE}x/data": [row]}, {"monitor_lineage": []},
                  {"runId": "example", "status": "completed"})
    assert store.read_dataset(_PRIVATE) == [row]  # mapped to a sibling .jsonl, not the proof
    assert store.read_dataset(f"{_PRIVATE}x/data") == [row]
    assert not (Path(store.current_generation()) / _PRIVATE).exists()


def test_monitor_lineage_invalid_private_declaration_vs_ordinary_manifest(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    manifest, rows = _ordinary(fixture)
    path = fixture.generation / _PRIVATE
    assert path.is_file(), "source generation missing private proof"
    valid_private = path.read_bytes()
    original = json.loads(valid_private)
    original["declaration"]["schema_version"] = "unexpected"
    path.write_text(json.dumps(original))
    assert _ordinary(fixture) == (manifest, rows)
    assert _private(fixture) is None
    path.write_bytes(valid_private)
    assert _private(fixture) is not None
    invalid = json.loads((fixture.generation / "manifest.json").read_bytes())
    invalid["datasets"]["entities/Resource"]["rowCount"] = -1
    (fixture.generation / "manifest.json").write_text(json.dumps(invalid))
    with pytest.raises(TypeError, match="row count is invalid"):
        fixture.store.read_verified_generation(fixture.run_id)
    assert path.read_bytes() == valid_private
    assert fixture.store.read_monitor_lineage(
        fixture.run_id, owner_root=fixture.store.root, ordinary_manifest=manifest,
    ) is None


def test_monitor_lineage_invalid_private_body_vs_ordinary_reads(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    _, rows = _ordinary(fixture)
    path = fixture.generation / _PRIVATE
    assert path.is_file(), "source generation missing private proof"
    original = json.loads(path.read_bytes())
    original["body"]["coverage"]["resource_id"] += "-other"
    path.write_text(json.dumps(original))
    assert _private(fixture) is None
    assert fixture.store.read_dataset("entities/Resource") == rows["entities/Resource"]


@pytest.mark.parametrize("invalid", [
    "run", "scope", "child", "fact", "unproved-fact", "older-change", "unrelated-edge", "empty-complete",
    "receipt", "provider-owner",
])
def test_monitor_lineage_checks_source_claims_independently_of_byte_integrity(tmp_path, monkeypatch, invalid):
    neighbor = _RESOURCE + "-neighbor"
    older = _raw_change("older-change", timestamp="2026-12-10T10:00:00Z")
    fixture = publish_monitor_fixture(
        tmp_path, monkeypatch, resources=[_raw_resource(), _raw_resource(id=neighbor)],
        changes=[_raw_change(), older] if invalid == "older-change" else _DEFAULT,
    )
    manifest, rows = _ordinary(fixture)
    envelope = _private(fixture)
    assert envelope is not None
    declaration, body = envelope["declaration"], envelope["body"]
    match invalid:
        case "run":
            body["source_bindings"]["run_id"] = "different-fixture-run"
        case "scope":
            body["source_bindings"]["scope"] = {}
        case "child":
            bundle, = body["bundles"]
            bundle["evidence"]["owner_key"] = "different-fixture-owner"
            body["coverage"]["bundle_membership"][0]["digest"] = datasets._canonical_hash(bundle)
        case "fact":
            body["fact_membership"]["changes"][0]["type"] = "Resource"
        case "unproved-fact":
            body["fact_membership"]["changes"][0]["key"] = "another-fixture-change"
        case "older-change":
            row, = [item for item in rows["changes/resource_changes"] if item["id"] == older["id"]]
            assert row["lastObservedTimestamp"] == body["coverage"]["window_end"]
            body["fact_membership"]["changes"] = [{
                "type": "Change", "key": row["id"], "digest": datasets._canonical_hash(row),
            }]
        case "unrelated-edge":
            edge, = [row for row in rows["relationships/relationships"] if row["subjectId"] == neighbor]
            body["fact_membership"]["edges"] = [{
                "type": "Relationship", "key": edge["relationshipId"], "digest": datasets._canonical_hash(edge),
            }]
        case "empty-complete":
            body["fact_membership"]["edges"] = []
            root = body["coverage"]["resource_membership"]
            body["fact_membership"]["endpoints"] = [root]
            body["source_bindings"]["containers"] = None
        case "receipt":
            body["source_bindings"]["changes"]["completed_at"] = "2026-12-12T12:00:04Z"
        case "provider-owner":
            bundle, = body["bundles"]
            bundle["incident"]["source_id"] = bundle["evidence"]["source_id"] = _raw_alert("Other-Alert")["id"]
            body["coverage"]["bundle_membership"][0]["digest"] = datasets._canonical_hash(bundle)
    declaration.pop("integrity_digest")
    declaration["integrity_digest"] = datasets._canonical_hash(envelope)
    (fixture.generation / _PRIVATE).write_text(json.dumps(envelope))
    assert _private(fixture) is None
    publication = datasets.MonitorLineagePublication(
        owner_root=fixture.store.root, consumer_role="activation_input", body=body,
    )
    assert json.loads(datasets._monitor_wire(publication, manifest, rows))["body"] == datasets.unavailable_monitor_lineage()
    assert _ordinary(fixture) == (manifest, rows)


@pytest.mark.parametrize("variant", ["unpartitioned-receipt", "partitioned-receipt", "wrong-partition", "foreign-change-id"])
def test_monitor_lineage_distinguishes_incompatible_ordinary_change_evidence(tmp_path, monkeypatch, variant):
    fixture = publish_monitor_fixture(tmp_path / "source", monkeypatch)
    body = _body(fixture)
    manifest, rows = _ordinary(fixture)
    if variant != "foreign-change-id":
        receipt, = [item for item in manifest["ontologyInventory"]["queries"] if item["query_name"] == "resource_changes"]
        receipt["paging"]["pages_fetched"] = 4
        receipt["sequence"] = "1.0.0:4:1"
        if variant != "unpartitioned-receipt":
            counts = [0] * 4
            change, = rows["changes/resource_changes"]
            bucket = hash_partition_index(change["id"], len(counts))
            counts[bucket if variant == "partitioned-receipt" else (bucket + 1) % len(counts)] = 1
            receipt["paging"]["hash_partitioning"] = {
                "algorithm": HASH_PARTITION_ALGORITHM, "row_counts": counts, "initial_total": 1, "final_total": 1,
            }
    else:
        change, = rows["changes/resource_changes"]
        change["id"] = change["id"].replace(_SUB, "99999999-2222-4333-8444-555555555555")
        body["fact_membership"]["changes"] = [{
            "type": "Change", "key": change["id"], "digest": datasets._canonical_hash(change),
        }]

    store = datasets.DatasetStore(tmp_path / "verification")
    ontology, = rows.pop("ontology/ontology")
    publication = datasets.MonitorLineagePublication(
        owner_root=store.root, consumer_role="activation_input", body=body,
    )
    with RunLock(store.root) as lock:
        published = store.publish(rows, {}, manifest, ontology=ontology,
                                  assert_lock_held=lock.assert_held, monitor_lineage=publication)
    private = store.read_monitor_lineage(fixture.run_id, owner_root=store.root, ordinary_manifest=published)
    assert private is not None
    assert private["body"] == (body if variant == "partitioned-receipt" else datasets.unavailable_monitor_lineage())
    assert store.read_dataset("changes/resource_changes") == rows["changes/resource_changes"]


def test_monitor_lineage_windows_compatibility_copy_is_ordinary_only(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    manifest, rows = _ordinary(fixture)
    private = (fixture.generation / _PRIVATE).read_bytes()
    fixture.store.current.unlink()
    monkeypatch.setattr(datasets, "sys", SimpleNamespace(platform="win32", maxsize=datasets.sys.maxsize))

    fixture.store._activate_generation(fixture.generation)

    assert fixture.store.current_generation() == str(fixture.generation)
    assert fixture.store.current.is_dir() and not fixture.store.current.is_symlink()
    assert fixture.store.read_dataset("entities/Resource") == rows["entities/Resource"]
    assert json.loads((fixture.store.current / "manifest.json").read_bytes()) == manifest
    assert not (fixture.store.current / _PRIVATE).exists()
    assert (fixture.generation / _PRIVATE).read_bytes() == private


def test_monitor_lineage_windows_has_no_private_acquisition_or_stage(tmp_path, monkeypatch):
    monkeypatch.setattr(datasets, "sys", SimpleNamespace(platform="win32", maxsize=datasets.sys.maxsize))
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    _, rows = _ordinary(fixture)
    assert fixture.requests == []
    assert not (fixture.generation / _PRIVATE).exists()
    assert not (fixture.store.current / _PRIVATE).exists()
    assert fixture.store.read_dataset("entities/Resource") == rows["entities/Resource"]


def test_monitor_lineage_ordinary_file_handles_reject_reserved_identity(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    generation = fixture.generation
    reserved = generation / _PRIVATE
    dataset = generation / "entities" / "ExampleAlias.jsonl"
    dataset.hardlink_to(reserved)
    with pytest.raises(ValueError, match="aliases the reserved"):
        fixture.store.read_dataset("entities/ExampleAlias")

    ontology = generation / "ontology" / "ontology.json"
    ontology.unlink()
    ontology.hardlink_to(reserved)
    with pytest.raises(ValueError, match="aliases the reserved"):
        fixture.store._current_ontology()
    with pytest.raises(ValueError, match="aliases the reserved"):
        fixture.store.read_verified_generation(fixture.run_id)


def test_monitor_lineage_mismatched_private_manifest_binding(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    manifest, _ = _ordinary(fixture)
    assert _private(fixture) is not None
    ordinary = fixture.generation / "manifest.json"
    manifest["fixture_revision"] = "independent-ordinary-revision"
    manifest["integrityHash"] = datasets._manifest_integrity_hash(manifest)
    ordinary.write_text(json.dumps(manifest))
    assert fixture.store.verify_generation(fixture.run_id) == manifest
    assert fixture.store.read_monitor_lineage(
        fixture.run_id, owner_root=fixture.store.root, ordinary_manifest=manifest,
    ) is None


def test_monitor_lineage_verified_ordinary_pin_cannot_be_substituted(tmp_path, monkeypatch):
    first = publish_monitor_fixture(tmp_path / "first", monkeypatch)
    another = publish_monitor_fixture(tmp_path / "another", monkeypatch)
    pin, manifest, rows = first.store.verify_monitor_ordinary_pin(
        first.run_id, owner_root=first.store.root, required_datasets={"entities/Resource"},
    )
    assert len(rows["entities/Resource"]) == 1
    assert first.store.read_monitor_lineage(
        first.run_id, owner_root=first.store.root, ordinary_manifest=manifest, verified_pin=pin,
    ) is not None
    assert another.store.verify_generation(another.run_id) == manifest
    assert another.store.read_monitor_lineage(
        another.run_id, owner_root=another.store.root, ordinary_manifest=manifest, verified_pin=pin,
    ) is None


def test_monitor_lineage_pin_binds_derived_manifest_fields(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    pin, manifest, _ = fixture.store.verify_monitor_ordinary_pin(fixture.run_id, owner_root=fixture.store.root)
    different = {**manifest, "contentHash": "1" * 64}
    for candidate in (None, pin):
        assert fixture.store.read_monitor_lineage(
            fixture.run_id, owner_root=fixture.store.root, ordinary_manifest=different, verified_pin=candidate,
        ) is None


def test_monitor_lineage_rejects_copied_root(tmp_path, monkeypatch):
    first = publish_monitor_fixture(tmp_path / "first", monkeypatch)
    second = publish_monitor_fixture(tmp_path / "second", monkeypatch)
    assert _ordinary(first) == _ordinary(second)
    assert (first.generation / _PRIVATE).is_file(), "source generation missing private proof"
    (second.generation / _PRIVATE).write_bytes((first.generation / _PRIVATE).read_bytes())
    assert _private(second) is None


def test_monitor_lineage_rejects_oversize_file(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    (fixture.generation / _PRIVATE).write_bytes(b" " * (512 * 1024 + 1))
    assert _private(fixture) is None


def test_monitor_lineage_rejects_private_symlink(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    path = fixture.generation / _PRIVATE
    backup = fixture.generation / "fixture-copy.json"
    assert path.is_file(), "source generation missing private proof"
    path.rename(backup)
    path.symlink_to(backup.name)
    assert _private(fixture) is None


def test_monitor_lineage_ordinary_read_refuses_reserved_symlink_mapping(tmp_path, monkeypatch):
    fixture = publish_monitor_fixture(tmp_path, monkeypatch)
    assert _private(fixture) is not None
    (fixture.generation / "fixture-alias.jsonl").symlink_to(_PRIVATE)
    with pytest.raises(ValueError, match="reserved"):
        fixture.store.read_dataset("fixture-alias")


def test_monitor_lineage_reused_id_suffix_cannot_renew_ownership(tmp_path, monkeypatch):
    first = publish_monitor_fixture(tmp_path, monkeypatch)
    second = publish_monitor_fixture(
        tmp_path, monkeypatch, run_id=first.run_id, clock=_START + timedelta(minutes=5),
    )
    selected = Path(second.store.current_generation())
    assert selected.name.startswith(f"{first.run_id}-")
    assert (first.generation / _PRIVATE).is_file()
    assert not (selected / _PRIVATE).exists()
    manifest, _ = second.store.read_verified_generation(selected.name, expected_run_id=first.run_id)
    (selected / _PRIVATE).write_bytes((first.generation / _PRIVATE).read_bytes())
    assert second.store.read_monitor_lineage(
        selected.name, owner_root=second.store.root, ordinary_manifest=manifest,
    ) is None


def test_monitor_lineage_late_staging_failure_preserves_pointer(tmp_path, monkeypatch):
    first = publish_monitor_fixture(tmp_path, monkeypatch)
    original = datasets._secure_text

    def interrupt(path, content):
        if path.name == _PRIVATE:
            assert (path.parent / "manifest.json").is_file()
            raise OSError("fixture-only stage interruption")
        return original(path, content)

    monkeypatch.setattr(datasets, "_secure_text", interrupt)
    second = publish_monitor_fixture(
        tmp_path, monkeypatch, run_id="monitor-source-b", clock=_START + timedelta(minutes=5),
    )
    assert second.report["status"] == "failed"
    assert Path(second.store.current_generation()) == first.generation
    assert not second.generation.exists()
    assert list(second.store.generations.iterdir()) == [first.generation]
