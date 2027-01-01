from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from api import runtime as api_runtime
from api.scope import Scope
from operations.tools import (
    STATUS_DENIED,
    STATUS_EMPTY,
    STATUS_OK,
    STATUS_PARTIAL,
    STATUS_UNAVAILABLE,
    FabricIQToolAdapter,
)


class Context:
    pass


class _Delegation:
    refused = False

    async def get_fabric_token(self) -> str:
        raise AssertionError("the adapter must hand the delegation on, not exchange it")


def _switch_on_data_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        api_runtime,
        "_fabric_iq_switches",
        lambda _store: api_runtime._FabricIqSwitches(enrichment=True, data_agent=True),
    )


def test_fabric_iq_is_bounded_scope_checked_and_not_identity_authority():
    context = Context()
    context.fabric_iq_provider = lambda: FabricIQToolAdapter(
        source="fabric-iq",
        query=lambda kind, args, scope: {
            "data": {"subject": args["subject"], "items": list(range(100))},
            "freshness": "fresh",
            "provenance": "ontology-test",
        },
    )
    result = context.fabric_iq_provider().run(
        "topology", {"subject": "/subscriptions/sub-1"}, Scope.unrestricted()
    )
    assert result.status == STATUS_OK
    assert len(result.data["enrichment"]["items"]) == 25
    assert result.data["metadata"]["identity_authority"] is False
    assert result.data["metadata"]["provenance"] == "ontology-test"


def test_fabric_iq_allowlist_and_provider_outcomes_are_explicit():
    scope = Scope.unrestricted()
    denied = FabricIQToolAdapter(lambda *_: {}).run("inventory", {}, scope)
    assert denied.status == STATUS_DENIED
    unavailable = FabricIQToolAdapter(lambda *_: (_ for _ in ()).throw(TimeoutError())).run(
        "topology", {"subject": "x"}, scope
    )
    assert unavailable.status == STATUS_UNAVAILABLE
    empty = FabricIQToolAdapter(lambda *_: {"data": {}}).run(
        "topology", {"subject": "x"}, scope
    )
    assert empty.status == STATUS_EMPTY


def test_settings_switches_apply_without_reloading_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    runtime = SimpleNamespace(
        config=SimpleNamespace(auth=object(), workspace_id="workspace-id"),
        service=SimpleNamespace(ontology_query=lambda question, entity, exact: _topology(entity)),
    )
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path))
    monkeypatch.setattr(api_runtime, "_fabric_runtime_from_environment", lambda: runtime)
    adapter = api_runtime._load_fabric_iq_adapter()

    def ask() -> object:
        return adapter.run("topology", {"subject": "vm-a"}, Scope.unrestricted())

    def switch(revision: int, **values: bool) -> None:
        api_runtime._settings_store().update(
            {"agent_policy": values}, expected_revision=revision, reason="test", actor="admin"
        )

    off = ask()
    assert off.status == STATUS_UNAVAILABLE
    assert "switched off" in off.warning

    switch(0, fabric_iq_enrichment_enabled=True)
    assert ask().status == STATUS_OK

    switch(1, fabric_data_agent_grounding_enabled=True)
    assert api_runtime._fabric_iq_switches(api_runtime._settings_store()) == (True, False, True)
    monkeypatch.delenv("FABRIC_GOLD_GROUNDING_AGENT_ID", raising=False)
    # The agent ID is read at load time, so this adapter has none.
    assert "no agent is configured" in api_runtime._load_fabric_iq_adapter().run(
        "topology", {"subject": "vm-a"}, Scope.unrestricted()
    ).warning

    (tmp_path / "state" / "enterprise_settings.json").write_text("not json", encoding="utf-8")
    broken = ask()
    assert broken.status == STATUS_UNAVAILABLE
    assert "switched off" in broken.warning


