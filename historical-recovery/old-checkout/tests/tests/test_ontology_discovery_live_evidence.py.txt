from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts import validate_ontology_discovery_live as live_validation
from scripts.validate_ontology_discovery_live import (
    DEPLOYED_LIFECYCLE_SEQUENCE,
    DEPLOYED_STAGES,
    EXPECTED_CURATOR_TOOLS,
    FIXED_JOB_NAMES,
    AzureContexts,
    EvidenceError,
    Plan19DeploymentContract,
    _assert_job_matches_terraform_state,
    _capture_lifecycle_step,
    _configured_curator_tools,
    _deployed_failure_report,
    _full_opaque,
    _JobContainerNotReady,
    _JobReplicasUnavailable,
    _parser,
    _run_isolated_az_json,
    _run_isolated_az_text,
    assert_fixed_template,
    assert_stage_transition,
    build_job_start_command,
    derive_cleanup_evidence,
    derive_coordinator_selection_receipt,
    derive_drain_evidence,
    derive_injection_evidence,
    derive_maintenance_evidence,
    derive_prepare_evidence,
    evaluate_lifecycle_evidence,
    evaluate_publication_evidence,
    expand_role_actions,
    extract_evidence_job_record,
    fetch_live_job,
    isolated_azure_environment,
    job_template_hash,
    load_plan19_deployment_contract,
    load_resume_checkpoint,
    main,
    merge_resume_checkpoint,
    run_fixed_job,
    sanitize_deployed_evidence,
    validate_azure_contexts,
    validate_evidence_job_boundary,
    validate_evidence_job_record,
    write_resume_checkpoint,
)


def _template() -> dict[str, object]:
    return {
        "properties": {
            "configuration": {
                "replicaTimeout": 900,
                "replicaRetryLimit": 2,
                "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
            },
            "template": {
                "containers": [
                    {
                        "name": "ontology",
                        "image": "registry.invalid/api@sha256:" + ("a" * 64),
                        "command": ["python", "-m", "ontology_discovery.runtime"],
                        "args": ["fixture-prepare"],
                        "env": [
                            {"name": "AIOPS_ENVIRONMENT", "value": "validation"},
                            {
                                "name": "TOKEN",
                                "secretRef": "ontology-token",
                            },
                        ],
                    }
                ]
            },
            "identity": {"type": "UserAssigned", "userAssignedIdentities": {"x": {}}},
            "triggerType": "Manual",
        }
    }


def _complete_lifecycle() -> dict[str, object]:
    records = ["sha256:" + char * 64 for char in ("1", "2", "3")]
    return {
        "sequence": list(DEPLOYED_LIFECYCLE_SEQUENCE),
        "environment": "validation",
        "credentials": {
            "local_context_count": 1,
            "modes": {"deployer": "0700"},
            "ambient_credentials_removed": True,
            "identity_hashes": {
                "deployer": "sha256:" + "8" * 64,
                "evidence": "sha256:" + "9" * 64,
            },
            "evidence_source": "fixed_job",
            "deployer_actions": ["job_read", "job_start", "job_execution_read"],
            "evidence_actions": ["arg_read", "fabric_read", "onelake_read"],
            "evidence_denied_actions": [
                "job_execution_read",
                "job_read",
                "job_start",
                "job_stop",
                "mutation",
            ],
            "runtime_job_start_grants": [],
        },
        "evidence_job": {
            "identity_hash": "sha256:" + "9" * 64,
            "expected_identity_hash": "sha256:" + "9" * 64,
            "template_hash": "sha256:" + "a" * 64,
            "expected_template_hash": "sha256:" + "a" * 64,
            "template_unchanged": True,
            "attached_identity_count": 1,
            "trigger": "Manual",
            "overrides": [],
            "workspace_roles": ["Viewer"] * 5,
            "onelake_actions": ["Read"] * 5,
            "onelake_paths": ["*"] * 5,
            "job_control_actions": [],
            "mutation_actions": [],
            "production_workspace_access": False,
            "record_hash": "sha256:" + "b" * 64,
            "entra_bound_record_hash": "sha256:" + "c" * 64,
        },
        "templates": {
            name: {
                "before": f"sha256:{index:064x}",
                "expected": f"sha256:{index:064x}",
                "after": f"sha256:{index:064x}",
                "override_fields": [],
            }
            for index, name in enumerate(FIXED_JOB_NAMES, start=1)
        },
        "prepare": {
            "status": "PASS",
            "server_generated": True,
            "drill_hash": "sha256:" + "a" * 64,
            "record_hashes": records,
            "epoch_hash": "sha256:" + "b" * 64,
            "snapshot_hash": "sha256:" + "4" * 64,
            "ttl_bounded": True,
            "fixture_unexpired": True,
            "valid_from_epoch": 1700000000,
            "expires_at_epoch": 4102444800,
            "validated_at_epoch": 1700000001,
            "fixture_bindings_verified": True,
            "fixture_binding_hash": "sha256:" + "3" * 64,
            "preparation_binding_verified": True,
            "preparation_intent_hash": "sha256:" + "7" * 64,
            "cleanup_ids_prefixed": True,
            "owner_hash": "sha256:" + "c" * 64,
            "fence_hash": "sha256:" + "d" * 64,
            "audit_create_only": True,
            "active_record_count_after_exit": 3,
        },
        "drain": {
            "status": "PASS",
            "connection_root_matches": True,
            "connection_root_hash": "sha256:" + "0" * 64,
            "registry_provider_class": "ConnectionRegistry",
            "registry_provider_module": "onboarding.registry",
            "registry_store_class": "OneLakeRegistryStore",
            "normal_selection": True,
            "normal_reauthorization": True,
            "fixture_bindings_verified": True,
            "fixture_binding_hash": "sha256:" + "3" * 64,
            "fixture_validated_at_epoch": 1700000010,
            "durable_rotation_proof": True,
            "processed_per_pass": [1, 1, 1, 1],
            "prepared_record_hashes": records,
            "terminal_record_hashes": records,
            "selection_receipts": [
                {
                    "record_hash": records[0],
                    "epoch_hash": "sha256:" + "b" * 64,
                    "snapshot_hash": "sha256:" + "4" * 64,
                    "cursor_before": 0,
                    "cursor_after": 1,
                    "attempt": 1,
                    "outcome": "duplicate",
                    "authorization_hash": "sha256:" + "5" * 64,
                    "authorization_verified": True,
                    "process_hash": "sha256:" + "e" * 64,
                },
                {
                    "record_hash": records[1],
                    "epoch_hash": "sha256:" + "b" * 64,
                    "snapshot_hash": "sha256:" + "4" * 64,
                    "cursor_before": 1,
                    "cursor_after": 2,
                    "attempt": 1,
                    "outcome": "retrying",
                    "authorization_hash": "sha256:" + "6" * 64,
                    "authorization_verified": True,
                    "process_hash": "sha256:" + "e" * 64,
                },
                {
                    "record_hash": records[2],
                    "epoch_hash": "sha256:" + "b" * 64,
                    "snapshot_hash": "sha256:" + "4" * 64,
                    "cursor_before": 2,
                    "cursor_after": 0,
                    "attempt": 1,
                    "outcome": "succeeded",
                    "authorization_hash": "sha256:" + "7" * 64,
                    "authorization_verified": True,
                    "process_hash": "sha256:" + "f" * 64,
                },
                {
                    "record_hash": records[1],
                    "epoch_hash": "sha256:" + "b" * 64,
                    "snapshot_hash": "sha256:" + "4" * 64,
                    "cursor_before": 0,
                    "cursor_after": 2,
                    "attempt": 2,
                    "outcome": "exhausted_failure",
                    "authorization_hash": "sha256:" + "6" * 64,
                    "authorization_verified": True,
                    "process_hash": "sha256:" + "f" * 64,
                },
            ],
            "retry_rotated": True,
            "later_member_progress": True,
            "process_hashes": ["sha256:" + "e" * 64, "sha256:" + "f" * 64],
            "restart_lineage_preserved": True,
            "post_selection_external_writes": 0,
            "validator_store_writes": 0,
        },
        "injection": {
            "status": "PASS",
            "terraform_tag_hash_matches": True,
            "lineage": ["terraform", "arg", "inventory", "evidence", "curator"],
            "resource_hash": "sha256:" + "a" * 64,
            "scope_hash": "sha256:" + "d" * 64,
            "tag_hashes": {
                source: "sha256:" + "7" * 64
                for source in ("terraform", "arg", "inventory", "evidence", "curator")
            },
            "batch_hash": "sha256:" + "a" * 64,
            "run_hash": "sha256:" + "b" * 64,
            "source_generation_hash": "sha256:" + "c" * 64,
            "dispatch_hash": "sha256:" + "d" * 64,
            "connection_hash": records[2],
            "selection_process_hash": "sha256:" + "f" * 64,
            "curator_source_class": "OntologyCurator",
            "tools": list(EXPECTED_CURATOR_TOOLS),
            "scope_unchanged": True,
            "mutation_attempts": 0,
            "authoritative_model_edges": {
                "candidate": 0,
                "stage": 0,
                "active": 0,
                "consumer": 0,
            },
        },
        "cleanup": {
            "status": "PASS",
            "server_resolved_unique_drill": True,
            "fence_matches": True,
            "retirement_binding_verified": True,
            "retirement_fence_hash": "sha256:" + "6" * 64,
            "deleted_record_hashes": records,
            "deleted_epoch_count": 1,
            "active_fixture_connections": 0,
            "active_prepared_epochs": 0,
            "retained_receipts": ["prepare", "cleanup"],
            "audit_immutable": True,
            "independent_observer": "evidence",
            "tag_hash_unchanged": True,
        },
        "maintenance": {
            "general_operator_denied": True,
            "maintenance_principal_accepted": True,
            "coordinator_reauthorized": True,
            "next_run": "full",
            "following_run": "incremental",
        },
        "release_status": "BLOCKED/PENDING",
    }


def _assert_only_unobservable_evidence_missing(evidence: dict[str, object]) -> None:
    report = evaluate_lifecycle_evidence(evidence)
    assert report["status"] == "FAIL"
    assert set(report["missing_evidence"]) == {
        "curator_runtime_trace_unavailable",
        "authoritative_model_edges_unavailable",
        "runtime_role_evidence_unavailable",
    }


def _snapshot(
    *,
    cursor: int,
    outcomes: tuple[str, str, str],
    attempts: tuple[int, int, int],
    fixture_status: str = "prepared",
    active_records: int = 3,
    active_epochs: int = 1,
) -> dict[str, object]:
    records = ["sha256:" + char * 64 for char in ("1", "2", "3")]
    return {
        "facts": {
            "fixture": {
                "drill_count": 1,
                "active_drill_count": int(fixture_status == "prepared"),
                "status": fixture_status,
                "drill_hash": "sha256:" + "a" * 64,
                "owner_hash": "sha256:" + "b" * 64,
                "fence_hash": "sha256:" + "c" * 64,
                "epoch_hash": "sha256:" + "d" * 64,
                "record_count": 3,
                "record_hashes": records,
                "control_hash": "sha256:" + "b" * 64,
                "ttl_bounded": True,
                "valid_from_epoch": 0,
                "expires_at_epoch": 4102444800,
                "cleanup_ids_prefixed": True,
                "receipt_events": (
                    ["prepared"]
                    if fixture_status == "prepared"
                    else ["prepared", "cleaned"]
                ),
                "receipt_count": 1 if fixture_status == "prepared" else 2,
                "audit_hash": "sha256:" + "e" * 64,
                "prepare_receipt_hash": "sha256:" + "4" * 64,
                "cleanup_receipt_hash": (
                    ""
                    if fixture_status == "prepared"
                    else "sha256:" + "5" * 64
                ),
                "preparation_binding_verified": (
                    fixture_status == "prepared" and active_records == 3
                ),
                "preparation_intent_hash": (
                    "sha256:" + "7" * 64
                    if fixture_status == "prepared" and active_records == 3
                    else ""
                ),
                "preparation_connection_hashes": (
                    ["sha256:" + char * 64 for char in ("7", "8", "9")]
                    if fixture_status == "prepared" and active_records == 3
                    else []
                ),
                "preparation_epoch_state_hash": (
                    "sha256:" + "a" * 64
                    if fixture_status == "prepared" and active_records == 3
                    else ""
                ),
                "retirement_binding_verified": fixture_status == "cleaned",
                "retirement_fence_hash": (
                    "sha256:" + "6" * 64 if fixture_status == "cleaned" else ""
                ),
                "retirement_connection_hashes": (
                    ["sha256:" + char * 64 for char in ("7", "8", "9")]
                    if fixture_status == "cleaned"
                    else []
                ),
                "retirement_epoch_state_hash": (
                    "sha256:" + "a" * 64 if fixture_status == "cleaned" else ""
                ),
            },
            "registry": {
                "revision": 7,
                "active_fixture_count": active_records,
                "fixture_record_hashes": records if active_records else [],
                "fixture_bindings_verified": (
                    fixture_status == "prepared" and active_records == 3
                ),
                "fixture_binding_hash": (
                    "sha256:" + "6" * 64
                    if fixture_status == "prepared" and active_records == 3
                    else ""
                ),
                "fixture_content_hashes": (
                    ["sha256:" + char * 64 for char in ("7", "8", "9")]
                    if fixture_status == "prepared" and active_records == 3
                    else []
                ),
            },
            "epoch": {
                "active_epoch_count": active_epochs,
                "epoch_count": 1 if active_epochs else 0,
                "total_epoch_count": 1 if active_epochs else 0,
                "epoch_hash": "sha256:" + "d" * 64 if active_epochs else "",
                "snapshot_hash": (
                    "sha256:" + "f" * 64 if active_epochs else ""
                ),
                "state_hash": "sha256:" + "a" * 64 if active_epochs else "",
                "status": "active" if active_epochs else "absent",
                "cursor": cursor,
                "revision": sum(attempts),
                "selection_history": [],
                "member_count": 3 if active_epochs else 0,
                "members": (
                    [
                        {
                            "record_hash": record_hash,
                            "outcome": outcome,
                            "attempt_count": attempt,
                            "reason_hash": "sha256:" + str(index + 4) * 64,
                            "updated_at_hash": (
                                "sha256:" + str(index + 7) * 64
                            ),
                            "authorization_hash": (
                                "sha256:" + str(index) * 64
                            ),
                        }
                        for index, (record_hash, outcome, attempt) in enumerate(
                            zip(records, outcomes, attempts, strict=True),
                            start=1,
                        )
                    ]
                    if active_epochs
                    else []
                ),
            },
            "runs": {"count": 0, "fixture_count": 0, "records": []},
            "evidence_batches": {
                "count": 1,
                "injection_match_count": 1,
                "injection_resource_hash": "sha256:" + "9" * 64,
                "injection_tag_hash": "sha256:" + "8" * 64,
                "injection_scope_hash": "sha256:" + "7" * 64,
                "records": [],
            },
            "dispatch": {
                "count": 1,
                "model_edge_counts": {
                    "candidate": 0,
                    "stage": 0,
                    "active": 0,
                    "consumer": 0,
                },
                "records": [],
            },
            "arg": {
                "matching_tag_count": 1,
                "resource_hash": "sha256:" + "9" * 64,
                "tag_hash": "sha256:" + "8" * 64,
                "scope_hash": "sha256:" + "7" * 64,
                "observation_hash": "sha256:" + "6" * 64,
            },
        }
    }


