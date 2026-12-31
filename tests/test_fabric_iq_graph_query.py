from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from api import runtime as api_runtime
from api.scope import Scope
from fabric import graph_query_client as graph
from fabric.graph_query_client import (
    MAX_NEIGHBOURS,
    GraphQueryUnavailable,
    execute_gql,
    neighbourhood_queries,
    parse_neighbourhood,
)
from operations.tools import STATUS_DENIED, STATUS_EMPTY, STATUS_OK

_WORKSPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_GRAPH = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_SUB_A = "11111111-1111-4111-8111-111111111111"
_SUB_B = "22222222-2222-4222-8222-222222222222"
_VM = f"/subscriptions/{_SUB_A}/resourcegroups/rg/providers/microsoft.compute/virtualmachines/vm1"
_NIC = f"/subscriptions/{_SUB_A}/resourcegroups/rg/providers/microsoft.network/networkinterfaces/vm1791"
_OTHER = f"/subscriptions/{_SUB_B}/resourcegroups/rg/providers/microsoft.network/networkinterfaces/other"


def _row(b_id: str, b_name: str, b_label: str, relationship: str, a_id: str = _VM) -> dict[str, Any]:
    return {
        "a_id": a_id,
        "a_name": "vm1",
        "a_labels": ["VirtualMachine"],
        "edge_type": [relationship],
        "b_id": b_id,
        "b_name": b_name,
        "b_labels": [b_label],
        "ontology_version": "activation-f285f513",
    }


def _response(body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://x"))


def _ok(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"status": {"code": "00000"}, "result": {"kind": "TABLE", "data": rows}}


def test_queries_filter_by_resource_id_or_name_and_are_bounded() -> None:
    by_id = neighbourhood_queries(_VM.upper())
    assert f"lower(a.resource_id) = '{_VM}'" in by_id["outgoing"]
    assert "LIMIT 50" in by_id["incoming"]
    by_name = neighbourhood_queries("VM1", limit=500)
    assert "lower(a.name) = 'vm1'" in by_name["outgoing"]
    assert by_name["outgoing"].endswith("LIMIT 50")


def test_query_aliases_avoid_gql_reserved_words() -> None:
    # The live GQL service rejected an alias named `relationship` with a syntax
    # error, so the projection aliases stay on a known-good set.
    queries = neighbourhood_queries("vm1")
    aliases = {
        alias
        for text in queries.values()
        for alias in re.findall(r" AS (\w+)", text)
    }
    assert aliases == {
        "a_id", "a_name", "a_labels", "edge_type", "b_id", "b_name", "b_labels",
        "ontology_version",
    }


@pytest.mark.parametrize(
    "subject",
    ["vm1' OR 1=1 --", "a\\b", "vm1\nMATCH (n)", "x)", "", "a" * 300],
)
def test_subjects_that_could_alter_the_query_are_rejected(subject: str) -> None:
    with pytest.raises(ValueError):
        neighbourhood_queries(subject)


def test_execute_posts_the_documented_request(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def post(url: str, **kwargs: Any) -> httpx.Response:
        seen.update(url=url, **kwargs)
        return _response(_ok([{"x": 1}]))

    monkeypatch.setattr(graph.httpx, "post", post)

    result = execute_gql(
        workspace_id=_WORKSPACE, graph_model_id=_GRAPH, query="MATCH (n) RETURN n", token="t"
    )

    assert result["data"] == [{"x": 1}]
    assert seen["url"] == (
        f"https://api.fabric.microsoft.com/v1/workspaces/{_WORKSPACE}"
        f"/graphModels/{_GRAPH}/executeQuery?beta=true"
    )
    assert seen["json"] == {"query": "MATCH (n) RETURN n"}
    assert seen["headers"]["Authorization"] == "Bearer t"
    assert seen["follow_redirects"] is False


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (_response({}, 401), "HTTP 401"),
        (_response({}, 403), "HTTP 403"),
        (_response({}, 429), "HTTP 429"),
        (_response({}, 500), "HTTP 500"),
        (_response({"status": {"code": "42000"}}), "GQL status 42000"),
        (_response({"status": {"code": "00000"}, "result": []}), "Malformed"),
        (httpx.Response(200, content=b"not json", request=httpx.Request("POST", "https://x")), "Malformed"),
    ],
)
def test_failures_are_sanitized_and_never_include_the_token(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response, message: str
) -> None:
    monkeypatch.setattr(graph.httpx, "post", lambda *_a, **_k: response)
    with pytest.raises(GraphQueryUnavailable, match=message) as info:
        execute_gql(
            workspace_id=_WORKSPACE, graph_model_id=_GRAPH, query="q", token="secret-token"
        )
    assert "secret-token" not in str(info.value)