def test_data_agent_backs_fabric_iq_with_generation_and_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    runtime = SimpleNamespace(
        config=SimpleNamespace(
            auth=object(),
            workspace_id="workspace-id",
        )
    )
    credential = SimpleNamespace(
        get_token=lambda *_scopes: SimpleNamespace(token="managed-token")
    )

    async def query_data_agent(**kwargs):
        calls.append(kwargs)
        finding = {
            "finding_id": "relationship-1",
            "resource_ids": [
                (
                    "/subscriptions/sub-a/resourceGroups/rg/providers/"
                    "Microsoft.Compute/virtualMachines/vm-a"
                )
            ],
            "citations": [
                {
                    "gold_table": "ontology_relationships",
                    "row_key": "relationship-1",
                    "as_of": "2026-09-23T00:00:00Z",
                    "confidence": 0.95,
                }
            ],
            "scope_ok": True,
            "summary": "Validated relationship context.",
        }
        return {"content": [{"type": "text", "text": json.dumps(finding)}]}

    _switch_on_data_agent(monkeypatch)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", "agent-id")
    monkeypatch.setattr(
        api_runtime,
        "_fabric_runtime_from_environment",
        lambda: runtime,
    )
    monkeypatch.setattr(api_runtime, "build_credential", lambda _auth: credential)
    monkeypatch.setattr(api_runtime, "query_data_agent", query_data_agent)

    adapter = api_runtime._load_fabric_iq_adapter()
    delegation = _Delegation()

    assert adapter is not None
    result = adapter.run(
        "relationships",
        {"subject": "vm-a", "generation_id": "generation:abc"},
        Scope.from_mapping({"subscription": ["sub-a"]}),
        delegation=delegation,
    )

    assert result.status == STATUS_OK
    assert calls[0]["delegation"] is delegation
    assert result.data["metadata"]["source"] == "fabric-data-agent"
    assert result.data["metadata"]["provenance"] == "fabric-data-agent"
    assert result.data["enrichment"]["generation_id"] == "generation:abc"
    question = str(calls[0]["question"])
    assert "Immutable generation: generation:abc" in question
    assert '"subscription": ["sub-a"]' in question


def test_data_agent_grounding_fails_closed_without_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SimpleNamespace(
        config=SimpleNamespace(auth=object(), workspace_id="workspace-id")
    )
    credential = SimpleNamespace(
        get_token=lambda *_scopes: SimpleNamespace(token="managed-token")
    )
    _switch_on_data_agent(monkeypatch)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", "agent-id")
    monkeypatch.setattr(
        api_runtime,
        "_fabric_runtime_from_environment",
        lambda: runtime,
    )
    monkeypatch.setattr(api_runtime, "build_credential", lambda _auth: credential)

    adapter = api_runtime._load_fabric_iq_adapter()

    assert adapter is not None
    result = adapter.run(
        "relationships",
        {"subject": "vm-a"},
        Scope.from_mapping({"subscription": ["sub-a"]}),
        delegation=_Delegation(),
    )
    assert result.status == STATUS_UNAVAILABLE
    assert "immutable generation" in result.warning


def test_data_agent_grounding_rejects_out_of_scope_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SimpleNamespace(
        config=SimpleNamespace(auth=object(), workspace_id="workspace-id")
    )
    credential = SimpleNamespace(
        get_token=lambda *_scopes: SimpleNamespace(token="managed-token")
    )
    finding = {
        "finding_id": "relationship-1",
        "resource_ids": [
            (
                "/subscriptions/sub-b/resourceGroups/rg/providers/"
                "Microsoft.Compute/virtualMachines/vm-b"
            )
        ],
        "citations": [
            {
                "gold_table": "ontology_relationships",
                "row_key": "relationship-1",
                "as_of": "2026-09-23T00:00:00Z",
                "confidence": 0.95,
            }
        ],
        "scope_ok": True,
        "summary": "Cross-scope result.",
    }
    _switch_on_data_agent(monkeypatch)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", "agent-id")
    monkeypatch.setattr(
        api_runtime,
        "_fabric_runtime_from_environment",
        lambda: runtime,
    )
    monkeypatch.setattr(api_runtime, "build_credential", lambda _auth: credential)
    async def cross_scope_result(**_kwargs):
        return {"content": [{"type": "text", "text": json.dumps(finding)}]}

    monkeypatch.setattr(
        api_runtime, "query_data_agent", cross_scope_result
    )

    adapter = api_runtime._load_fabric_iq_adapter()

    assert adapter is not None
    result = adapter.run(
        "relationships",
        {"subject": "vm-b", "generation_id": "generation:abc"},
        Scope.from_mapping({"subscription": ["sub-a"]}),
        delegation=_Delegation(),
    )
    assert result.status == STATUS_DENIED
    assert result.warning == "Fabric IQ access is not authorized"


