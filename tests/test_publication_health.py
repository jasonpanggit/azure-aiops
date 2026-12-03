from __future__ import annotations

import json
from datetime import UTC, datetime
from itertools import permutations

import pytest

from fabric.publication_health import check_publication_health, main
from tests.test_semantic_definition_validator import complete_definition

NOW = datetime(2026, 10, 18, 14, tzinfo=UTC)


def snapshot():
    return {
        "definition": complete_definition(),
        "expected_tables": ["gold_patch_risk"],
        "source_status": [
            {
                "table_name": "gold_patch_risk",
                "status": "succeeded",
                "availability": "available",
                "quality": "complete",
                "observed_at": "2026-10-18T13:55:00Z",
                "row_count": 10,
                "requested_scope": {"subscription": ["test"]},
            }
        ],
    }


def check(payload):
    return check_publication_health(**payload, clock=lambda: NOW)


def test_healthy_snapshot_is_explicitly_not_live_or_scope_certification():
    report = check(snapshot())
    assert report["overall_status"] == "healthy"
    assert report["scope_coverage"] == "not-verified"
    assert report["native_publication"] == "not-checked"
    assert report["live_binding_and_queryability"] == "not-checked"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"status": "failed"}, "failed"),
        ({"availability": "unavailable"}, "unavailable"),
        ({"availability": "failed"}, "failed"),
        ({"quality": "degraded"}, "degraded"),
        ({"quality": "unknown"}, "unknown"),
        ({"status": "running"}, "unknown"),
        ({"observed_at": "bad"}, "unknown"),
        ({"observed_at": "2026-10-19T00:00:00Z"}, "unknown"),
        ({"observed_at": "2026-10-18T00:00:00Z"}, "stale"),
        ({"row_count": -1}, "unknown"),
    ],
)
def test_unhealthy_evidence_never_yields_healthy(changes, expected):
    payload = snapshot()
    payload["source_status"][0].update(changes)
    assert check(payload)["overall_status"] == expected


def test_row_count_only_is_unknown_not_success():
    payload = snapshot()
    payload["source_status"] = []
    payload["row_counts"] = {"gold_patch_risk": 100}
    assert check(payload)["overall_status"] == "unknown"


def test_fresh_successful_empty_is_healthy_empty():
    payload = snapshot()
    payload["source_status"][0]["row_count"] = 0
    assert check(payload)["tables"][0]["availability"] == "healthy-empty"


def test_missing_row_count_is_not_an_observed_zero():
    payload = snapshot()
    payload["source_status"][0].pop("row_count")
    report = check(payload)
    assert report["overall_status"] == "unknown"
    assert report["tables"][0]["row_count"] is None


def test_degraded_quality_is_preserved():
    payload = snapshot()
    payload["source_status"][0]["quality"] = "degraded"
    assert check(payload)["tables"][0]["quality"] == "degraded"


def test_ingestion_does_not_make_old_observations_fresh():
    payload = snapshot()
    payload["source_status"][0].update(
        ingested_at="2026-10-18T13:59:00Z", observed_at="2026-10-18T00:00:00Z"
    )
    assert check(payload)["overall_status"] == "stale"


def test_conflicting_status_at_same_time_is_unknown():
    payload = snapshot()
    payload["source_status"].append({**payload["source_status"][0], "row_count": 99})
    assert check(payload)["overall_status"] == "unknown"


def test_latest_conflict_preserves_failure_independent_of_row_order():
    payload = snapshot()
    succeeded = payload["source_status"][0]
    failed = {**succeeded, "status": "failed"}
    for rows in permutations([succeeded, failed]):
        payload["source_status"] = list(rows)
        report = check(payload)
        assert report["overall_status"] == "failed"
        assert report["tables"][0]["reason_codes"] == ["conflicting_latest_status"]


def test_newer_status_supersedes_historical_conflicts_in_every_order():
    payload = snapshot()
    older = payload["source_status"][0]
    conflict = {**older, "status": "failed", "row_count": 99}
    newer = {**older, "observed_at": "2026-10-18T13:59:00Z", "row_count": 12}
    for rows in permutations([older, conflict, newer]):
        payload["source_status"] = list(rows)
        report = check(payload)
        assert report["overall_status"] == "healthy"
        assert report["tables"][0]["row_count"] == 12
        assert report["tables"][0]["reason_codes"] == []


def test_conflicting_latest_counts_are_unknown_not_input_order_selected():
    payload = snapshot()
    original = payload["source_status"][0]
    for rows in permutations([original, {**original, "row_count": 99}]):
        payload["source_status"] = list(rows)
        report = check(payload)
        assert report["overall_status"] == "unknown"
        assert report["tables"][0]["row_count"] is None
        assert report["tables"][0]["observed_scope_count"] == 1


