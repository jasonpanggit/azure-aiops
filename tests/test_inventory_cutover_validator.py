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
    return {
        gate.name: gate.reasons
        for gate in report.gates
        if gate.status == validator.FAILED
    }


def _estate_evidence(total: int = 145) -> dict:
    evidence = _evidence()
    scale = evidence["fabric_scale"]
    scale.update(corpus_kind="authorized_estate", scale_target_met=False)
    scale["unfiltered_total"] = {"expected": total, "observed": total}
    scale["offset_page"] = {"offset": 10000, "row_count": 0}
    scale["full_scan"].update(
        expected_total=total,
        scan_count=total,
        unique_count=total,
    )
    return evidence


def _gate(report, name: str):
    return next(g for g in report.gates if g.name == name)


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
    payload = json.loads(report.to_json())
    assert payload["passed"] is True and payload["complete"] is True
    assert payload["failed_gates"] == [] and payload["unmeasured_gates"] == []
    assert _gate(report, "publication").details["p95_comparison"] == "compared"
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


def test_shadow_arm_absent_records_product_p95_without_ratio() -> None:
    evidence = _evidence()
    del evidence["publication"]["arms"]["shadow_stage"]
    gate = validator.validate_publication_gates(evidence)
    assert gate.passed, gate.reasons
    assert gate.details["p95_comparison"] == "record_only"
    assert "inventory_product_p95_ms" in gate.details
    assert "shadow_stage_p95_ms" not in gate.details
    assert validator.validate_cutover_evidence(evidence).passed


def test_shadow_arm_absent_still_requires_product_samples() -> None:
    evidence = _evidence()
    del evidence["publication"]["arms"]["shadow_stage"]
    evidence["publication"]["arms"]["inventory_product"]["warmup_ms"] = [1.0] * 4
    assert "publication" in _failed(evidence)


def test_shadow_arm_present_over_limit_still_fails() -> None:
    evidence = _evidence()
    evidence["publication"]["arms"]["inventory_product"]["measurement_ms"] = [
        150.0
    ] * 20
    assert "exceeds 110%" in " ".join(_failed(evidence)["publication"])


@pytest.mark.parametrize("section", ["fabric_scale", "scope_isolation"])
def test_absent_section_fails_without_flag_and_is_unmeasured_with_it(
    section: str,
) -> None:
    evidence = _evidence()
    del evidence[section]
    assert section in _failed(evidence)
    report = validator.validate_cutover_evidence(evidence, frozenset({section}))
    assert _gate(report, section).status == validator.UNMEASURED
    assert report.unmeasured_gates == (section,)
    assert report.failed_gates == ()
    assert not report.passed and not report.complete


def test_both_sections_unmeasured_when_both_accepted() -> None:
    evidence = _evidence()
    del evidence["fabric_scale"], evidence["scope_isolation"]
    report = validator.validate_cutover_evidence(
        evidence, validator.ACCEPTABLE_UNMEASURED_GATES
    )
    assert set(report.unmeasured_gates) == {"fabric_scale", "scope_isolation"}
    assert not report.failed_gates


@pytest.mark.parametrize("section", ["fabric_scale", "scope_isolation"])
def test_invalid_present_section_fails_even_with_flag(section: str) -> None:
    evidence = _evidence()
    if section == "fabric_scale":
        evidence[section]["full_scan"]["omission_count"] = 1
    else:
        evidence[section]["out_of_scope"]["status"] = 403
    report = validator.validate_cutover_evidence(evidence, frozenset({section}))
    assert section in report.failed_gates and not report.passed
    evidence[section] = "not-an-object"
    report = validator.validate_cutover_evidence(evidence, frozenset({section}))
    assert section in report.failed_gates


def test_estate_scan_below_target_is_unmeasured_not_passed() -> None:
    report = validator.validate_cutover_evidence(_estate_evidence())
    gate = _gate(report, "fabric_scale")
    assert gate.status == validator.UNMEASURED
    assert gate.details["observed_total"] == 145
    assert report.unmeasured_gates == ("fabric_scale",)
    assert not report.failed_gates
    assert not report.passed and not report.complete


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["full_scan"].update(scan_count=146, duplicate_count=1),
        lambda s: s["full_scan"].update(
            scan_count=144, unique_count=144, omission_count=1
        ),
        lambda s: s["filtered_total"].update(observed=119),
        lambda s: s["unfiltered_total"].update(observed=144),
        lambda s: s["full_scan"].update(
            expected_ordered_id_digest="sha256:" + "b" * 64
        ),
    ],
)
def test_estate_scan_integrity_failures_still_fail(mutate) -> None:
    evidence = _estate_evidence()
    mutate(evidence["fabric_scale"])
    assert "fabric_scale" in _failed(evidence)


