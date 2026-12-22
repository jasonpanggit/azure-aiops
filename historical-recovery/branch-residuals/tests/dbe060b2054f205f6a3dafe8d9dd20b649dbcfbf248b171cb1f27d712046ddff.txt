from __future__ import annotations

import asyncio
import copy
import json
import sys
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

from intelligence.vulnerability.acquisition import QueryExecutionReceipt
from onboarding.arg_partitioning import hash_partition_index, hash_partition_predicate
from onboarding.arg_query_execution import query_digest, sent_query_digest
from onboarding.azure_clients import AzureResourceGraphClient, PagedArgQueryResult
from onboarding.discovery_source import AzureResourceGraphSource
from onboarding.inventory_coverage import InventoryCoverageError
from onboarding.query_catalog import QueryCatalog
from ontology_discovery.resource_query_proof import verify_bound_resource_query
from ontology_discovery.source_binding import (
    INVENTORY_GRAPH_DATASETS,
    manifest_digest,
    verify_fresh_bound_source,
)
from storage.bounded_reads import BoundedReadLimitError, BoundedReadUnsupportedError
from storage.datasets import _manifest_integrity_hash
from tests.test_ontology_inventory_coverage import (
    CONNECTION,
    _claimed_run,
    _processor_environment,
)
from tests.test_ontology_source_binding import _produce

_FILTER = " | where type !~ 'microsoft.compute/virtualmachines'"


class FixtureRequester:
    def __init__(self, rows, base_query, *, page_size=1000, mutate=None, attach=True):
        self.rows = rows
        self.base_query = base_query
        self.page_size = page_size
        self.mutate = mutate
        self.attach = attach
        self.requests = []

    def __call__(self, method, url, **kwargs):
        body = copy.deepcopy(kwargs["json"])
        query = body["query"]
        partition = next(
            (
                (count, index)
                for count in (4, 16)
                for index in range(count)
                if query == (
                    f"{self.base_query} | where {hash_partition_predicate(index, count)}"
                )
            ),
            None,
        )
        is_resource = query == self.base_query or partition is not None
        rows = self.rows if is_resource else []
        if partition is not None:
            count, index = partition
            rows = [
                row for row in rows if hash_partition_index(row["id"], count) == index
            ]
        page = rows[:self.page_size]
        payload = {
            "data": copy.deepcopy(page),
            "count": len(page),
            "totalRecords": len(rows),
            "resultTruncated": str(len(rows) > len(page)).lower(),
        }
        if len(rows) > len(page):
            payload["$skipToken"] = "next"
        if is_resource and self.mutate:
            self.mutate(body, partition)
        request = httpx.Request(
            method, url, params=kwargs["params"], headers=kwargs["headers"], json=body
        )
        if is_resource:
            self.requests.append(request)
        return httpx.Response(200, json=payload, request=request if self.attach else None)


def _publish(
    tmp_path,
    monkeypatch,
    *,
    source_filter=False,
    mutate=None,
    attach=True,
    inject_requester=False,
    page_size=1000,
    rows=None,
):
    clock, source, ingestion, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    spec = next(spec for spec in QueryCatalog().build(None) if spec.name == "resources")
    actual_query = spec.query + (_FILTER if source_filter else "")
    fixture_rows = copy.deepcopy(source.payload["resources"] if rows is None else rows)
    if source_filter:
        fixture_rows = [
            row for row in fixture_rows
            if row["type"].casefold() != "microsoft.compute/virtualmachines"
        ]
    requester = FixtureRequester(
        fixture_rows, actual_query, page_size=page_size, mutate=mutate, attach=attach
    )
    credential = SimpleNamespace(get_token=lambda _: SimpleNamespace(token="fixture-token"))
    if not inject_requester:
        monkeypatch.setattr("onboarding.azure_clients.httpx.request", requester)
    client = AzureResourceGraphClient(
        credential,
        page_size=page_size,
        max_pages=16,
        requester=requester if inject_requester else None,
    )
    real_source = AzureResourceGraphSource(
        mcp=None,
        arg=client,
        tenant_id=CONNECTION.tenant_id,
        connection_id=CONNECTION.connection_id,
        clock=lambda: clock[0],
        retirement_safe_partitioning=True,
    )
    ingestion.source = real_source
    run = _claimed_run(store, "logical-source-1", clock[0])
    if source_filter:
        original_build = QueryCatalog.build

        def filtered_build(self, *args, **kwargs):
            return [
                replace(item, query=actual_query) if item.name == "resources" else item
                for item in original_build(self, *args, **kwargs)
            ]

        with monkeypatch.context() as patch:
            patch.setattr(QueryCatalog, "build", filtered_build)
            asyncio.run(processor(CONNECTION, run))
    else:
        asyncio.run(processor(CONNECTION, run))
    dispatch = dispatches.coordinator().list_publish()[0]
    return SimpleNamespace(
        clock=clock,
        ingestion=ingestion,
        binding=dispatch["candidate"]["source_binding"],
        requester=requester,
        spec=spec,
    )


