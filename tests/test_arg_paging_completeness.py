from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from intelligence.vulnerability.acquisition import (
    AcquisitionBatchFailure,
    AcquisitionFailure,
    AcquisitionFailureCode,
    AcquisitionSuccess,
    successful_rows_by_query,
)
from onboarding.arg_partitioning import hash_partition_index, hash_partition_predicate
from onboarding.azure_clients import (
    AzureCliArgClient,
    AzureResourceGraphClient,
    CommandResult,
)
from onboarding.discovery_source import AzureResourceGraphSource
from onboarding.query_contract import QuerySpec

SPEC = QuerySpec("resources", "Resources", "Resources | project id", False)


@pytest.fixture(params=["cli", "rest"])
def client_factory(request):
    def build(payloads, *, max_pages=3):
        remaining = list(payloads)
        calls = []
        if request.param == "cli":
            def run(command, timeout):
                calls.append(command)
                return CommandResult(0, json.dumps(remaining.pop(0)), "")

            client = AzureCliArgClient(
                runner=SimpleNamespace(run=run), max_pages=max_pages,
            )
        else:
            def requester(method, url, **kwargs):
                calls.append(kwargs["json"])
                return httpx.Response(200, json=remaining.pop(0))

            credential = SimpleNamespace(
                get_token=lambda _: SimpleNamespace(token="test-token"),
            )
            client = AzureResourceGraphClient(
                credential, requester=requester, max_pages=max_pages,
            )
        return client, calls

    return build


@pytest.mark.parametrize("flag", ["resultTruncated", "result_truncated"])
@pytest.mark.parametrize("value", ["true", True])
def test_truncated_page_without_continuation_never_returns_complete(client_factory, flag, value):
    client, calls = client_factory([{"data": [{"id": "partial"}], flag: value}])
    with pytest.raises(RuntimeError, match="truncated.*continuation"):
        client.query_with_metadata(SPEC, ["sub"])
    assert len(calls) == 1


@pytest.mark.parametrize("flag", ["resultTruncated", "result_truncated"])
@pytest.mark.parametrize("value", [None, "unknown", 1, [], {}])
def test_invalid_truncation_metadata_fails_closed(client_factory, flag, value):
    client, _ = client_factory([{"data": [], flag: value}])
    with pytest.raises(TypeError, match="truncation"):
        client.query_with_metadata(SPEC, ["sub"])


@pytest.mark.parametrize("flag", ["resultTruncated", "result_truncated"])
@pytest.mark.parametrize("value", ["false", False])
def test_explicit_complete_page_is_preserved(client_factory, flag, value):
    client, _ = client_factory([{"data": [{"id": "a"}], flag: value}])
    result = client.query_with_metadata(SPEC, ["sub"])
    assert result.complete
    assert result.pages_fetched == 1
    assert result.rows == ({"id": "a"},)


@pytest.mark.parametrize("token_key", ["skip_token", "skipToken", "$skipToken"])
def test_truncated_page_with_valid_continuation_is_fully_drained(client_factory, token_key):
    client, calls = client_factory([
        {"data": [{"id": "a"}], "resultTruncated": "true", token_key: "next"},
        {"data": [{"id": "b"}], "resultTruncated": "false"},
    ])
    result = client.query_with_metadata(SPEC, ["sub"])
    assert result.complete
    assert result.pages_fetched == 2
    assert result.rows == ({"id": "a"}, {"id": "b"})
    assert "next" in json.dumps(calls[1])


def test_later_unpageable_truncation_cannot_return_partial_accumulation(client_factory):
    client, calls = client_factory([
        {"data": [{"id": "a"}], "$skipToken": "next"},
        {"data": [{"id": "b"}], "resultTruncated": "true"},
    ])
    with pytest.raises(RuntimeError, match="truncated.*continuation"):
        client.query(SPEC, ["sub"])
    assert len(calls) == 2


def test_continuation_still_obeys_existing_page_budget(client_factory):
    client, calls = client_factory([
        {"data": [{"id": "a"}], "resultTruncated": "true", "$skipToken": "next"},
    ], max_pages=1)
    with pytest.raises(RuntimeError, match="exceeded max_pages=1"):
        client.query_with_metadata(SPEC, ["sub"])
    assert len(calls) == 1


@pytest.mark.parametrize("value", [1, True, {}, ["next"], " "])
def test_malformed_continuation_is_not_used_as_completion_proof(client_factory, value):
    client, _ = client_factory([{"data": [], "$skipToken": value}])
    with pytest.raises(TypeError, match="continuation"):
        client.query_with_metadata(SPEC, ["sub"])