def test_equal_latest_counts_are_not_double_counted_despite_status_conflict():
    payload = snapshot()
    original = payload["source_status"][0]
    payload["source_status"].append({**original, "quality": "degraded"})
    report = check(payload)
    assert report["overall_status"] == "degraded"
    assert report["tables"][0]["row_count"] == 10


def test_missing_count_in_latest_tie_prevents_partial_total():
    payload = snapshot()
    missing = dict(payload["source_status"][0])
    missing.pop("row_count")
    payload["source_status"].append(missing)
    report = check(payload)
    assert report["overall_status"] == "unknown"
    assert report["tables"][0]["row_count"] is None
    assert report["tables"][0]["reason_codes"] == [
        "conflicting_latest_status",
        "row_count_unknown",
    ]


def test_explicit_observed_total_does_not_clear_latest_status_conflict():
    payload = snapshot()
    payload["source_status"].append({**payload["source_status"][0], "row_count": 99})
    payload["row_counts"] = {"gold_patch_risk": 25}
    report = check(payload)
    assert report["overall_status"] == "unknown"
    assert report["tables"][0]["row_count"] == 25
    assert report["tables"][0]["reason_codes"] == ["conflicting_latest_status"]


def test_duplicate_latest_rows_count_once_per_scope():
    payload = snapshot()
    original = payload["source_status"][0]
    payload["source_status"] = [
        original,
        dict(original),
        {
            **original,
            "requested_scope": {"subscription": ["second"]},
            "row_count": 7,
        },
    ]
    report = check(payload)
    assert report["overall_status"] == "healthy"
    assert report["tables"][0]["row_count"] == 17
    assert report["tables"][0]["observed_scope_count"] == 2


def test_duplicate_scope_values_and_order_do_not_create_conflicts_or_extra_counts():
    payload = snapshot()
    payload["source_status"][0]["requested_scope"] = {
        "subscription": ["second", "first", "first"]
    }
    payload["source_status"].append(
        {
            **payload["source_status"][0],
            "requested_scope": {"subscription": ["first", "second"]},
        }
    )
    report = check(payload)
    assert report["overall_status"] == "healthy"
    assert report["tables"][0]["row_count"] == 10
    assert report["tables"][0]["observed_scope_count"] == 1


def test_failed_scope_dominates_other_stale_scope():
    payload = snapshot()
    payload["source_status"][0]["status"] = "failed"
    payload["source_status"].append(
        {
            **payload["source_status"][0],
            "status": "succeeded",
            "requested_scope": {"subscription": ["other"]},
            "observed_at": "2026-10-18T00:00:00Z",
        }
    )
    assert check(payload)["overall_status"] == "failed"


def test_each_scope_must_be_fresh():
    payload = snapshot()
    payload["source_status"].append(
        {
            **payload["source_status"][0],
            "requested_scope": {"subscription": ["other"]},
            "observed_at": "2026-10-18T00:00:00Z",
        }
    )
    assert check(payload)["overall_status"] == "stale"


def test_latest_scope_attempt_failure_is_not_hidden_by_old_success():
    payload = snapshot()
    payload["source_status"].append(
        {
            **payload["source_status"][0],
            "status": "failed",
            "observed_at": "2026-10-18T13:59:00Z",
        }
    )
    assert check(payload)["overall_status"] == "failed"


def test_invalid_semantic_definition_dominates_healthy_data():
    payload = snapshot()
    payload["definition"] = {"parts": []}
    assert check(payload)["overall_status"] == "deployment-blocked"


def test_expected_table_mismatch_blocks():
    payload = snapshot()
    payload["expected_tables"] = ["different"]
    assert check(payload)["overall_status"] == "deployment-blocked"


def generation_snapshot(annotations):
    from tests.test_semantic_definition_validator import model_of, set_model

    payload = snapshot()
    model = model_of(payload["definition"])
    model["annotations"] = annotations
    set_model(payload["definition"], model)
    payload["expected_ontology_generation"] = "v1:generation-one"
    return payload


def test_matching_ontology_generation_is_snapshot_only():
    payload = generation_snapshot(
        [{"name": "aiops.ontologyGeneration", "value": "v1:generation-one"}]
    )
    report = check(payload)
    assert report["overall_status"] == "healthy"
    assert report["ontology_generation_binding"] == "matched-snapshot"
    assert report["native_publication"] == "not-checked"
    assert report["scope_coverage"] == "not-verified"