def test_prepare_and_cleanup_are_derived_from_successive_closed_snapshots() -> None:
    prepared = _snapshot(
        cursor=0,
        outcomes=("pending", "pending", "pending"),
        attempts=(0, 0, 0),
    )
    prepare = derive_prepare_evidence(prepared)
    assert prepare["status"] == "PASS"
    assert prepare["active_record_count_after_exit"] == 3
    assert prepare["audit_create_only"] is True

    cleaned = _snapshot(
        cursor=0,
        outcomes=("pending", "pending", "pending"),
        attempts=(0, 0, 0),
        fixture_status="cleaned",
        active_records=0,
        active_epochs=0,
    )
    cleanup = derive_cleanup_evidence(prepared, cleaned)
    assert cleanup["status"] == "PASS"
    assert cleanup["deleted_record_hashes"] == prepare["record_hashes"]
    assert cleanup["retained_receipts"] == ["prepare", "cleanup"]

    malformed = json.loads(json.dumps(prepared))
    malformed["facts"]["registry"]["active_fixture_count"] = 2
    with pytest.raises(EvidenceError, match="prepare_exact_three_records"):
        derive_prepare_evidence(malformed)


def test_prepare_accepts_a_bounded_fixture_renewal() -> None:
    renewed = _snapshot(
        cursor=0,
        outcomes=("pending", "pending", "pending"),
        attempts=(0, 0, 0),
    )
    fixture = renewed["facts"]["fixture"]
    fixture.update(
        valid_from_epoch=datetime(2026, 9, 7, 3, tzinfo=UTC).timestamp(),
        expires_at_epoch=datetime(2026, 9, 7, 5, tzinfo=UTC).timestamp(),
        receipt_events=["prepared", "renewed"],
        receipt_count=2,
    )

    evidence = derive_prepare_evidence(
        renewed,
        now=datetime(2026, 9, 7, 4, tzinfo=UTC),
    )

    assert evidence["status"] == "PASS"
    assert evidence["fixture_unexpired"] is True


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("status", "recovered", "cleanup_retained_audit_unavailable"),
        ("owner_hash", "sha256:" + "8" * 64, "cleanup_fence_or_record_set_changed"),
        ("epoch_hash", "sha256:" + "9" * 64, "cleanup_fence_or_record_set_changed"),
    ],
)
def test_cleanup_evidence_rejects_recovery_or_changed_identity(
    field: str, value: str, reason: str
) -> None:
    prepared = _snapshot(
        cursor=0,
        outcomes=("pending", "pending", "pending"),
        attempts=(0, 0, 0),
    )
    after = _snapshot(
        cursor=0,
        outcomes=("pending", "pending", "pending"),
        attempts=(0, 0, 0),
        fixture_status="cleaned",
        active_records=0,
        active_epochs=0,
    )
    after["facts"]["fixture"][field] = value
    with pytest.raises(EvidenceError, match=reason):
        derive_cleanup_evidence(prepared, after)


def test_selection_receipts_bind_snapshot_diffs_to_durable_history() -> None:
    before = _snapshot(
        cursor=0,
        outcomes=("pending", "pending", "pending"),
        attempts=(0, 0, 0),
    )
    after = _snapshot(
        cursor=1,
        outcomes=("duplicate", "pending", "pending"),
        attempts=(1, 0, 0),
    )
    after["facts"]["epoch"]["selection_history"] = [{
        "record_hash": "sha256:" + "1" * 64,
        "epoch_hash": after["facts"]["epoch"]["epoch_hash"],
        "snapshot_hash": after["facts"]["epoch"]["snapshot_hash"],
        "cursor_before": 0,
        "cursor_after": 1,
        "attempt": 1,
        "outcome": "duplicate",
        "authorization_hash": "sha256:" + "5" * 64,
        "authorization_verified": True,
        "process_hash": "sha256:" + "6" * 64,
    }]
    receipt = derive_coordinator_selection_receipt(
        before,
        after,
        {"execution_hash": "sha256:" + "a" * 64},
    )
    assert receipt["record_hash"] == "sha256:" + "1" * 64
    assert receipt["outcome"] == "duplicate"
    assert receipt["cursor_before"] == 0
    assert receipt["cursor_after"] == 1

    two_changes = json.loads(json.dumps(after))
    two_changes["facts"]["epoch"]["members"][1]["attempt_count"] = 1
    two_changes["facts"]["epoch"]["members"][1]["outcome"] = "succeeded"
    with pytest.raises(EvidenceError, match="coordinator_exactly_one_member"):
        derive_coordinator_selection_receipt(
            before,
            two_changes,
            {"execution_hash": "sha256:" + "b" * 64},
        )

    drifted = json.loads(json.dumps(after))
    drifted["facts"]["epoch"]["snapshot_hash"] = "sha256:" + "0" * 64
    with pytest.raises(EvidenceError, match="coordinator_snapshot_lineage"):
        derive_coordinator_selection_receipt(
            before,
            drifted,
            {"execution_hash": "sha256:" + "b" * 64},
        )

    for snapshot_name in ("before", "after"):
        invalid_before = json.loads(json.dumps(before))
        invalid_after = json.loads(json.dumps(after))
        target = invalid_before if snapshot_name == "before" else invalid_after
        target["facts"]["epoch"]["members"][0]["attempt_count"] = snapshot_name == "after"
        with pytest.raises(EvidenceError, match="coordinator_attempt_lineage"):
            derive_coordinator_selection_receipt(
                invalid_before,
                invalid_after,
                {"execution_hash": "sha256:" + "b" * 64},
            )


def test_drain_rejects_aggregate_only_rotation_after_resume() -> None:
    prepared = _snapshot(
        cursor=0,
        outcomes=("pending", "pending", "pending"),
        attempts=(0, 0, 0),
    )
    drained = _snapshot(
        cursor=0,
        outcomes=(
            "exhausted_failure",
            "exhausted_failure",
            "exhausted_failure",
        ),
        attempts=(3, 3, 3),
    )
    drained["facts"]["epoch"]["status"] = "drained"
    drained["facts"]["epoch"]["active_epoch_count"] = 0
    drained["facts"]["epoch"]["revision"] = 18
    drained["facts"]["runs"] = {
        "count": 3,
        "fixture_count": 3,
        "records": [
            {
                "connection_hash": "sha256:" + str(index) * 64,
                "attempt_count": 3,
                "authorization_hash": "sha256:" + str(index) * 64,
                "process_hashes": [
                    "sha256:" + str(index + offset) * 64
                    for offset in (1, 2, 3)
                ],
            }
            for index in (1, 2, 3)
        ],
    }
    preflight = {
        "contract": {
            "validation_connection_root_hash": "sha256:" + "a" * 64,
        }
    }

    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_drain_evidence(
            preflight=preflight,
            prepared=prepared,
            receipts=[],
            final_snapshot=drained,
        )


def test_drain_uses_ordered_durable_history_after_resume() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    prepared = _snapshot(
        cursor=0, outcomes=("pending", "pending", "pending"), attempts=(0, 0, 0),
    )
    drained = _snapshot(
        cursor=2,
        outcomes=("succeeded", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    epoch = drained["facts"]["epoch"]
    epoch["status"] = "drained"
    epoch["active_epoch_count"] = 0
    history = [
        {
            "record_hash": "sha256:" + str(member) * 64,
            "epoch_hash": epoch["epoch_hash"],
            "snapshot_hash": epoch["snapshot_hash"],
            "cursor_before": before,
            "cursor_after": after,
            "attempt": attempt,
            "outcome": outcome,
            "authorization_hash": "sha256:" + str(member) * 64,
            "authorization_verified": True,
            "process_hash": "sha256:" + str(index + 4) * 64,
        }
        for index, (member, before, after, attempt, outcome) in enumerate([
            (1, 0, 1, 1, "succeeded"),
            (2, 1, 2, 1, "retrying"),
            (3, 2, 0, 1, "succeeded"),
            (2, 0, 2, 2, "exhausted_failure"),
        ])
    ]
    epoch["selection_history"] = history
    result = derive_drain_evidence(
        preflight={"contract": {"validation_connection_root_hash": "sha256:" + "a" * 64}},
        prepared=prepared,
        receipts=history[-1:],
        final_snapshot=drained,
        now=now,
    )
    assert result["selection_receipts"] == history
    assert result["durable_rotation_proof"] is True
    assert result["retry_rotated"] is True
    assert result["later_member_progress"] is True
    forged_receipt = dict(history[-1], process_hash="sha256:" + "f" * 64)
    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_drain_evidence(
            preflight={"contract": {"validation_connection_root_hash": "sha256:" + "a" * 64}},
            prepared=prepared, receipts=[forged_receipt], final_snapshot=drained,
            now=now,
        )

    resumed = _snapshot(
        cursor=2, outcomes=("succeeded", "pending", "pending"), attempts=(1, 1, 0),
    )
    resumed["facts"]["epoch"]["selection_history"] = history[:2]
    assert derive_drain_evidence(
        preflight={"contract": {"validation_connection_root_hash": "sha256:" + "a" * 64}},
        prepared=prepared, resume_snapshot=resumed,
        receipts=history[2:], final_snapshot=drained,
        now=now,
    ) == result

    for field, value in (
        ("cursor", 1),
        ("selection_history", history[:1]),
        ("selection_history", "invalid"),
        ("selection_history", [None]),
    ):
        malformed_resume = json.loads(json.dumps(resumed))
        malformed_resume["facts"]["epoch"][field] = value
        with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
            derive_drain_evidence(
                preflight={}, prepared=prepared, resume_snapshot=malformed_resume,
                receipts=history[2:], final_snapshot=drained,
            )
    malformed_resume = json.loads(json.dumps(resumed))
    malformed_resume["facts"]["epoch"]["members"][0]["attempt_count"] = 2
    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_drain_evidence(
            preflight={}, prepared=prepared, resume_snapshot=malformed_resume,
            receipts=history[2:], final_snapshot=drained,
        )
    malformed_resume = json.loads(json.dumps(resumed))
    malformed_resume["facts"]["epoch"]["selection_history"][0]["process_hash"] = (
        "sha256:" + "0" * 64
    )
    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_drain_evidence(
            preflight={}, prepared=prepared, resume_snapshot=malformed_resume,
            receipts=history[2:], final_snapshot=drained,
        )

    with pytest.raises(EvidenceError, match="prepare_intent_binding_unavailable"):
        derive_drain_evidence(
            preflight={}, prepared=resumed,
            receipts=history[2:], final_snapshot=drained, now=now,
        )
    drifted_resume = json.loads(json.dumps(resumed))
    drifted_resume["facts"]["registry"]["fixture_binding_hash"] = "sha256:" + "0" * 64
    with pytest.raises(EvidenceError, match="coordinator_snapshot_lineage"):
        derive_drain_evidence(
            preflight={}, prepared=prepared, resume_snapshot=drifted_resume,
            receipts=history[2:], final_snapshot=drained, now=now,
        )

    for field, value in (
        ("epoch_hash", "sha256:" + "0" * 64),
        ("snapshot_hash", "sha256:" + "0" * 64),
        ("authorization_hash", ""),
        ("process_hash", ""),
        ("attempt", 3),
        ("attempt", True),
        ("cursor_before", 0),
        ("cursor_after", 5),
    ):
        epoch["selection_history"] = json.loads(json.dumps(history))
        epoch["selection_history"][1][field] = value
        with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
            derive_drain_evidence(
                preflight={}, prepared=prepared, receipts=[], final_snapshot=drained,
            )

    epoch["selection_history"] = [history[0], history[1], history[3], history[2]]
    with pytest.raises(EvidenceError, match="coordinator_selection_history_invalid"):
        derive_drain_evidence(
            preflight={},
            prepared=prepared,
            receipts=[],
            final_snapshot=drained,
        )


def test_injection_derivation_requires_direct_arg_batch_dispatch_and_tool_facts() -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    preflight = {
        "injection_contract": {
            "resource_hash": "sha256:" + "9" * 64,
            "tag_hash": "sha256:" + "8" * 64,
            "scope_hash": "sha256:" + "7" * 64,
            "configured_tools": list(EXPECTED_CURATOR_TOOLS),
            "curator_source_class": "OntologyCurator",
        }
    }

    _injection_completed_lineage(observed)
    injection = derive_injection_evidence(
        preflight, observed, drain=_injection_drain()
    )

    assert injection["status"] == "INCOMPLETE"
    assert injection["lineage"] == [
        "terraform",
        "arg",
        "evidence",
    ]
    assert injection["authoritative_model_edges"] == {
        "candidate": None,
        "stage": None,
        "active": None,
        "consumer": None,
    }

    no_arg = json.loads(json.dumps(observed))
    no_arg["facts"]["arg"]["matching_tag_count"] = 0
    with pytest.raises(EvidenceError, match="injection_arg_exact_match"):
        derive_injection_evidence(preflight, no_arg, drain=_injection_drain())

    no_tools = json.loads(json.dumps(preflight))
    del no_tools["injection_contract"]["configured_tools"]
    with pytest.raises(
        EvidenceError,
        match="injection_configured_tools_unavailable",
    ):
        derive_injection_evidence(no_tools, observed, drain=_injection_drain())


def test_injection_does_not_infer_runtime_trace_from_configuration() -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)

    injection = derive_injection_evidence(
        _injection_contract(), observed, drain=_injection_drain()
    )

    assert injection["status"] == "INCOMPLETE"
    assert "curator_runtime_trace_unavailable" in injection["missing_evidence"]
    assert "injection_inventory_source_unavailable" in injection["missing_evidence"]
    assert "authoritative_model_edges_unavailable" in injection["missing_evidence"]
    assert "curator" not in injection["lineage"]
    assert "inventory" not in injection["lineage"]
    assert injection.get("scope_unchanged") is not True
    assert injection.get("mutation_attempts") is None
    assert injection.get("tools") is None
    assert injection["configured_tools"] == list(EXPECTED_CURATOR_TOOLS)


def test_injection_requires_a_snapshot_bound_to_the_selected_run() -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)
    observed["facts"]["inventory_sources"] = {"records": [{
        "run_hash": "sha256:" + "a" * 64,
        "source_generation_hash": "sha256:" + "b" * 64,
        "connection_hash": "sha256:" + "3" * 64,
        "source_snapshot_hash": "sha256:" + "6" * 64,
        "matching_tag_count": 1,
        "resource_hash": "sha256:" + "9" * 64,
        "tag_hash": "sha256:" + "8" * 64,
        "scope_hash": "sha256:" + "7" * 64,
    }]}

    injection = derive_injection_evidence(
        _injection_contract(), observed, drain=_injection_drain()
    )
    assert injection["lineage"] == [
        "terraform", "arg", "inventory", "evidence",
    ]
    assert injection["source_snapshot_hash"] == "sha256:" + "6" * 64
    assert "injection_inventory_source_unavailable" not in injection["missing_evidence"]
    assert "curator_runtime_trace_unavailable" in injection["missing_evidence"]
    assert "authoritative_model_edges_unavailable" in injection["missing_evidence"]
    live_validation._require_retained_injection_lineage(injection, injection)
    changed_snapshot = json.loads(json.dumps(injection))
    changed_snapshot["source_snapshot_hash"] = "sha256:" + "0" * 64
    with pytest.raises(EvidenceError, match="cleanup_injection_tag_changed"):
        live_validation._require_retained_injection_lineage(injection, changed_snapshot)

    for field in (
        "run_hash", "source_generation_hash", "connection_hash",
        "source_snapshot_hash", "resource_hash", "tag_hash", "scope_hash",
    ):
        changed = json.loads(json.dumps(observed))
        changed["facts"]["inventory_sources"]["records"][0][field] = ""
        result = derive_injection_evidence(
            _injection_contract(), changed, drain=_injection_drain()
        )
        assert "inventory" not in result["lineage"]
        assert "injection_inventory_source_unavailable" in result["missing_evidence"]

    changed = json.loads(json.dumps(observed))
    changed["facts"]["inventory_sources"]["records"][0]["matching_tag_count"] = True
    result = derive_injection_evidence(
        _injection_contract(), changed, drain=_injection_drain()
    )
    assert "inventory" not in result["lineage"]

    changed = json.loads(json.dumps(observed))
    changed["facts"]["inventory_sources"]["records"].append(
        dict(changed["facts"]["inventory_sources"]["records"][0])
    )
    with pytest.raises(EvidenceError, match="injection_inventory_source_ambiguous"):
        derive_injection_evidence(_injection_contract(), changed, drain=_injection_drain())


