"""The mapped providers' ontology rows come only from the published product.

There is no raw-generation compatibility reader and no staged off/shadow/on
toggle: ``_load_ontology_rows`` reads ``semantic_graph_snapshot`` or fails.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from api import runtime
from network.design import NetworkDesignPolicy

ROOT = Path(__file__).resolve().parents[1]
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


def _published_runtime() -> SimpleNamespace:
    calls = {"count": 0}

    def semantic_graph_snapshot() -> dict[str, Any]:
        calls["count"] += 1
        return {
            "entities": _entities(),
            "relationships": _relationships(),
            "knowledge_version": "semantic-test",
            "freshness": OBSERVED_AT,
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
    monkeypatch.setattr(runtime, "_network_policy_store", lambda: _PolicyStore())
    runtime._published_ontology_rows_cache.clear()
    runtime._published_rows_last_failure.clear()
    monkeypatch.setattr(runtime, "_published_runtime_holder", {})


def _use_published(monkeypatch) -> SimpleNamespace:
    fabric = _published_runtime()
    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", lambda: fabric)
    return fabric


def test_rows_and_downstream_models_come_from_the_published_product(monkeypatch) -> None:
    _use_published(monkeypatch)

    assert runtime._load_ontology_rows() == (_entities(), _relationships(), OBSERVED_AT)
    semantic = runtime._load_semantic_snapshot()
    network = runtime._load_network_service()
    findings = [{"server_id": VM_ID, "finding_id": "f1"}]
    runtime._attach_business_context(findings)
    resolver = runtime._network_reachability_resolver()

    assert set(semantic.indexes.entities) >= {VM_ID.casefold(), INTERNAL_VM_ID.casefold()}
    assert semantic.freshness == "2024-06-01T00:00:00Z"
    assert {nic.attached_resource_id for nic in network.snapshot.nics} == {
        VM_ID,
        INTERNAL_VM_ID,
    }
    assert findings[0]["business_service"] == "Payments"
    assert resolver(VM_ID)["network_exposure"] == "internet"
    assert resolver("unknown-resource")["verdict"] == "indeterminate"


def test_without_a_published_runtime_rows_fail_visibly_with_no_fallback(
    monkeypatch,
) -> None:
    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", lambda: None)

    with pytest.raises(runtime.PublishedReaderUnavailableError):
        runtime._load_ontology_rows()
    with pytest.raises(runtime.PublishedReaderUnavailableError):
        runtime._load_semantic_snapshot()
    with pytest.raises(runtime.PublishedReaderUnavailableError):
        runtime._load_network_service()


def test_enrichment_fallbacks_report_unavailable_instead_of_reading_generations(
    monkeypatch,
) -> None:
    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", lambda: None)
    findings = [{"server_id": VM_ID}]

    runtime._attach_business_context(findings)

    assert findings == [{"server_id": VM_ID}]
    assert runtime._network_reachability_resolver() is None


def test_a_read_slower_than_the_ttl_is_still_cached_after_it_completes(
    monkeypatch,
) -> None:
    clock = {"now": 1_000.0}
    monkeypatch.setattr(
        runtime,
        "time",
        SimpleNamespace(time=lambda: clock["now"], monotonic=lambda: clock["now"]),
    )
    reads = {"count": 0}

    def slow_snapshot() -> dict[str, Any]:
        reads["count"] += 1
        clock["now"] += runtime._PUBLISHED_ROWS_CACHE_TTL_SECONDS * 4
        return {"entities": _entities(), "relationships": [], "freshness": OBSERVED_AT}

    fabric = SimpleNamespace(
        service=SimpleNamespace(semantic_graph_snapshot=slow_snapshot)
    )
    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", lambda: fabric)

    for _ in range(4):
        runtime._load_ontology_rows()

    assert reads["count"] == 1


def test_a_failed_read_is_not_repeated_by_every_caller_in_the_backoff_window(
    monkeypatch,
) -> None:
    attempts = {"count": 0}

    def broken() -> SimpleNamespace:
        attempts["count"] += 1
        raise OSError("lakehouse offline")

    monkeypatch.setattr(runtime, "_fabric_runtime_from_environment", broken)

    with pytest.raises(OSError):
        runtime._load_ontology_rows()
    for _ in range(3):
        with pytest.raises(runtime.PublishedReaderUnavailableError):
            runtime._load_ontology_rows()
    assert attempts["count"] == 1

    # Enrichment fallbacks degrade to "unavailable" without another read.
    findings = [{"server_id": VM_ID}]
    runtime._attach_business_context(findings)
    assert runtime._network_reachability_resolver() is None
    assert attempts["count"] == 1


def test_published_rows_are_read_once_per_ttl_and_served_as_copies(monkeypatch) -> None:
    fabric = _use_published(monkeypatch)

    first = runtime._load_ontology_rows()
    first[0].clear()
    second = runtime._load_ontology_rows()

    assert len(second[0]) == len(_entities())
    assert fabric.calls["count"] == 1


def test_fabric_vulnerability_provider_enriches_through_the_published_product(
    monkeypatch,
) -> None:
    _use_published(monkeypatch)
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
        semantic_engine=lambda: (_ for _ in ()).throw(ValueError("unavailable")),
    )

    service = runtime._fabric_vulnerability_service(fabric)

    assert service is not None
    assert service.asset_exposures()[0]["business_service"] == "Payments"


def test_legacy_reader_and_its_toggles_are_gone() -> None:
    for symbol in (
        "_load_snapshot_tables",
        "_remap_snapshot_tables",
        "_snapshot_tables_cache",
        "_load_vulnerability_service",
        "_compatibility_reader_mode",
        "CompatibilityReaderMode",
        "CompatibilityReaderDisabledError",
        "ENV_INVENTORY_COMPATIBILITY_READER_MODE",
        "ENV_ONTOLOGY_ROWS_READER_STAGE",
        "PublishedReaderStage",
    ):
        assert not hasattr(runtime, symbol), symbol

    tokens = (
        "_load_snapshot_tables",
        "CompatibilityReader",
        "COMPATIBILITY_READER_MODE",
        "ONTOLOGY_ROWS_READER_STAGE",
    )
    scanned = [
        *(ROOT / "src").rglob("*.py"),
        *(ROOT / "infra" / "terraform").glob("*.tf"),
    ]
    offenders = [
        f"{path.relative_to(ROOT)}: {token}"
        for path in scanned
        for token in tokens
        if token in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
