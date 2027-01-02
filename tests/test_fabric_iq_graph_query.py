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
    DEFAULT_GRAPH_TIMEOUT_SECONDS,
    MAX_ROWS,
    GraphQueryUnavailable,
    execute_gql,
    hop_query,
    node_query,
    read_neighbourhood,
)
from operations.tools import STATUS_DENIED, STATUS_EMPTY, STATUS_OK, STATUS_UNAVAILABLE

_WORKSPACE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_GRAPH = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_SUB_A = "11111111-1111-4111-8111-111111111111"
_SUB_B = "22222222-2222-4222-8222-222222222222"


def _arm(path: str, subscription: str = _SUB_A, group: str = "rg") -> str:
    return f"/subscriptions/{subscription}/resourcegroups/{group}/providers/microsoft.{path}"


_VM = _arm("compute/virtualmachines/vm1")
_NIC = _arm("network/networkinterfaces/vm1791")
_VNET = _arm("network/virtualnetworks/aiops-dev-vnet")
_SUBNET = f"{_VNET}/subnets/azurebastionsubnet"
_APP = "ontology://application/abc"


class _Graph:
    """An in-memory graph that answers the node and hop queries it is sent."""

    def __init__(self) -> None:
        self.nodes: dict[str, str] = {}
        self.edges: list[tuple[str, str, str]] = []
        self.queries: list[str] = []

    def node(self, resource_id: str, name: str = "") -> str:
        self.nodes[resource_id] = name or resource_id.rsplit("/", 1)[-1]
        return resource_id

    def link(self, source: str, label: str, target: str) -> None:
        for resource_id in (source, target):
            if resource_id not in self.nodes:
                self.node(resource_id)
        self.edges.append((source, label, target))

    def run(self, query: str, timeout: float = 0.0) -> dict[str, Any]:
        self.queries.append(query)
        where = query.split(" RETURN ")[0]
        ids = re.findall(r"lower\(a\.resource_id\) = '([^']+)'", where)
        prefixes = re.findall(r"lower\(a\.resource_id\) STARTS WITH '([^']+)'", where)
        limit = int(query.rsplit(" LIMIT ", 1)[1])
        if query.startswith("MATCH (a) "):
            names = re.findall(r"lower\(a\.name\) = '([^']+)'", where)
            rows = [
                {"a_id": key, "a_name": name, "a_labels": ["Node"], "ontology_version": "v1"}
                for key, name in self.nodes.items()
                if (key.casefold() in ids or name.casefold() in names)
                and (not prefixes or key.casefold().startswith(tuple(prefixes)))
            ]
            return {"data": rows[:limit]}
        outgoing = "-[e]->" in query
        linked = tuple(re.findall(r"b\.resource_id STARTS WITH '([^']+)'", where))
        rows = []
        for source, label, target in self.edges:
            a_id, b_id = (source, target) if outgoing else (target, source)
            if a_id.casefold() not in ids or (linked and not b_id.startswith(linked)):
                continue
            rows.append(
                {
                    "a_id": a_id,
                    "edge_type": [label],
                    "b_id": b_id,
                    "b_name": self.nodes[b_id],
                    "b_labels": ["Node"],
                    "ontology_version": "v1",
                }
            )
        return {"data": rows[:limit]}


