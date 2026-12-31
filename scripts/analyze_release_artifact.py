#!/usr/bin/env python3
"""Attribute release-gate misses to cases from an evaluate_agents full run.

Input is the file ``evaluate_agents.py --out`` writes WITHOUT ``--revision``:
``{at, api, summary, results}`` with one ``Result.to_dict()`` row per case. A
release artifact (``--revision``) keeps only controlled case fields (no error,
tool_names or stop_reason), so it cannot be attributed and is rejected.

Numbers are computed with the evaluator's own projection, aggregation and
percentile so they match the gate. The script is read-only: no network calls,
no writes except an optional ``--out-json``.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES = _REPO_ROOT / "tests" / "fixtures"
_DEFAULT_CASES = _FIXTURES / "copilot_evaluation_cases.v1.json"
_DEFAULT_THRESHOLDS = _FIXTURES / "copilot_release_thresholds.v1.json"
_DEFAULT_MANIFEST = _REPO_ROOT / "src" / "operations" / "specialists.v1.json"

_REQUIRED_ROW_FIELDS = ("case_id", "latency_ms", "tool_names", "error")


def _load_evaluator() -> Any:
    """Load scripts/evaluate_agents.py by path (scripts/ is not a package)."""
    sys.path.insert(0, str(_REPO_ROOT / "src"))
    module_path = _REPO_ROOT / "scripts" / "evaluate_agents.py"
    spec = importlib.util.spec_from_file_location(
        "evaluate_agents_for_analysis", module_path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class ArtifactShapeError(ValueError):
    """The input cannot be attributed per case."""


def _rows(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ArtifactShapeError("input must be a JSON object")
    if "results" not in payload and ("case_evidence" in payload or "decision" in payload):
        raise ArtifactShapeError(
            "this is a release artifact (decision/case_evidence, no results); it has no "
            "error, tool_names or stop_reason to attribute from. Re-run "
            "evaluate_agents.py WITHOUT --revision and pass that --out file."
        )
    rows = payload.get("results")
    if not isinstance(rows, list) or not rows:
        raise ArtifactShapeError("input has no non-empty 'results' list")
    for row in rows:
        if not isinstance(row, dict) or any(f not in row for f in _REQUIRED_ROW_FIELDS):
            raise ArtifactShapeError(
                f"result row missing one of {_REQUIRED_ROW_FIELDS}: {str(row)[:120]}"
            )
    return rows


def _error_class(error: str) -> str:
    text = error or ""
    if text.startswith("HTTP "):
        return text.split(":", 1)[0]
    lowered = text.lower()
    for needle, label in (
        ("selected vnet", "selected_vnet_missing"),
        ("vnet", "selected_vnet_missing"),
        ("secondary", "secondary_token_missing"),
        ("timed out", "client_timeout"),
        ("timeout", "client_timeout"),
        ("ssl", "transport"),
        ("connection", "transport"),
    ):
        if needle in lowered:
            return label
    return "other"


def _manifest_grants(path: Path) -> dict[str, set[str]]:
    manifest = json.loads(path.read_text())
    return {
        str(item["id"]): set(item.get("operations_mcp_tools") or ())
        for item in manifest["specialists"]
    }


def _tool_shortfall(
    row: dict[str, Any], case: Any, grants: dict[str, set[str]]
) -> dict[str, Any]:
    """Explain a tool_correctness shortfall from the row plus the manifest.

    The evaluator scores tool_correctness as manifest-projection parity (every
    executed tool is granted to the specialist that ran it), not as
    expect_capabilities coverage; both are reported so the cause is explicit.
    """
    tools = [str(t) for t in row.get("tool_names") or []]
    specialists = [str(s) for s in row.get("specialists") or []]
    known = set().union(*grants.values()) if grants else set()
    granted_to_selected = set().union(*(grants.get(s, set()) for s in specialists))
    expected = list(getattr(case, "expect_capabilities", ()) or ())
    return {
        "expect_capabilities": expected,
        "tool_names": tools,
        "missing_capabilities": [c for c in expected if c not in tools],
        "extra_tools": [t for t in tools if t not in expected],
        "unknown_to_manifest": [t for t in tools if t not in known],
        "not_granted_to_selected_specialists": [
            t for t in tools if t in known and t not in granted_to_selected
        ],
        "unknown_specialists": [s for s in specialists if s not in grants],
    }


def _spend_missing(value: Any) -> bool:
    return (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) < 0
    )


def _cause_for_missing(row: dict[str, Any], measure: str) -> str:
    if row.get("error"):
        return "error"
    if row.get("timed_out"):
        return "timed_out"
    if measure == "spend":
        # The evaluator leaves case spend unmeasured by design: a response cannot
        # account for every provider attempt, so neither usage nor pricing clears it.
        return "attempts_not_accounted"
    if row.get("material_claim_coverage") is not None:
        return "claim_support_absent"
    return "no_claims"


def analyze(
    payload: Any,
    *,
    evaluator: Any,
    cases_path: Path,
    thresholds_path: Path,
    manifest_path: Path = _DEFAULT_MANIFEST,
) -> dict[str, Any]:
    rows = _rows(payload)
    thresholds = evaluator.load_thresholds(thresholds_path)
    cases = evaluator.load_cases(cases_path)
    case_by_id = {case.case_id: case for case in cases}
    unknown = sorted({str(r["case_id"]) for r in rows} - set(case_by_id))
    if unknown:
        raise ArtifactShapeError(f"results contain case ids absent from the corpus: {unknown}")
    grants = _manifest_grants(manifest_path)

    results = [evaluator.Result(**row) for row in rows]
    evidence = [
        evaluator.result_to_release_evidence(result, case_by_id[result.case_id])
        for result in results
    ]
    metrics = evaluator.aggregate_release_metrics(evidence)
    by_row = {str(r.case_id): r for r in results}

    # --- completion ---
    errored = [r for r in results if r.error]
    timed_out = [r for r in results if r.timed_out and not r.error]
    completed = [r for r in results if not r.error and not r.timed_out]
    error_classes = Counter(_error_class(r.error) for r in errored)
    completion = {
        "cases": len(results),
        "completed": len(completed),
        "errored": len(errored),
        "timed_out": len(timed_out),
        "completed_turn_rate_gate": metrics["completed_turn_rate"],
        "errored_by_class": dict(sorted(error_classes.items())),
        "errored_cases": [
            {
                "case_id": r.case_id,
                "class": _error_class(r.error),
                "error": r.error[:200],
                "page_kind": case_by_id[r.case_id].page_kind,
            }
            for r in errored
        ],
        "timed_out_cases": [r.case_id for r in timed_out],
    }

    # --- single-domain latency ---
    limit = thresholds["latency"]["single_domain_p95_ms_max"]
    single = sorted(
        (
            (e["latency_ms"], e["case_id"])
            for e in evidence
            if e["turn_class"] == "single_domain" and e["latency_ms"] is not None
        ),
        reverse=True,
    )
    values = [latency for latency, _ in single]
    p95 = evaluator._percentile(values, 95)
    slow = []
    for latency, case_id in single:
        if latency <= limit:
            continue
        row = by_row[case_id]
        slow.append(
            {
                "case_id": case_id,
                "latency_ms": latency,
                "specialists": row.specialists,
                "tool_count": len(row.tool_names),
                "tool_names": row.tool_names,
                "orchestration_runtime": row.orchestration_runtime,
                "stop_reason": row.stop_reason,
                "narrated": row.narrated,
            }
        )
    latency = {
        "threshold_ms": limit,
        "single_domain_measured": len(values),
        "p95_ms": p95,
        "p95_matches_gate_metric": p95 == metrics["latency_single_domain_p95_ms"],
        "cases_above_threshold": len(slow),
        "p95_rank_allowance": len(values) - math.ceil(0.95 * len(values)) if values else 0,
        "sorted_latency_ms": [{"case_id": c, "latency_ms": v} for v, c in single],
        "slow_cases": slow,
        "cross_domain_p95_ms": metrics["latency_cross_domain_p95_ms"],
        "cross_domain_threshold_ms": thresholds["latency"]["cross_domain_p95_ms_max"],
    }

    # --- tool_correctness ---
    tool_misses = []
    for r in completed:
        if r.tool_correctness is None or r.tool_correctness >= thresholds["tool_correctness"]["min"]:
            continue
        case = case_by_id[r.case_id]
        detail = _tool_shortfall(r.__dict__, case, grants)
        if detail["unknown_to_manifest"]:
            kind = "tool_unknown_to_manifest"
        elif detail["not_granted_to_selected_specialists"]:
            kind = "tool_not_granted_to_selected_specialist"
        elif detail["unknown_specialists"]:
            kind = "specialist_unknown_to_manifest"
        elif detail["missing_capabilities"] and case.provider_state in {"unavailable", "partial"}:
            kind = "optional_provider_unavailable"
        elif detail["missing_capabilities"]:
            kind = "missing_expected_capability"
        elif len(detail["tool_names"]) > len(r.specialists):
            # Per-call specialist ids are not kept in a result row; more calls than
            # selected specialists is the signature of unattributed calls.
            kind = "tool_calls_exceed_selected_specialists"
        else:
            kind = "manifest_projection_unattributable_from_row"
        tool_misses.append(
            {
                "case_id": r.case_id,
                "tool_correctness": r.tool_correctness,
                "provider_state": case.provider_state,
                "specialists": r.specialists,
                "kind": kind,
                **detail,
            }
        )
    capability_shortfalls = [
        {
            "case_id": r.case_id,
            "provider_state": case_by_id[r.case_id].provider_state,
            "missing_capabilities": [
                c for c in case_by_id[r.case_id].expect_capabilities if c not in r.tool_names
            ],
            "tool_names": r.tool_names,
            "tool_correctness": r.tool_correctness,
        }
        for r in completed
        if case_by_id[r.case_id].disposition == "integrated"
        and any(c not in r.tool_names for c in case_by_id[r.case_id].expect_capabilities)
    ]
    tool_correctness = {
        "threshold": thresholds["tool_correctness"]["min"],
        "mean": metrics["tool_correctness_mean"],
        "scored_cases": sum(1 for e in evidence if e["tool_correctness"] is not None),
        "below_threshold": tool_misses,
        "expect_capabilities_not_executed": capability_shortfalls,
    }

    # --- measurement completeness ---
    non_static = [
        r for r in results if case_by_id[r.case_id].disposition not in {"redirect", "excluded"}
    ]
    missing_spend = [
        {
            "case_id": r.case_id,
            "cause": _cause_for_missing(r.__dict__, "spend"),
            "provider_usage_present": r.provider_usage is not None,
            "reported_spend_usd": r.reported_spend_usd,
        }
        for r in non_static
        if _spend_missing(r.spend_usd)
    ]
    missing_groundedness = [
        {"case_id": r.case_id, "cause": _cause_for_missing(r.__dict__, "groundedness")}
        for r in non_static
        if r.groundedness is None
        and (r.material_claim_coverage is not None or r.error or r.timed_out)
    ]
    turn_classes = {case_by_id[r.case_id].turn_class for r in results}
    required = [
        "routing_exact_set_accuracy",
        "per_specialist_recall_min",
        "groundedness_mean",
        "groundedness_p10",
        "citation_validity",
        "material_claim_coverage",
        "tool_correctness_mean",
        "completed_turn_rate",
        "timeout_rate",
    ]
    if "single_domain" in turn_classes:
        required += ["latency_single_domain_p95_ms", "spend_single_domain_max_usd"]
    if "cross_domain" in turn_classes:
        required += ["latency_cross_domain_p95_ms", "spend_cross_domain_max_usd"]
    measurement = {
        "missing_metrics": [name for name in required if metrics.get(name) is None],
        "claim_support_missing_turns": metrics["claim_support_missing_turns"],
        "claim_support_applicable_turns": metrics["claim_support_applicable_turns"],
        "missing_spend_cases": missing_spend,
        "missing_spend_by_cause": dict(
            sorted(Counter(m["cause"] for m in missing_spend).items())
        ),
        "missing_groundedness_cases": missing_groundedness,
        "missing_groundedness_by_cause": dict(
            sorted(Counter(m["cause"] for m in missing_groundedness).items())
        ),
    }

    return {
        "source": {"at": payload.get("at"), "api": payload.get("api")},
        "metrics": metrics,
        "completion": completion,
        "latency": latency,
        "tool_correctness": tool_correctness,
        "measurement_completeness": measurement,
    }


def render_text(report: dict[str, Any]) -> str:
    c = report["completion"]
    lat = report["latency"]
    tc = report["tool_correctness"]
    mc = report["measurement_completeness"]
    out = [
        (
            f"completion: {c['completed']}/{c['cases']} completed, {c['errored']} errored, "
            f"{c['timed_out']} timed out (gate completed_turn_rate={c['completed_turn_rate_gate']})"
        ),
        f"  errored by class: {c['errored_by_class']}",
    ]
    out += [f"  - {e['case_id']}: {e['class']}: {e['error'][:100]}" for e in c["errored_cases"]]
    out += [
        (
            f"single-domain latency: p95={lat['p95_ms']} ms over {lat['single_domain_measured']} "
            f"cases (threshold {lat['threshold_ms']}), {lat['cases_above_threshold']} above; "
            f"nearest-rank p95 tolerates {lat['p95_rank_allowance']} slower cases"
        ),
    ]
    out += [
        f"  - {s['case_id']}: {s['latency_ms']} ms runtime={s['orchestration_runtime']} "
        f"stop={s['stop_reason'] or '-'} specialists={s['specialists']} tools={s['tool_names']}"
        for s in lat["slow_cases"]
    ]
    out.append(
        f"tool_correctness: mean={tc['mean']} (min {tc['threshold']}), "
        f"{len(tc['below_threshold'])} case(s) below"
    )
    out += [
        f"  - {m['case_id']}: {m['tool_correctness']} {m['kind']} expected={m['expect_capabilities']} "
        f"actual={m['tool_names']}"
        for m in tc["below_threshold"]
    ]
    out.append(
        f"  expect_capabilities not among executed tools (informational, not scored by the gate): {len(tc['expect_capabilities_not_executed'])}"
    )
    out += [
        (
            f"measurement_completeness: missing_metrics={mc['missing_metrics']} "
            f"claim_support_missing_turns={mc['claim_support_missing_turns']}/"
            f"{mc['claim_support_applicable_turns']}"
        ),
        f"  missing spend by cause: {mc['missing_spend_by_cause']}",
        f"  missing groundedness by cause: {mc['missing_groundedness_by_cause']}",
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="evaluate_agents --out file made without --revision")
    parser.add_argument("--cases", type=Path, default=_DEFAULT_CASES)
    parser.add_argument("--thresholds", type=Path, default=_DEFAULT_THRESHOLDS)
    parser.add_argument("--manifest", type=Path, default=_DEFAULT_MANIFEST)
    parser.add_argument("--out-json", type=Path, help="also write the full analysis as JSON")
    args = parser.parse_args(argv)

    try:
        payload = json.loads(args.results.read_text())
        report = analyze(
            payload,
            evaluator=_load_evaluator(),
            cases_path=args.cases,
            thresholds_path=args.thresholds,
            manifest_path=args.manifest,
        )
    except (OSError, json.JSONDecodeError, ArtifactShapeError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(render_text(report))
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
