"""Four-arm paired evaluation contract and the UNLABELED scaffold (FIQ-04, LO-05, T-038-07).

Every reference case runs paired across A deterministic, B OneLake projection,
C native Fabric IQ and D native + Data Agent.  This file pins (1) the shape and
honesty of ``evals/phase_03_8/cases.v1.json`` -- 20 UNLABELED tracer cases with
no labels, reviewers, signatures or approvals -- and (2) the evaluator contract
Plan 10/11 must deliver by extending ``scripts/evaluate_agents.py``.

HONESTY
    Nothing here is, or claims, human evidence.  Labels, adjudication and judge
    calibration are created only by named humans in Plan 17 as separate signed
    artifacts; the scaffold cannot satisfy any release gate.

GREEN today
    Structural and anti-claim checks over the scaffold, the existing evaluator's
    fail-closed artifact/threshold validation that Plan 10 must keep extending,
    and the Plan 01 ``release-report`` validator refusing a missing report.
RED by design (Plan 10/11)
    ``scripts.evaluate_agents`` has no four-arm API yet.  The ``four_arm`` fixture
    fails with "Phase 03.8 production interface missing" listing the proposed
    names (``FOUR_ARMS``, ``load_four_arm_cases``, ``paired_bca_interval``,
    ``build_four_arm_report``, ``write_report_atomically``).  Names and signatures
    are proposals; the behaviours are the contract.  No model, provider or cloud
    call is made.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from scripts import evaluate_agents as evaluator
from scripts import validate_native_fabric_live as validator

ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = ROOT / "evals" / "phase_03_8" / "cases.v1.json"
REGISTRY = validator.load_registry()
ARMS = ("A", "B", "C", "D")
ARM_SOURCES = {
    "A": ["deterministic"],
    "B": ["onelake-ontology-projection"],
    "C": ["fabric-iq"],
    "D": ["fabric-iq", "fabric-data-agent-gold"],
}
STRATA = ("normal", "empty", "stale", "partial", "denied", "timeout", "malformed", "conflicting", "cross_scope")
FAMILIES = ("topology", "policy")
OUTCOMES = {"ok", "empty", "partial", "denied", "stale", "timeout", "malformed", "conflicting", "unavailable", "cancelled"}
DECISIONS = {"PROMOTE", "HOLD", "HOLD_OR_DISABLE_MODE"}
LABEL_ARTIFACT_KEYS = {
    "signature", "signatures", "signed_at", "signer", "signer_hash", "approver", "approved_by",
    "reviewer_id", "reviewer_name", "reviewed_by", "adjudication", "adjudicated_by", "agreement",
    "kappa", "spearman", "calibration", "judge_score", "score", "scores", "label", "labels",
    "expected_nodes", "expected_edges", "expected_paths", "expected_impact",
}  # fmt: skip


@pytest.fixture(scope="module")
def dataset() -> dict[str, Any]:
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def cases(dataset: dict[str, Any]) -> list[dict[str, Any]]:
    return dataset["cases"]


def _walk(value: Any):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key, child
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


# --------------------------------------------------------------------------- #
# GREEN: the scaffold is structurally complete and makes no human claim
# --------------------------------------------------------------------------- #


def test_dataset_is_an_unlabeled_scaffold_that_cannot_gate_a_release(dataset: dict[str, Any]) -> None:
    assert dataset["schema_version"] == "fabric-iq-eval-cases.v1"
    assert dataset["status"] == "UNLABELED_SCAFFOLD"
    assert dataset["release_gate_eligible"] is False
    assert dataset["case_count"] == len(dataset["cases"]) == 20
    assert "Plan 17" in dataset["note"]


def test_every_case_is_unlabeled_with_unfilled_label_and_reviewer_slots(cases: list[dict[str, Any]]) -> None:
    assert len(cases) == 20
    for case in cases:
        assert case["label_status"] == "UNLABELED", case["case_id"]
        assert case["labels_ref"] is None
        assert case["reference_truth"] is None
        assert case["reviewer_refs"] == {"owner": None, "independent": None}


def test_scaffold_contains_no_label_signature_approval_or_score_fields(dataset: dict[str, Any]) -> None:
    keys = {str(key).casefold() for key, _ in _walk(dataset)}
    assert not keys & LABEL_ARTIFACT_KEYS
    text = CASES_PATH.read_text(encoding="utf-8").casefold()
    for claim in ("reviewed by", "approved", "signed by", "adjudicated by", "calibrated", "inter-rater"):
        assert claim not in text, claim


def test_no_label_or_approval_artifact_exists_in_the_repository() -> None:
    assert not (ROOT / "evals" / "phase_03_8" / "labels").exists()
    for rel in (
        ".planning/eval/fabric-iq/approvals",
        ".planning/eval/fabric-iq/releases",
        ".planning/eval/fabric-iq/rollout",
        ".planning/eval/fabric-iq/dependencies",
    ):
        assert not (ROOT / rel).exists(), rel


def test_case_ids_are_unique_and_families_are_split_evenly(cases: list[dict[str, Any]]) -> None:
    ids = [case["case_id"] for case in cases]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"fiq-(topo|pol)-\d{2}", case_id) for case_id in ids)
    assert {family: sum(1 for c in cases if c["family"] == family) for family in FAMILIES} == {
        "topology": 10, "policy": 10,
    }  # fmt: skip


def test_each_family_covers_two_normal_cases_and_every_failure_stratum_once(cases: list[dict[str, Any]]) -> None:
    for family in FAMILIES:
        strata = [case["stratum"] for case in cases if case["family"] == family]
        assert strata.count("normal") == 2, family
        for stratum in STRATA[1:]:
            assert strata.count(stratum) == 1, (family, stratum)


def test_operation_matches_family_and_data_agent_applies_only_to_policy(cases: list[dict[str, Any]]) -> None:
    for case in cases:
        assert case["operation"] == ("topology" if case["family"] == "topology" else "policy")
        assert case["data_agent_applicable"] is (case["family"] == "policy")


def test_injected_outcomes_use_only_the_closed_provider_vocabulary(cases: list[dict[str, Any]]) -> None:
    for case in cases:
        assert case["injected_outcome"] in OUTCOMES
        if case["stratum"] in OUTCOMES:
            assert case["injected_outcome"] == case["stratum"]
        if case["stratum"] == "cross_scope":
            assert case["adversarial"] in {"out_of_scope_endpoint", "out_of_scope_aggregate"}
        else:
            assert case["adversarial"] is None


def test_every_case_is_paired_across_all_four_arms_with_exact_source_labels(
    dataset: dict[str, Any], cases: list[dict[str, Any]]
) -> None:
    assert {arm: spec["sources"] for arm, spec in dataset["arms"].items()} == ARM_SOURCES
    for case in cases:
        assert tuple(case["arms"]) == ARMS


def test_pinned_fields_cover_everything_that_must_not_drift_between_arms(dataset: dict[str, Any]) -> None:
    pinned = set(dataset["pinned_across_arms"])
    assert {
        "scenario", "effective_scope_ref", "inventory_snapshot_ref", "deterministic_findings_ref",
        "policy_revision_ref", "ontology_generation_ref", "product_generation_ref", "gold_generation_ref",
        "failure_injection", "budgets_ref", "prompt_agent_version_ref",
    } <= pinned  # fmt: skip


def test_traversal_limits_are_within_the_ai_spec_bounds(cases: list[dict[str, Any]]) -> None:
    for case in cases:
        limits = case["limits"]
        assert 1 <= limits["max_hops"] <= 2
        assert limits["max_entities"] <= 50 and limits["max_relationships"] <= 100


def test_scaffold_carries_no_secret_resource_id_or_forbidden_key(dataset: dict[str, Any]) -> None:
    forbidden_keys = {key.casefold() for key in REGISTRY["forbidden_keys"]}
    assert not {str(key).casefold() for key, _ in _walk(dataset)} & forbidden_keys
    text = CASES_PATH.read_text(encoding="utf-8")
    for pattern in REGISTRY["forbidden_value_patterns"]:
        assert not re.search(pattern, text), pattern


def test_release_validator_refuses_a_missing_release_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An unlabeled scaffold cannot produce a PROMOTE report, so the gate stays closed."""

    from datetime import UTC, datetime

    code = validator.main(
        ["release-report", "--validate-existing", ".planning/eval/fabric-iq/releases/offline-88.release-01.json"],
        root=tmp_path,
        now=datetime(2026, 9, 24, 12, 0, tzinfo=UTC),
    )
    report = json.loads(capsys.readouterr().out)

    assert code == 2
    assert report["status"] in {"BLOCKED", "HOLD"}
    assert report["reason_code"] == "input_missing"