def test_conflicting_token_aliases_are_not_silently_selected(client_factory):
    client, _ = client_factory([{
        "data": [], "$skipToken": "one", "skip_token": "another",
    }])
    with pytest.raises(TypeError, match="conflicting continuation"):
        client.query_with_metadata(SPEC, ["sub"])


def test_conflicting_truncation_aliases_are_rejected(client_factory):
    client, _ = client_factory([{
        "data": [], "resultTruncated": False, "result_truncated": True,
        "$skipToken": "next",
    }])
    with pytest.raises(TypeError, match="conflicting truncation"):
        client.query_with_metadata(SPEC, ["sub"])


def test_repeated_continuation_token_fails_without_exhausting_page_budget(client_factory):
    client, calls = client_factory([
        {"data": [], "$skipToken": "same"},
        {"data": [], "$skipToken": "same"},
    ])
    with pytest.raises(RuntimeError, match="paging repeated"):
        client.query_with_metadata(SPEC, ["sub"])
    assert len(calls) == 2


def test_truncated_acquisition_is_failure_not_successful_empty_source(client_factory):
    client, _ = client_factory([{"data": [], "resultTruncated": "true"}])
    source = AzureResourceGraphSource(mcp=None, arg=client, connection_id="demo")
    outcomes = source.fetch([SPEC], ["sub"])
    failure = outcomes[SPEC.name]
    assert isinstance(failure, AcquisitionFailure)
    assert failure.error_code is AcquisitionFailureCode.PAGING_INCOMPLETE
    assert failure.connection_id == "demo"
    assert failure.scope == ("sub",)
    assert not hasattr(failure, "rows")
    with pytest.raises(AcquisitionBatchFailure):
        successful_rows_by_query(outcomes)


def test_paging_proof_requires_matching_provider_counts_on_every_page(client_factory):
    client, _ = client_factory([
        {
            "data": [{"id": "a"}], "count": 1, "totalRecords": 2,
            "resultTruncated": "false", "$skipToken": "next",
        },
        {
            "data": [{"id": "b"}], "count": 1, "totalRecords": 2,
            "resultTruncated": "false",
        },
    ])
    result = client.query_with_metadata(SPEC, ["sub"])
    assert result.provider_verified is True
    assert len(result.rows) == 2


def test_single_page_provider_metadata_can_be_verified(client_factory):
    client, _ = client_factory([{
        "data": [{"id": "a"}], "count": 1, "totalRecords": 1,
        "resultTruncated": "false",
    }])
    result = client.query_with_metadata(SPEC, ["sub"])
    assert result.complete is True
    assert result.provider_verified is True


@pytest.mark.parametrize(
    ("payloads", "count_conflict"),
    [
        ([{"data": [{"id": "a"}]}], False),
        ([{"data": [{"id": "a"}], "count": 1, "totalRecords": 1}], False),
        ([{"data": [{"id": "a"}], "count": 1, "totalRecords": 2}], True),
        ([{"data": [{"id": "a"}], "totalRecords": 2}], True),
        ([{
            "data": [{"id": "a"}], "totalRecords": 1, "total_records": 2,
        }], True),
        ([{
            "data": [{"id": "a"}], "count": 1, "totalRecords": 2,
            "resultTruncated": "false",
        }], True),
        ([
            {"data": [{"id": "a"}], "count": 1, "totalRecords": 2,
             "resultTruncated": "false", "$skipToken": "next"},
            {"data": [{"id": "b"}], "count": 1, "totalRecords": 3,
             "resultTruncated": "false"},
        ], True),
        ([
            {"data": [{"id": "a"}], "count": 1, "totalRecords": 2,
             "resultTruncated": "false", "$skipToken": "next"},
            {"data": [{"id": "b"}]},
        ], False),
        ([
            {"data": [{"id": "a"}], "count": 1, "totalRecords": 2,
             "resultTruncated": "false", "$skipToken": "next"},
            {"data": [{"id": "b"}], "totalRecords": 3},
        ], True),
        ([
            {"data": [{"id": "a"}], "count": 1, "totalRecords": 3,
             "resultTruncated": "false", "$skipToken": "next"},
            {"data": [{"id": "b"}]},
        ], True),
    ],
)
def test_missing_or_inconsistent_provider_counts_do_not_prove_coverage(
    client_factory, payloads, count_conflict
):
    client, _ = client_factory(payloads)
    result = client.query_with_metadata(SPEC, ["sub"])
    assert result.complete is True
    assert result.provider_verified is False
    assert result.provider_count_conflict is count_conflict