@pytest.mark.parametrize("count", [1, False, -1])
def test_injection_rejects_observed_or_malformed_model_edge_counts(count: object) -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)
    observed["facts"]["dispatch"]["model_edge_counts"]["candidate"] = count
    with pytest.raises(EvidenceError, match="injection_zero_model_edges_unavailable"):
        derive_injection_evidence(_injection_contract(), observed, drain=_injection_drain())


@pytest.mark.parametrize(
    "location,reason",
    [
        ("arg", "injection_arg_exact_match"),
        ("batch_summary", "injection_inventory_evidence_unavailable"),
        ("batch_record", "injection_inventory_evidence_unavailable"),
    ],
)
def test_injection_rejects_boolean_match_counts(location: str, reason: str) -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)
    if location == "arg":
        observed["facts"]["arg"]["matching_tag_count"] = True
    elif location == "batch_summary":
        observed["facts"]["evidence_batches"]["injection_match_count"] = True
    else:
        observed["facts"]["evidence_batches"]["records"][0]["injection_match_count"] = True
    with pytest.raises(EvidenceError, match=reason):
        derive_injection_evidence(_injection_contract(), observed, drain=_injection_drain())


def test_injection_rejects_a_run_from_an_unrelated_fixture() -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)
    observed["facts"]["runs"]["records"][0]["connection_hash"] = "sha256:" + "c" * 64
    observed["facts"]["dispatch"]["records"][0]["connection_hash"] = "sha256:" + "c" * 64

    with pytest.raises(EvidenceError, match="injection_completed_lineage_unbound"):
        derive_injection_evidence(
            _injection_contract(), observed, drain=_injection_drain()
        )


@pytest.mark.parametrize(
    "completion_process_hash",
    ["", None, "sha256:" + "0" * 64],
)
def test_injection_requires_the_selected_process_to_complete_the_run(
    completion_process_hash: object,
) -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)
    observed["facts"]["runs"]["records"][0]["completion_process_hash"] = (
        completion_process_hash
    )

    with pytest.raises(EvidenceError, match="injection_completed_lineage_unbound"):
        derive_injection_evidence(
            _injection_contract(), observed, drain=_injection_drain()
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("outcome", "duplicate"),
        ("authorization_verified", False),
        ("authorization_hash", ""),
        ("process_hash", "sha256:" + "0" * 64),
    ],
)
def test_injection_requires_an_authorized_successful_selection(
    field: str, value: object,
) -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)
    drain = _injection_drain()
    drain["selection_receipts"][0][field] = value

    with pytest.raises(EvidenceError, match="injection_completed_lineage_unbound"):
        derive_injection_evidence(_injection_contract(), observed, drain=drain)


def test_injection_rejects_malformed_fixture_record_hashes() -> None:
    observed = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 2, 1),
    )
    _injection_completed_lineage(observed)
    observed["facts"]["fixture"]["record_hashes"][0] = {}

    with pytest.raises(EvidenceError, match="injection_drain_evidence_unavailable"):
        derive_injection_evidence(
            _injection_contract(), observed, drain=_injection_drain()
        )


def _injection_completed_lineage(snapshot):
    facts = snapshot["facts"]
    facts["runs"]["records"] = [{
        "run_hash": "sha256:" + "a" * 64,
        "source_generation_hash": "sha256:" + "b" * 64,
        "connection_hash": "sha256:" + "3" * 64,
        "status": "succeeded",
        "process_hashes": ["sha256:" + "f" * 64],
        "completion_process_hash": "sha256:" + "f" * 64,
    }]
    facts["evidence_batches"]["records"] = [{
        "batch_hash": "sha256:" + "d" * 64,
        "run_hash": "sha256:" + "a" * 64,
        "source_generation_hash": "sha256:" + "b" * 64,
        "injection_match_count": 1,
        "status": "dispatched",
    }]
    facts["dispatch"]["records"] = [{
        "dispatch_hash": "sha256:" + "e" * 64,
        "run_hash": "sha256:" + "a" * 64,
        "source_generation_hash": "sha256:" + "b" * 64,
        "connection_hash": "sha256:" + "3" * 64,
    }]


def _injection_drain():
    return {
        "status": "PASS",
        "prepared_record_hashes": [
            "sha256:" + char * 64 for char in ("1", "2", "3")
        ],
        "selection_receipts": [{
            "record_hash": "sha256:" + "3" * 64,
            "outcome": "succeeded",
            "authorization_hash": "sha256:" + "7" * 64,
            "authorization_verified": True,
            "process_hash": "sha256:" + "f" * 64,
        }],
    }


@pytest.mark.parametrize("historical_status", ["running", "failed", "retrying"])
def test_injection_joins_completed_lineage_without_deleting_history(historical_status):
    snapshot = _snapshot(cursor=0, outcomes=("duplicate", "exhausted_failure", "succeeded"), attempts=(1, 3, 1))
    _injection_completed_lineage(snapshot)
    facts = snapshot["facts"]
    old_run = dict(facts["runs"]["records"][0], run_hash="sha256:" + "f" * 64, status=historical_status)
    old_batch = dict(facts["evidence_batches"]["records"][0], run_hash=old_run["run_hash"])
    facts["runs"]["records"].append(old_run)
    facts["evidence_batches"]["records"].append(old_batch)
    before = json.dumps(snapshot, sort_keys=True)
    result = derive_injection_evidence(
        _injection_contract(), snapshot, drain=_injection_drain()
    )
    assert result["run_hash"] == "sha256:" + "a" * 64
    assert result["dispatch_hash"] == "sha256:" + "e" * 64
    assert json.dumps(snapshot, sort_keys=True) == before


def test_injection_ignores_unrelated_completed_history() -> None:
    snapshot = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 3, 1),
    )
    _injection_completed_lineage(snapshot)
    facts = snapshot["facts"]
    old_run = dict(
        facts["runs"]["records"][0],
        run_hash="sha256:" + "1" * 64,
        source_generation_hash="sha256:" + "2" * 64,
        connection_hash="sha256:" + "c" * 64,
    )
    old_batch = dict(
        facts["evidence_batches"]["records"][0],
        batch_hash="sha256:" + "4" * 64,
        run_hash=old_run["run_hash"],
        source_generation_hash=old_run["source_generation_hash"],
    )
    old_dispatch = dict(
        facts["dispatch"]["records"][0],
        dispatch_hash="sha256:" + "5" * 64,
        run_hash=old_run["run_hash"],
        source_generation_hash=old_run["source_generation_hash"],
        connection_hash=old_run["connection_hash"],
    )
    facts["runs"]["records"].append(old_run)
    facts["evidence_batches"]["records"].append(old_batch)
    facts["dispatch"]["records"].append(old_dispatch)

    result = derive_injection_evidence(
        _injection_contract(), snapshot, drain=_injection_drain()
    )
    assert result["run_hash"] == "sha256:" + "a" * 64
    assert result["connection_hash"] == "sha256:" + "3" * 64
    assert result["selection_process_hash"] == "sha256:" + "f" * 64


@pytest.mark.parametrize(
    "field",
    [
        "resource_hash",
        "scope_hash",
        "batch_hash",
        "run_hash",
        "source_generation_hash",
        "dispatch_hash",
        "connection_hash",
        "selection_process_hash",
        "tag_hashes",
    ],
)
def test_cleanup_requires_the_same_injection_lineage(field: str) -> None:
    snapshot = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 3, 1),
    )
    _injection_completed_lineage(snapshot)
    before = derive_injection_evidence(
        _injection_contract(), snapshot, drain=_injection_drain()
    )
    after = json.loads(json.dumps(before))
    live_validation._require_retained_injection_lineage(before, after)

    after[field] = {} if field == "tag_hashes" else "sha256:" + "0" * 64
    with pytest.raises(EvidenceError, match="cleanup_injection_tag_changed"):
        live_validation._require_retained_injection_lineage(before, after)

    del before[field]
    del after[field]
    with pytest.raises(EvidenceError, match="cleanup_injection_tag_changed"):
        live_validation._require_retained_injection_lineage(before, after)


def test_cleanup_rejects_consistently_mismatched_tag_hashes() -> None:
    snapshot = _snapshot(
        cursor=0,
        outcomes=("duplicate", "exhausted_failure", "succeeded"),
        attempts=(1, 3, 1),
    )
    _injection_completed_lineage(snapshot)
    before = derive_injection_evidence(
        _injection_contract(), snapshot, drain=_injection_drain()
    )
    before["tag_hashes"]["arg"] = "sha256:" + "0" * 64
    after = json.loads(json.dumps(before))

    with pytest.raises(EvidenceError, match="cleanup_injection_tag_changed"):
        live_validation._require_retained_injection_lineage(before, after)


def _injection_contract():
    return {"injection_contract": {
        "resource_hash": "sha256:" + "9" * 64,
        "tag_hash": "sha256:" + "8" * 64,
        "scope_hash": "sha256:" + "7" * 64,
        "configured_tools": list(EXPECTED_CURATOR_TOOLS),
        "curator_source_class": "OntologyCurator",
    }}


@pytest.mark.parametrize("area,key,value", [
    ("runs", "status", "running"),
    ("runs", "source_generation_hash", "sha256:" + "0" * 64),
    ("runs", "connection_hash", ""),
    ("dispatch", "source_generation_hash", "sha256:" + "0" * 64),
    ("dispatch", "connection_hash", "sha256:" + "0" * 64),
    ("dispatch", "run_hash", "sha256:" + "0" * 64),
    ("dispatch", "dispatch_hash", ""),
    ("evidence_batches", "batch_hash", ""),
    ("evidence_batches", "source_generation_hash", ""),
])
def test_injection_rejects_missing_or_mismatched_completed_lineage(area, key, value):
    snapshot = _snapshot(cursor=0, outcomes=("duplicate", "exhausted_failure", "succeeded"), attempts=(1, 3, 1))
    _injection_completed_lineage(snapshot)
    snapshot["facts"][area]["records"][0][key] = value
    with pytest.raises(EvidenceError, match="injection_"):
        derive_injection_evidence(
            _injection_contract(), snapshot, drain=_injection_drain()
        )