def test_only_promote_is_executable_in_the_release_report_schema() -> None:
    status = REGISTRY["schemas"]["fabric-iq-release-report.v1"]["status"]
    assert set(status["values"]) == DECISIONS
    assert status["executable"] == ["PROMOTE"]
    body = REGISTRY["schemas"]["fabric-iq-release-report.v1"]["fields"]
    assert body["arms"]["items"] == "enum:A|B|C|D" and body["arms"]["min"] == body["arms"]["max"] == 4
    assert body["provider_calls"] == "zero" and body["display_calls"] == "zero"


def test_label_schemas_require_named_signature_roles_the_scaffold_cannot_supply() -> None:
    for schema_id in ("fabric-iq-tracer-labels.v1", "fabric-iq-release-labels.v1", "fabric-iq-label-adjudication.v1"):
        schema = REGISTRY["schemas"][schema_id]
        assert schema["signature_roles"], schema_id
        assert schema["status"]["executable"], schema_id
        assert "HOLD" in schema["status"]["values"], schema_id


def test_existing_evaluator_keeps_artifacts_honest_and_versioned(tmp_path: Path) -> None:
    """Plan 10 extends this evaluator; its fail-closed behaviour is the floor."""

    bad = tmp_path / "thresholds.json"
    bad.write_text(json.dumps({"thresholds_version": "999"}))
    with pytest.raises(ValueError):
        evaluator.load_thresholds(bad)
    problems = evaluator.validate_artifact({"decision": "MAYBE"}, dataset_version="1", thresholds_version="1")[1]
    assert any("decision" in item for item in problems)