class _RecordingMetrics:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def record_call(self, **kwargs: object) -> None:
        self.calls.append(kwargs)


def _enable_data_agent(monkeypatch: pytest.MonkeyPatch, service: object) -> _RecordingMetrics:
    runtime = SimpleNamespace(
        config=SimpleNamespace(auth=object(), workspace_id="workspace-id"),
        service=service,
    )
    metrics = _RecordingMetrics()
    _switch_on_data_agent(monkeypatch)
    monkeypatch.setenv("FABRIC_GOLD_GROUNDING_AGENT_ID", "agent-id")
    monkeypatch.setattr(api_runtime, "_fabric_runtime_from_environment", lambda: runtime)
    monkeypatch.setattr(api_runtime, "build_credential", lambda _auth: object())
    monkeypatch.setattr(api_runtime, "_fabric_iq_metrics", lambda: metrics)
    return metrics


def _topology(*names: str) -> dict[str, object]:
    """The shape ``OntologyQueryService.answer`` returns."""
    return {
        "question": "application topology",
        "count": len(names),
        "returned": len(names),
        "truncated": False,
        "items": [{"name": name} for name in names],
    }


@pytest.mark.parametrize("restricted", [False, True])
def test_unavailable_data_agent_falls_back_to_the_named_projection(
    monkeypatch: pytest.MonkeyPatch, restricted: bool
) -> None:
    service = SimpleNamespace(ontology_query=lambda question, entity, exact: _topology("app-a"))
    metrics = _enable_data_agent(monkeypatch, service)

    async def unavailable(**_kwargs):
        raise api_runtime.DataAgentMcpUnavailable("timed out")

    monkeypatch.setattr(api_runtime, "query_data_agent", unavailable)

    result = api_runtime._load_fabric_iq_adapter().run(
        "topology",
        {"subject": "vm-a", "generation_id": "generation:abc"},
        Scope.from_mapping({"subscription": ["sub-a"]}) if restricted else Scope.unrestricted(),
        delegation=_Delegation(),
    )

    if restricted:
        # Projection rows carry no subscription, so nothing is shown.
        assert result.status == STATUS_UNAVAILABLE
        assert "fabric-data-agent query failed (timed out)" in result.warning
        assert "within the authorized scope" in result.warning
        outcome = "unavailable"
    else:
        assert result.status == STATUS_OK
        metadata = result.data["metadata"]
        assert metadata["source"] == "onelake-ontology-projection"
        assert metadata["provenance"] == "onelake-ontology-projection"
        assert metadata["fallback_from"] == "fabric-data-agent"
        assert metadata["fallback_reason"] == "timed out"
        outcome = "fallback"
    assert [(c["provenance"], c["outcome"], c["reason"]) for c in metrics.calls] == [
        ("fabric-data-agent", outcome, "timed out")
    ]


