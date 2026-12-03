"""Reconstruct candidates from verified rows, never from Data Agent claims."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, asdict, replace
from datetime import UTC, datetime, timedelta

import pytest

from api.scope import Scope
from fabric_pipelines.gold_grounding_contract import (
    GoldGroundedCitation,
    GoldGroundedFinding,
)
from ontology_discovery.gold_source_provenance import (
    VerifiedGoldEntitySource,
    verify_gold_entity_source,
)
from ontology_discovery.maintenance_materialization import VerifiedProductSnapshot
from operations.gold_entity_candidates import (
    GoldCandidateRejected,
    reconstruct_gold_entity_candidates,
)
from tests.test_gold_source_provenance import _arguments
from tests.test_ontology_source_binding import _local_worker, _produce

_NOW = datetime(2026, 9, 7, 6, 30, tzinfo=UTC)
_RESOURCE = (
    "/subscriptions/sub-1/resourceGroups/rg/providers/"
    "Microsoft.Compute/virtualMachines/vm-1"
)
_OTHER = (
    "/subscriptions/sub-1/resourceGroups/rg/providers/"
    "Microsoft.Compute/virtualMachines/vm-2"
)


def _row(**overrides):
    return {
        "tenant_id": "tenant-1",
        "subscription_id": "sub-1",
        "resource_id": _RESOURCE,
        "ingestion_run_id": "ingestion-1",
        "entity_type": "VirtualMachine",
        "name": "verified-vm",
        "resource_type": "Microsoft.Compute/virtualMachines",
        "location": "australiaeast",
        "lifecycle_status": "active",
        "valid_from": _NOW.isoformat(),
        "retired_at": "",
        **overrides,
    }


def _source(rows):
    snapshot = VerifiedProductSnapshot(
        generation_id="publication-1",
        receipt_digest="a" * 64,
        table="ontology_entities",
        table_version=1,
        product_digest="b" * 64,
        row_count=len(rows),
        _rows_json=json.dumps(rows).encode(),
    )
    return VerifiedGoldEntitySource(
        snapshot=snapshot,
        pointer_etag="etag-1",
        source_generation="source-1",
        ingestion_generation="ingestion-1",
        tenant_id="tenant-1",
        subscription_id="sub-1",
        source_observed_at=_NOW,
        verified_at=_NOW + timedelta(seconds=30),
    )


def _finding(
    resource_id=_RESOURCE, *, row_key=None, table="ontology_entities", **changes
):
    values = {
        "finding_id": "untrusted-finding",
        "resource_ids": [resource_id],
        "citations": [
            GoldGroundedCitation(
                gold_table=table,
                row_key=row_key or resource_id,
                as_of=datetime(2099, 1, 1, tzinfo=UTC),
                confidence=0.99,
            )
        ],
        "scope_ok": True,
        "summary": "UNTRUSTED: the resource is retired and requires action",
    }
    values.update(changes)
    return GoldGroundedFinding(**values)


def _reconstruct(*, source=None, findings=None, allowed=None, scope=None, verify=None):
    return reconstruct_gold_entity_candidates(
        findings=findings if findings is not None else [_finding()],
        authorized_resource_ids=allowed if allowed is not None else {_RESOURCE},
        effective_scope=scope if scope is not None else Scope.unrestricted(),
        verify_source=verify or (lambda: source or _source([_row()])),
    )


def test_reconstructs_only_server_rows_and_never_promotes_model_claims():
    source = _source([_row()])
    result = _reconstruct(source=source)
    entity = result.entities[0]

    assert entity.resource_id == _RESOURCE.casefold()
    assert entity.name == "verified-vm"
    assert entity.entity_type == "VirtualMachine"
    assert entity.ontology_active_from == _NOW
    assert entity.source_observed_at == _NOW
    assert result.publication_generation == "publication-1"
    assert result.ingestion_generation == "ingestion-1"
    assert "UNTRUSTED" not in repr(asdict(result))
    assert "2099" not in repr(asdict(result))
    assert "confidence" not in asdict(entity)
    assert "lifecycle_status" not in asdict(entity)
    with pytest.raises(FrozenInstanceError):
        entity.name = "changed"


@pytest.mark.parametrize(
    "changes",
    [
        {"lifecycle_status": "retired", "retired_at": _NOW.isoformat()},
        {"lifecycle_status": "active", "retired_at": _NOW.isoformat()},
        {"lifecycle_status": "ACTIVE"},
        {"lifecycle_status": None},
        {"retired_at": None},
        {"valid_from": None},
        {"valid_from": ""},
        {"valid_from": f" {_NOW.isoformat()}"},
        {"valid_from": "2026-09-07T06:30:00"},
        {"valid_from": "not-a-timestamp"},
        {"valid_from": "x" * 65},
        {"valid_from": "0001-01-01T00:00:00+14:00"},
        {"valid_from": (_NOW + timedelta(seconds=30, microseconds=1)).isoformat()},
    ],
)
def test_unverified_ontology_lifecycle_rejects_candidate(changes):
    with pytest.raises(GoldCandidateRejected, match="lifecycle_unverified"):
        _reconstruct(source=_source([_row(**changes)]))


def test_ontology_lifecycle_start_accepts_verification_time_with_offset():
    source = _source(
        [_row(valid_from="2026-09-07T14:30:30+08:00")]
    )
    result = _reconstruct(source=source)
    assert result.entities[0].ontology_active_from == _NOW + timedelta(seconds=30)


def test_one_retired_ontology_row_rejects_the_whole_candidate_batch():
    source = _source(
        [
            _row(),
            _row(
                resource_id=_OTHER,
                lifecycle_status="retired",
                retired_at=_NOW.isoformat(),
            ),
        ]
    )
    with pytest.raises(GoldCandidateRejected, match="lifecycle_unverified"):
        _reconstruct(
            source=source,
            findings=[_finding(), _finding(_OTHER)],
            allowed={_RESOURCE, _OTHER},
        )


@pytest.mark.parametrize("character", ["\n", "\t", "\x1b", "\u200b"])
@pytest.mark.parametrize("invalid_input", ["allowlist", "finding"])
def test_nonprintable_resource_ids_are_rejected_before_source_read(character, invalid_input):
    invalid_id = _RESOURCE.replace("vm-1", f"vm{character}-1")

    def unexpected_source():
        pytest.fail("invalid resource IDs must not read the source")

    with pytest.raises(GoldCandidateRejected, match="identity_invalid"):
        _reconstruct(
            findings=[_finding(invalid_id)] if invalid_input == "finding" else [_finding()],
            allowed={invalid_id} if invalid_input == "allowlist" else {_RESOURCE},
            verify=unexpected_source,
        )


@pytest.mark.parametrize(
    "invalid_id",
    [
        "/subscriptions/sub-1/providers/Microsoft.Compute/virtualMachines",
        "/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines",
        "/subscriptions/sub-1/extra/providers/Microsoft.Compute/virtualMachines/vm-1",
        "/subscriptions/sub-1/resourceGroups/rg/extra/providers/Microsoft.Compute/virtualMachines/vm-1",
        f"{_RESOURCE}/extensions",
        f"{_RESOURCE}/providers/Microsoft.Insights",
        f"{_RESOURCE}/providers/Microsoft.Insights/providers/Microsoft.Authorization/locks/lock-1",
    ],
)
@pytest.mark.parametrize("invalid_input", ["allowlist", "finding", "citation"])
def test_incomplete_or_misplaced_resource_paths_fail_before_source_read(
    invalid_id, invalid_input
):
    def unexpected_source():
        pytest.fail("invalid resource IDs must not read the source")

    finding = (
        _finding(invalid_id)
        if invalid_input == "finding"
        else _finding(row_key=invalid_id) if invalid_input == "citation" else _finding()
    )
    with pytest.raises(GoldCandidateRejected, match="identity_invalid"):
        _reconstruct(
            findings=[finding],
            allowed={invalid_id} if invalid_input == "allowlist" else {_RESOURCE},
            verify=unexpected_source,
        )


def test_matching_allowlist_and_source_cannot_authorize_a_collection_path():
    invalid_id = "/subscriptions/sub-1/providers/Microsoft.Compute/virtualMachines"

    def unexpected_source():
        pytest.fail("a collection path must be rejected before the source is read")

    with pytest.raises(GoldCandidateRejected, match="identity_invalid"):
        _reconstruct(
            findings=[_finding(invalid_id)],
            allowed={invalid_id},
            verify=unexpected_source,
        )


def test_one_malformed_citation_rejects_the_whole_candidate_batch():
    def unexpected_source():
        pytest.fail("an invalid batch must be rejected before the source is read")

    with pytest.raises(GoldCandidateRejected, match="identity_invalid"):
        _reconstruct(
            findings=[
                _finding(),
                _finding(_OTHER, row_key=f"{_OTHER}/extensions"),
            ],
            allowed={_RESOURCE, _OTHER},
            verify=unexpected_source,
        )


@pytest.mark.parametrize(
    "resource_id",
    [
        "/subscriptions/sub-1/providers/Microsoft.Authorization/roleAssignments/role-1",
        f"{_RESOURCE}/extensions/extension-1",
        f"{_RESOURCE}/providers/Microsoft.Insights/diagnosticSettings/default",
        (
            f"{_RESOURCE}/providers/Microsoft.Insights/diagnosticSettings/default"
            "/providers/Microsoft.Authorization/locks/lock-1"
        ),
    ],
)
def test_subscription_child_and_extension_resources_reconstruct(resource_id):
    result = _reconstruct(
        source=_source([_row(resource_id=resource_id)]),
        findings=[_finding(resource_id)],
        allowed={resource_id},
    )
    assert result.entities[0].resource_id == resource_id.casefold()


def test_resource_id_matching_preserves_case_and_separator_normalization():
    normalized_alias = _RESOURCE.upper().replace("/RESOURCEGROUPS/", "//RESOURCEGROUPS/") + "/"
    result = _reconstruct(
        source=_source([_row()]),
        findings=[_finding(normalized_alias)],
        allowed={normalized_alias},
    )
    assert result.entities[0].resource_id == _RESOURCE.casefold()


@pytest.mark.parametrize(
    ("findings", "allowed", "scope", "reason"),
    [
        ([], {_RESOURCE}, Scope.unrestricted(), "batch_invalid"),
        ([_finding()], {_OTHER}, Scope.unrestricted(), "scope_conflict"),
        ([_finding(row_key=_OTHER)], {_RESOURCE}, Scope.unrestricted(), "citation_conflict"),
        ([_finding(table="ontology_relationships")], {_RESOURCE}, Scope.unrestricted(), "table_unsupported"),
        ([_finding(table="untrusted.ontology_entities")], {_RESOURCE}, Scope.unrestricted(), "table_unsupported"),
        ([_finding(degraded=True)], {_RESOURCE}, Scope.unrestricted(), "batch_invalid"),
        ([_finding(scope_ok=False)], {_RESOURCE}, Scope.unrestricted(), "batch_invalid"),
        ([_finding()], {_RESOURCE}, Scope({"subscription": ["sub-1"]}), "scope_unavailable"),
        ([_finding()] * 51, {_RESOURCE}, Scope.unrestricted(), "batch_invalid"),
        (
            [_finding(), _finding(_OTHER, table="other")],
            {_RESOURCE, _OTHER},
            Scope.unrestricted(),
            "table_unsupported",
        ),
    ],
)
def test_invalid_or_partial_candidate_batches_fail_before_source_read(
    findings, allowed, scope, reason
):
    def unexpected_source():
        pytest.fail("invalid batches must not read the source")

    with pytest.raises(GoldCandidateRejected, match=reason):
        _reconstruct(findings=findings, allowed=allowed, scope=scope, verify=unexpected_source)


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ([], "row_missing"),
        ([_row(), _row(resource_id=_RESOURCE.casefold())], "row_ambiguous"),
        ([_row(tenant_id="other")], "source_conflict"),
        ([_row(subscription_id="other")], "source_conflict"),
        ([_row(ingestion_run_id="other-generation")], "source_conflict"),
        ([_row(name="malicious\ninstruction")], "row_invalid"),
        ([_row(name="x" * 513)], "row_invalid"),
    ],
)
def test_missing_ambiguous_cross_source_or_invalid_rows_reject_the_batch(rows, reason):
    with pytest.raises(GoldCandidateRejected, match=reason):
        _reconstruct(source=_source(rows))


def test_every_selected_row_must_be_verified_before_any_result_is_returned():
    source = _source([_row(), _row(resource_id=_OTHER, tenant_id="other")])
    with pytest.raises(GoldCandidateRejected, match="source_conflict"):
        _reconstruct(
            source=source,
            findings=[_finding(), _finding(_OTHER)],
            allowed={_RESOURCE, _OTHER},
        )


@pytest.mark.parametrize("change", ["pointer", "receipt", "generation", "clock"])
def test_source_is_rechecked_after_reconstruction(change):
    first = _source([_row()])
    if change == "pointer":
        second = replace(first, pointer_etag="etag-2")
    elif change == "receipt":
        second = replace(
            first, snapshot=replace(first.snapshot, receipt_digest="c" * 64)
        )
    elif change == "generation":
        second = replace(first, ingestion_generation="different")
    else:
        second = replace(first, verified_at=_NOW + timedelta(seconds=20))
    reads = iter([first, second])
    with pytest.raises(GoldCandidateRejected, match="source_changed"):
        _reconstruct(verify=lambda: next(reads))


def test_real_local_ingestion_and_publication_supply_the_reconstructed_row(
    tmp_path, monkeypatch
):
    clock, ingestion, dispatches, _dispatch = _produce(tmp_path, monkeypatch)
    worker, materializer, _fabric, publication = _local_worker(
        tmp_path, ingestion, dispatches, clock
    )
    assert worker.run_once(now=clock[0])["succeeded"] == 1
    arguments = _arguments(
        reader=materializer.reader,
        publication=publication,
        source_root=ingestion.config.output_dir,
        clock=lambda: clock[0],
    )
    verify = lambda: verify_gold_entity_source(**arguments)
    proof = verify()
    rows = [
        row
        for row in proof.snapshot.rows()
        if str(row.get("resource_id", "")).startswith("/subscriptions/")
        and "/providers/" in str(row.get("resource_id", ""))
        and row.get("tenant_id") == proof.tenant_id
        and row.get("subscription_id") == proof.subscription_id
        and row.get("ingestion_run_id") == proof.ingestion_generation
    ]
    assert rows
    row = rows[0]
    result = _reconstruct(
        findings=[_finding(row["resource_id"])],
        allowed={row["resource_id"]},
        verify=verify,
    )
    assert result.entities[0].resource_id == row["resource_id"].casefold()
    assert result.entities[0].name == row["name"]
    assert result.entities[0].ontology_active_from == datetime.fromisoformat(row["valid_from"])
    assert result.ingestion_generation == proof.ingestion_generation