def test_provider_count_conflict_survives_typed_source_adapter(client_factory):
    client, _ = client_factory([{
        "data": [{"id": "a"}], "count": 1, "totalRecords": 2,
        "resultTruncated": "false",
    }])
    source = AzureResourceGraphSource(mcp=None, arg=client, connection_id="demo")

    outcome = source.fetch([SPEC], ["sub"])[SPEC.name]

    assert isinstance(outcome, AcquisitionSuccess)
    assert outcome.paging.complete is True
    assert outcome.paging.provider_verified is False
    assert outcome.paging.provider_count_conflict is True


def test_conflicting_empty_result_is_not_healthy_empty(client_factory):
    client, _ = client_factory([{
        "data": [], "count": 0, "totalRecords": 1, "resultTruncated": "false",
    }])
    source = AzureResourceGraphSource(mcp=None, arg=client, connection_id="demo")

    outcome = source.fetch([SPEC], ["sub"])[SPEC.name]

    assert isinstance(outcome, AcquisitionSuccess)
    assert outcome.paging.provider_count_conflict is True
    assert outcome.healthy_empty is False


@pytest.mark.parametrize("count", [-1, 0, True, "1"])
def test_malformed_provider_row_count_fails_explicitly(client_factory, count):
    client, _ = client_factory([{
        "data": [{"id": "a"}], "count": count, "totalRecords": 1,
        "resultTruncated": "false",
    }])
    with pytest.raises(TypeError, match="count metadata"):
        client.query_with_metadata(SPEC, ["sub"])


def test_rest_legacy_list_remains_readable_but_is_not_verified():
    credential = SimpleNamespace(get_token=lambda _: SimpleNamespace(token="test-token"))
    client = AzureResourceGraphClient(
        credential,
        requester=lambda *_args, **_kwargs: httpx.Response(200, json=[{"id": "a"}]),
    )
    result = client.query_with_metadata(SPEC, ["sub"])
    assert result.rows == ({"id": "a"},)
    assert result.provider_verified is False


class PartitionProvider:
    def __init__(self, rows, page_size=2, *, spec=SPEC, alter=None):
        self.rows = rows
        self.page_size = page_size
        self.spec = spec
        self.alter = alter
        self.calls = []
        self.root_calls = 0

    def __call__(self, _method, _url, **kwargs):
        query = kwargs["json"]["query"]
        self.calls.append(kwargs["json"])
        if query == self.spec.query:
            self.root_calls += 1
            partition = None
            rows = self.rows
        else:
            partition = next(
                (count, index)
                for count in (4, 16)
                for index in range(count)
                if query.endswith(hash_partition_predicate(index, count))
            )
            count, index = partition
            rows = [
                row for row in self.rows
                if hash_partition_index(row["id"], count) == index
            ]
        page = rows[:self.page_size]
        payload = {
            "data": page,
            "count": len(page),
            "totalRecords": len(rows),
            "resultTruncated": "false",
        }
        if len(rows) > len(page):
            payload["$skipToken"] = "next"
        if self.alter:
            self.alter(partition, self.root_calls, payload)
        return httpx.Response(200, json=payload)


def _partition_rows(partition_count, sizes):
    rows = []
    for index, size in enumerate(sizes):
        candidate = 0
        while sum(
            hash_partition_index(row["id"], partition_count) == index for row in rows
        ) < size:
            resource_id = f"/subscriptions/sub/resource-{index}-{candidate}"
            candidate += 1
            if hash_partition_index(resource_id, partition_count) == index:
                rows.append({"id": resource_id})
    return rows


def _partition_client(provider, *, max_pages=16):
    credential = SimpleNamespace(get_token=lambda _: SimpleNamespace(token="test-token"))
    return AzureResourceGraphClient(
        credential, page_size=provider.page_size, max_pages=max_pages, requester=provider
    )


def test_partitioned_query_verifies_all_four_disjoint_buckets_and_totals():
    rows = _partition_rows(4, [2, 2, 2, 2])
    provider = PartitionProvider(rows)
    result = _partition_client(provider).query_partitioned_with_metadata(SPEC, ["sub"])

    assert {row["id"] for row in result.rows} == {row["id"] for row in rows}
    assert result.provider_verified is True
    assert result.pages_fetched == 4
    assert result.hash_partition_counts == (2, 2, 2, 2)
    assert result.hash_partition_initial_total == result.hash_partition_final_total == 8
    assert len(provider.calls) == 6
    assert all("$skipToken" not in call["options"] for call in provider.calls)


def test_partitioned_query_uses_one_request_for_a_verified_single_page():
    rows = _partition_rows(4, [1, 0, 0, 0])
    provider = PartitionProvider(rows)
    result = _partition_client(provider).query_partitioned_with_metadata(SPEC, ["sub"])
    assert result.rows == tuple(rows)
    assert result.pages_fetched == 1
    assert result.provider_verified is True
    assert result.hash_partition_counts == ()
    assert len(provider.calls) == 1


