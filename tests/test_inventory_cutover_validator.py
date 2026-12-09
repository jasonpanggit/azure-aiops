from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "validate_inventory_product_cutover",
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "validate_inventory_product_cutover.py",
)
assert _SPEC is not None and _SPEC.loader is not None
validator = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = validator
_SPEC.loader.exec_module(validator)

FP = "sha256:" + "a" * 64
IDENTITY = {
    "source_generation": "gen-0001",
    "deployment_id": "sha256:" + "1" * 64,
    "fabric_capacity_id": "sha256:" + "2" * 64,
    "config_hash": "sha256:" + "3" * 64,
}
LOOKUP = {"status": 404, "error_code": "RESOURCE_NOT_FOUND", "body_digest": FP}


def _evidence() -> dict:
    samples = [100.0 + i for i in range(20)]
    return {
        "schema_version": validator.SCHEMA_VERSION,
        "environment": {
            "kind": "deployed",
            "image_digest": "sha256:" + "4" * 64,
            "implementation_commit": "5" * 40,
        },
        "publication": {
            "tables": sorted(validator.EXPECTED_PRODUCT_TABLES),
            "arms": {
                "shadow_stage": {
                    **IDENTITY,
                    "warmup_ms": [90.0] * 5,
                    "measurement_ms": samples,
                },
                "inventory_product": {
                    **IDENTITY,
                    "warmup_ms": [95.0] * 5,
                    "measurement_ms": [s + 5 for s in samples],
                },
            },
        },
        "fabric_scale": {
            **IDENTITY,
            "corpus_kind": "deterministic_fabric_corpus",
            "unfiltered_total": {"expected": 25001, "observed": 25001},
            "filtered_total": {"expected": 120, "observed": 120},
            "offset_page": {"offset": 10000, "row_count": 1},
            "full_scan": {
                "pinned_generation": "gen-0001",
                "expected_total": 25001,
                "scan_count": 25001,
                "unique_count": 25001,
                "duplicate_count": 0,
                "omission_count": 0,
                "ordered_id_digest": FP,
                "expected_ordered_id_digest": FP,
            },
        },
        "rollback": {
            **IDENTITY,
            "moved": ["inventory_product_pointer"],
            "preserved": {
                name: {"before": 7, "after": 7, "deleted": 0}
                for name in validator.PRESERVED_CATEGORIES
            },
        },
        "scope_isolation": {
            **IDENTITY,
            "out_of_scope": dict(LOOKUP),
            "absent": dict(LOOKUP),
        },
    }


def _failed(evidence: dict) -> dict[str, tuple[str, ...]]:
    report = validator.validate_cutover_evidence(evidence)
    assert not report.passed
    return {gate.name: gate.reasons for gate in report.gates if not gate.passed}


def test_five_tables_match_product_contracts() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from intelligence.inventory.fabric_publication import (
        inventory_product_table_contracts,
    )

    assert {c.physical_name for c in inventory_product_table_contracts()} == (
        validator.EXPECTED_PRODUCT_TABLES
    )


def test_happy_path_is_json_serializable() -> None:
    report = validator.validate_cutover_evidence(_evidence())
    assert report.passed, report.to_json()
    assert json.loads(report.to_json())["passed"] is True
    assert {g.name for g in report.gates} == {
        "sanitization",
        "baseline_identity",
        "publication",
        "fabric_scale",
        "rollback",
        "scope_isolation",
    }


def test_mismatched_capacity_id_is_rejected() -> None:
    evidence = _evidence()
    evidence["publication"]["arms"]["inventory_product"]["fabric_capacity_id"] = (
        "sha256:" + "9" * 64
    )
    assert "fabric_capacity_id differs" in " ".join(
        _failed(evidence)["baseline_identity"]
    )


def test_local_only_evidence_is_not_deployed() -> None:
    evidence = _evidence()
    evidence["environment"]["kind"] = "local"
    assert "deployed" in " ".join(_failed(evidence)["baseline_identity"])


def test_missing_provenance_is_rejected() -> None:
    evidence = _evidence()
    del evidence["environment"]["image_digest"]
    del evidence["environment"]["implementation_commit"]
    reasons = " ".join(_failed(evidence)["baseline_identity"])
    assert "image_digest" in reasons and "implementation_commit" in reasons


def test_raw_identifier_is_not_a_sanitized_fingerprint() -> None:
    evidence = _evidence()
    evidence["fabric_scale"]["fabric_capacity_id"] = (
        "11111111-2222-3333-4444-555555555555"
    )
    assert "baseline_identity" in _failed(evidence)