@pytest.mark.parametrize(
    ("annotations", "reason"),
    [
        ([], "ontology_generation_missing"),
        ({}, "ontology_generation_missing"),
        ([{"name": "unrelated", "value": "v1:generation-one"}], "ontology_generation_missing"),
        ([{"name": "aiops.ontologyGeneration"}], "ontology_generation_mismatch"),
        (
            [{"name": "aiops.ontologyGeneration", "value": "v2:generation-one"}],
            "ontology_generation_mismatch",
        ),
        (
            [{"name": "aiops.ontologyGeneration", "value": "v1:generation-two"}],
            "ontology_generation_mismatch",
        ),
        (
            [{"name": "aiops.ontologyGeneration", "value": "v1:generation-one"}] * 2,
            "ontology_generation_ambiguous",
        ),
    ],
)
def test_invalid_ontology_binding_blocks_healthy_snapshots(annotations, reason):
    report = check(generation_snapshot(annotations))
    assert report["overall_status"] == "deployment-blocked"
    assert report["ontology_generation_binding"] == "blocked"
    assert report["reason_codes"] == [reason]
    assert "generation-one" not in json.dumps(report)


@pytest.mark.parametrize("value", ["", "v1", ":generation", "v1:", "v1:a:b", 1, [], " v1:a"])
def test_invalid_expected_generation_rejected(value):
    payload = snapshot()
    payload["expected_ontology_generation"] = value
    with pytest.raises(ValueError, match="invalid_expected_ontology_generation"):
        check(payload)


def test_generation_check_is_opt_in():
    assert check(snapshot())["ontology_generation_binding"] == "not-checked"


def test_cli_checks_saved_ontology_generation(tmp_path, capsys):
    payload = generation_snapshot(
        [{"name": "aiops.ontologyGeneration", "value": "v1:other"}]
    )
    path = tmp_path / "generation.json"
    path.write_text(json.dumps(payload))
    assert main(["--input", str(path), "--as-of", NOW.isoformat()]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["reason_codes"] == ["ontology_generation_mismatch"]


@pytest.mark.parametrize("tables", [[], ["a", "A"], "a", [""]])
def test_invalid_expected_tables_rejected(tables):
    payload = snapshot()
    payload["expected_tables"] = tables
    with pytest.raises(ValueError):
        check(payload)


def test_cli_is_offline_read_only_and_returns_status(tmp_path, capsys, monkeypatch):
    import socket

    def no_network(*args, **kwargs):
        raise AssertionError("network forbidden")

    monkeypatch.setattr(socket, "create_connection", no_network)
    path = tmp_path / "snapshot.json"
    original = json.dumps(snapshot()).encode()
    path.write_bytes(original)
    assert main(["--input", str(path), "--as-of", NOW.isoformat()]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["evidence_mode"] == "offline-snapshot"
    assert path.read_bytes() == original
    payload = snapshot()
    payload["source_status"] = []
    path.write_text(json.dumps(payload))
    assert main(["--input", str(path), "--as-of", NOW.isoformat()]) == 1


def test_cli_conflicting_latest_counts_returns_findings_with_null_count(tmp_path, capsys):
    payload = snapshot()
    payload["source_status"].append({**payload["source_status"][0], "row_count": 99})
    path = tmp_path / "conflict.json"
    path.write_text(json.dumps(payload))
    assert main(["--input", str(path), "--as-of", NOW.isoformat()]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["tables"][0]["row_count"] is None
    assert report["tables"][0]["reason_codes"] == ["conflicting_latest_status"]


@pytest.mark.parametrize("raw", ['{"secret":"DO_NOT_PRINT"}', "[]", "x", "[" * 2000])
def test_invalid_cli_input_is_sanitized(tmp_path, capsys, raw):
    path = tmp_path / "bad.json"
    path.write_text(raw)
    assert main(["--input", str(path)]) == 2
    assert "DO_NOT_PRINT" not in capsys.readouterr().out


def test_large_input_is_rejected(tmp_path, capsys):
    path = tmp_path / "large.json"
    path.write_bytes(b" " * (5 * 1024 * 1024 + 1))
    assert main(["--input", str(path)]) == 2


def test_status_row_limit_is_enforced():
    payload = snapshot()
    payload["source_status"] *= 10_001
    with pytest.raises(ValueError, match="invalid_source_status"):
        check(payload)


def test_invalid_as_of_is_rejected(tmp_path, capsys):
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot()))
    assert main(["--input", str(path), "--as-of", "2026-10-18T14:00:00"]) == 2