@pytest.mark.parametrize("omit_truncation", [False, True])
def test_partitioned_single_page_reports_a_provider_count_conflict(omit_truncation):
    rows = _partition_rows(4, [1, 0, 0, 0])

    def alter(_partition, _root_calls, payload):
        payload["totalRecords"] += 1
        if omit_truncation:
            payload.pop("resultTruncated")

    result = _partition_client(PartitionProvider(rows, alter=alter)).query_partitioned_with_metadata(
        SPEC, ["sub"]
    )

    assert result.provider_verified is False
    assert result.provider_count_conflict is True


def test_oversized_four_way_bucket_retries_with_sixteen_buckets():
    rows = _partition_rows(16, [1, 1, 1, 1] + [0] * 12)
    provider = PartitionProvider(rows)
    result = _partition_client(provider).query_partitioned_with_metadata(SPEC, ["sub"])
    assert result.pages_fetched == 16
    assert result.hash_partition_counts == (1, 1, 1, 1) + (0,) * 12
    assert result.hash_partition_initial_total == result.hash_partition_final_total == 4


def test_oversized_smallest_bucket_and_low_page_budget_fail_closed():
    rows = _partition_rows(16, [3] + [0] * 15)
    with pytest.raises(RuntimeError, match="partition capacity"):
        _partition_client(PartitionProvider(rows)).query_partitioned_with_metadata(SPEC, ["sub"])
    with pytest.raises(RuntimeError, match="max_pages"):
        _partition_client(PartitionProvider(rows), max_pages=3).query_partitioned_with_metadata(
            SPEC, ["sub"]
        )


@pytest.mark.parametrize(
    "damage", ["final_total", "missing_metadata", "misplaced", "duplicate", "missing_id"]
)
def test_partitioned_query_refuses_unproved_or_misplaced_rows(damage):
    rows = _partition_rows(4, [2, 2, 2, 2])

    def alter(partition, root_calls, payload):
        if damage == "final_total" and partition is None and root_calls == 2:
            payload["totalRecords"] += 1
        elif partition == (4, 0) and damage == "missing_metadata":
            payload.pop("resultTruncated")
        elif partition == (4, 0) and damage == "misplaced":
            payload["data"][0] = next(
                row for row in rows if hash_partition_index(row["id"], 4) == 1
            )
        elif partition == (4, 0) and damage == "duplicate":
            payload["data"][1] = payload["data"][0]
        elif partition == (4, 0) and damage == "missing_id":
            payload["data"][0] = {"id": ""}

    provider = PartitionProvider(rows, alter=alter)
    with pytest.raises((RuntimeError, TypeError)):
        _partition_client(provider).query_partitioned_with_metadata(SPEC, ["sub"])


def test_partitioned_query_rejects_moving_query_window():
    spec = QuerySpec(
        "changes", "ResourceChanges",
        "ResourceChanges | where timestamp >= ago(7d) | project id", True,
    )
    provider = PartitionProvider(_partition_rows(4, [2, 2, 0, 0]), spec=spec)
    with pytest.raises(RuntimeError, match="moving partition window"):
        _partition_client(provider).query_partitioned_with_metadata(spec, ["sub"])
    assert len(provider.calls) == 1


def test_partitioning_is_opt_in_and_proof_flows_to_typed_outcome():
    rows = _partition_rows(4, [2, 2, 2, 2])
    provider = PartitionProvider(rows)
    client = _partition_client(provider)
    source = AzureResourceGraphSource(
        mcp=None, arg=client, connection_id="demo", retirement_safe_partitioning=True,
    )
    outcome = source.fetch([SPEC], ["sub"])[SPEC.name]
    assert isinstance(outcome, AcquisitionSuccess)
    assert outcome.paging.hash_partition_counts == (2, 2, 2, 2)
    assert outcome.paging.hash_partition_initial_total == 8
    assert outcome.paging.hash_partition_final_total == 8

    calls = []

    class Client:
        def query_with_metadata(self, spec, scope):
            calls.append("ordinary")
            return _partition_client(PartitionProvider([])).query_with_metadata(spec, scope)

        def query_partitioned_with_metadata(self, _spec, _scope):
            pytest.fail("ordinary ingestion must not enable ontology partitioning")

    ordinary = AzureResourceGraphSource(mcp=None, arg=Client(), connection_id="demo")
    assert isinstance(ordinary.fetch([SPEC], ["sub"])[SPEC.name], AcquisitionSuccess)
    assert calls == ["ordinary"]