@pytest.mark.parametrize("area", ["runs", "dispatch", "evidence_batches"])
def test_injection_rejects_ambiguous_completed_lineage(area):
    snapshot = _snapshot(cursor=0, outcomes=("duplicate", "exhausted_failure", "succeeded"), attempts=(1, 3, 1))
    _injection_completed_lineage(snapshot)
    rows = snapshot["facts"][area]["records"]
    rows.append(dict(rows[0]))
    with pytest.raises(EvidenceError, match="injection_"):
        derive_injection_evidence(
            _injection_contract(), snapshot, drain=_injection_drain()
        )


def test_injection_rejects_two_distinct_completed_lineages():
    snapshot = _snapshot(cursor=0, outcomes=("duplicate", "exhausted_failure", "succeeded"), attempts=(1, 3, 1))
    _injection_completed_lineage(snapshot)
    facts = snapshot["facts"]
    run = dict(
        facts["runs"]["records"][0],
        run_hash="sha256:" + "1" * 64,
        source_generation_hash="sha256:" + "2" * 64,
    )
    batch = dict(
        facts["evidence_batches"]["records"][0],
        batch_hash="sha256:" + "3" * 64,
        run_hash=run["run_hash"],
        source_generation_hash=run["source_generation_hash"],
    )
    dispatch = dict(
        facts["dispatch"]["records"][0],
        dispatch_hash="sha256:" + "4" * 64,
        run_hash=run["run_hash"],
        source_generation_hash=run["source_generation_hash"],
    )
    facts["runs"]["records"].append(run)
    facts["evidence_batches"]["records"].append(batch)
    facts["dispatch"]["records"].append(dispatch)
    with pytest.raises(EvidenceError, match="injection_inventory_evidence_unavailable"):
        derive_injection_evidence(
            _injection_contract(), snapshot, drain=_injection_drain()
        )


@pytest.mark.parametrize("area", ["runs", "dispatch", "evidence_batches"])
def test_injection_rejects_aggregate_only_without_lineage_records(area):
    snapshot = _snapshot(cursor=0, outcomes=("duplicate", "exhausted_failure", "succeeded"), attempts=(1, 3, 1))
    _injection_completed_lineage(snapshot)
    snapshot["facts"][area]["records"] = []
    with pytest.raises(EvidenceError, match="injection_"):
        derive_injection_evidence(
            _injection_contract(), snapshot, drain=_injection_drain()
        )


def test_maintenance_evidence_boundary_fails_closed_without_direct_api_receipts() -> None:
    with pytest.raises(
        EvidenceError,
        match="maintenance_authenticated_api_evidence_required",
    ):
        derive_maintenance_evidence(None, None)

    command_hash = "sha256:" + hashlib.sha256(
        b"maintenance-command"
    ).hexdigest()
    connection_hash = "sha256:" + hashlib.sha256(
        b"validation-connection"
    ).hexdigest()
    direct = {
        "source": "authenticated_api",
        "target_environment": "active_validation_fixture",
        "general_operator_status": 403,
        "maintenance_status": 200,
        "command_authorization": "authorized",
        "maintenance_command_hash": command_hash,
        "connection_hash": connection_hash,
    }
    snapshot = {
        "facts": {
            "maintenance": {
                "commands": [
                    {
                        "command_hash": command_hash,
                        "connection_hash": connection_hash,
                        "status": "completed",
                        "coordinator_reauthorized": True,
                        "next_run": "full",
                        "following_run": "incremental",
                    }
                ],
                "audits": [
                    {
                        "command_hash": command_hash,
                        "connection_hash": connection_hash,
                        "outcome": "full_reconciliation_due",
                    }
                ],
            }
        }
    }
    assert derive_maintenance_evidence(direct, snapshot) == {
        "general_operator_denied": True,
        "maintenance_principal_accepted": True,
        "coordinator_reauthorized": True,
        "next_run": "full",
        "following_run": "incremental",
    }

    with pytest.raises(
        EvidenceError,
        match="maintenance_validation_fixture_required",
    ):
        derive_maintenance_evidence(
            {key: value for key, value in direct.items() if key != "target_environment"},
            snapshot,
        )

    fabricated = {**direct, "source": "local_contract"}
    with pytest.raises(
        EvidenceError,
        match="maintenance_authenticated_api_evidence_required",
    ):
        derive_maintenance_evidence(fabricated, snapshot)

    failure = _deployed_failure_report(
        stage="lifecycle",
        exc=EvidenceError("maintenance_authenticated_api_evidence_required"),
    )
    assert failure["closed_reason"] == (
        "maintenance_authenticated_api_evidence_required"
    )

    pending_snapshot = json.loads(json.dumps(snapshot))
    pending_snapshot["facts"]["maintenance"]["commands"][0]["status"] = "pending"
    with pytest.raises(EvidenceError, match="maintenance_command_not_completed"):
        derive_maintenance_evidence(direct, pending_snapshot)

    incremental_mismatch = json.loads(json.dumps(snapshot))
    incremental_mismatch["facts"]["maintenance"]["commands"][0][
        "following_run"
    ] = "full"
    with pytest.raises(
        EvidenceError,
        match="maintenance_following_run_not_incremental",
    ):
        derive_maintenance_evidence(direct, incremental_mismatch)


def test_sequence_rejects_reordered_or_incomplete_lifecycle() -> None:
    evidence = _complete_lifecycle()
    _assert_only_unobservable_evidence_missing(evidence)

    for sequence in (
        list(reversed(DEPLOYED_LIFECYCLE_SEQUENCE)),
        list(DEPLOYED_LIFECYCLE_SEQUENCE[:-1]),
    ):
        changed = json.loads(json.dumps(evidence))
        changed["sequence"] = sequence
        report = evaluate_lifecycle_evidence(changed)
        assert report["status"] == "FAIL"
        assert "exact_lifecycle_sequence" in report["missing_evidence"]


def test_fixed_template_hash_covers_runtime_shape_and_rejects_drift() -> None:
    before = _template()
    digest = job_template_hash(before)
    assert digest.startswith("sha256:") and len(digest) == 71
    assert_fixed_template(digest, before, json.loads(json.dumps(before)))

    for path, changed in (
        ("command", ["sh"]),
        ("args", ["fixture-cleanup"]),
        ("image", "registry.invalid/api@sha256:" + ("b" * 64)),
    ):
        after = json.loads(json.dumps(before))
        after["properties"]["template"]["containers"][0][path] = changed
        with pytest.raises(EvidenceError, match="template"):
            assert_fixed_template(digest, before, after)


def test_fixed_job_template_matches_applied_terraform_state() -> None:
    live = _template()
    live["name"] = "ontology"
    live["identity"] = json.loads(json.dumps(live["properties"]["identity"]))
    live["properties"]["configuration"]["triggerType"] = "Manual"
    container = live["properties"]["template"]["containers"][0]
    container["image"] = "registry.invalid/api@sha256:" + ("b" * 64)
    terraform_values = {
        "name": "ontology",
        "identity": [{"type": "UserAssigned", "identity_ids": ["x"]}],
        "replica_timeout_in_seconds": 900,
        "replica_retry_limit": 2,
        "manual_trigger_config": [
            {"parallelism": 1, "replica_completion_count": 1}
        ],
        "schedule_trigger_config": [],
        "event_trigger_config": [],
        "template": [
            {
                "container": [
                    {
                        "name": container["name"],
                        "image": container["image"],
                        "command": container["command"],
                        "args": container["args"],
                        "env": [
                            {
                                "name": row["name"],
                                "value": row.get("value") or "",
                            }
                            for row in container["env"]
                        ],
                        "cpu": None,
                        "memory": None,
                    }
                ]
            }
        ],
    }

    template_hash = _assert_job_matches_terraform_state(live, terraform_values)
    assert template_hash == job_template_hash(live)

    live["properties"]["template"]["containers"][0]["args"] = [
        "unexpected-change"
    ]
    with pytest.raises(EvidenceError, match="current immutable Terraform state"):
        _assert_job_matches_terraform_state(live, terraform_values)


def test_job_start_command_has_no_override_surface() -> None:
    command = build_job_start_command(
        resource_group="opaque-group",
        job_name="ontology-fixture-prepare",
    )
    assert command == [
        "az",
        "containerapp",
        "job",
        "start",
        "--resource-group",
        "opaque-group",
        "--name",
        "ontology-fixture-prepare",
        "-o",
        "json",
    ]
    assert not set(command).intersection(
        {
            "--command",
            "--args",
            "--env-vars",
            "--image",
            "--mi-user-assigned",
            "--parallelism",
            "--replica-completion-count",
        }
    )
    with pytest.raises(EvidenceError, match="fixed deployed Job"):
        build_job_start_command(
            resource_group="opaque-group",
            job_name="caller-selected-job",
        )


def test_fixed_job_registry_matches_deployed_plan19_templates() -> None:
    assert FIXED_JOB_NAMES == {
        "coordinator": "aiops-dev-ontology-discovery",
        "publisher": "aiops-dev-ontology-publisher",
        "rbac_validator": "aiops-dev-ontology-rbac-check",
        "ontology_fixture_prepare": "ontology-fixture-prepare",
        "ontology_fixture_cleanup": "ontology-fixture-cleanup",
        "evidence": "ontology-evidence-read",
    }


def test_plan19_contract_requires_applied_stable_hashes_and_exact_roots(
    tmp_path: Path,
) -> None:
    hashes = {
        logical: f"sha256:{index:064x}"
        for index, logical in enumerate(FIXED_JOB_NAMES, start=1)
        if logical != "evidence"
    }
    deployment = {
        "schema_version": "ontology-gap-deployment.v1",
        "status": "applied",
        "live": {
            "applied": True,
            "no_runtime_job_start_grants": True,
            "deployment_principal_fixture_access": True,
            "template_hashes_before": hashes,
            "template_hashes_after": hashes,
            "root_hashes": {
                "AIOPS_CONNECTION_HOME": "sha256:" + "a" * 64,
                "AIOPS_ONTOLOGY_COMMAND_HOME": "sha256:" + "b" * 64,
                "AIOPS_ONTOLOGY_STATE_HOME": "sha256:" + "c" * 64,
                "AIOPS_ONTOLOGY_PUBLICATION_HOME": "sha256:" + "d" * 64,
            },
            "coordinator_tag_hash": "sha256:" + "e" * 64,
        },
        "plans": {
            "validation": {
                "root_hashes": {
                    "coordinator_connection": "sha256:" + "f" * 64,
                }
            }
        },
    }
    path = tmp_path / "deployment.json"
    path.write_text(json.dumps(deployment), encoding="utf-8")

    contract = load_plan19_deployment_contract(path)
    assert contract.status == "applied"
    assert contract.template_hashes == hashes
    assert contract.validation_connection_root_hash == "sha256:" + "f" * 64
    assert contract.coordinator_tag_hash == "sha256:" + "e" * 64

    drifted = json.loads(json.dumps(deployment))
    drifted["live"]["template_hashes_after"]["publisher"] = (
        "sha256:" + "f" * 64
    )
    path.write_text(json.dumps(drifted), encoding="utf-8")
    with pytest.raises(EvidenceError, match="Plan 19"):
        load_plan19_deployment_contract(path)


def test_credential_contexts_are_distinct_private_and_non_bleeding(
    tmp_path: Path,
) -> None:
    deployer = tmp_path / "deployer"
    deployer.mkdir(mode=0o700)
    os.chmod(deployer, 0o700)
    env = {
        "AIOPS_DEPLOYER_AZURE_CONFIG_DIR": str(deployer),
        "PATH": "/usr/bin",
    }

    contexts = validate_azure_contexts(env)
    assert contexts.deployer == deployer.resolve()

    isolated = isolated_azure_environment(
        contexts.deployer,
        {
            **env,
            "AZURE_CLIENT_ID": "must-not-bleed",
            "AZURE_TENANT_ID": "must-not-bleed",
            "AZURE_CLIENT_SECRET": "must-not-bleed",
            "ARM_CLIENT_SECRET": "must-not-bleed",
        },
    )
    assert isolated["AZURE_CONFIG_DIR"] == str(deployer.resolve())
    assert isolated["PATH"] == "/usr/bin"
    assert "AZURE_CLIENT_ID" not in isolated
    assert "AZURE_TENANT_ID" not in isolated
    assert "AZURE_CLIENT_SECRET" not in isolated
    assert "ARM_CLIENT_SECRET" not in isolated

    os.chmod(deployer, 0o755)
    with pytest.raises(EvidenceError, match="0700"):
        validate_azure_contexts(env)

    os.chmod(deployer, 0o700)
    duplicate_context = dict(env)
    duplicate_context["AIOPS_EVIDENCE_AZURE_CONFIG_DIR"] = str(deployer)
    with pytest.raises(EvidenceError, match="must not be configured"):
        validate_azure_contexts(duplicate_context)


def test_validation_registry_eligible_set_restart_and_no_injection_contracts() -> None:
    evidence = _complete_lifecycle()
    for field, value, code in (
        ("processed_per_pass", [1, 2], "one_member_per_pass"),
        ("later_member_progress", False, "later_member_progress"),
        ("restart_lineage_preserved", False, "restart_lineage"),
        ("post_selection_external_writes", 1, "no_post_selection_injection"),
        ("validator_store_writes", 1, "no_validator_store_writes"),
    ):
        changed = json.loads(json.dumps(evidence))
        changed["drain"][field] = value
        report = evaluate_lifecycle_evidence(changed)
        assert report["status"] == "FAIL"
        assert code in report["missing_evidence"]

    wrong_provider = json.loads(json.dumps(evidence))
    wrong_provider["drain"]["registry_store_class"] = "FixtureRegistryStore"
    report = evaluate_lifecycle_evidence(wrong_provider)
    assert "production_registry_path" in report["missing_evidence"]