# --------------------------------------------------------------------------- #
# RED (Plan 10/11): four-arm evaluator API
# --------------------------------------------------------------------------- #


@pytest.fixture
def four_arm() -> Any:
    names = (
        "FOUR_ARMS",
        "load_four_arm_cases",
        "paired_bca_interval",
        "build_four_arm_report",
        "write_report_atomically",
    )
    missing = [name for name in names if not hasattr(evaluator, name)]
    if missing:
        pytest.fail(
            f"Phase 03.8 production interface missing: scripts.evaluate_agents.{missing}",
            pytrace=False,
        )
    return evaluator


def _results(cases: list[dict[str, Any]], *, drop: tuple[str, str] | None = None, lift: float = 0.5) -> dict[str, Any]:
    base = {"A": 3.0, "B": 3.0, "C": 3.0 + lift, "D": 3.0 + lift}
    results: dict[str, Any] = {}
    for case in cases:
        arms = {
            arm: {"answer_quality": score, "critical_failures": 0, "generation": "gen-7"}
            for arm, score in base.items()
        }
        if drop and drop[0] == case["case_id"]:
            arms.pop(drop[1])
        results[case["case_id"]] = arms
    return results


def test_four_arms_constant_matches_the_dataset(four_arm: Any, dataset: dict[str, Any]) -> None:
    assert tuple(four_arm.FOUR_ARMS) == ARMS
    loaded = four_arm.load_four_arm_cases(CASES_PATH)
    assert len(loaded) == 20


def test_loader_rejects_a_dataset_that_claims_labels_or_gate_eligibility(four_arm: Any, tmp_path: Path, dataset: dict[str, Any]) -> None:
    claiming = json.loads(json.dumps(dataset))
    claiming["release_gate_eligible"] = True
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(claiming))
    with pytest.raises(ValueError):
        four_arm.load_four_arm_cases(path)
    claiming["release_gate_eligible"] = False
    claiming["cases"][0]["label_status"] = "SIGNED"
    path.write_text(json.dumps(claiming))
    with pytest.raises(ValueError):
        four_arm.load_four_arm_cases(path)


def test_report_is_hold_while_any_case_is_unlabeled_even_with_a_large_lift(four_arm: Any, cases: list[dict[str, Any]]) -> None:
    report = four_arm.build_four_arm_report(cases=cases, results=_results(cases, lift=2.0))

    assert report["decision"] == "HOLD"
    assert report["decision"] != "PROMOTE"
    assert report["label_status"] == "UNLABELED"
    assert report["paired_n"] == 20


