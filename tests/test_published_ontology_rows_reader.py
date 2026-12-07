"""Staged published-product reader for the mapped providers' ontology rows.

The default (``off``) keeps the raw-generation compatibility reader; ``shadow``
serves it and compares the published product; ``on`` serves the published
product and never reaches ``_load_snapshot_tables``.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from api import runtime
from network.design import NetworkDesignPolicy

TENANT = "tenant-1"
SUB = "sub-prod"
OBSERVED_AT = "2024-06-01T00:00:00+00:00"
_BASE = f"/subscriptions/{SUB}/resourcegroups/rg-prod/providers"
VM_ID = f"{_BASE}/microsoft.compute/virtualmachines/vm-app-1"
INTERNAL_VM_ID = f"{_BASE}/microsoft.compute/virtualmachines/vm-app-2"
NIC_ID = f"{_BASE}/microsoft.network/networkinterfaces/nic-app-1"
INTERNAL_NIC_ID = f"{_BASE}/microsoft.network/networkinterfaces/nic-app-2"
PIP_ID = f"{_BASE}/microsoft.network/publicipaddresses/pip-app-1"


def _row(entity_type: str, resource_id: str, name: str, **payload: Any) -> dict[str, Any]:
    body = {
        "id": resource_id,
        "name": name,
        "entityType": entity_type,
        "subscriptionId": SUB,
        **payload,
    }
    return {
        "tenant_id": TENANT,
        "subscription_id": SUB,
        "resource_id": resource_id,
        "entity_type": entity_type,
        "name": name,
        "timestamp": OBSERVED_AT,
        "payload_json": json.dumps(body),
    }


def _entities() -> list[dict[str, Any]]:
    return [
        _row(
            "VirtualMachine",
            VM_ID,
            "vm-app-1",
            environment_name="prod",
            business_service_name="Payments",
            application_name="checkout",
            tags={"owner": "team-payments", "criticality": "critical", "region": "eastus"},
        ),
        _row("VirtualMachine", INTERNAL_VM_ID, "vm-app-2", environment_name="prod"),
        _row(
            "NetworkInterface",
            NIC_ID,
            "nic-app-1",
            attachedResourceId=VM_ID,
            privateIps=["10.1.0.10"],
            publicIps=[PIP_ID],
        ),
        _row(
            "NetworkInterface",
            INTERNAL_NIC_ID,
            "nic-app-2",
            attachedResourceId=INTERNAL_VM_ID,
            privateIps=["10.1.0.20"],
        ),
    ]


def _relationships() -> list[dict[str, Any]]:
    return [
        {
            "tenant_id": TENANT,
            "subscription_id": SUB,
            "resource_id": f"{NIC_ID}|attached_to|{VM_ID}",
            "subject_id": NIC_ID,
            "subject_type": "NetworkInterface",
            "predicate": "attached_to",
            "object_id": VM_ID,
            "object_type": "VirtualMachine",
            "timestamp": OBSERVED_AT,
        }
    ]


def _published_runtime(
    entities: list[dict[str, Any]] | None = None,
    relationships: list[dict[str, Any]] | None = None,
    freshness: str = OBSERVED_AT,
) -> SimpleNamespace:
    calls = {"count": 0}

    def semantic_graph_snapshot() -> dict[str, Any]:
        calls["count"] += 1
        return {
            "entities": _entities() if entities is None else entities,
            "relationships": _relationships() if relationships is None else relationships,
            "knowledge_version": "semantic-test",
            "freshness": freshness,
        }

    return SimpleNamespace(
        service=SimpleNamespace(semantic_graph_snapshot=semantic_graph_snapshot),
        calls=calls,
    )


class _PolicyStore:
    def read_with_revision_or_raise(self):
        return NetworkDesignPolicy(), 1


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("AIOPS_HOME", str(tmp_path / "aiops"))
    monkeypatch.delenv(runtime.ENV_ONTOLOGY_ROWS_READER_STAGE, raising=False)
    monkeypatch.delenv(runtime.ENV_INVENTORY_COMPATIBILITY_READER_MODE, raising=False)
    monkeypatch.setattr(runtime, "_network_policy_store", lambda: _PolicyStore())
    for cache in (
        runtime._snapshot_tables_cache,
        runtime._published_ontology_rows_cache,
        runtime._published_shadow_cache,
    ):
        cache.clear()
    monkeypatch.setattr(runtime, "_published_runtime_holder", {})


class _Metrics:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    def record_published_reader_use(self, *, stage, provider, outcome):
        self.events.append((stage, provider, outcome))

    def record_compatibility_reader_use(self, **_kwargs):
        pass


def _legacy_tables(monkeypatch) -> dict[str, int]:
    calls = {"count": 0}

    def fake() -> tuple[list[dict[str, list[dict]]], str]:
        calls["count"] += 1
        return (
            [
                {
                    "ontology_entities": _entities(),
                    "ontology_relationships": _relationships(),
                }
            ],
            OBSERVED_AT,
        )

    monkeypatch.setattr(runtime, "_load_snapshot_tables", fake)
    return calls


def _forbid_legacy(monkeypatch) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("an `on` request path reached the legacy snapshot reader")

    monkeypatch.setattr(runtime, "_load_snapshot_tables", forbidden)
    monkeypatch.setattr(runtime, "_remap_snapshot_tables", forbidden)


def _use_published(monkeypatch, fabric: SimpleNamespace | None = None) -> SimpleNamespace:
    fabric = fabric or _published_runtime()
    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", lambda: fabric)
    return fabric


def _set_stage(monkeypatch, stage: str | None) -> None:
    if stage is None:
        monkeypatch.delenv(runtime.ENV_ONTOLOGY_ROWS_READER_STAGE, raising=False)
    else:
        monkeypatch.setenv(runtime.ENV_ONTOLOGY_ROWS_READER_STAGE, stage)


def test_stage_defaults_off_and_rejects_unknown_values(monkeypatch) -> None:
    assert runtime._ontology_rows_reader_stage() is runtime.PublishedReaderStage.OFF
    for value in ("off", "SHADOW", " on "):
        _set_stage(monkeypatch, value)
        assert runtime._ontology_rows_reader_stage().value == value.strip().casefold()
    _set_stage(monkeypatch, "canary")
    with pytest.raises(RuntimeError, match="must be one of"):
        runtime._ontology_rows_reader_stage()
    with pytest.raises(RuntimeError, match="must be one of"):
        runtime._build_provider_runtime(SimpleNamespace())


def test_default_env_is_unchanged_and_never_touches_the_published_product(
    monkeypatch,
) -> None:
    calls = _legacy_tables(monkeypatch)
    monkeypatch.setattr(
        runtime,
        "_fabric_runtime_from_environment",
        lambda: pytest.fail("the default environment read the published product"),
    )

    entities, relationships, freshness = runtime._load_ontology_rows()

    assert (entities, relationships, freshness) == (
        _entities(),
        _relationships(),
        OBSERVED_AT,
    )
    assert calls["count"] == 1
    assert runtime._load_semantic_snapshot() is not None


def test_default_env_still_fails_closed_when_the_compatibility_reader_is_disabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv(runtime.ENV_INVENTORY_COMPATIBILITY_READER_MODE, "disabled")
    monkeypatch.setattr(
        runtime,
        "_fabric_runtime_from_environment",
        lambda: pytest.fail("the default environment read the published product"),
    )
    with pytest.raises(runtime.CompatibilityReaderDisabledError):
        runtime._load_ontology_rows()


def test_published_rows_match_legacy_rows_and_downstream_models(monkeypatch) -> None:
    _legacy_tables(monkeypatch)
    legacy_rows = runtime._load_ontology_rows()
    legacy_semantic = runtime._load_semantic_snapshot()
    legacy_network = runtime._load_network_service()
    legacy_findings = [{"server_id": VM_ID, "finding_id": "f1"}]
    runtime._attach_business_context(legacy_findings)
    legacy_resolver = runtime._network_reachability_resolver()

    _forbid_legacy(monkeypatch)
    _use_published(monkeypatch)
    _set_stage(monkeypatch, "on")
    assert runtime._load_ontology_rows() == legacy_rows
    semantic = runtime._load_semantic_snapshot()
    network = runtime._load_network_service()
    findings = [{"server_id": VM_ID, "finding_id": "f1"}]
    runtime._attach_business_context(findings)
    resolver = runtime._network_reachability_resolver()

    assert set(semantic.indexes.entities) == set(legacy_semantic.indexes.entities)
    assert semantic.freshness == legacy_semantic.freshness
    assert [nic.attached_resource_id for nic in network.snapshot.nics] == [
        nic.attached_resource_id for nic in legacy_network.snapshot.nics
    ]
    assert findings == legacy_findings
    assert findings[0]["business_service"] == "Payments"
    for server in (VM_ID, INTERNAL_VM_ID, "unknown-resource"):
        assert resolver(server) == legacy_resolver(server)


def test_on_stage_never_calls_the_legacy_snapshot_reader(monkeypatch) -> None:
    _forbid_legacy(monkeypatch)
    _use_published(monkeypatch)
    _set_stage(monkeypatch, "on")

    runtime._load_ontology_rows()
    assert runtime._load_semantic_snapshot() is not None
    assert runtime._load_network_service() is not None
    assert runtime._load_incident_engine() is not None
    runtime._attach_business_context([{"server_id": VM_ID}])
    assert runtime._network_reachability_resolver() is not None


def test_on_stage_providers_load_with_the_compatibility_reader_disabled(
    monkeypatch,
) -> None:
    monkeypatch.setenv(runtime.ENV_INVENTORY_COMPATIBILITY_READER_MODE, "disabled")
    _use_published(monkeypatch)
    _set_stage(monkeypatch, "on")

    assert runtime._load_semantic_snapshot() is not None
    assert runtime._load_network_service() is not None
    assert runtime._load_incident_engine() is not None


def test_fabric_vulnerability_provider_loads_with_disabled_reader_and_on_stage(
    monkeypatch,
) -> None:
    monkeypatch.setenv(runtime.ENV_INVENTORY_COMPATIBILITY_READER_MODE, "disabled")
    _use_published(monkeypatch)
    _set_stage(monkeypatch, "on")
    monkeypatch.setattr(runtime, "_durable_enrichment_records", lambda: ())

    fabric = SimpleNamespace(
        service=SimpleNamespace(
            patch_intelligence_snapshot=lambda: {
                "findings": [
                    {
                        "resource_id": "finding-1",
                        "target_resource_id": VM_ID,
                        "subscription_id": SUB,
                        "kb_id": "5001",
                        "status": "missing",
                        "timestamp": OBSERVED_AT,
                    }
                ],
                "defender_findings": [],
            },
            defender_intelligence_snapshot=lambda: {"assessments": []},
            semantic_snapshot=lambda: (_ for _ in ()).throw(RuntimeError("unavailable")),
        ),
        config=SimpleNamespace(exposure=SimpleNamespace(enabled=False, rollback_mode=False)),
        # Enrichment unavailable: the vulnerability builder falls back to the
        # ontology-row loaders that used to remap raw generations.
        semantic_engine=lambda: (_ for _ in ()).throw(ValueError("unavailable")),
    )

    service = runtime._fabric_vulnerability_service(fabric)

    assert service is not None
    exposure = service.asset_exposures()[0]
    assert exposure["business_service"] == "Payments"


def test_vulnerability_loader_remains_on_the_legacy_reader(monkeypatch) -> None:
    """Container-image exposure has no published table, so this caller is not staged."""
    monkeypatch.setenv(runtime.ENV_INVENTORY_COMPATIBILITY_READER_MODE, "disabled")
    _set_stage(monkeypatch, "on")
    with pytest.raises(runtime.CompatibilityReaderDisabledError):
        runtime._load_vulnerability_service()


def test_on_stage_without_a_published_runtime_fails_visibly(monkeypatch) -> None:
    _forbid_legacy(monkeypatch)
    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", lambda: None)
    metrics = _Metrics()
    monkeypatch.setattr(runtime, "_compatibility_metrics", lambda: metrics)
    _set_stage(monkeypatch, "on")

    with pytest.raises(runtime.PublishedReaderUnavailableError):
        runtime._load_ontology_rows()
    assert metrics.events == [("on", "ontology_rows", "failure")]


def test_on_stage_meters_each_actual_read_and_serves_copies(monkeypatch) -> None:
    fabric = _use_published(monkeypatch)
    metrics = _Metrics()
    monkeypatch.setattr(runtime, "_compatibility_metrics", lambda: metrics)
    _set_stage(monkeypatch, "on")

    first = runtime._load_ontology_rows()
    first[0].clear()
    second = runtime._load_ontology_rows()

    assert len(second[0]) == len(_entities())
    assert fabric.calls["count"] == 1
    assert metrics.events == [("on", "ontology_rows", "success")]


def test_shadow_serves_legacy_rows_and_reports_a_match_without_payloads(
    monkeypatch, caplog
) -> None:
    calls = _legacy_tables(monkeypatch)
    fabric = _use_published(monkeypatch)
    metrics = _Metrics()
    monkeypatch.setattr(runtime, "_compatibility_metrics", lambda: metrics)
    _set_stage(monkeypatch, "shadow")

    with caplog.at_level(logging.INFO, logger=runtime.__name__):
        served = runtime._load_ontology_rows()
        runtime._load_ontology_rows()

    assert served == (_entities(), _relationships(), OBSERVED_AT)
    assert calls["count"] == 2
    assert fabric.calls["count"] == 1
    assert metrics.events == [("shadow", "ontology_rows", "match")]
    assert "ontology_rows_shadow outcome=match" in caplog.text
    assert "legacy_entities=4 published_entities=4" in caplog.text
    assert "vm-app-1" not in caplog.text
    assert "Payments" not in caplog.text


def test_shadow_reports_a_mismatch_by_counts_only(monkeypatch, caplog) -> None:
    _legacy_tables(monkeypatch)
    _use_published(monkeypatch, _published_runtime(entities=_entities()[:3]))
    metrics = _Metrics()
    monkeypatch.setattr(runtime, "_compatibility_metrics", lambda: metrics)
    _set_stage(monkeypatch, "shadow")

    with caplog.at_level(logging.INFO, logger=runtime.__name__):
        served = runtime._load_ontology_rows()

    assert len(served[0]) == 4
    assert metrics.events == [("shadow", "ontology_rows", "mismatch")]
    assert "entities_only_legacy=1" in caplog.text
    assert "entities_only_published=0" in caplog.text
    assert INTERNAL_NIC_ID not in caplog.text


def test_shadow_published_failure_never_affects_the_served_result(monkeypatch) -> None:
    _legacy_tables(monkeypatch)

    def broken() -> SimpleNamespace:
        raise OSError("lakehouse offline")

    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", broken)
    metrics = _Metrics()
    monkeypatch.setattr(runtime, "_compatibility_metrics", lambda: metrics)
    _set_stage(monkeypatch, "shadow")

    assert runtime._load_ontology_rows() == (_entities(), _relationships(), OBSERVED_AT)
    assert metrics.events == [("shadow", "ontology_rows", "unavailable")]


def test_published_reader_metric_accepts_only_closed_dimensions() -> None:
    from fabric.telemetry import FabricMetrics

    metrics = FabricMetrics()
    metrics.record_published_reader_use(
        stage="shadow", provider="ontology_rows", outcome="match"
    )
    for bad in (
        {"stage": "off", "provider": "ontology_rows", "outcome": "success"},
        {"stage": "on", "provider": "/subscriptions/abc", "outcome": "success"},
        {"stage": "on", "provider": "ontology_rows", "outcome": "boom: secret"},
    ):
        with pytest.raises(ValueError):
            metrics.record_published_reader_use(**bad)