def test_timeout_and_network_errors_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(*_a: Any, **_k: Any) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    def network(*_a: Any, **_k: Any) -> httpx.Response:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(graph.httpx, "post", timeout)
    with pytest.raises(GraphQueryUnavailable, match="timed out"):
        execute_gql(workspace_id=_WORKSPACE, graph_model_id=_GRAPH, query="q", token="t")
    monkeypatch.setattr(graph.httpx, "post", network)
    with pytest.raises(GraphQueryUnavailable, match="network"):
        execute_gql(workspace_id=_WORKSPACE, graph_model_id=_GRAPH, query="q", token="t")


def test_invalid_targets_fail_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph.httpx, "post", lambda *_a, **_k: pytest.fail("no request"))
    with pytest.raises(GraphQueryUnavailable, match="target"):
        execute_gql(workspace_id="nope", graph_model_id=_GRAPH, query="q", token="t")


def test_parse_keeps_direction_versions_and_neighbour_subscription() -> None:
    parsed = parse_neighbourhood(
        {
            "outgoing": {
                "data": [
                    _row("ontology://application/abc", "azure-aiops", "Application", "member_of_VirtualMachine_Application"),
                    _row(_NIC, "vm1791", "NetworkInterface", "hasNetworkInterface_VirtualMachine_NetworkInterface"),
                ]
            },
            "incoming": {"data": []},
        }
    )

    assert parsed["anchor"]["subscription_id"] == _SUB_A
    assert parsed["ontology_versions"] == ["activation-f285f513"]
    app, nic = parsed["relationships"]
    assert "subscription_id" not in app
    assert nic["subscription_id"] == _SUB_A
    assert nic["direction"] == "outgoing"
    assert nic["neighbour"]["type"] == "NetworkInterface"


