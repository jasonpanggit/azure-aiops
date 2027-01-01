"""Quick task 261231-q9r: projection fallback (CR-01) and Data Agent warnings (WR-01..03)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_entity_builder import resource

from api import runtime as api_runtime
from api.scope import Scope
from ontology.entity_builder import EntityBuilder
from ontology.graph_queries import OntologyQueryService
from ontology.relationship_builder import RelationshipBuilder
from operations.tools import STATUS_EMPTY, STATUS_OK, STATUS_UNAVAILABLE


class _Delegation:
    refused = False


class _Metrics:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def record_call(self, **kwargs: object) -> None:
        self.calls.append(kwargs)


def _adapter(monkeypatch, *, data_agent: bool = False, service: object = None):
    if service is None:
        entities = EntityBuilder().build([resource()], "run-1")
        query = OntologyQueryService(entities, RelationshipBuilder().build(entities, "run-1"))
        service = SimpleNamespace(
            ontology_query=query.answer,
            semantic_version=lambda: "semantic-1",
        )
    runtime = SimpleNamespace(
        config=SimpleNamespace(auth=object(), workspace_id="workspace-id"), service=service
    )
    metrics = _Metrics()
    monkeypatch.setattr(
        api_runtime,
        "_fabric_iq_switches",
        lambda _store: api_runtime._FabricIqSwitches(enrichment=True, data_agent=data_agent),
    )
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", "agent-id")
    monkeypatch.setattr(api_runtime, "_fabric_runtime_from_environment", lambda: runtime)
    monkeypatch.setattr(api_runtime, "build_credential", lambda _auth: object())
    monkeypatch.setattr(api_runtime, "_fabric_iq_metrics", lambda: metrics)
    return api_runtime._load_fabric_iq_adapter(), metrics


@pytest.mark.parametrize("kind", ["topology", "relationships"])
def test_projection_looks_up_the_subject(monkeypatch, kind) -> None:
    adapter, _ = _adapter(monkeypatch)

    result = adapter.run(kind, {"subject": "vm1"}, Scope.unrestricted())

    assert result.status == STATUS_OK, result.warning
    assert any(item["entity_type"] == "Application" for item in result.data["enrichment"]["items"])


def test_projection_reports_no_match_as_empty_and_policy_as_unavailable(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch)

    assert adapter.run("topology", {"subject": "absent-9"}, Scope.unrestricted()).status == STATUS_EMPTY
    policy = adapter.run("policy", {"subject": "vm1"}, Scope.unrestricted())
    assert policy.status == STATUS_UNAVAILABLE
    assert "does not serve policy" in policy.warning


def test_projection_withholds_rows_the_scope_cannot_be_checked_against(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch)

    result = adapter.run("topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": ["sub-a"]}))

    assert result.status == STATUS_UNAVAILABLE
    assert "authorized scope" in result.warning
    assert result.data is None


def _vm(name: str, group: str = "rg") -> dict[str, object]:
    resource_id = f"/subscriptions/sub-1/resourcegroups/{group}/providers/microsoft.compute/virtualmachines/{name}"
    payload = json.loads(str(resource()["payload_json"]))
    payload |= {"id": resource_id, "name": name, "resourceGroup": group}
    return resource(resource_id=resource_id, name=name, payload_json=json.dumps(payload))


def _estate(*rows: dict[str, object]) -> object:
    entities = EntityBuilder().build(list(rows), "run-1")
    query = OntologyQueryService(entities, RelationshipBuilder().build(entities, "run-1"))
    return SimpleNamespace(ontology_query=query.answer, semantic_version=lambda: "semantic-1")


@pytest.mark.parametrize("subject", ["vm1", "vm"])
def test_projection_never_answers_for_a_partial_name(monkeypatch, subject) -> None:
    adapter, _ = _adapter(monkeypatch, service=_estate(_vm("vm10")))

    result = adapter.run("topology", {"subject": subject}, Scope.unrestricted())

    assert result.status == STATUS_EMPTY, result.data


@pytest.mark.parametrize("subject", ["VM10", _vm("vm10")["resource_id"].upper()])
def test_projection_answers_for_an_exact_name_or_id(monkeypatch, subject) -> None:
    adapter, _ = _adapter(monkeypatch, service=_estate(_vm("vm10")))

    result = adapter.run("topology", {"subject": subject}, Scope.unrestricted())

    assert result.status == STATUS_OK, result.warning


def test_projection_does_not_merge_resources_sharing_a_name(monkeypatch) -> None:
    adapter, _ = _adapter(monkeypatch, service=_estate(_vm("vm1", "a"), _vm("vm1", "b")))

    result = adapter.run("topology", {"subject": "vm1"}, Scope.unrestricted())

    assert result.status == STATUS_UNAVAILABLE
    assert "more than one resource" in result.warning


@pytest.mark.parametrize("dimension", ["subscription", "region"])
def test_scoped_answer_does_not_reveal_out_of_scope_data(monkeypatch, dimension) -> None:
    scope = Scope.from_mapping({dimension: ["elsewhere"]})
    outcomes = []
    for rows in ([_vm("db7")], [_vm("vm1")], [_vm("vm1", "a"), _vm("vm1", "b")]):
        adapter, _ = _adapter(monkeypatch, service=_estate(*rows))
        result = adapter.run("topology", {"subject": "vm1"}, scope)
        outcomes.append((result.status, result.warning, result.data))

    assert outcomes[0][0] == STATUS_UNAVAILABLE
    assert outcomes[1:] == outcomes[:1] * 2


def test_restricted_scope_gets_no_neighbours_of_a_subject_it_cannot_check(monkeypatch) -> None:
    service = SimpleNamespace(
        ontology_query=lambda question, **kwargs: {"count": 1, "items": [{"region": "eastus"}]},
        semantic_version=lambda: "semantic-1",
    )
    adapter, _ = _adapter(monkeypatch, service=service)

    result = adapter.run("topology", {"subject": "vm1"}, Scope.from_mapping({"region": ["eastus"]}))

    assert result.status == STATUS_UNAVAILABLE
    assert result.data is None


def _finding(**overrides: object) -> dict[str, object]:
    return {
        "finding_id": "f-1",
        "resource_ids": ["/subscriptions/sub-a/resourceGroups/rg/providers/p/t/n"],
        "citations": [
            {"gold_table": "t", "row_key": "k", "as_of": "2026-12-22T07:46:22Z", "confidence": 1}
        ],
        "scope_ok": True,
        "summary": "ok",
        **overrides,
    }


def test_unenforceable_scope_never_calls_the_data_agent(monkeypatch) -> None:
    service = SimpleNamespace(ontology_query=lambda question, **kwargs: {"count": 1, "items": [{}]})
    adapter, metrics = _adapter(monkeypatch, data_agent=True, service=service)
    calls: list[object] = []

    async def remote(**kwargs):
        calls.append(kwargs)
        return {"content": [{"type": "text", "text": json.dumps(_finding())}]}

    monkeypatch.setattr(api_runtime, "query_data_agent", remote)

    result = adapter.run(
        "topology", {"subject": "vm1"}, Scope.from_mapping({"environment": ["prod"]}),
        delegation=_Delegation(),
    )

    assert calls == []
    assert result.status == STATUS_UNAVAILABLE
    assert [c["outcome"] for c in metrics.calls] == ["unavailable"]


def test_degraded_in_scope_finding_falls_back_instead_of_denying(monkeypatch) -> None:
    service = SimpleNamespace(
        ontology_query=lambda question, **kwargs: {"count": 1, "items": [{}]},
        semantic_version=lambda: "semantic-1",
    )
    adapter, metrics = _adapter(monkeypatch, data_agent=True, service=service)

    async def remote(**_kwargs):
        finding = _finding(degraded=True, degraded_reason="stale")
        return {"content": [{"type": "text", "text": json.dumps(finding)}]}

    monkeypatch.setattr(api_runtime, "query_data_agent", remote)

    result = adapter.run(
        "topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": ["sub-a"]}),
        delegation=_Delegation(),
    )

    # The projection cannot be checked against a restricted scope: unavailable, not denied.
    assert result.status == STATUS_UNAVAILABLE
    assert "fabric-data-agent query failed (ValueError)" in result.warning
    assert [(c["provenance"], c["outcome"]) for c in metrics.calls] == [
        ("fabric-data-agent", "unavailable")
    ]


@pytest.mark.parametrize("kind", ["topology", "relationships"])
def test_projection_says_not_supported_outside_any_application(monkeypatch, kind) -> None:
    payload = json.loads(str(resource()["payload_json"])) | {"tags": {}}
    adapter, metrics = _adapter(
        monkeypatch, service=_estate(resource(payload_json=json.dumps(payload)))
    )

    result = adapter.run(kind, {"subject": "vm1"}, Scope.unrestricted())

    assert result.status == STATUS_UNAVAILABLE, result.data
    assert "not supported" in result.warning
    assert [c["outcome"] for c in metrics.calls] == ["empty"]


def test_native_failure_is_recorded_when_the_projection_also_fails(monkeypatch) -> None:
    def broken(question, **_kwargs):
        raise RuntimeError("ontology unreadable")

    service = SimpleNamespace(ontology_query=broken, semantic_version=lambda: "semantic-1")
    adapter, metrics = _adapter(monkeypatch, data_agent=True, service=service)

    async def remote(**_kwargs):
        raise api_runtime.DataAgentMcpUnavailable("timed out")

    monkeypatch.setattr(api_runtime, "query_data_agent", remote)

    result = adapter.run(
        "topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": ["sub-a"]}),
        delegation=_Delegation(),
    )

    assert result.status == STATUS_UNAVAILABLE
    assert [(c["outcome"], c["reason"]) for c in metrics.calls] == [("unavailable", "timed out")]