def test_estate_below_target_requires_explicit_false_label() -> None:
    evidence = _estate_evidence()
    del evidence["fabric_scale"]["scale_target_met"]
    assert "fabric_scale" in _failed(evidence)
    evidence["fabric_scale"]["scale_target_met"] = True
    assert "fabric_scale" in _failed(evidence)


def test_scale_target_met_false_rejected_for_corpus_or_large_estate() -> None:
    evidence = _evidence()
    evidence["fabric_scale"]["scale_target_met"] = False
    assert "fabric_scale" in _failed(evidence)
    large = _estate_evidence(25001)
    large["fabric_scale"]["offset_page"]["row_count"] = 1
    assert "fabric_scale" in _failed(large)
    large["fabric_scale"].pop("scale_target_met")
    assert validator.validate_cutover_evidence(large).passed


def test_cli_unmeasured_exits_zero_with_stderr_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "estate.json"
    path.write_text(json.dumps(_estate_evidence()))
    out = tmp_path / "report.json"
    assert validator.main([str(path), "--output", str(out)]) == 0
    captured = capsys.readouterr()
    assert "UNMEASURED" in captured.err and "fabric_scale" in captured.err
    report = json.loads(out.read_text())
    assert report["passed"] is False and report["complete"] is False
    assert report["unmeasured_gates"] == ["fabric_scale"]


def test_cli_accept_unmeasured_flag(tmp_path: Path) -> None:
    evidence = _evidence()
    del evidence["fabric_scale"]
    path = tmp_path / "e.json"
    path.write_text(json.dumps(evidence))
    assert validator.main([str(path)]) == 1
    assert validator.main([str(path), "--accept-unmeasured", "fabric_scale"]) == 0


@pytest.mark.parametrize("value", ["rollback", "fabric_scale,publication", ""])
def test_cli_unknown_accept_unmeasured_name_exits_2(tmp_path: Path, value: str) -> None:
    path = tmp_path / "e.json"
    path.write_text(json.dumps(_evidence()))
    with pytest.raises(SystemExit) as exc:
        validator.main([str(path), "--accept-unmeasured", value])
    assert exc.value.code == 2


DRILL_IDENTITY = {
    "source_generation": "drill-gen-0001",
    "deployment_id": "sha256:" + "6" * 64,
    "fabric_capacity_id": "sha256:" + "7" * 64,
    "config_hash": "sha256:" + "8" * 64,
}


def _drill_evidence() -> dict:
    evidence = _evidence()
    rollback = evidence["rollback"]
    rollback.update(
        DRILL_IDENTITY,
        drill_scope="isolated_prefix",
        drill_root_kind="onelake",
        drill_passed=True,
        drill_report_digest=FP,
    )
    rollback["preserved"]["audit_records"] = {"before": 4, "after": 5, "deleted": 0}
    return evidence


def test_drill_scoped_rollback_passes_and_is_listed() -> None:
    report = validator.validate_cutover_evidence(_drill_evidence())
    assert report.passed and report.drill_scope_gates == ("rollback",)
    assert report.to_dict()["drill_scope_gates"] == ("rollback",)
    assert validator.validate_cutover_evidence(_evidence()).drill_scope_gates == ()


def test_identity_mismatch_is_tolerated_only_for_drill_scope() -> None:
    evidence = _drill_evidence()
    del evidence["rollback"]["drill_scope"]
    assert "baseline_identity" in _failed(evidence)


def test_drill_identity_must_still_be_sanitized() -> None:
    evidence = _drill_evidence()
    evidence["rollback"]["fabric_capacity_id"] = "raw-capacity-guid"
    assert "baseline_identity" in _failed(evidence)


def test_drill_does_not_excuse_identity_drift_in_other_sections() -> None:
    evidence = _drill_evidence()
    evidence["scope_isolation"]["config_hash"] = "sha256:" + "9" * 64
    assert "baseline_identity" in _failed(evidence)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(drill_scope="live_pointer"),
        lambda r: r.update(drill_root_kind="local"),
        lambda r: r.update(drill_passed=False),
        lambda r: r.pop("drill_report_digest"),
        lambda r: r.update(drill_report_digest="not-a-digest"),
        lambda r: r["preserved"].pop("audit_records"),
        lambda r: r["preserved"]["audit_records"].update(after=3),
        lambda r: r["preserved"]["audit_records"].update(deleted=1),
        lambda r: r["preserved"]["page_snapshots"].update(after=8),
        lambda r: r["preserved"]["product_history"].update(deleted=1),
        lambda r: r["preserved"]["ontology_audits"].update(after=8),
    ],
)
def test_drill_scoped_rollback_rejections(mutate) -> None:
    evidence = _drill_evidence()
    mutate(evidence["rollback"])
    report = validator.validate_cutover_evidence(evidence)
    assert "rollback" in report.failed_gates
    assert report.drill_scope_gates == ()


