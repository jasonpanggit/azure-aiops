from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CASES = _REPO_ROOT / "tests" / "fixtures" / "copilot_evaluation_cases.v1.json"
_THRESHOLDS = _REPO_ROOT / "tests" / "fixtures" / "copilot_release_thresholds.v1.json"


def _load(name: str, relative: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, _REPO_ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


evaluator = _load("evaluate_agents_for_analyzer_test", "scripts/evaluate_agents.py")
analyzer = _load("analyze_release_artifact_under_test", "scripts/analyze_release_artifact.py")


def _single_domain_ids(count: int) -> list[str]:
    cases = [
        c
        for c in evaluator.load_cases(_CASES)
        if c.turn_class == "single_domain"
        and c.disposition == "integrated"
        and c.provider_state == "normal"
        and c.expect_capabilities
    ]
    return [c.case_id for c in cases[:count]]


def _row(case_id: str, **overrides: Any) -> dict[str, Any]:
    case = next(c for c in evaluator.load_cases(_CASES) if c.case_id == case_id)
    values: dict[str, Any] = {
        "case_id": case_id,
        "ok": True,
        "specialists": list(case.expect_specialists),
        "expected_specialists": list(case.expect_specialists),
        "orchestration_runtime": "deterministic",
        "tool_correctness": 1.0,
        "latency_ms": 1000.0,
        "tool_names": list(case.expect_capabilities),
        "groundedness": 1.0,
        "material_claim_coverage": 1.0,
        "spend_usd": 0.0,
    }
    values.update(overrides)
    return evaluator.Result(**values).to_dict()


def _analyze(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return analyzer.analyze(
        {"at": "t", "api": "https://x", "summary": {}, "results": rows},
        evaluator=evaluator,
        cases_path=_CASES,
        thresholds_path=_THRESHOLDS,
    )


def test_p95_matches_gate_and_errored_cases_are_excluded_from_latency() -> None:
    ids = _single_domain_ids(21)
    rows = [_row(cid, latency_ms=1000.0 + index * 100) for index, cid in enumerate(ids[:20])]
    rows[19]["latency_ms"] = 12200.0
    rows.append(_row(ids[20], latency_ms=99999.0, error="HTTP 500: boom"))

    report = _analyze(rows)

    latency = report["latency"]
    assert latency["single_domain_measured"] == 20
    assert latency["p95_ms"] == report["metrics"]["latency_single_domain_p95_ms"] == 2800.0
    assert latency["p95_matches_gate_metric"] is True
    assert [s["case_id"] for s in latency["slow_cases"]] == [ids[19]]
    assert report["completion"]["errored_by_class"] == {"HTTP 500": 1}
    assert report["completion"]["completed"] == 20


def test_tool_correctness_miss_names_the_missing_capability() -> None:
    ids = _single_domain_ids(2)
    rows = [
        _row(ids[0]),
        _row(ids[1], tool_names=["application_context"], tool_correctness=0.0),
    ]

    report = _analyze(rows)

    misses = report["tool_correctness"]["below_threshold"]
    assert [m["case_id"] for m in misses] == [ids[1]]
    assert misses[0]["kind"] == "missing_expected_capability"
    assert "arm_execute_query" in misses[0]["missing_capabilities"]


def test_manifest_projection_miss_with_more_calls_than_specialists_is_named() -> None:
    row = _row(
        "dedicated.copilot",
        specialists=["vulnerability"],
        tool_names=["business_service_context", "application_context", "risk_context"],
        tool_correctness=0.0,
    )

    miss = _analyze([row])["tool_correctness"]["below_threshold"][0]

    assert miss["kind"] == "tool_calls_exceed_selected_specialists"
    assert miss["unknown_to_manifest"] == []


def test_unmeasured_spend_and_groundedness_are_listed_per_case_with_cause() -> None:
    ids = _single_domain_ids(3)
    rows = [
        _row(ids[0], spend_usd=None, provider_usage=None),
        _row(
            ids[1], groundedness=None, material_claim_coverage=1.0, spend_usd=None,
            provider_usage={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5},
            reported_spend_usd=0.02,
        ),
        _row(
            ids[2],
            error="HTTP 503: x",
            spend_usd=None,
            groundedness=None,
            material_claim_coverage=None,
        ),
    ]

    report = _analyze(rows)

    measurement = report["measurement_completeness"]
    assert {
        m["case_id"]: (m["cause"], m["provider_usage_present"], m["reported_spend_usd"])
        for m in measurement["missing_spend_cases"]
    } == {
        ids[0]: ("attempts_not_accounted", False, None),
        ids[1]: ("attempts_not_accounted", True, 0.02),
        ids[2]: ("error", False, None),
    }
    assert {m["case_id"]: m["cause"] for m in measurement["missing_groundedness_cases"]} == {
        ids[1]: "claim_support_absent",
        ids[2]: "error",
    }
    assert measurement["claim_support_missing_turns"] == 1


def test_release_artifact_input_is_rejected_with_exit_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    artifact = tmp_path / "release.json"
    artifact.write_text(
        json.dumps({"decision": "HOLD", "metrics": {}, "gates": {}, "case_evidence": [{}]})
    )

    assert analyzer.main([str(artifact)]) == 2
    assert "release artifact" in capsys.readouterr().err


def test_cli_writes_json_analysis_for_a_full_results_file(tmp_path: Path) -> None:
    ids = _single_domain_ids(2)
    source = tmp_path / "run.json"
    source.write_text(
        json.dumps({"at": "t", "api": "a", "summary": {}, "results": [_row(i) for i in ids]})
    )
    out = tmp_path / "analysis.json"

    assert analyzer.main([str(source), "--out-json", str(out)]) == 0
    assert json.loads(out.read_text())["completion"]["completed"] == 2