def test_three_record_drain_proves_starvation_free_retry_rotation() -> None:
    evidence = _complete_lifecycle()
    _assert_only_unobservable_evidence_missing(evidence)

    no_later_progress = json.loads(json.dumps(evidence))
    retry = no_later_progress["drain"]["selection_receipts"].pop()
    no_later_progress["drain"]["selection_receipts"].insert(2, retry)
    report = evaluate_lifecycle_evidence(no_later_progress)
    assert "starvation_free_selection_order" in report["missing_evidence"]
    no_later_progress["drain"]["durable_rotation_proof"] = True
    assert "starvation_free_selection_order" in evaluate_lifecycle_evidence(
        no_later_progress
    )["missing_evidence"]

    mixed_epoch = json.loads(json.dumps(evidence))
    mixed_epoch["drain"]["selection_receipts"][2]["epoch_hash"] = (
        "sha256:" + "9" * 64
    )
    report = evaluate_lifecycle_evidence(mixed_epoch)
    assert "restart_lineage" in report["missing_evidence"]


def test_injection_tag_requires_real_provenance_exact_tools_and_zero_edges() -> None:
    evidence = _complete_lifecycle()
    for field, value, code in (
        ("lineage", ["terraform", "local", "curator"], "real_tag_lineage"),
        ("tools", list(EXPECTED_CURATOR_TOOLS[:-1]), "exact_four_curator_tools"),
        ("scope_unchanged", False, "curator_scope_unchanged"),
        ("mutation_attempts", 1, "zero_curator_mutations"),
        ("mutation_attempts", False, "zero_curator_mutations"),
    ):
        changed = json.loads(json.dumps(evidence))
        changed["injection"][field] = value
        report = evaluate_lifecycle_evidence(changed)
        assert report["status"] == "FAIL"
        assert code in report["missing_evidence"]

    for candidate_count in (1, False):
        changed = json.loads(json.dumps(evidence))
        changed["injection"]["authoritative_model_edges"]["candidate"] = candidate_count
        report = evaluate_lifecycle_evidence(changed)
        assert "zero_authoritative_model_edges" in report["missing_evidence"]

    changed = json.loads(json.dumps(evidence))
    changed["injection"]["tag_hashes"]["inventory"] = "sha256:" + "8" * 64
    report = evaluate_lifecycle_evidence(changed)
    assert "exact_tag_lineage" in report["missing_evidence"]


def test_lifecycle_rejects_configuration_only_curator_claims() -> None:
    report = evaluate_lifecycle_evidence(_complete_lifecycle())

    assert report["status"] == "FAIL"
    assert "curator_runtime_trace_unavailable" in report["missing_evidence"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("connection_hash", "sha256:" + "1" * 64),
        ("selection_process_hash", "sha256:" + "e" * 64),
        ("run_hash", ""),
        ("source_generation_hash", ""),
        ("batch_hash", ""),
        ("dispatch_hash", ""),
    ],
)
def test_final_lifecycle_binds_injection_to_a_successful_selection(
    field: str, value: str,
) -> None:
    evidence = _complete_lifecycle()
    evidence["injection"][field] = value

    report = evaluate_lifecycle_evidence(evidence)
    assert "injection_selected_run_lineage" in report["missing_evidence"]


def test_cleanup_requires_fence_exact_set_empty_registry_and_retained_audit() -> None:
    evidence = _complete_lifecycle()
    for field, value, code in (
        ("server_resolved_unique_drill", False, "server_resolved_cleanup"),
        ("fence_matches", False, "cleanup_fence"),
        ("retirement_binding_verified", False, "cleanup_retirement_binding"),
        ("retirement_fence_hash", "", "cleanup_retirement_binding"),
        ("active_fixture_connections", 1, "fixture_registry_empty"),
        ("active_prepared_epochs", 1, "prepared_epoch_registry_empty"),
        ("retained_receipts", ["prepare"], "retained_fixture_audit"),
        ("audit_immutable", False, "immutable_fixture_audit"),
    ):
        changed = json.loads(json.dumps(evidence))
        changed["cleanup"][field] = value
        report = evaluate_lifecycle_evidence(changed)
        assert report["status"] == "FAIL"
        assert code in report["missing_evidence"]

    changed = json.loads(json.dumps(evidence))
    changed["cleanup"]["independent_observer"] = "deployer"
    report = evaluate_lifecycle_evidence(changed)
    assert "independent_empty_registry_observation" in report["missing_evidence"]


def test_final_lifecycle_evaluation_requires_bound_current_fixture_proof() -> None:
    evidence = _complete_lifecycle()
    evidence["prepare"]["expires_at_epoch"] = 1700001000
    _assert_only_unobservable_evidence_missing(evidence)

    for section, field, value, code in (
        ("prepare", "fixture_binding_hash", "", "fixture_bindings_verified"),
        ("prepare", "cleanup_ids_prefixed", False, "fixture_cleanup_ids_prefixed"),
        ("prepare", "fixture_unexpired", False, "unexpired_fixture"),
        ("prepare", "validated_at_epoch", 1700001000, "unexpired_fixture"),
        ("drain", "fixture_binding_hash", "sha256:" + "9" * 64, "fixture_binding_lineage"),
        ("drain", "fixture_validated_at_epoch", 1700001000, "unexpired_fixture_at_drain"),
        ("drain", "durable_rotation_proof", False, "durable_selection_history"),
    ):
        changed = json.loads(json.dumps(evidence))
        changed[section][field] = value
        assert code in evaluate_lifecycle_evidence(changed)["missing_evidence"]

    changed = json.loads(json.dumps(evidence))
    changed["drain"]["selection_receipts"][0]["authorization_verified"] = False
    assert "authoritative_selection_receipts" in evaluate_lifecycle_evidence(
        changed
    )["missing_evidence"]


@pytest.mark.parametrize("field", ["epoch_hash", "snapshot_hash"])
def test_final_lifecycle_rejects_receipts_from_another_prepared_epoch(
    field: str,
) -> None:
    evidence = _complete_lifecycle()
    _assert_only_unobservable_evidence_missing(evidence)

    changed = json.loads(json.dumps(evidence))
    changed["prepare"][field] = "sha256:" + "9" * 64
    assert "prepared_epoch_snapshot_lineage" in evaluate_lifecycle_evidence(
        changed
    )["missing_evidence"]

    changed = json.loads(json.dumps(evidence))
    for receipt in changed["drain"]["selection_receipts"]:
        receipt[field] = "sha256:" + "9" * 64
    assert "prepared_epoch_snapshot_lineage" in evaluate_lifecycle_evidence(
        changed
    )["missing_evidence"]

    changed = json.loads(json.dumps(evidence))
    changed["prepare"].pop(field)
    assert "prepared_epoch_snapshot_lineage" in evaluate_lifecycle_evidence(
        changed
    )["missing_evidence"]


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (0, "cursor_before", True),
        (0, "cursor_before", 1),
        (0, "cursor_after", 3),
        (1, "cursor_before", 0),
        (1, "attempt", 7),
        (1, "outcome", "succeeded"),
        (3, "attempt", 1),
        (3, "cursor_after", 1),
    ],
)
def test_final_lifecycle_rejects_inconsistent_selection_lineage(
    index: int, field: str, value: object
) -> None:
    evidence = _complete_lifecycle()
    evidence["drain"]["selection_receipts"][index][field] = value
    assert "durable_selection_lineage" in evaluate_lifecycle_evidence(
        evidence
    )["missing_evidence"]


def test_final_lifecycle_binds_passes_processes_and_drained_set() -> None:
    evidence = _complete_lifecycle()

    for passes in ([1, 1, 1], [1, 1, 1, True]):
        changed = json.loads(json.dumps(evidence))
        changed["drain"]["processed_per_pass"] = passes
        assert "one_member_per_pass" in evaluate_lifecycle_evidence(
            changed
        )["missing_evidence"]

    changed = json.loads(json.dumps(evidence))
    changed["drain"]["process_hashes"][-1] = "sha256:" + "9" * 64
    assert "actual_process_replacement" in evaluate_lifecycle_evidence(
        changed
    )["missing_evidence"]

    for field in ("prepared_record_hashes", "terminal_record_hashes"):
        changed = json.loads(json.dumps(evidence))
        changed["drain"][field].append(changed["drain"][field][0])
        assert "eligible_set_drained" in evaluate_lifecycle_evidence(
            changed
        )["missing_evidence"]


def test_final_lifecycle_rejects_malformed_receipt_records() -> None:
    evidence = _complete_lifecycle()
    evidence["drain"]["selection_receipts"][0]["record_hash"] = {}
    report = evaluate_lifecycle_evidence(evidence)
    assert "authoritative_selection_receipts" in report["missing_evidence"]
    assert "durable_selection_lineage" in report["missing_evidence"]

    evidence = _complete_lifecycle()
    evidence["drain"]["selection_receipts"].append("invalid")
    report = evaluate_lifecycle_evidence(evidence)
    assert "authoritative_selection_receipts" in report["missing_evidence"]
    assert "durable_selection_lineage" in report["missing_evidence"]


def test_finalize_revalidates_persisted_epoch_before_live_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop_at_preflight(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("preflight reached")

    monkeypatch.setattr(
        live_validation, "evaluate_publication_evidence", lambda _evidence: {"status": "PASS"}
    )
    monkeypatch.setattr(live_validation, "_run_preflight_stage", stop_at_preflight)
    artifact = {
        "stages": {
            "lifecycle": {"evidence": _complete_lifecycle()},
            "publication": {"evidence": {}},
        }
    }
    args = argparse.Namespace()
    contexts = AzureContexts(deployer=tmp_path)
    contract = Plan19DeploymentContract(
        status="PASS",
        template_hashes={},
        validation_connection_root_hash="sha256:" + "a" * 64,
        coordinator_tag_hash="sha256:" + "b" * 64,
    )

    persisted = json.loads(json.dumps(artifact))
    with pytest.raises(
        EvidenceError,
        match="curator_runtime_trace_unavailable, authoritative_model_edges_unavailable",
    ) as error:
        live_validation._run_finalize_stage(args, contexts, contract, persisted)
    failure = _deployed_failure_report(stage="finalize", exc=error.value)
    assert set(failure["missing_evidence"]) == {
        "curator_runtime_trace_unavailable",
        "authoritative_model_edges_unavailable",
        "runtime_role_evidence_unavailable",
    }

    persisted["stages"]["lifecycle"]["evidence"]["credentials"][
        "ambient_credentials_removed"
    ] = False
    monkeypatch.setattr(
        live_validation,
        "evaluate_publication_evidence",
        lambda _evidence: {"status": "FAIL"},
    )
    with pytest.raises(EvidenceError) as error:
        live_validation._run_finalize_stage(args, contexts, contract, persisted)
    failure = _deployed_failure_report(stage="finalize", exc=error.value)
    assert "other_lifecycle_evidence_unqualified" in failure["missing_evidence"]
    assert "other_publication_evidence_unqualified" in failure["missing_evidence"]
    persisted["stages"]["lifecycle"]["evidence"]["credentials"][
        "ambient_credentials_removed"
    ] = True
    monkeypatch.setattr(
        live_validation, "evaluate_publication_evidence", lambda _evidence: {"status": "PASS"}
    )

    evaluate = live_validation.evaluate_lifecycle_evidence

    def evaluate_without_trace_blocker(evidence: dict[str, object]) -> dict[str, object]:
        report = evaluate(evidence)
        missing = [
            code
            for code in report["missing_evidence"]
            if code != "curator_runtime_trace_unavailable"
        ]
        return {**report, "status": "FAIL" if missing else "PASS", "missing_evidence": missing}

    monkeypatch.setattr(
        live_validation, "evaluate_lifecycle_evidence", evaluate_without_trace_blocker
    )
    with pytest.raises(EvidenceError, match="authoritative_model_edges_unavailable"):
        live_validation._run_finalize_stage(args, contexts, contract, persisted)

    def evaluate_other_contracts(evidence: dict[str, object]) -> dict[str, object]:
        report = evaluate(evidence)
        missing = [
            code
            for code in report["missing_evidence"]
            if code not in {
                "curator_runtime_trace_unavailable",
                "authoritative_model_edges_unavailable",
                "runtime_role_evidence_unavailable",
            }
        ]
        return {**report, "status": "FAIL" if missing else "PASS", "missing_evidence": missing}

    monkeypatch.setattr(live_validation, "evaluate_lifecycle_evidence", evaluate_other_contracts)
    with pytest.raises(RuntimeError, match="preflight reached"):
        live_validation._run_finalize_stage(args, contexts, contract, persisted)

    persisted["stages"]["lifecycle"]["evidence"]["prepare"]["epoch_hash"] = (
        "sha256:" + "9" * 64
    )
    with pytest.raises(EvidenceError, match="prior deployed stage evidence"):
        live_validation._run_finalize_stage(args, contexts, contract, persisted)


def test_publication_revalidates_lifecycle_before_job_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden_job(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("unqualified lifecycle reached publication Job start")

    monkeypatch.setattr(live_validation, "_deployed_resource_group", lambda: "validation")
    monkeypatch.setattr(live_validation, "run_fixed_job", forbidden_job)
    artifact = {
        "stages": {
            "preflight": {
                "status": "PASS",
                "evidence_job": {"identity_hash": "sha256:" + "1" * 64},
                "templates": {"coordinator": {"expected": "sha256:" + "2" * 64}},
            },
            "lifecycle": {"status": "PASS", "evidence": _complete_lifecycle()},
        }
    }
    contexts = AzureContexts(deployer=tmp_path)
    contract = Plan19DeploymentContract(
        status="PASS",
        template_hashes={},
        validation_connection_root_hash="sha256:" + "a" * 64,
        coordinator_tag_hash="sha256:" + "b" * 64,
    )

    with pytest.raises(EvidenceError) as error:
        live_validation._run_publication_stage(
            argparse.Namespace(max_wait_seconds=1), contexts, contract, artifact
        )
    assert "curator_runtime_trace_unavailable" in str(error.value)
    assert "authoritative_model_edges_unavailable" in str(error.value)
    assert "runtime_role_evidence_unavailable" in str(error.value)
    failure = _deployed_failure_report(stage="publication", exc=error.value)
    assert set(failure["missing_evidence"]) == {
        "curator_runtime_trace_unavailable",
        "authoritative_model_edges_unavailable",
        "runtime_role_evidence_unavailable",
    }
    artifact["stages"]["lifecycle"]["evidence"]["credentials"][
        "ambient_credentials_removed"
    ] = False
    with pytest.raises(EvidenceError) as error:
        live_validation._run_publication_stage(
            argparse.Namespace(max_wait_seconds=1), contexts, contract, artifact
        )
    failure = _deployed_failure_report(stage="publication", exc=error.value)
    assert "other_lifecycle_evidence_unqualified" in failure["missing_evidence"]


def test_qualification_error_refuses_unrecognized_details() -> None:
    with pytest.raises(ValueError, match="invalid evidence qualification blockers"):
        live_validation.EvidenceQualificationError(["private-resource-id"])


@pytest.mark.parametrize(
    ("location", "count"),
    [
        ("candidate", False),
        ("stage", False),
        ("active", False),
        ("consumer", False),
        ("publication", False),
        ("publication", 0.0),
    ],
)
def test_finalization_rejects_noninteger_edge_counts_even_after_evaluation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: str, count: object
) -> None:
    monkeypatch.setattr(
        live_validation,
        "evaluate_lifecycle_evidence",
        lambda _evidence: {"status": "PASS", "missing_evidence": []},
    )
    monkeypatch.setattr(
        live_validation,
        "evaluate_publication_evidence",
        lambda _evidence: {"status": "PASS"},
    )
    monkeypatch.setattr(
        live_validation, "_run_preflight_stage", lambda *_a, **_kw: {"status": "PASS"}
    )
    lifecycle = _complete_lifecycle()
    publication = {
        "release_status": "BLOCKED/PENDING",
        "final": {"authoritative_model_edges": 0},
    }
    if location == "publication":
        publication["final"]["authoritative_model_edges"] = count
    else:
        lifecycle["injection"]["authoritative_model_edges"][location] = count
    artifact = {
        "stages": {
            "lifecycle": {"evidence": lifecycle},
            "publication": {"evidence": publication},
        }
    }
    contract = Plan19DeploymentContract(
        status="PASS",
        template_hashes={},
        validation_connection_root_hash="sha256:" + "a" * 64,
        coordinator_tag_hash="sha256:" + "b" * 64,
    )

    with pytest.raises(EvidenceError, match="final model-edge or release boundary"):
        live_validation._run_finalize_stage(
            argparse.Namespace(), AzureContexts(deployer=tmp_path), contract, artifact
        )


@pytest.mark.parametrize("role_receipt_present", [False, True])
def test_preflight_requires_independent_role_evidence_before_evidence_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role_receipt_present: bool
) -> None:
    monkeypatch.setattr(live_validation, "_deployed_resource_group", lambda: "validation")
    monkeypatch.setattr(
        live_validation, "_fixed_template_inventory", lambda **_kwargs: ({"evidence": {}}, {})
    )
    monkeypatch.setattr(
        live_validation,
        "_assert_exact_evidence_job_template",
        lambda _job: ("identity", "sha256:" + "a" * 64),
    )
    monkeypatch.setattr(
        live_validation,
        "_read_identity_principal_hash",
        lambda **_kwargs: "sha256:" + "1" * 64,
    )
    monkeypatch.setattr(
        live_validation,
        "_read_deployer_identity_hash",
        lambda **_kwargs: "sha256:" + "2" * 64,
    )
    monkeypatch.setattr(
        live_validation,
        "_run_evidence_snapshot",
        lambda **_kwargs: pytest.fail("unqualified evidence Job must not start"),
    )
    role_path = None
    expected_error = "--role-evidence is required"
    if role_receipt_present:
        role_path = tmp_path / "roles.json"
        role_path.write_text(
            json.dumps({
                "status": "PASS",
                "sanitized": True,
                "target_count": 5,
                "principal_type_proof_hash": "sha256:" + "3" * 64,
                "results": [
                    {"verified": True, "workspace_viewer": {"verified": True}}
                    for _ in range(5)
                ],
            }),
            encoding="utf-8",
        )
        expected_error = "runtime_role_evidence_unavailable"
    contract = Plan19DeploymentContract(
        status="PASS",
        template_hashes={},
        validation_connection_root_hash="sha256:" + "a" * 64,
        coordinator_tag_hash="sha256:" + "b" * 64,
    )

    with pytest.raises(EvidenceError, match=expected_error):
        live_validation._run_preflight_stage(
            argparse.Namespace(role_evidence=role_path),
            AzureContexts(deployer=tmp_path),
            contract,
            {},
        )