def test_product_p95_over_110_percent_fails() -> None:
    evidence = _evidence()
    evidence["publication"]["arms"]["inventory_product"]["measurement_ms"] = [
        200.0
    ] * 20
    assert "exceeds 110%" in " ".join(_failed(evidence)["publication"])


def test_p95_exactly_at_limit_passes() -> None:
    evidence = _evidence()
    evidence["publication"]["arms"]["shadow_stage"]["measurement_ms"] = [100.0] * 20
    evidence["publication"]["arms"]["inventory_product"]["measurement_ms"] = [
        110.0
    ] * 20
    assert validator.validate_publication_gates(evidence).passed


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e["publication"]["tables"].pop(),
        lambda e: e["publication"]["tables"].__setitem__(
            0, "inventory_other_product_v1"
        ),
        lambda e: e["publication"]["arms"]["shadow_stage"].__setitem__(
            "warmup_ms", [1.0] * 4
        ),
        lambda e: e["publication"]["arms"]["inventory_product"].__setitem__(
            "measurement_ms", [1.0] * 19
        ),
    ],
)
def test_publication_table_and_sample_requirements(mutate) -> None:
    evidence = _evidence()
    mutate(evidence)
    assert "publication" in _failed(evidence)


def test_legacy_performance_claim_is_rejected() -> None:
    evidence = _evidence()
    evidence["publication"]["legacy_improvement_pct"] = 40
    assert "sanitization" in _failed(evidence)


def test_scale_duplicates_fail() -> None:
    evidence = _evidence()
    scan = evidence["fabric_scale"]["full_scan"]
    scan.update(scan_count=25002, duplicate_count=1)
    assert "duplicates" in " ".join(_failed(evidence)["fabric_scale"])


def test_scale_omissions_total_mismatch_and_empty_offset_page_fail() -> None:
    evidence = _evidence()
    evidence["fabric_scale"]["full_scan"].update(
        scan_count=25000, unique_count=25000, omission_count=1
    )
    evidence["fabric_scale"]["filtered_total"]["observed"] = 119
    evidence["fabric_scale"]["offset_page"]["row_count"] = 0
    reasons = " ".join(_failed(evidence)["fabric_scale"])
    assert (
        "omits" in reasons and "filtered_total" in reasons and "offset_page" in reasons
    )


def test_scale_scan_must_be_pinned_to_source_generation() -> None:
    evidence = _evidence()
    evidence["fabric_scale"]["full_scan"]["pinned_generation"] = "gen-other"
    assert "pinned" in " ".join(_failed(evidence)["fabric_scale"])


def test_rollback_deletion_fails() -> None:
    evidence = _evidence()
    evidence["rollback"]["preserved"]["page_snapshots"].update(after=6, deleted=1)
    assert "page_snapshots" in " ".join(_failed(evidence)["rollback"])


def test_rollback_moving_more_than_pointer_fails() -> None:
    evidence = _evidence()
    evidence["rollback"]["moved"].append("product_history")
    assert "rollback" in _failed(evidence)


def test_distinguishable_scope_lookups_fail() -> None:
    evidence = _evidence()
    evidence["scope_isolation"]["out_of_scope"]["status"] = 403
    assert "distinguishable" in " ".join(_failed(evidence)["scope_isolation"])


@pytest.mark.parametrize(
    "key", ["access_token", "client_secret", "password", "Authorization"]
)
def test_secret_like_keys_are_rejected_without_echoing_values(key: str) -> None:
    evidence = _evidence()
    evidence["environment"][key] = "value-that-must-not-appear"
    reasons = " ".join(_failed(evidence)["sanitization"])
    assert key in reasons and "value-that-must-not-appear" not in reasons


def test_missing_sections_fail_without_raising() -> None:
    assert not validator.validate_cutover_evidence({}).passed
    assert not validator.validate_cutover_evidence([]).passed


def test_cli_exit_codes_and_output(tmp_path: Path) -> None:
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(_evidence()))
    broken = copy.deepcopy(_evidence())
    broken["environment"]["kind"] = "fixture"
    bad.write_text(json.dumps(broken))
    out = tmp_path / "report.json"
    assert validator.main([str(good), "--output", str(out)]) == 0
    assert json.loads(out.read_text())["passed"] is True
    assert validator.main([str(bad)]) == 1
    assert validator.main([str(tmp_path / "missing.json")]) == 2