def _adapter(monkeypatch: pytest.MonkeyPatch, graph_flag: bool = True) -> tuple[Any, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    service = SimpleNamespace(
        ontology_query=lambda question, entity, exact: {"entities": [], "freshness": "runtime"}
    )
    runtime = SimpleNamespace(
        config=SimpleNamespace(auth=object(), workspace_id=_WORKSPACE), service=service
    )
    credential = SimpleNamespace(get_token=lambda *_s: SimpleNamespace(token="managed-token"))
    metrics = SimpleNamespace(record_call=lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(
        api_runtime,
        "_fabric_iq_switches",
        lambda _store: api_runtime._FabricIqSwitches(enrichment=True, graph=graph_flag),
    )
    monkeypatch.setenv("FABRIC_IQ_GRAPH_MODEL_ID", _GRAPH)
    monkeypatch.setattr(api_runtime, "_fabric_runtime_from_environment", lambda: runtime)
    monkeypatch.setattr(api_runtime, "build_credential", lambda _auth: credential)
    monkeypatch.setattr(api_runtime, "_fabric_iq_metrics", lambda: metrics)
    return api_runtime._load_fabric_iq_adapter(), calls


def _stub_graph(monkeypatch: pytest.MonkeyPatch, rows: dict[str, list[dict[str, Any]]]) -> list[str]:
    queries: list[str] = []

    def execute(**kwargs: Any) -> dict[str, Any]:
        queries.append(kwargs["query"])
        key = "outgoing" if "-[e]->" in kwargs["query"] else "incoming"
        assert kwargs["token"] == "managed-token"
        assert kwargs["graph_model_id"] == _GRAPH
        return {"data": rows.get(key, [])}

    monkeypatch.setattr(api_runtime, "execute_gql", execute)
    return queries


def test_graph_is_off_unless_flag_and_model_id_are_set(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch, graph_flag=False)
    monkeypatch.setattr(api_runtime, "execute_gql", lambda **_k: pytest.fail("graph disabled"))

    result = adapter.run("topology", {"subject": "vm1"}, Scope.unrestricted())

    assert result.status == STATUS_OK
    assert result.data["metadata"]["provenance"] == "onelake-ontology-projection"
    assert not [c for c in calls if c["provenance"] == "fabric-iq-graph"]


def test_graph_topology_is_native_cited_and_scope_filtered(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch)
    queries = _stub_graph(
        monkeypatch,
        {
            "outgoing": [
                _row(_NIC, "vm1791", "NetworkInterface", "hasNetworkInterface_VirtualMachine_NetworkInterface"),
                _row(_OTHER, "other", "NetworkInterface", "hasNetworkInterface_VirtualMachine_NetworkInterface"),
                _row("ontology://application/abc", "azure-aiops", "Application", "member_of_VirtualMachine_Application"),
            ]
        },
    )

    result = adapter.run("topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": [_SUB_A]}))

    assert result.status == STATUS_OK
    metadata = result.data["metadata"]
    assert metadata["source"] == "fabric-iq"
    assert metadata["provenance"] == "fabric-iq-graph"
    assert metadata["freshness"] == "ontology:activation-f285f513"
    assert metadata["identity_authority"] is False
    names = [r["neighbour"]["name"] for r in result.data["enrichment"]["relationships"]]
    assert names == ["vm1791", "azure-aiops"]
    assert len(queries) == 2
    assert [(c["provenance"], c["outcome"]) for c in calls] == [("fabric-iq-graph", "ok")]


def test_anchor_outside_the_scope_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch)
    _stub_graph(monkeypatch, {"outgoing": [_row(_NIC, "n", "NetworkInterface", "r")]})

    result = adapter.run("topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": [_SUB_B]}))

    assert result.status == STATUS_DENIED
    assert calls[-1]["outcome"] == "denied"


@pytest.mark.parametrize("other_first", [False, True])
def test_same_named_resource_outside_the_scope_contributes_nothing(
    monkeypatch: pytest.MonkeyPatch, other_first: bool
) -> None:
    other_vm = _VM.replace(_SUB_A, _SUB_B)
    rows = [
        _row("ontology://application/mine", "app-allowed", "Application", "member_of"),
        _row("ontology://application/theirs", "app-other", "Application", "member_of", a_id=other_vm),
        _row(_NIC, "unattributed", "NetworkInterface", "r", a_id=""),
    ]
    adapter, _calls = _adapter(monkeypatch)
    _stub_graph(monkeypatch, {"outgoing": rows[::-1] if other_first else rows})

    result = adapter.run("topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": [_SUB_A]}))

    assert result.status == STATUS_OK
    assert result.data["enrichment"]["anchor"]["resource_id"] == _VM
    names = [r["neighbour"]["name"] for r in result.data["enrichment"]["relationships"]]
    assert names == ["app-allowed"]
    assert other_vm not in str(result.data)


def test_a_name_matching_several_resources_returns_no_merged_relationships(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_vm = _VM.replace(_SUB_A, _SUB_B)
    adapter, calls = _adapter(monkeypatch)
    _stub_graph(
        monkeypatch,
        {
            "outgoing": [_row(_NIC, "n", "NetworkInterface", "r")],
            "incoming": [_row(_OTHER, "o", "NetworkInterface", "r", a_id=other_vm)],
        },
    )

    result = adapter.run(
        "topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": [_SUB_A, _SUB_B]})
    )

    assert result.status == STATUS_OK
    assert "relationships" not in result.data["enrichment"] or not result.data["enrichment"]["relationships"]
    assert result.data["enrichment"]["ambiguous_resource_ids"] == sorted([_VM, other_vm])
    assert calls[-1]["outcome"] == "empty"