def _arguments(publication):
    return {
        "connection_id": CONNECTION.connection_id,
        "logical_source_generation": "logical-source-1",
        "source_root": publication.ingestion.config.output_dir,
        "now": publication.clock[0],
        "max_age_seconds": 3600,
        "max_generation_bytes": 4_000_000,
    }


def _legacy(publication):
    return verify_fresh_bound_source(publication.binding, **_arguments(publication))


def _strict(publication, **overrides):
    return verify_bound_resource_query(
        publication.binding, **{**_arguments(publication), **overrides}
    )


def _manifest(publication):
    path = (
        publication.ingestion.config.output_dir
        / "generations"
        / publication.binding["ingestion_generation"]
        / "manifest.json"
    )
    return path, json.loads(path.read_text())


def _resource_query(manifest):
    return next(
        item for item in manifest["ontologyInventory"]["queries"]
        if item["query_name"] == "resources"
    )


def test_real_publication_binds_dispatched_query_to_the_generation(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    proof = _strict(publication)
    _, manifest = _manifest(publication)
    receipt = _resource_query(manifest)["query_execution"]

    assert proof.binding() == publication.binding
    assert proof.catalog_query_digest == query_digest(publication.spec.query)
    assert proof.request_count == 1
    assert receipt["generation_id"] == publication.binding["ingestion_generation"]
    assert receipt["query_digests"] == [proof.catalog_query_digest]
    assert json.loads(publication.requester.requests[0].content)["query"] == publication.spec.query
    assert not hasattr(proof, "present_as_of")
    assert not hasattr(proof, "absent_as_of")


@pytest.mark.parametrize("where_changed", ["source", "transport"])
def test_changed_executed_query_with_same_name_and_version_is_rejected(
    tmp_path, monkeypatch, where_changed
):
    def rewrite(body, _partition):
        body["query"] += _FILTER

    rows = None
    if where_changed == "transport":
        from tests.test_ontology_inventory_coverage import FIXTURE

        rows = [
            row for row in json.loads(FIXTURE.read_text())["resources"]
            if row["type"].casefold() != "microsoft.compute/virtualmachines"
        ]
    publication = _publish(
        tmp_path,
        monkeypatch,
        source_filter=where_changed == "source",
        mutate=rewrite if where_changed == "transport" else None,
        rows=rows,
    )
    _, manifest = _manifest(publication)
    query = _resource_query(manifest)
    actual = json.loads(publication.requester.requests[0].content)["query"]

    assert actual == publication.spec.query + _FILTER
    assert query["query_name"] == query["outcome_name"] == "resources"
    assert query["sequence"].startswith(f"{publication.spec.version}:")
    assert query["query_execution"]["query_digests"] == [query_digest(actual)]
    assert _legacy(publication).binding() == publication.binding
    with pytest.raises(ValueError, match="ingestion_resource_query_execution_conflict"):
        _strict(publication)


def test_old_receipts_remain_usable_only_by_non_strict_consumers(tmp_path, monkeypatch):
    clock, ingestion, _, dispatch = _produce(tmp_path, monkeypatch)
    publication = SimpleNamespace(
        clock=clock, ingestion=ingestion, binding=dispatch["candidate"]["source_binding"]
    )
    assert _legacy(publication).binding() == publication.binding
    with pytest.raises(ValueError, match="ingestion_resource_query_execution_unproved"):
        _strict(publication)


@pytest.mark.parametrize(
    "damage", ["missing-request", "wrong-scope", "wrong-options", "custom-requester"]
)
def test_unverifiable_dispatched_request_does_not_mint_receipt(tmp_path, monkeypatch, damage):
    def mutate(body, _partition):
        if damage == "wrong-scope":
            body["subscriptions"] = ["sub-other"]
        if damage == "wrong-options":
            body["options"]["$top"] = 1

    publication = _publish(
        tmp_path,
        monkeypatch,
        attach=damage != "missing-request",
        mutate=mutate,
        inject_requester=damage == "custom-requester",
    )
    _, manifest = _manifest(publication)
    assert "query_execution" not in _resource_query(manifest)
    assert _legacy(publication).binding() == publication.binding
    with pytest.raises(ValueError, match="ingestion_resource_query_execution_unproved"):
        _strict(publication)


def test_custom_arg_client_cannot_inject_an_execution_receipt():
    spec = next(spec for spec in QueryCatalog().build(None) if spec.name == "resources")

    class CustomArg:
        def query_with_metadata(self, _spec, _scope):
            return PagedArgQueryResult(
                rows=(),
                pages_fetched=1,
                page_size=1,
                max_pages=1,
                complete=True,
                provider_verified=True,
                query_execution=QueryExecutionReceipt((query_digest(spec.query),)),
            )

    source = AzureResourceGraphSource(mcp=None, arg=CustomArg(), connection_id="connection")
    outcome = source.fetch([spec], ["sub-1"])["resources"]
    assert outcome.query_execution is None


def test_replacing_the_default_requester_does_not_mint_a_receipt(monkeypatch):
    spec = next(spec for spec in QueryCatalog().build(None) if spec.name == "resources")
    original = FixtureRequester([], spec.query)
    replacement = FixtureRequester([], spec.query)
    monkeypatch.setattr("onboarding.azure_clients.httpx.request", original)
    credential = SimpleNamespace(get_token=lambda _: SimpleNamespace(token="fixture-token"))
    client = AzureResourceGraphClient(credential)
    client.requester = replacement
    result = client.query_with_metadata(spec, ["sub-1"])
    assert result.complete and result.provider_verified
    assert result.query_execution is None


def test_custom_source_cannot_publish_an_injected_execution_receipt(tmp_path, monkeypatch):
    clock, source, ingestion, store, dispatches, processor = _processor_environment(
        tmp_path, monkeypatch, None
    )
    spec = next(spec for spec in QueryCatalog().build(None) if spec.name == "resources")
    original_fetch = source.fetch

    def fetch(specs, subscriptions):
        outcomes = original_fetch(specs, subscriptions)
        if "resources" in outcomes:
            outcomes["resources"] = replace(
                outcomes["resources"],
                query_execution=QueryExecutionReceipt((query_digest(spec.query),)),
            )
        return outcomes

    monkeypatch.setattr(source, "fetch", fetch)
    run = _claimed_run(store, "logical-source-1", clock[0])
    asyncio.run(processor(CONNECTION, run))
    dispatch = dispatches.coordinator().list_publish()[0]
    publication = SimpleNamespace(
        clock=clock, ingestion=ingestion, binding=dispatch["candidate"]["source_binding"]
    )
    _, manifest = _manifest(publication)
    assert "query_execution" not in _resource_query(manifest)
    assert _legacy(publication).binding() == publication.binding
    with pytest.raises(ValueError, match="ingestion_resource_query_execution_unproved"):
        _strict(publication)


def test_legacy_client_page_override_remains_non_strictly_usable():
    spec = next(spec for spec in QueryCatalog().build(None) if spec.name == "resources")

    class LegacyClient(AzureResourceGraphClient):
        def _query_page(self, _spec, _scope, _token, **_kwargs):
            return (
                {"data": [], "count": 0, "totalRecords": 0, "resultTruncated": "false"},
                [],
            )

    credential = SimpleNamespace(get_token=lambda _: SimpleNamespace(token="fixture-token"))
    result = LegacyClient(credential).query_with_metadata(spec, ["sub-1"])
    assert result.complete and result.provider_verified
    assert result.query_execution is None


def _same_four_way_bucket(template):
    result = []
    for bucket in range(4):
        candidate = 0
        while True:
            resource_id = (
                "/subscriptions/sub-1/resourceGroups/rg-prod/providers/"
                f"Microsoft.Compute/virtualMachines/query-proof-{bucket}-{candidate}"
            )
            candidate += 1
            if hash_partition_index(resource_id, 16) == bucket:
                row = copy.deepcopy(template)
                row["id"] = resource_id
                row["name"] = resource_id.rsplit("/", 1)[1]
                result.append(row)
                break
    return result


@pytest.mark.parametrize("partition_count", [4, 16])
def test_partitioned_publication_verifies_every_dispatched_variant(
    tmp_path, monkeypatch, partition_count
):
    rows = None
    page_size = 1
    if partition_count == 16:
        from tests.test_ontology_inventory_coverage import FIXTURE

        template = json.loads(FIXTURE.read_text())["resources"][0]
        rows = _same_four_way_bucket(template)
        page_size = 2
    publication = _publish(tmp_path, monkeypatch, page_size=page_size, rows=rows)
    proof = _strict(publication)
    _, manifest = _manifest(publication)
    query = _resource_query(manifest)
    assert query["paging"]["pages_fetched"] == partition_count
    assert proof.request_count == len(publication.requester.requests)
    assert proof.request_count == (6 if partition_count == 4 else 19)


def test_changed_partition_query_is_detected_even_with_valid_coverage(tmp_path, monkeypatch):
    def rewrite(body, partition):
        if partition == (4, 1):
            body["query"] += " | where isnotempty(id)"

    publication = _publish(tmp_path, monkeypatch, page_size=1, mutate=rewrite)
    assert _legacy(publication).binding() == publication.binding
    with pytest.raises(ValueError, match="ingestion_resource_query_execution_conflict"):
        _strict(publication)


def test_receipt_requires_valid_version_shape_generation_and_catalog_digest(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    path, original = _manifest(publication)
    original_binding = publication.binding
    for mutation, error in (
        (lambda r: r.update(version="old"), "unproved"),
        (lambda r: r.update(query_digests=[]), "unproved"),
        (lambda r: r.update(query_digests=["0" * 64]), "conflict"),
        (lambda r: r.update(query_digests=["invalid"]), "unproved"),
        (lambda r: r.update(generation_id="other"), "conflict"),
        (lambda r: r.update(extra=True), "unproved"),
    ):
        damaged = copy.deepcopy(original)
        mutation(_resource_query(damaged)["query_execution"])
        damaged["integrityHash"] = _manifest_integrity_hash(damaged)
        path.write_text(json.dumps(damaged))
        publication.binding = {**original_binding, "manifest_digest": manifest_digest(damaged)}
        with pytest.raises(ValueError, match=f"ingestion_resource_query_execution_{error}"):
            _strict(publication)
    path.write_text(json.dumps(original))
    publication.binding = original_binding
    assert _strict(publication).binding() == original_binding


def test_catalog_query_text_change_rejects_an_earlier_receipt(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    original_build = QueryCatalog.build

    def revised_build(self, *args, **kwargs):
        return [
            replace(spec, query=spec.query + _FILTER) if spec.name == "resources" else spec
            for spec in original_build(self, *args, **kwargs)
        ]

    monkeypatch.setattr(QueryCatalog, "build", revised_build)
    assert _legacy(publication).binding() == publication.binding
    with pytest.raises(ValueError, match="ingestion_resource_query_execution_conflict"):
        _strict(publication)


def test_scoped_coverage_is_still_required_for_query_proof(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    path, manifest = _manifest(publication)
    _resource_query(manifest)["scope"] = ["sub-other"]
    manifest["integrityHash"] = _manifest_integrity_hash(manifest)
    path.write_text(json.dumps(manifest))
    publication.binding["manifest_digest"] = manifest_digest(manifest)
    with pytest.raises(InventoryCoverageError, match="inventory_query_unavailable:resources"):
        _strict(publication)


def test_manifest_and_partition_tampering_are_rejected(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    _, manifest = _manifest(publication)
    publication.binding = {**publication.binding, "manifest_digest": "0" * 64}
    with pytest.raises(ValueError, match="manifest_conflict"):
        _strict(publication)

    publication.binding["manifest_digest"] = manifest_digest(manifest)
    path = (
        publication.ingestion.config.output_dir
        / "generations"
        / publication.binding["ingestion_generation"]
        / "exposure"
        / "source_partition_rows.jsonl"
    )
    with path.open("a") as stream:
        stream.write("{}\n")
    with pytest.raises(ValueError, match="row count mismatch|hash mismatch"):
        _strict(publication)


def test_bounded_source_read_exact_limit_and_unsupported_legacy_reader(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    manifest_path, manifest = _manifest(publication)
    generation = manifest_path.parent
    names = (INVENTORY_GRAPH_DATASETS | {"entities/Situation"}) & manifest["datasets"].keys()
    limit = manifest_path.stat().st_size + sum(
        (generation / f"{name}.jsonl").stat().st_size for name in names
    )
    assert _strict(publication, max_generation_bytes=limit).binding() == publication.binding
    with pytest.raises(BoundedReadLimitError):
        _strict(publication, max_generation_bytes=limit - 1)

    def unsupported_reader(*_args, **_kwargs):
        pytest.fail("unbounded legacy reader must not be called")

    monkeypatch.setattr(
        "ontology_discovery.source_binding.DatasetStore",
        lambda _root: SimpleNamespace(read_verified_generation=unsupported_reader),
    )
    with pytest.raises(BoundedReadUnsupportedError, match="bounded_reader_unsupported"):
        _strict(publication)
    monkeypatch.setattr(
        "ontology_discovery.source_binding.DatasetStore",
        lambda _root: SimpleNamespace(),
    )
    with pytest.raises(BoundedReadUnsupportedError, match="bounded_reader_unsupported"):
        _strict(publication)


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, sys.maxsize])
def test_invalid_byte_limits_fail_before_access(tmp_path, monkeypatch, limit):
    publication = _publish(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "ontology_discovery.source_binding.DatasetStore",
        lambda _root: pytest.fail("source must not be accessed"),
    )
    with pytest.raises(ValueError, match="byte_limit_invalid"):
        _strict(publication, max_generation_bytes=limit)


def test_current_pointer_advance_cannot_replace_the_bound_receipt(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    original = _strict(publication)
    publication.requester.mutate = lambda body, _: body.update(query=body["query"] + _FILTER)
    later = publication.ingestion.run()
    assert later["runId"] != publication.binding["ingestion_generation"]
    assert _strict(publication) == original

    publication.binding = {
        **publication.binding,
        "ingestion_generation": later["runId"],
        "manifest_digest": manifest_digest(later),
    }
    with pytest.raises(ValueError, match="ingestion_resource_query_execution_conflict"):
        _strict(publication)


def test_stale_bound_source_does_not_gain_query_proof(tmp_path, monkeypatch):
    publication = _publish(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="stale_or_future"):
        _strict(publication, now=publication.clock[0] + timedelta(hours=2))


def test_ambiguous_request_json_cannot_be_captured():
    endpoint = AzureResourceGraphClient.endpoint
    request = httpx.Request(
        "POST",
        endpoint,
        params={"api-version": AzureResourceGraphClient.api_version},
        headers={"Content-Type": "application/json"},
        content=(
            b'{"subscriptions":["sub-1"],"query":"Resources",'
            b'"query":"Resources | where false","options":{"$top":1000}}'
        ),
    )
    response = httpx.Response(200, json={"data": []}, request=request)
    assert sent_query_digest(
        response,
        endpoint=endpoint,
        api_version=AzureResourceGraphClient.api_version,
        scope_ids=["sub-1"],
        options={"$top": 1000},
    ) is None


def test_request_options_must_match_json_types_exactly():
    endpoint = AzureResourceGraphClient.endpoint
    request = httpx.Request(
        "POST",
        endpoint,
        params={"api-version": AzureResourceGraphClient.api_version},
        json={"subscriptions": ["sub-1"], "query": "Resources", "options": {"$top": True}},
    )
    response = httpx.Response(200, json={"data": []}, request=request)
    assert sent_query_digest(
        response,
        endpoint=endpoint,
        api_version=AzureResourceGraphClient.api_version,
        scope_ids=["sub-1"],
        options={"$top": 1},
    ) is None