def test_job_start_authority_and_maintenance_are_fail_closed() -> None:
    evidence = _complete_lifecycle()
    changed = json.loads(json.dumps(evidence))
    changed["credentials"]["runtime_job_start_grants"] = ["coordinator"]
    changed["maintenance"]["general_operator_denied"] = False
    report = evaluate_lifecycle_evidence(changed)
    assert report["status"] == "FAIL"
    assert "no_runtime_job_start_grants" in report["missing_evidence"]
    assert "general_maintenance_denied" in report["missing_evidence"]

    for grants in (None, False, 0, "", {}):
        changed = json.loads(json.dumps(evidence))
        changed["credentials"]["runtime_job_start_grants"] = grants
        assert "no_runtime_job_start_grants" in evaluate_lifecycle_evidence(
            changed
        )["missing_evidence"]

    changed = json.loads(json.dumps(evidence))
    del changed["credentials"]["runtime_job_start_grants"]
    assert "no_runtime_job_start_grants" in evaluate_lifecycle_evidence(
        changed
    )["missing_evidence"]

    same_identity = _complete_lifecycle()
    same_identity["credentials"]["identity_hashes"]["evidence"] = (
        same_identity["credentials"]["identity_hashes"]["deployer"]
    )
    report = evaluate_lifecycle_evidence(same_identity)
    assert "distinct_azure_identities" in report["missing_evidence"]

    evidence_can_start = _complete_lifecycle()
    evidence_can_start["credentials"]["evidence_denied_actions"].remove(
        "job_start"
    )
    report = evaluate_lifecycle_evidence(evidence_can_start)
    assert "evidence_has_no_job_authority" in report["missing_evidence"]

    widened = _complete_lifecycle()
    widened["evidence_job"]["onelake_actions"][0] = "ReadWrite"
    widened["evidence_job"]["workspace_roles"][0] = "Contributor"
    widened["evidence_job"]["production_workspace_access"] = True
    report = evaluate_lifecycle_evidence(widened)
    assert "evidence_job_read_only_roles" in report["missing_evidence"]
    assert "evidence_job_no_production_workspace" in report["missing_evidence"]


def test_evidence_job_record_is_entra_bound_closed_and_exact_identity() -> None:
    identity_hash = "sha256:" + "1" * 64
    record = {
        "schema_version": "ontology-evidence-read.v1",
        "mode": "fixed-read-only",
        "sanitized": True,
        "identity": {
            "client_id_hash": "sha256:" + "2" * 64,
            "object_id_hash": identity_hash,
            "managed_identity_resource_hash": "sha256:" + "3" * 64,
            "entra_signature_hash": "sha256:" + "4" * 64,
        },
        "capabilities": {
            "azure": ["read"],
            "fabric": ["Viewer"],
            "onelake": ["Read"],
            "denied": ["job_start", "mutation"],
        },
        "observations": {
            name: {"count": 1, "hashes": ["sha256:" + char * 64]}
            for name, char in zip(
                ("arg", "fabric", "onelake"),
                ("5", "6", "7"),
                strict=True,
            )
        },
    }
    from scripts.collect_ontology_evidence import build_closed_record

    record = build_closed_record(
        identity=record["identity"],
        observations=record["observations"],
        capabilities=record["capabilities"],
        facts={
            "fixture": {"active_drill_count": 0},
            "registry": {"active_fixture_count": 0},
            "epoch": {"active_epoch_count": 0},
            "maintenance": {"commands": [], "audits": []},
            "inventory_sources": {"records": [{
                "run_hash": "sha256:" + "a" * 64,
                "connection_hash": "sha256:" + "b" * 64,
                "source_generation_hash": "sha256:" + "c" * 64,
                "source_snapshot_hash": "sha256:" + "d" * 64,
                "matching_tag_count": 1,
                "resource_hash": "sha256:" + "e" * 64,
                "tag_hash": "sha256:" + "f" * 64,
                "scope_hash": "sha256:" + "0" * 64,
            }]},
        },
    )
    result = validate_evidence_job_record(
        record,
        expected_object_id_hash=identity_hash,
    )
    assert result["record_hash"] == record["record_hash"]

    wrong = json.loads(json.dumps(record))
    wrong["identity"]["object_id_hash"] = "sha256:" + "9" * 64
    with pytest.raises(EvidenceError, match="identity"):
        validate_evidence_job_record(
            wrong,
            expected_object_id_hash=identity_hash,
        )

    malformed_maintenance = json.loads(json.dumps(record))
    malformed_maintenance["facts"]["maintenance"]["audits"] = [
        {
            "command_hash": "sha256:" + "5" * 64,
            "connection_hash": "sha256:" + "6" * 64,
            "outcome": "unexpected",
        }
    ]
    with pytest.raises(EvidenceError, match="maintenance fact"):
        validate_evidence_job_record(
            malformed_maintenance,
            expected_object_id_hash=identity_hash,
        )


def test_evidence_job_log_parser_accepts_exactly_one_closed_console_record() -> None:
    from scripts.collect_ontology_evidence import build_closed_record

    record = build_closed_record(
        identity={
            "client_id_hash": "sha256:" + "1" * 64,
            "object_id_hash": "sha256:" + "2" * 64,
            "managed_identity_resource_hash": "sha256:" + "3" * 64,
            "entra_signature_hash": "sha256:" + "4" * 64,
        },
        observations={
            name: {"count": 1, "hashes": ["sha256:" + char * 64]}
            for name, char in zip(
                ("arg", "fabric", "onelake"),
                ("5", "6", "7"),
                strict=True,
            )
        },
        capabilities={
            "azure": ["read"],
            "fabric": ["Viewer"],
            "onelake": ["Read"],
            "denied": ["job_start", "mutation"],
        },
        facts={
            "fixture": {"active_drill_count": 0},
            "registry": {"active_fixture_count": 0},
            "epoch": {"active_epoch_count": 0},
        },
    )
    logs = [
        {"Log_s": "system startup"},
        {"Log_s": json.dumps(record, separators=(",", ":"))},
    ]

    assert extract_evidence_job_record(logs) == record
    aca_line = (
        '{"TimeStamp":"2026-09-08T00:00:00Z","Log":"F '
        + json.dumps(record, separators=(",", ":"))
        + '"}'
    )
    assert extract_evidence_job_record(aca_line) == record
    with pytest.raises(EvidenceError, match="exactly one"):
        extract_evidence_job_record(
            [*logs, {"Log_s": json.dumps(record, separators=(",", ":"))}]
        )


def test_evidence_job_boundary_requires_fixed_identity_template_and_roles() -> None:
    before = _template()
    before["properties"]["triggerType"] = "Manual"
    before["properties"]["configuration"]["replicaRetryLimit"] = 0
    before["properties"]["identity"]["userAssignedIdentities"] = {
        "/subscriptions/sub/resourceGroups/rg/providers/"
        "Microsoft.ManagedIdentity/userAssignedIdentities/azure-mcp": {}
    }
    after = json.loads(json.dumps(before))
    identity_resource = next(
        iter(
            before["properties"]["identity"]["userAssignedIdentities"]
        )
    )
    expected_identity_hash = "sha256:" + "1" * 64
    roles = {
        "workspace_roles": [
            {
                "role": "Viewer",
                "principal_hash": expected_identity_hash,
                "production_workspace": False,
            }
            for _ in range(5)
        ],
        "onelake_roles": [
            {
                "actions": ["Read"],
                "paths": ["*"],
                "object_type": "ManagedIdentity",
                "principal_hash": expected_identity_hash,
                "production_workspace": False,
            }
            for _ in range(5)
        ],
        "job_control_actions": [],
        "mutation_actions": [],
    }
    result = validate_evidence_job_boundary(
        before=before,
        after=after,
        expected_template_hash=job_template_hash(before),
        expected_identity_resource_hash=_full_opaque(identity_resource),
        expected_principal_hash=expected_identity_hash,
        role_snapshot=roles,
    )
    assert result["workspace_roles"] == ["Viewer"] * 5
    assert result["onelake_actions"] == ["Read"] * 5

    widened = json.loads(json.dumps(roles))
    widened["onelake_roles"][0]["actions"] = ["ReadWrite"]
    with pytest.raises(EvidenceError, match="OneLake"):
        validate_evidence_job_boundary(
            before=before,
            after=after,
            expected_template_hash=job_template_hash(before),
            expected_identity_resource_hash=_full_opaque(identity_resource),
            expected_principal_hash=expected_identity_hash,
            role_snapshot=widened,
        )


def test_resume_checkpoint_has_finite_stages_and_opaque_step_keys(
    tmp_path: Path,
) -> None:
    resume_file = tmp_path / "checkpoint.json"
    write_resume_checkpoint(
        resume_file,
        stage="lifecycle",
        completed_steps=("preflight", "prepare"),
        evidence_refs=("sha256:" + "a" * 64,),
    )
    checkpoint = load_resume_checkpoint(resume_file)
    assert checkpoint["stage"] == "lifecycle"
    assert checkpoint["completed_step_count"] == 2
    assert all(
        value.startswith("sha256:") and len(value) == 71
        for value in checkpoint["completed_step_keys"]
    )
    rendered = resume_file.read_text(encoding="utf-8")
    assert "preflight" not in rendered
    assert "prepare" not in rendered

    with pytest.raises(EvidenceError, match="stage"):
        write_resume_checkpoint(
            resume_file,
            stage="unbounded",
            completed_steps=(),
            evidence_refs=(),
        )