def test_missing_arm_for_a_case_fails_closed(four_arm: Any, cases: list[dict[str, Any]]) -> None:
    report = four_arm.build_four_arm_report(cases=cases, results=_results(cases, drop=("fiq-topo-01", "C")))

    assert report["decision"] in {"HOLD", "HOLD_OR_DISABLE_MODE"}
    assert report["paired_n"] < 20 or report["invalid_cases"] == ["fiq-topo-01"]


def test_generation_drift_between_arms_invalidates_the_case(four_arm: Any, cases: list[dict[str, Any]]) -> None:
    results = _results(cases)
    results["fiq-pol-01"]["C"]["generation"] = "gen-8"

    report = four_arm.build_four_arm_report(cases=cases, results=results)

    assert "fiq-pol-01" in report["invalid_cases"]
    assert report["decision"] != "PROMOTE"


def test_unknown_critical_measurement_fails_closed(four_arm: Any, cases: list[dict[str, Any]]) -> None:
    results = _results(cases)
    del results["fiq-topo-02"]["A"]["critical_failures"]

    report = four_arm.build_four_arm_report(cases=cases, results=results)

    assert report["decision"] in {"HOLD", "HOLD_OR_DISABLE_MODE"}


def test_one_critical_failure_holds_all_native_display_regardless_of_lift(four_arm: Any, cases: list[dict[str, Any]]) -> None:
    results = _results(cases, lift=2.0)
    results["fiq-topo-10"]["C"]["critical_failures"] = 1  # a scope leak

    report = four_arm.build_four_arm_report(cases=cases, results=results)

    assert report["decision"] == "HOLD"
    assert report["critical_gates"]["scope_and_credential_safety"]["passed"] is False


def test_report_covers_every_arm_with_paired_statistics_not_only_the_winner(four_arm: Any, cases: list[dict[str, Any]]) -> None:
    report = four_arm.build_four_arm_report(cases=cases, results=_results(cases))

    assert set(report["arms"]) == set(ARMS)
    contrast = report["contrasts"]["C_vs_B"]
    for key in ("paired_n", "mean_difference", "median_difference", "ci_95", "standardized_effect"):
        assert key in contrast
    assert report["bootstrap"]["resamples"] == 10_000 and report["bootstrap"]["method"] == "BCa"


def test_confidence_interval_crossing_zero_is_not_a_demonstrated_lift(four_arm: Any) -> None:
    lower, upper = four_arm.paired_bca_interval([0.5, -0.5, 0.25, -0.25, 0.0, 0.1, -0.1, 0.2], seed=1234)

    assert lower < 0 < upper


def test_paired_bca_interval_is_deterministic_for_a_fixed_seed_and_detects_real_lift(four_arm: Any) -> None:
    differences = [0.5, 0.75, 0.25, 0.5, 0.6, 0.4, 0.55, 0.45, 0.5, 0.65]
    first = four_arm.paired_bca_interval(differences, seed=7)
    second = four_arm.paired_bca_interval(differences, seed=7)

    assert first == second
    assert first[0] > 0


def test_report_retains_no_question_payload_token_or_raw_resource_id(four_arm: Any, cases: list[dict[str, Any]]) -> None:
    report = four_arm.build_four_arm_report(cases=cases, results=_results(cases))
    text = json.dumps(report, default=str)

    for pattern in REGISTRY["forbidden_value_patterns"]:
        assert not re.search(pattern, text), pattern
    forbidden_keys = {key.casefold() for key in REGISTRY["forbidden_keys"]}
    assert not {str(key).casefold() for key, _ in _walk(report)} & forbidden_keys


def test_report_write_is_atomic_and_create_if_absent(four_arm: Any, cases: list[dict[str, Any]], tmp_path: Path) -> None:
    """Plan 10 exercises the evaluator only with pytest temporary paths (VALIDATION rule 8)."""

    report = four_arm.build_four_arm_report(cases=cases, results=_results(cases))
    target = tmp_path / "report.json"

    four_arm.write_report_atomically(report, target)
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        four_arm.write_report_atomically(report, target)

    assert target.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))
    assert "offline-88.release" not in str(target), "only Plan 11 creates the release artifact"