@pytest.mark.parametrize(
    ("service_rows", "outcome"),
    [
        (_topology("app-a"), "ok"),
        ({**_topology(), "outside_application_topology": True}, "empty"),
        (_topology(), "empty"),
        (None, "unavailable"),
    ],
)
def test_projection_calls_are_counted_by_what_they_returned(
    monkeypatch: pytest.MonkeyPatch, service_rows: dict[str, object] | None, outcome: str
) -> None:
    def ontology_query(question: str, entity: str, exact: bool) -> dict[str, object]:
        if service_rows is None:
            raise LookupError("more than one resource has that name")
        return service_rows

    metrics = _enable_data_agent(monkeypatch, SimpleNamespace(ontology_query=ontology_query))
    monkeypatch.setattr(
        api_runtime,
        "_fabric_iq_switches",
        lambda _store: api_runtime._FabricIqSwitches(enrichment=True),
    )

    api_runtime._load_fabric_iq_adapter().run(
        "relationships", {"subject": "vm-a"}, Scope.unrestricted()
    )

    assert [call["outcome"] for call in metrics.calls] == [outcome]


def test_an_empty_answer_after_a_failed_query_is_not_an_observed_empty() -> None:
    adapter = FabricIQToolAdapter(
        lambda *_: {
            "data": {},
            "source": "onelake-ontology-projection",
            "fallback_from": "fabric-iq-graph",
            "fallback_reason": "Fabric graph request timed out",
        }
    )

    result = adapter.run("topology", {"subject": "x"}, Scope.unrestricted())

    assert result.status == STATUS_PARTIAL
    assert result.data["metadata"]["fallback_from"] == "fabric-iq-graph"
    assert "Fabric graph request timed out" in result.warning


def test_native_calls_record_outcome_citations_and_latency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = _enable_data_agent(monkeypatch, SimpleNamespace())
    finding = {
        "finding_id": "f-1",
        "resource_ids": ["/subscriptions/sub-a/resourceGroups/rg/providers/p/t/n"],
        "citations": [
            {
                "gold_table": "ontology_entities",
                "row_key": "k",
                "as_of": "2026-12-22T07:46:22Z",
                "confidence": 1,
            }
        ],
        "scope_ok": True,
        "summary": "ok",
    }

    async def answer(**_kwargs):
        return {"content": [{"type": "text", "text": json.dumps(finding)}]}

    monkeypatch.setattr(api_runtime, "query_data_agent", answer)

    result = api_runtime._load_fabric_iq_adapter().run(
        "policy",
        {"subject": "vm-a", "generation_id": "generation:abc"},
        Scope.from_mapping({"subscription": ["sub-a"]}),
        delegation=_Delegation(),
    )

    assert result.data["metadata"]["source"] == "fabric-data-agent"
    (call,) = metrics.calls
    assert (call["kind"], call["outcome"], call["citations"]) == ("policy", "ok", 1)
    assert call["duration_ms"] >= 0


def test_data_agent_timeout_default_covers_the_observed_latency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("FABRIC_DATA_AGENT_TIMEOUT_SECONDS", raising=False)
    assert api_runtime._fabric_data_agent_timeout_seconds() >= 60.0
    monkeypatch.setenv("FABRIC_DATA_AGENT_TIMEOUT_SECONDS", "120")
    assert api_runtime._fabric_data_agent_timeout_seconds() == 120.0
    for invalid in ("0", "-5", "nan", "abc", "9999"):
        monkeypatch.setenv("FABRIC_DATA_AGENT_TIMEOUT_SECONDS", invalid)
        assert api_runtime._fabric_data_agent_timeout_seconds() == 90.0


def test_sync_bridge_works_inside_a_running_event_loop() -> None:
    import asyncio

    async def value() -> int:
        return 7

    async def caller() -> int:
        return api_runtime._run_coroutine_sync(value)

    assert asyncio.run(caller()) == 7
    assert api_runtime._run_coroutine_sync(value) == 7