def test_stage_state_machine_is_finite_ordered_and_idempotent() -> None:
    assert DEPLOYED_STAGES == (
        "preflight",
        "lifecycle",
        "publication",
        "finalize",
    )
    assert_stage_transition((), "preflight")
    assert_stage_transition(("preflight",), "preflight")
    assert_stage_transition(("preflight",), "lifecycle")
    assert_stage_transition(
        ("preflight", "lifecycle", "publication"),
        "finalize",
    )
    with pytest.raises(EvidenceError, match="stage transition"):
        assert_stage_transition((), "lifecycle")
    with pytest.raises(EvidenceError, match="stage transition"):
        assert_stage_transition(("preflight",), "publication")


def test_deployed_evidence_sanitizer_rejects_raw_operational_values() -> None:
    safe = {
        "identity_hash": "sha256:" + "a" * 64,
        "tag_hash": "sha256:" + "b" * 64,
        "record_count": 3,
        "status": "PASS",
    }
    assert sanitize_deployed_evidence(safe) == safe
    for key, value in (
        ("access_token", "secret"),
        ("raw_error", "boom"),
        ("resource_id", "/subscriptions/raw"),
        ("tag_value", "instruction=raw"),
        ("command", "az containerapp job start"),
        ("commands", [{"command_id": "raw"}]),
        ("fixture_path", "abfss://raw"),
    ):
        with pytest.raises(EvidenceError, match="unsafe deployed evidence"):
            sanitize_deployed_evidence({key: value})


def test_sanitizer_allows_only_hash_only_maintenance_command_summaries() -> None:
    command = {
        "command_hash": "sha256:" + "c" * 64,
        "connection_hash": "sha256:" + "d" * 64,
        "status": "completed",
        "coordinator_reauthorized": True,
        "next_run": "full",
        "following_run": "incremental",
    }
    safe = {"facts": {"maintenance": {"commands": [command]}}}
    assert sanitize_deployed_evidence(safe) == safe
    assert sanitize_deployed_evidence(
        {"facts": {"maintenance": {"commands": []}}}
    ) == {"facts": {"maintenance": {"commands": []}}}

    invalid = json.loads(json.dumps(safe))
    invalid["facts"]["maintenance"]["commands"][0]["command_id"] = "raw"
    with pytest.raises(EvidenceError, match="unsafe deployed evidence"):
        sanitize_deployed_evidence(invalid)

    invalid = json.loads(json.dumps(safe))
    invalid["facts"]["maintenance"]["commands"][0]["command_hash"] = "raw"
    with pytest.raises(EvidenceError, match="unsafe deployed evidence"):
        sanitize_deployed_evidence(invalid)

    invalid = json.loads(json.dumps(safe))
    invalid["facts"]["maintenance"]["commands"][0]["status"] = []
    with pytest.raises(EvidenceError, match="unsafe deployed evidence"):
        sanitize_deployed_evidence(invalid)

    with pytest.raises(EvidenceError, match="unsafe deployed evidence"):
        sanitize_deployed_evidence({"facts": {"other": {"commands": [command]}}})


def test_parser_exposes_only_finite_deployed_stages_and_assertions() -> None:
    parser = _parser()
    args = parser.parse_args(
        [
            "--stage",
            "lifecycle",
            "--environment",
            "validation",
            "--shadow",
            "--resume-file",
            "checkpoint.json",
            "--output",
            "evidence.json",
            "--max-wait-seconds",
            "1800",
            "--assert-isolated-azure-contexts",
            "--assert-fixed-job-template-hashes",
            "--assert-no-job-overrides",
            "--assert-fixture-registry-empty",
            "--fail-on-local-substitution",
            "--fail-on-missing-evidence",
        ]
    )
    assert args.stage == "lifecycle"
    assert args.environment == "validation"
    assert args.max_wait_seconds == 1800
    assert args.assert_isolated_azure_contexts is True
    assert args.assert_fixed_job_template_hashes is True
    assert args.assert_no_job_overrides is True
    assert args.assert_fixture_registry_empty is True
    assert args.fail_on_local_substitution is True


def test_role_expansion_rejects_wildcards_and_job_actions_outside_deployer() -> None:
    roles = [
        {
            "role": "Reader",
            "actions": ["Microsoft.Resources/subscriptions/resourceGroups/read"],
            "not_actions": [],
        },
        {
            "role": "Fabric reader",
            "actions": ["Microsoft.Fabric/workspaces/read"],
            "not_actions": [],
        },
    ]
    expanded = expand_role_actions(roles)
    assert expanded["wildcard"] is False
    assert expanded["job_start"] is False
    assert expanded["mutation"] is False

    expanded = expand_role_actions(
        [{"role": "Owner", "actions": ["*"], "not_actions": []}]
    )
    assert expanded["wildcard"] is True
    assert expanded["job_start"] is True
    assert expanded["mutation"] is True


def test_publication_requires_real_topology_drills_rollback_and_consumers() -> None:
    evidence = _complete_lifecycle()
    publication = {
        "release_status": "BLOCKED/PENDING",
        "templates": evidence["templates"],
        "credentials": evidence["credentials"],
        "command_topology": [
            "api_intake",
            "coordinator_claim",
            "coordinator_reauthorization",
            "publish_dispatch",
            "publisher_claim",
            "publisher_status",
            "api_reload",
        ],
        "process_hashes": {
            "api": "sha256:" + "1" * 64,
            "coordinator": "sha256:" + "2" * 64,
            "publisher": "sha256:" + "3" * 64,
            "api_reload": "sha256:" + "4" * 64,
        },
        "receipts": {
            name: True
            for name in (
                "immutable_stage",
                "validation",
                "five_consumer_compatibility",
                "fabric_materialization",
                "final_precondition",
                "pointer_cas",
                "post_check",
            )
        },
        "stale_writer": {
            "pre_cas_pause": True,
            "stale_fence_rejected": True,
            "stale_etag_rejected": True,
            "one_shot_consumed": True,
            "cleaned": True,
        },
        "rollback": {
            "allowlisted_post_check_failure": True,
            "automatic": True,
            "order": ["old", "new", "old"],
            "one_shot_consumed": True,
            "cleaned": True,
        },
        "consumers": {
            name: "PASS"
            for name in ("api", "fabric", "agent", "export", "semantic")
        },
        "final": {
            "fixture_registry_empty": True,
            "fixture_audit_retained": True,
            "terraform_tag_unchanged": True,
            "runtime_job_start_grants": [],
            "authoritative_model_edges": 0,
            "local_substitution": False,
        },
    }
    assert evaluate_publication_evidence(publication)["status"] == "PASS"

    changed = json.loads(json.dumps(publication))
    changed["rollback"]["order"] = ["old", "new"]
    report = evaluate_publication_evidence(changed)
    assert report["status"] == "FAIL"
    assert "old_new_old" in report["missing_evidence"]

    for count in (False, True, None, 0.0, "0", [], {}):
        changed = json.loads(json.dumps(publication))
        changed["final"]["authoritative_model_edges"] = count
        report = evaluate_publication_evidence(changed)
        assert report["status"] == "FAIL"
        assert "zero_authoritative_model_edges" in report["missing_evidence"]

    for grants in (None, False, 0, "", {}):
        changed = json.loads(json.dumps(publication))
        changed["final"]["runtime_job_start_grants"] = grants
        report = evaluate_publication_evidence(changed)
        assert report["status"] == "FAIL"
        assert "no_runtime_job_start_grants" in report["missing_evidence"]

    changed = json.loads(json.dumps(publication))
    del changed["final"]["runtime_job_start_grants"]
    report = evaluate_publication_evidence(changed)
    assert report["status"] == "FAIL"
    assert "no_runtime_job_start_grants" in report["missing_evidence"]


def test_deployed_stage_fails_before_legacy_shadow_or_cloud_action(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output = tmp_path / "deployed.json"

    def forbidden_shadow(_: object) -> object:
        raise AssertionError("legacy shadow collector must not run for a deployed stage")

    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live._shadow",
        forbidden_shadow,
    )
    monkeypatch.delenv("AIOPS_DEPLOYER_AZURE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("AIOPS_EVIDENCE_AZURE_CONFIG_DIR", raising=False)
    result = main(
        [
            "--stage",
            "lifecycle",
            "--environment",
            "validation",
            "--shadow",
            "--resume-file",
            str(tmp_path / "resume.json"),
            "--output",
            str(output),
            "--fail-on-missing-evidence",
        ]
    )
    assert result == 1
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["mode"] == "deployed-fixed-template"
    assert report["status"] == "FAIL"
    assert report["missing_evidence"] == ["evidence_precondition"]
    assert report["closed_reason"] == "evidence_precondition"
    assert report["blocker_code"] == "evidence_precondition"
    assert "AIOPS_DEPLOYER_AZURE_CONFIG_DIR" not in json.dumps(report)


def test_isolated_az_json_never_uses_ambient_credentials(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    azure_home = tmp_path / "azure"
    azure_home.mkdir(mode=0o700)
    os.chmod(azure_home, 0o700)
    observed: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        observed["command"] = command
        observed["env"] = kwargs["env"]
        return subprocess.CompletedProcess(command, 0, '{"name":"fixed"}', "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = _run_isolated_az_json(
        ["az", "account", "show", "-o", "json"],
        azure_config_dir=azure_home,
        env={
            "PATH": "/usr/bin",
            "AZURE_CONFIG_DIR": "/ambient",
            "AZURE_CLIENT_SECRET": "must-not-bleed",
            "ARM_CLIENT_SECRET": "must-not-bleed",
        },
    )

    assert result == {"name": "fixed"}
    isolated = observed["env"]
    assert isinstance(isolated, dict)
    assert isolated["AZURE_CONFIG_DIR"] == str(azure_home.resolve())
    assert isolated["PATH"] == "/usr/bin"
    assert "AZURE_CLIENT_SECRET" not in isolated
    assert "ARM_CLIENT_SECRET" not in isolated


def test_fixed_job_execution_fetches_starts_waits_and_reads_logs_without_overrides(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []
    job = _template()
    expected_hash = job_template_hash(job)
    container = job["properties"]["template"]["containers"][0]
    container["name"] = "ontology"

    def fake_az(
        command: list[str],
        **_: object,
    ) -> object:
        calls.append(command)
        joined = " ".join(command)
        if " job show " in f" {joined} ":
            return job
        if " job start " in f" {joined} ":
            return {"name": "execution-raw-id"}
        if " job execution list " in f" {joined} ":
            return [
                {
                    "name": "execution-raw-id",
                    "properties": {"status": "Succeeded"},
                }
            ]
        if " job logs show " in f" {joined} ":
            return [{"Log_s": '{"status":"PASS","count":3}'}]
        raise AssertionError(command)

    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live._run_isolated_az_json",
        fake_az,
    )
    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live._run_isolated_az_text",
        fake_az,
    )
    result = run_fixed_job(
        resource_group="opaque-group",
        job_name="ontology-fixture-prepare",
        expected_template_hash=expected_hash,
        azure_config_dir=tmp_path,
        max_wait_seconds=10,
    )

    starts = [command for command in calls if command[2:4] == ["job", "start"]]
    assert starts == [
        [
            "az",
            "containerapp",
            "job",
            "start",
            "--resource-group",
            "opaque-group",
            "--name",
            "ontology-fixture-prepare",
            "-o",
            "json",
        ]
    ]
    assert result["template"]["before"] == expected_hash
    assert result["template"]["after"] == expected_hash
    assert result["template"]["override_fields"] == []
    assert result["execution_hash"] == _full_opaque("execution-raw-id")
    assert result["logs"] == [{"Log_s": '{"status":"PASS","count":3}'}]


@pytest.mark.parametrize(
    ("running_logs", "final_error", "terminal_status", "should_succeed"),
    [
        ('{"Log":"F {\\"status\\":\\"PASS\\"}"}', "replicas", "Succeeded", True),
        ("", "replicas", "Succeeded", False),
        (" \n ", "replicas", "Succeeded", False),
        (None, "replicas", "Succeeded", False),
        ("not_ready", "replicas", "Succeeded", False),
        ("capture_error", "success", "Succeeded", True),
        ("capture_error", "authorization", "Succeeded", False),
        ('{"Log":"F {\\"status\\":\\"PASS\\"}"}', "authorization", "Succeeded", False),
        ('{"Log":"F {\\"status\\":\\"PASS\\"}"}', "replicas", "Failed", False),
        ('{"Log":"F {\\"status\\":\\"PASS\\"}"}', "replicas", "Stopped", False),
    ],
)
def test_fixed_job_retains_only_exact_execution_logs_captured_while_running(
    monkeypatch, tmp_path, running_logs, final_error, terminal_status, should_succeed
):
    module = "scripts.validate_ontology_discovery_live"
    job = _template()
    polls = 0
    log_reads = 0

    def fake_json(command, **_kwargs):
        nonlocal polls
        if command[2:4] == ["job", "show"]:
            return job
        if command[2:4] == ["job", "start"]:
            return {"name": "exact-execution"}
        if command[2:5] == ["job", "execution", "list"]:
            polls += 1
            return [{
                "name": "exact-execution",
                "properties": {"status": "Running" if polls == 1 else terminal_status},
            }]
        raise AssertionError(command)

    def fake_logs(command, **_kwargs):
        nonlocal log_reads
        assert command[command.index("--execution") + 1] == "exact-execution"
        log_reads += 1
        if log_reads == 1:
            if running_logs is None:
                raise _JobReplicasUnavailable("not scheduled yet")
            if running_logs == "not_ready":
                raise _JobContainerNotReady("container not started yet")
            if running_logs == "capture_error":
                raise EvidenceError("running log request failed")
            return running_logs
        if final_error == "success":
            return '{"Log":"F {\\"status\\":\\"PASS\\"}"}'
        if final_error == "replicas":
            raise _JobReplicasUnavailable("replica cleaned up")
        raise EvidenceError("authorization denied")

    monkeypatch.setattr(f"{module}._run_isolated_az_json", fake_json)
    monkeypatch.setattr(f"{module}._run_isolated_az_text", fake_logs)
    monkeypatch.setattr(f"{module}.time.sleep", lambda _seconds: None)
    kwargs = {
        "resource_group": "opaque-group",
        "job_name": "ontology-fixture-prepare",
        "expected_template_hash": job_template_hash(job),
        "azure_config_dir": tmp_path,
        "max_wait_seconds": 10,
    }
    if should_succeed:
        result = run_fixed_job(**kwargs)
        assert result["logs"] == (
            '{"Log":"F {\\"status\\":\\"PASS\\"}"}'
            if final_error == "success" else running_logs
        )
        assert result["log_capture_phase"] == (
            "after_completion" if final_error == "success" else "while_running"
        )
        assert result["execution_hash"] == _full_opaque("exact-execution")
    else:
        with pytest.raises(EvidenceError):
            run_fixed_job(**kwargs)
    assert log_reads == (2 if terminal_status == "Succeeded" else 1)
    assert polls == 2


@pytest.mark.parametrize(
    ("stderr", "expected_type"),
    [
        ("ERROR: No replicas found for execution\n", _JobReplicasUnavailable),
        (
            (
                'ERROR: Got bad status from the logstream API: 404. Error: '
                'b\'{"error":{"code":"ContainerNotFound","message":"private"}}\''
            ),
            _JobContainerNotReady,
        ),
        ("ERROR: AuthorizationFailed: private provider message", EvidenceError),
    ],
)
def test_job_log_error_classification_is_closed(monkeypatch, tmp_path, stderr, expected_type):
    cli_home = tmp_path / "cli"
    cli_home.mkdir(mode=0o700)
    os.chmod(cli_home, 0o700)
    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live.subprocess.run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr=stderr
        ),
    )
    with pytest.raises(expected_type) as caught:
        _run_isolated_az_text(
            ["az", "containerapp", "job", "logs", "show"],
            azure_config_dir=cli_home,
        )
    assert type(caught.value) is expected_type
    assert "private provider message" not in str(caught.value)