def test_a_full_page_is_disclosed_and_is_not_treated_as_a_denial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = Scope.from_mapping({"subscription": [_SUB_A]})
    other_vm = _VM.replace(_SUB_A, _SUB_B)
    adapter, _calls = _adapter(monkeypatch)
    _stub_graph(
        monkeypatch,
        {"outgoing": [_row(_OTHER, "o", "NetworkInterface", "r", a_id=other_vm)] * MAX_NEIGHBOURS},
    )
    hidden = adapter.run("topology", {"subject": "vm1"}, scope)
    assert hidden.status == STATUS_OK
    assert "Ask again with one resource id" in hidden.data["enrichment"]["detail"]
    assert other_vm not in str(hidden.data)

    _stub_graph(monkeypatch, {"outgoing": [_row(_NIC, "n", "NetworkInterface", "r")] * MAX_NEIGHBOURS})
    partial = adapter.run("topology", {"subject": "vm1"}, scope)
    assert partial.data["enrichment"]["truncated"] is True

    # An id names one resource, so a full page of another subscription's rows is still a denial.
    _stub_graph(
        monkeypatch,
        {"outgoing": [_row(_OTHER, "o", "NetworkInterface", "r", a_id=other_vm)] * MAX_NEIGHBOURS},
    )
    assert adapter.run("topology", {"subject": other_vm}, scope).status == STATUS_DENIED

    # The adapter cuts lists shorter than a graph page, and that is disclosed too.
    _stub_graph(monkeypatch, {"outgoing": [_row(_NIC, "n", "NetworkInterface", "r")] * 30})
    cut = adapter.run("topology", {"subject": "vm1"}, scope).data["enrichment"]
    assert (len(cut["relationships"]), cut["truncated"]) == (25, True)


def test_an_ambiguous_ontology_id_can_be_asked_for_again() -> None:
    query = neighbourhood_queries("ontology://application/abc")["outgoing"]
    assert "lower(a.resource_id) = 'ontology://application/abc'" in query


def test_no_rows_is_empty_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch)
    _stub_graph(monkeypatch, {})

    result = adapter.run("relationships", {"subject": "missing"}, Scope.unrestricted())

    assert result.status == STATUS_EMPTY
    assert calls[-1]["outcome"] == "empty"


def test_graph_failure_falls_back_to_the_named_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch)

    def fail(**_k: Any) -> dict[str, Any]:
        raise GraphQueryUnavailable("Fabric graph access denied (HTTP 403)")

    monkeypatch.setattr(api_runtime, "execute_gql", fail)

    result = adapter.run("topology", {"subject": "vm1"}, Scope.unrestricted())

    assert result.data["metadata"]["source"] == "onelake-ontology-projection"
    assert (calls[-1]["provenance"], calls[-1]["outcome"], calls[-1]["reason"]) == (
        "fabric-iq-graph",
        "fallback",
        "Fabric graph access denied (HTTP 403)",
    )


def test_scope_axes_the_graph_cannot_enforce_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch)
    monkeypatch.setattr(api_runtime, "execute_gql", lambda **_k: pytest.fail("not queried"))

    result = adapter.run(
        "topology", {"subject": "vm1"}, Scope.from_mapping({"environment": ["prod"]})
    )

    assert result.data["metadata"]["provenance"] == "onelake-ontology-projection"
    assert calls[-1]["reason"] == "scope axes are not enforceable natively"


def test_policy_context_never_uses_the_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, _calls = _adapter(monkeypatch)
    monkeypatch.setattr(api_runtime, "execute_gql", lambda **_k: pytest.fail("graph is not for policy"))

    adapter.run("policy", {"subject": "vm1"}, Scope.unrestricted())