def _response(body: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://x"))


def _ok(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"status": {"code": "00000"}, "result": {"kind": "TABLE", "data": rows}}


def test_node_and_hop_queries_are_bounded_and_filter_by_id_or_name() -> None:
    assert f"WHERE lower(a.resource_id) = '{_VM}' RETURN" in node_query(_VM.upper())
    assert "lower(a.name) = 'vm1' RETURN" in node_query("VM1")
    assert node_query("vm1").endswith(f"LIMIT {MAX_ROWS}")
    outgoing = hop_query([_VM, _NIC], direction="outgoing")
    assert outgoing.startswith(
        f"MATCH (a)-[e]->(b) WHERE lower(a.resource_id) = '{_VM}' "
        f"OR lower(a.resource_id) = '{_NIC}' RETURN"
    )
    incoming = hop_query([_VM], direction="incoming", resources_only=True)
    assert incoming.startswith("MATCH (a)<-[e]-(b)")
    assert "AND (b.resource_id STARTS WITH '/subscriptions/' OR " in incoming
    assert incoming.endswith("LIMIT 500")


def test_query_aliases_avoid_gql_reserved_words() -> None:
    # The live GQL service rejected an alias named `relationship` with a syntax
    # error, so the projection aliases stay on a known-good set.
    aliases = {
        alias
        for text in (node_query("vm1"), hop_query([_VM], direction="outgoing"))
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
        node_query(subject)
    with pytest.raises(ValueError):
        hop_query([subject], direction="outgoing")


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


def _adapter(monkeypatch: pytest.MonkeyPatch, graph_flag: bool = True) -> tuple[Any, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []
    service = SimpleNamespace(
        ontology_query=lambda question, entity, exact: {
            "count": 1, "returned": 1, "truncated": False, "items": [{"name": "projected"}],
        }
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


def _serve(monkeypatch: pytest.MonkeyPatch, fake: _Graph) -> None:
    def execute(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["token"] == "managed-token"
        assert kwargs["graph_model_id"] == _GRAPH
        return fake.run(kwargs["query"])

    monkeypatch.setattr(api_runtime, "execute_gql", execute)


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    fake: _Graph,
    subject: str,
    *subscriptions: str,
    kind: str = "topology",
) -> Any:
    adapter, _calls = _adapter(monkeypatch)
    _serve(monkeypatch, fake)
    scope = (
        Scope.from_mapping({"subscription": list(subscriptions)})
        if subscriptions
        else Scope.unrestricted()
    )
    return adapter.run(kind, {"subject": subject}, scope)


def _names(enrichment: dict[str, Any]) -> list[str]:
    return [row["neighbour"]["name"] for row in enrichment["relationships"]]


def _network() -> _Graph:
    fake = _Graph()
    fake.link(_VM, "hasNetworkInterface", _NIC)
    fake.link(_NIC, "connectedTo", _SUBNET)
    fake.link(_VNET, "hasSubnet", _SUBNET)
    fake.link(_VNET, "peeredWith", _arm("network/virtualnetworks/hub"))
    return fake


def test_graph_is_off_unless_flag_and_model_id_are_set(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch, graph_flag=False)
    monkeypatch.setattr(api_runtime, "execute_gql", lambda **_k: pytest.fail("graph disabled"))

    result = adapter.run("topology", {"subject": "vm1"}, Scope.unrestricted())

    assert result.status == STATUS_OK
    assert result.data["metadata"]["provenance"] == "onelake-ontology-projection"
    assert not [c for c in calls if c["provenance"] == "fabric-iq-graph"]


def test_topology_reaches_the_network_and_relationships_stay_one_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _ask(monkeypatch, _network(), "vm1")

    assert result.status == STATUS_OK
    enrichment = result.data["enrichment"]
    assert [(r["hop"], r["neighbour"]["name"], r["from_id"]) for r in enrichment["relationships"]] == [
        (1, "vm1791", _VM),
        (2, "azurebastionsubnet", _NIC),
        (3, "aiops-dev-vnet", _SUBNET),
    ]
    assert enrichment["anchor"] == {
        "resource_id": _VM, "name": "vm1", "type": "Node", "subscription_id": _SUB_A,
    }
    assert enrichment["truncated"] is False
    metadata = result.data["metadata"]
    assert (metadata["source"], metadata["provenance"]) == ("fabric-iq", "fabric-iq-graph")
    assert metadata["freshness"] == "ontology:v1"
    assert metadata["identity_authority"] is False

    one_hop = _ask(monkeypatch, _network(), "vm1", kind="relationships").data["enrichment"]
    assert _names(one_hop) == ["vm1791"]


def test_resource_groups_and_subscriptions_are_never_expanded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = f"/subscriptions/{_SUB_A}/resourcegroups/rg"
    sibling = _arm("storage/storageaccounts/sibling")
    fake = _Graph()
    fake.link(_VM, "inGroup", group)
    fake.link(_VM, "inSubscription", f"/subscriptions/{_SUB_A}")
    fake.link(sibling, "inGroup", group)

    enrichment = _ask(monkeypatch, fake, "vm1").data["enrichment"]

    assert _names(enrichment) == ["rg", _SUB_A]
    assert len(fake.queries) == 3


def test_findings_with_arm_ids_rank_after_resource_links_and_are_not_expanded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _network()
    findings = [f"{_VM}/providers/microsoft.security/assessments/{index}" for index in range(40)]
    for finding in findings:
        fake.link(finding, "impacts", _VM)

    enrichment = _ask(monkeypatch, fake, _VM).data["enrichment"]

    assert _names(enrichment)[:3] == ["vm1791", "azurebastionsubnet", "aiops-dev-vnet"]
    assert enrichment["omitted"] == {"impacts": 18}
    assert not any("/assessments/" in query for query in fake.queries[1:])


def test_a_node_whose_links_cannot_be_read_is_not_answered_as_having_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Graph()
    fake.link(_arm("compute/virtualmachines/vm1", group="rg-app(prod)"), "uses", _NIC)

    unqueryable = _ask(monkeypatch, fake, "vm1").data

    assert unqueryable["metadata"]["provenance"] == "onelake-ontology-projection"
    assert unqueryable["metadata"]["fallback_reason"] == (
        "the resource id cannot be queried, so its links were not read"
    )

    half = _Graph()
    half.node(_VM)

    def one_direction_fails(query: str, timeout: float = 0.0) -> dict[str, Any]:
        if "<-[e]-" in query:
            raise GraphQueryUnavailable("Fabric graph request timed out")
        return half.run(query)

    with pytest.raises(GraphQueryUnavailable, match="timed out"):
        read_neighbourhood("vm1", run=one_direction_fails)


def _busy(costs: int) -> _Graph:
    fake = _Graph()
    for index in range(costs):
        fake.link(_VM, "hasCost", fake.node(f"ontology://cost/{index:04}", f"cost-{index}"))
    for index in range(3):
        fake.link(_VM, "hasAlert", fake.node(f"ontology://alert/{index}", f"alert-{index}"))
    fake.link(_VM, "member_of", fake.node(_APP, "azure-aiops"))
    return fake


def test_the_application_link_survives_many_cost_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    enrichment = _ask(monkeypatch, _busy(60), _VM).data["enrichment"]

    assert _names(enrichment)[:5] == ["azure-aiops", "alert-0", "cost-0", "alert-1", "cost-1"]
    assert len(enrichment["relationships"]) == 25
    assert enrichment["omitted"] == {"hasCost": 39}
    assert enrichment["truncated"] is True
    assert "omitted_is_lower_bound" not in enrichment


def test_a_full_page_rereads_resource_links_and_reports_lower_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _busy(MAX_ROWS)
    # Both sit behind a full page of cost rows.
    fake.edges.sort(key=lambda edge: edge[1] != "hasCost")
    fake.link(_VM, "hasNetworkInterface", _NIC)

    enrichment = _ask(monkeypatch, fake, _VM, kind="relationships").data["enrichment"]

    assert _names(enrichment)[:2] == ["vm1791", "azure-aiops"]
    assert enrichment["omitted_is_lower_bound"] is True
    assert enrichment["truncated"] is True
    assert enrichment["omitted"] == {"hasCost": MAX_ROWS - 23}
    assert sum("b.resource_id STARTS WITH" in query for query in fake.queries) == 1


def test_parent_child_subject_matches_the_child_of_that_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _network()
    other = _arm("network/virtualnetworks/other")
    fake.link(other, "hasSubnet", f"{other}/subnets/azurebastionsubnet")

    enrichment = _ask(
        monkeypatch, fake, "aiops-dev-vnet/AzureBastionSubnet", kind="relationships"
    ).data["enrichment"]

    assert enrichment["anchor"]["resource_id"] == _SUBNET
    assert sorted(_names(enrichment)) == ["aiops-dev-vnet", "vm1791"]


def test_a_few_same_named_resources_are_answered_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arc = _arm("hybridcompute/machines/vm1")
    fake = _network()
    fake.link(arc, "hasExtension", _arm("hybridcompute/machines/vm1/extensions/ama"))

    enrichment = _ask(monkeypatch, fake, "vm1", kind="relationships").data["enrichment"]

    assert {m["anchor"]["resource_id"]: _names(m) for m in enrichment["matches"]} == {
        _VM: ["vm1791"],
        arc: ["ama"],
    }
    assert "relationships" not in enrichment


def test_more_than_five_matches_returns_the_ids_only(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Graph()
    ids = [fake.node(_arm("compute/virtualmachines/vm1", group=f"rg{index}")) for index in range(6)]

    enrichment = _ask(monkeypatch, fake, "vm1").data["enrichment"]

    assert enrichment["ambiguous_resource_ids"] == sorted(ids)
    assert "matches" not in enrichment and "relationships" not in enrichment
    assert len(fake.queries) == 1


def test_not_found_differs_from_no_relationships(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Graph()
    fake.node(_VM)

    alone = _ask(monkeypatch, fake, "vm1")
    assert alone.status == STATUS_OK
    assert alone.data["enrichment"]["anchor"]["resource_id"] == _VM
    assert alone.data["enrichment"]["relationships"] == []
    assert _ask(monkeypatch, fake, "missing").status == STATUS_EMPTY


def test_a_restricted_scope_filters_every_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    foreign = _arm("network/virtualnetworks/theirs/subnets/shared", _SUB_B)
    beyond = _arm("network/virtualnetworks/beyond")
    fake = _Graph()
    fake.link(_VM, "hasNetworkInterface", _NIC)
    fake.link(_NIC, "connectedTo", foreign)
    fake.link(beyond, "hasSubnet", foreign)
    other_vm = fake.node(_arm("compute/virtualmachines/vm1", _SUB_B))
    fake.link(other_vm, "member_of", fake.node("ontology://application/theirs", "app-other"))

    result = _ask(monkeypatch, fake, "vm1", _SUB_A)

    assert result.status == STATUS_OK
    assert _names(result.data["enrichment"]) == ["vm1791"]
    assert _SUB_B not in str(result.data)
    assert not [query for query in fake.queries if _SUB_B in query]


def test_a_name_outside_the_scope_looks_like_a_missing_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _network()
    adapter, calls = _adapter(monkeypatch)
    _serve(monkeypatch, fake)
    scope = Scope.from_mapping({"subscription": [_SUB_B]})

    outside = adapter.run("topology", {"subject": "vm1"}, scope)
    missing = adapter.run("topology", {"subject": "nothing"}, scope)

    assert outside == missing
    assert outside.status == STATUS_EMPTY
    assert [call["outcome"] for call in calls] == ["denied", "empty"]
    assert adapter.run("topology", {"subject": _VM}, scope).status == STATUS_DENIED
    assert calls[-1]["outcome"] == "denied"


def test_in_scope_matches_cut_off_by_a_full_page_are_still_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Graph()
    for index in range(MAX_ROWS):
        fake.node(_arm("compute/virtualmachines/vm1", _SUB_B, f"rg{index}"))
    fake.link(_VM, "hasNetworkInterface", _NIC)

    assert _names(_ask(monkeypatch, fake, "vm1", _SUB_A).data["enrichment"]) == ["vm1791"]

    fake.nodes.pop(_VM)
    fake.edges.clear()
    assert _ask(monkeypatch, fake, "vm1", _SUB_A).status == STATUS_EMPTY


def test_graph_returned_ids_pass_the_subject_allowlist_before_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hostile = _arm("storage/storageaccounts/x' OR 1=1 --")
    fake = _Graph()
    fake.link(_VM, "uses", hostile)

    enrichment = _ask(monkeypatch, fake, _VM).data["enrichment"]

    assert (enrichment["skipped_ids"], enrichment["truncated"]) == (1, True)
    assert not [query for query in fake.queries if "OR 1=1" in query]


def test_only_twenty_nodes_are_expanded_per_hop(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Graph()
    for index in range(23):
        fake.link(_VM, "hasDisk", _arm(f"compute/disks/disk{index:02}"))

    enrichment = _ask(monkeypatch, fake, _VM).data["enrichment"]

    assert enrichment["unexpanded_nodes"] == 3
    assert max(query.count("lower(a.resource_id)") for query in fake.queries) == 20


@pytest.mark.parametrize("first_hop_seconds", [60.0, 101.0])
def test_the_shared_deadline_returns_the_rows_already_read(
    monkeypatch: pytest.MonkeyPatch, first_hop_seconds: float
) -> None:
    now = [0.0]
    monkeypatch.setattr(graph, "time", SimpleNamespace(monotonic=lambda: now[0]))
    fake = _network()
    timeouts: list[float] = []
    sent: list[str] = []

    def run(query: str, timeout: float) -> dict[str, Any]:
        timeouts.append(timeout)
        sent.append(query)
        # The second hop never answers within its time.
        if f"lower(a.resource_id) = '{_NIC}'" in query:
            raise GraphQueryUnavailable("Fabric graph request timed out")
        if "-[e]->" in query:
            now[0] = first_hop_seconds
        return fake.run(query)

    found = read_neighbourhood(_VM, run=run, hops=3)

    (match,) = found["matches"]
    assert _names(match) == ["vm1791"]
    assert match["truncated"] is True and found["truncated"] is True
    assert match["incomplete"] == "Fabric graph request timed out"
    assert max(timeouts) == DEFAULT_GRAPH_TIMEOUT_SECONDS
    second_hop = [query for query in sent if _NIC in query]
    if first_hop_seconds < 100:
        assert timeouts[-1] == 40.0 and len(second_hop) == 2
    else:
        assert second_hop == []


def test_an_ambiguous_ontology_id_can_be_asked_for_again() -> None:
    assert "lower(a.resource_id) = 'ontology://application/abc'" in node_query(_APP)


def test_graph_failure_falls_back_to_the_named_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch)

    def fail(**_k: Any) -> dict[str, Any]:
        raise GraphQueryUnavailable("Fabric graph access denied (HTTP 403)")

    monkeypatch.setattr(api_runtime, "execute_gql", fail)

    result = adapter.run("topology", {"subject": "vm1"}, Scope.unrestricted())

    metadata = result.data["metadata"]
    assert metadata["source"] == "onelake-ontology-projection"
    assert (metadata["fallback_from"], metadata["fallback_reason"]) == (
        "fabric-iq-graph",
        "Fabric graph access denied (HTTP 403)",
    )
    assert "query failed" in result.warning
    assert (calls[-1]["provenance"], calls[-1]["outcome"], calls[-1]["reason"]) == (
        "fabric-iq-graph",
        "fallback",
        "Fabric graph access denied (HTTP 403)",
    )

    restricted = adapter.run(
        "topology", {"subject": "vm1"}, Scope.from_mapping({"subscription": [_SUB_A]})
    )
    assert restricted.status == STATUS_UNAVAILABLE
    assert "fabric-iq-graph query failed (Fabric graph access denied (HTTP 403))" in restricted.warning


def test_scope_axes_the_graph_cannot_enforce_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, calls = _adapter(monkeypatch)
    monkeypatch.setattr(api_runtime, "execute_gql", lambda **_k: pytest.fail("not queried"))

    result = adapter.run(
        "topology", {"subject": "vm1"}, Scope.from_mapping({"environment": ["prod"]})
    )

    assert result.status == STATUS_UNAVAILABLE
    assert "within the authorized scope" in result.warning
    assert calls[-1]["reason"] == "scope axes are not enforceable natively"


def test_policy_context_never_uses_the_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, _calls = _adapter(monkeypatch)
    monkeypatch.setattr(api_runtime, "execute_gql", lambda **_k: pytest.fail("graph is not for policy"))

    adapter.run("policy", {"subject": "vm1"}, Scope.unrestricted())