def test_non_drill_rollback_is_unchanged_and_ignores_audit_records() -> None:
    evidence = _evidence()
    assert validator.validate_cutover_evidence(evidence).passed
    evidence["rollback"]["preserved"]["audit_records"] = {
        "before": 4,
        "after": 3,
        "deleted": 1,
    }
    assert validator.validate_cutover_evidence(evidence).passed
    evidence["rollback"]["preserved"]["ontology_audits"]["after"] = 8
    assert "rollback" in _failed(evidence)


def test_cli_prints_drill_scoped_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "drill.json"
    path.write_text(json.dumps(_drill_evidence()))
    out = tmp_path / "report.json"
    assert validator.main([str(path), "--output", str(out)]) == 0
    err = capsys.readouterr().err
    assert "DRILL-SCOPED" in err and "rollback" in err and "UNMEASURED" not in err
    assert json.loads(out.read_text())["drill_scope_gates"] == ["rollback"]


def _scale_drill_evidence() -> dict:
    evidence = _evidence()
    scale = evidence["fabric_scale"]
    scale.update(
        DRILL_IDENTITY,
        drill_scope="isolated_prefix",
        drill_root_kind="onelake",
        drill_passed=True,
        drill_report_digest=FP,
    )
    scale["full_scan"]["pinned_generation"] = DRILL_IDENTITY["source_generation"]
    return evidence


def test_drill_scoped_scale_passes_and_is_listed() -> None:
    report = validator.validate_cutover_evidence(_scale_drill_evidence())
    assert report.passed and report.complete
    assert _gate(report, "fabric_scale").status == validator.PASSED
    assert report.drill_scope_gates == ("fabric_scale",)


def test_both_drill_scoped_gates_are_listed() -> None:
    evidence = _scale_drill_evidence()
    evidence["rollback"] = _drill_evidence()["rollback"]
    report = validator.validate_cutover_evidence(evidence)
    assert report.passed
    assert set(report.drill_scope_gates) == {"fabric_scale", "rollback"}


def test_scale_identity_mismatch_is_tolerated_only_with_drill_scope() -> None:
    evidence = _scale_drill_evidence()
    del evidence["fabric_scale"]["drill_scope"]
    failed = _failed(evidence)
    assert "baseline_identity" in failed


def test_scale_drill_identity_must_still_be_sanitized() -> None:
    evidence = _scale_drill_evidence()
    evidence["fabric_scale"]["deployment_id"] = "raw-subscription-guid"
    assert "baseline_identity" in _failed(evidence)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s.update(drill_scope="live_pointer"),
        lambda s: s.update(drill_root_kind="local"),
        lambda s: s.update(drill_passed=False),
        lambda s: s.pop("drill_report_digest"),
        lambda s: s.update(drill_report_digest="not-a-digest"),
        lambda s: s.update(corpus_kind="authorized_estate"),
        lambda s: s.update(scale_target_met=False),
        lambda s: s["unfiltered_total"].update(expected=25000, observed=25000),
        lambda s: s["full_scan"].update(expected_total=25000),
        lambda s: s["offset_page"].update(row_count=0),
        lambda s: s["full_scan"].update(duplicate_count=1),
        lambda s: s["full_scan"].update(unique_count=25000, omission_count=1),
        lambda s: s["full_scan"].update(pinned_generation="gen-other"),
        lambda s: s["full_scan"].update(ordered_id_digest="sha256:" + "b" * 64),
    ],
)
def test_drill_scoped_scale_rejections(mutate) -> None:
    evidence = _scale_drill_evidence()
    mutate(evidence["fabric_scale"])
    report = validator.validate_cutover_evidence(evidence)
    assert "fabric_scale" in report.failed_gates
    assert "fabric_scale" not in report.drill_scope_gates
    assert "fabric_scale" not in report.unmeasured_gates


def test_scale_without_drill_scope_is_unchanged() -> None:
    assert validator.validate_cutover_evidence(_evidence()).drill_scope_gates == ()
    report = validator.validate_cutover_evidence(_estate_evidence())
    assert report.unmeasured_gates == ("fabric_scale",)
    assert report.drill_scope_gates == ()


def test_cli_drill_scoped_line_lists_scale(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "scale-drill.json"
    path.write_text(json.dumps(_scale_drill_evidence()))
    assert validator.main([str(path)]) == 0
    err = capsys.readouterr().err
    assert "DRILL-SCOPED" in err and "fabric_scale" in err
    assert "UNMEASURED" not in err