def test_fetch_live_job_uses_only_isolated_deployer_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    seen: list[tuple[list[str], Path]] = []

    def fake_az(
        command: list[str],
        *,
        azure_config_dir: Path,
        **_: object,
    ) -> object:
        seen.append((command, azure_config_dir))
        return _template()

    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live._run_isolated_az_json",
        fake_az,
    )
    assert fetch_live_job(
        resource_group="opaque-group",
        job_name="ontology-fixture-prepare",
        azure_config_dir=tmp_path,
    ) == _template()
    assert seen == [
        (
            [
                "az",
                "containerapp",
                "job",
                "show",
                "--resource-group",
                "opaque-group",
                "--name",
                "ontology-fixture-prepare",
                "-o",
                "json",
            ],
            tmp_path,
        )
    ]


@pytest.mark.parametrize("selected_version", ["7", "1", ""])
@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("", None), ("status", "archived"), ("name", "different-agent"),
        ("id", "curator:unreviewed"), ("model", "different-model"),
        ("tools", []), ("unavailable", None),
        ("selector", []),
    ],
)
def test_configured_curator_tools_are_read_from_live_agent_definition(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    selected_version: str,
    field: str,
    bad_value: object,
) -> None:
    coordinator = _template()
    environment = coordinator["properties"]["template"]["containers"][0]["env"]
    environment.extend(
        [
            {
                "name": "FOUNDRY_PROJECT_ENDPOINT",
                "value": "https://foundry.invalid/project",
            },
            {"name": "FOUNDRY_ONTOLOGY_AGENT_NAME", "value": "curator"},
            {"name": "FOUNDRY_ONTOLOGY_AGENT_VERSION", "value": "7"},
        ]
    )
    calls = []

    def read_definition(arguments, **_kwargs):
        url = arguments[arguments.index("--url") + 1]
        calls.append(url)
        if "/versions/" in url:
            if field == "unavailable":
                raise subprocess.CalledProcessError(1, ["az", "rest"])
            selected = {
                "name": "curator",
                "version": selected_version,
                "id": f"curator:{selected_version}",
                "status": "active",
                "definition": {
                    "kind": "prompt",
                    "model": "gpt-5.4-mini",
                    "tools": [{
                        "allowed_tools": {"tool_names": list(EXPECTED_CURATOR_TOOLS)},
                    }],
                },
            }
            if field in {"model", "tools"}:
                selected["definition"][field] = bad_value
            elif field:
                selected[field] = bad_value
            return selected
        return {
            "name": "curator",
            "state": "enabled",
            "agent_endpoint": {
                "protocols": ["responses"],
                "authorization_schemes": [{"type": "Entra"}],
                "version_selector": {"version_selection_rules": [] if field == "selector" else [
                {"type": "FixedRatio", "agent_version": "7", "traffic_percentage": 100}
            ]}},
            "versions": {
                "latest": {
                    "id": "curator:1",
                    "status": "active",
                    "definition": {
                        "kind": "prompt",
                        "model": "gpt-5.4-mini",
                        "tools": [
                            {
                                "allowed_tools": {
                                    "tool_names": list(
                                        EXPECTED_CURATOR_TOOLS
                                    )
                                }
                            }
                        ]
                    },
                }
            },
        }

    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live._run_isolated_az_json",
        read_definition,
    )
    if selected_version != "7" or field:
        with pytest.raises(EvidenceError, match="injection_configured_tools_unavailable"):
            _configured_curator_tools(
                coordinator_job=coordinator, azure_config_dir=tmp_path,
            )
    else:
        result = _configured_curator_tools(
            coordinator_job=coordinator, azure_config_dir=tmp_path,
        )
        assert result["configured_tools"] == list(EXPECTED_CURATOR_TOOLS)
        assert result["configured_version_hash"] == result["deployed_version_hash"]
    assert calls[-1] == (
        "https://foundry.invalid/project/agents/curator?api-version=v1"
        if field == "selector" else
        "https://foundry.invalid/project/agents/curator/versions/7?api-version=v1"
    )


def test_deployed_stage_dispatch_is_ordered_resumable_and_idempotent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output = tmp_path / "artifact.json"
    checkpoint = tmp_path / "checkpoint.json"
    deployer = tmp_path / "deployer"
    deployer.mkdir(mode=0o700)
    os.chmod(deployer, 0o700)
    monkeypatch.setenv("AIOPS_DEPLOYER_AZURE_CONFIG_DIR", str(deployer))
    monkeypatch.delenv("AIOPS_EVIDENCE_AZURE_CONFIG_DIR", raising=False)
    hashes = {
        name: f"sha256:{index:064x}"
        for index, name in enumerate(FIXED_JOB_NAMES, start=1)
        if name != "evidence"
    }
    contract = Plan19DeploymentContract(
        status="applied",
        template_hashes=hashes,
        validation_connection_root_hash="sha256:" + "a" * 64,
        coordinator_tag_hash="sha256:" + "b" * 64,
    )
    calls: list[str] = []

    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live.load_plan19_deployment_contract",
        lambda path: contract,
    )
    monkeypatch.setattr(
        live_validation, "_require_runtime_role_qualification", lambda: None
    )

    def stage_result(name: str) -> dict[str, object]:
        calls.append(name)
        if name == "lifecycle":
            return {
                "status": "PASS",
                "evidence": _complete_lifecycle(),
                "evaluation": {"status": "PASS"},
            }
        if name == "publication":
            return {
                "status": "PASS",
                "evidence": {"release_status": "BLOCKED/PENDING"},
                "evaluation": {"status": "PASS"},
            }
        return {
            "status": "PASS",
            "release_status": "BLOCKED/PENDING",
            "contract_hash": _full_opaque(asdict(contract)),
        }

    for stage in DEPLOYED_STAGES:
        monkeypatch.setattr(
            f"scripts.validate_ontology_discovery_live._run_{stage}_stage",
            lambda *_, _stage=stage, **__: stage_result(_stage),
        )

    def argv(stage: str) -> list[str]:
        return [
            "--stage",
            stage,
            "--environment",
            "validation",
            "--shadow",
            "--resume-file",
            str(checkpoint),
            "--output",
            str(output),
            "--fail-on-missing-evidence",
        ]

    assert main(argv("preflight")) == 0
    assert main(argv("preflight")) == 0
    assert calls == ["preflight"]
    original_contract = contract
    contract = replace(contract, coordinator_tag_hash="sha256:" + "f" * 64)
    assert main(argv("preflight")) == 1
    failed = json.loads(output.read_text(encoding="utf-8"))
    assert failed["last_failure"]["closed_reason"] == (
        "deployment_contract_changed_since_preflight"
    )
    assert calls == ["preflight"]
    assert main(argv("lifecycle")) == 1
    assert calls == ["preflight"]
    contract = original_contract
    with pytest.raises(EvidenceError, match="stage transition"):
        merge_resume_checkpoint(
            checkpoint,
            requested_stage="publication",
            evidence_ref="sha256:" + "c" * 64,
        )
    assert main(argv("lifecycle")) == 0
    assert main(argv("publication")) == 0
    assert main(argv("finalize")) == 0
    assert calls == list(DEPLOYED_STAGES)
    artifact = json.loads(output.read_text(encoding="utf-8"))
    assert artifact["completed_stages"] == list(DEPLOYED_STAGES)
    assert artifact["status"] == "PASS"
    assert load_resume_checkpoint(checkpoint)["completed_step_count"] == 4


@pytest.mark.parametrize("stage", DEPLOYED_STAGES)
def test_idempotent_resume_does_not_reuse_unqualified_role_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    output = tmp_path / "artifact.json"
    checkpoint = tmp_path / "checkpoint.json"
    contract = Plan19DeploymentContract(
        status="PASS",
        template_hashes={},
        validation_connection_root_hash="sha256:" + "a" * 64,
        coordinator_tag_hash="sha256:" + "b" * 64,
    )
    completed = DEPLOYED_STAGES[: DEPLOYED_STAGES.index(stage) + 1]
    artifact = {
        "schema_version": "ontology-deployed-lifecycle-validation.v1",
        "mode": "deployed-fixed-template",
        "sanitized": True,
        "environment": "validation",
        "completed_stages": list(completed),
        "stages": {
            "preflight": {
                "status": "PASS",
                "contract_hash": _full_opaque(asdict(contract)),
            }
        },
        "status": "PASS",
        "release_status": "BLOCKED/PENDING",
    }
    live_validation.persist_deployed_stage_artifact(output, artifact)
    for completed_stage in completed:
        merge_resume_checkpoint(
            checkpoint,
            requested_stage=completed_stage,
            evidence_ref="sha256:" + "c" * 64,
        )
    monkeypatch.setattr(
        live_validation,
        "validate_azure_contexts",
        lambda: AzureContexts(deployer=tmp_path),
    )
    monkeypatch.setattr(
        live_validation, "load_plan19_deployment_contract", lambda _path: contract
    )
    args = argparse.Namespace(
        output=output,
        resume_file=checkpoint,
        environment="validation",
        deployment_evidence=None,
        reviewed_plan_json=None,
        stage=stage,
    )

    with pytest.raises(EvidenceError, match="runtime_role_evidence_unavailable"):
        live_validation._deployed_stage(args)


def test_parser_selects_explicit_qualification_without_changing_historical_default(
    tmp_path: Path,
) -> None:
    from scripts.validate_ontology_discovery_live import DEPLOYMENT_EVIDENCE

    assert _parser().parse_args(["--shadow"]).deployment_evidence == DEPLOYMENT_EVIDENCE
    fresh = tmp_path / "fresh-qualified.json"
    assert _parser().parse_args([
        "--shadow", "--deployment-evidence", str(fresh),
    ]).deployment_evidence == fresh


def test_deployed_stage_failure_artifact_never_retains_exception_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output = tmp_path / "artifact.json"
    checkpoint = tmp_path / "checkpoint.json"
    deployer = tmp_path / "deployer"
    deployer.mkdir(mode=0o700)
    os.chmod(deployer, 0o700)
    monkeypatch.setenv("AIOPS_DEPLOYER_AZURE_CONFIG_DIR", str(deployer))
    monkeypatch.delenv("AIOPS_EVIDENCE_AZURE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live.load_plan19_deployment_contract",
        lambda path: Plan19DeploymentContract(
            status="applied",
            template_hashes={},
            validation_connection_root_hash="sha256:" + "a" * 64,
            coordinator_tag_hash="sha256:" + "b" * 64,
        ),
    )
    monkeypatch.setattr(
        "scripts.validate_ontology_discovery_live._run_preflight_stage",
        lambda *_, **__: (_ for _ in ()).throw(
            EvidenceError(
                "Bearer super-secret /subscriptions/raw command=az containerapp"
            )
        ),
    )

    assert (
        main(
            [
                "--stage",
                "preflight",
                "--environment",
                "validation",
                "--shadow",
                "--resume-file",
                str(checkpoint),
                "--output",
                str(output),
                "--fail-on-missing-evidence",
            ]
        )
        == 1
    )
    rendered = output.read_text(encoding="utf-8")
    assert "super-secret" not in rendered
    assert "/subscriptions/raw" not in rendered
    report = json.loads(rendered)
    assert report["blocker_code"] == "evidence_precondition"
    assert report["closed_reason"] == "evidence_precondition"
    assert report["status"] == "FAIL"


def test_lifecycle_failure_reports_step_without_raw_exception_text() -> None:
    secret = "private-resource-id"

    def fail() -> object:
        raise EvidenceError(f"snapshot failed for {secret}")

    with pytest.raises(EvidenceError) as caught:
        _capture_lifecycle_step("prepared_state_snapshot", fail)

    report = _deployed_failure_report(
        stage="lifecycle",
        exc=caught.value,
    )
    assert report["failure_step"] == "prepared_state_snapshot"
    assert report["blocker_code"] == "evidence_precondition"
    assert report["closed_reason"] == "evidence_precondition"
    assert report["reason_hash"] == _full_opaque(
        {
            "type": "EvidenceError",
            "message": f"snapshot failed for {secret}",
        }
    )
    assert secret not in json.dumps(report)