def test_generation_comes_from_the_published_ontology_version_when_the_tool_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = SimpleNamespace(semantic_version=lambda: "semantic-c2d218cecf98853d")
    _enable_data_agent(monkeypatch, service)
    questions: list[str] = []
    finding = {
        "finding_id": "f-1",
        "resource_ids": ["/subscriptions/sub-a/resourceGroups/rg/providers/p/t/n"],
        "citations": [
            {
                "gold_table": "ontology_entities",
                "row_key": "k",
                "as_of": "2026-12-22T07:46:22Z",
                "confidence": 1,
            }
        ],
        "scope_ok": True,
        "summary": "ok",
    }

    async def answer(**kwargs):
        questions.append(str(kwargs["question"]))
        return {"content": [{"type": "text", "text": json.dumps(finding)}]}

    monkeypatch.setattr(api_runtime, "query_data_agent", answer)

    result = api_runtime._load_fabric_iq_adapter().run(
        "topology", {"subject": "vm-a"}, Scope.from_mapping({"subscription": ["sub-a"]}),
        delegation=_Delegation(),
    )

    assert result.status == STATUS_OK
    assert result.data["enrichment"]["generation_id"] == "semantic-c2d218cecf98853d"
    assert "Immutable generation: semantic-c2d218cecf98853d" in questions[0]


@pytest.mark.parametrize("kind", ["topology", "policy"])
@pytest.mark.parametrize("refused", [False, True])
def test_data_agent_is_never_asked_without_a_usable_user_delegation(
    monkeypatch: pytest.MonkeyPatch, kind: str, refused: bool
) -> None:
    service = SimpleNamespace(
        ontology_query=lambda question, entity, exact: _topology(entity),
        semantic_version=lambda: "semantic-1",
    )
    metrics = _enable_data_agent(monkeypatch, service)
    calls: list[object] = []

    async def remote(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(api_runtime, "query_data_agent", remote)
    delegation = None
    if refused:
        delegation = _Delegation()
        delegation.refused = True

    result = api_runtime._load_fabric_iq_adapter().run(
        kind, {"subject": "vm-a"}, Scope.unrestricted(), delegation=delegation
    )

    assert calls == []
    if refused:
        assert result.status == STATUS_DENIED
        assert [call["outcome"] for call in metrics.calls] == ["denied"]
    elif kind == "topology":
        assert result.status == STATUS_OK
        assert result.data["metadata"]["source"] == "onelake-ontology-projection"
        assert [(c["outcome"], c["reason"]) for c in metrics.calls] == [
            ("fallback", "no user delegation")
        ]
    else:
        assert result.status == STATUS_UNAVAILABLE


def test_cached_adapter_does_not_reuse_an_earlier_requests_delegation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = SimpleNamespace(
        ontology_query=lambda question, entity, exact: _topology(entity),
        semantic_version=lambda: "semantic-1",
    )
    _enable_data_agent(monkeypatch, service)
    seen: list[object] = []

    async def remote(**kwargs):
        seen.append(kwargs["delegation"])
        raise api_runtime.DataAgentMcpUnavailable("timed out")

    monkeypatch.setattr(api_runtime, "query_data_agent", remote)
    adapter = api_runtime._load_fabric_iq_adapter()
    first = _Delegation()

    adapter.run("topology", {"subject": "vm-a"}, Scope.unrestricted(), delegation=first)
    adapter.run("topology", {"subject": "vm-a"}, Scope.unrestricted())

    assert seen == [first]


@pytest.mark.parametrize("version", ["", "semantic-unversioned"])
def test_unversioned_ontology_never_supplies_a_generation(version: str) -> None:
    runtime = SimpleNamespace(service=SimpleNamespace(semantic_version=lambda: version))
    assert api_runtime._published_ontology_generation(runtime) == ""


def test_unreadable_semantic_service_yields_no_generation() -> None:
    def broken() -> str:
        raise RuntimeError("unavailable")

    runtime = SimpleNamespace(service=SimpleNamespace(semantic_version=broken))
    assert api_runtime._published_ontology_generation(runtime) == ""
    assert api_runtime._published_ontology_generation(SimpleNamespace()) == ""
