from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

from intelligence.vulnerability.observations import current_key_for

NOW = datetime(2026, 12, 17, tzinfo=UTC)
TENANT = "tenant-1"


def _load() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "measure_exposure_closure.py"
    spec = importlib.util.spec_from_file_location("measure_exposure_closure", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load()


def _target(n: int, subscription: str = "sub-1") -> str:
    return (
        f"/subscriptions/{subscription}/resourcegroups/rg/providers/"
        f"microsoft.compute/virtualmachines/vm-{n}"
    )


def _row(n: int, event: str, ingested: str, *, family: str = "defender_subassessment"):
    target = _target(n)
    return {
        "observation_id": f"obs-{n}-{event}-{ingested}",
        "current_key": current_key_for(
            tenant_id=TENANT,
            target_id=target,
            target_kind="server",
            weakness_kind="cve",
            weakness_id=f"CVE-2026-{n:04d}",
        ),
        "event": event,
        "event_time": ingested,
        "operation_succeeded": True if event == "resolved" else None,
        "source_sequence": "",
        "source_generation": "g",
        "ingested_at": ingested,
        "source_family": family,
        "connection_id": "conn",
        "tenant_id": TENANT,
        "target_id": target,
        "target_kind": "server",
        "weakness_id": f"CVE-2026-{n:04d}",
        "weakness_kind": "cve",
    }


def _history():
    return [
        _row(1, "missing", "2026-12-16T12:00:00Z"),  # open, under a day
        _row(2, "missing", "2026-12-12T00:00:00Z"),  # open, 1 to 7 days, before cutoff
        _row(3, "missing", "2026-12-01T00:00:00Z"),  # open, over 7 days, before cutoff
        _row(4, "missing", "2026-12-10T00:00:00Z"),
        _row(4, "resolved", "2026-12-16T00:00:00Z"),  # resolved
    ]


def _report():
    fold = script.ClosureFold()
    fold.add_batches([_history()[:2], _history()[2:]])
    return fold.report(now=NOW, cutoff=datetime(2026, 12, 15, tzinfo=UTC))


def test_counts_states_families_and_age_buckets() -> None:
    report, open_defender = _report()
    assert report["current_keys"] == 4
    assert report["observation_rows"] == 5
    assert report["open_keys"] == 3
    assert report["resolved_keys"] == 1
    assert report["open_keys_by_source_family"] == {"defender": 3}
    assert report["open_keys_by_target_kind"] == {"server": 3}
    assert report["open_defender_server_cve_keys"] == 3
    assert report["keys_by_last_write_age"] == {
        "lt_1d": 1,
        "1_to_7d": 2,
        "gt_7d": 1,
        "written_before_cutoff": 2,
        "unknown": 0,
    }
    assert len(open_defender) == 3


def test_source_closure_counts_split_closable_active_and_absent_keys() -> None:
    _, open_defender = _report()

    def sub_assessment(n: int, status: str):
        return {
            "id": f"/subscriptions/sub-1/providers/microsoft.security/assessments/a/subassessments/{n}",
            "tenantId": TENANT,
            "properties": {
                "status": {"code": status},
                "resourceDetails": {"Id": _target(n)},
                "additionalData": {"cveId": f"CVE-2026-{n:04d}"},
            },
        }

    counts = script.source_closure_counts(
        [sub_assessment(1, "Healthy"), sub_assessment(2, "Unhealthy"), sub_assessment(9, "Healthy")],
        open_defender,
        ["sub-1"],
    )
    assert counts == {
        "fetched_rows": 3,
        "inactive_rows": 2,
        "open_keys_in_scope": 3,
        "open_keys_closable_by_inactive_row": 1,
        "open_keys_reported_active": 1,
        "open_keys_absent_from_fetch": 1,
    }
    assert script.source_closure_counts([], open_defender, ["other-sub"])["open_keys_in_scope"] == 0


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], 0),
        (["--min-resolved", "1"], 0),
        (["--min-resolved", "2"], 1),
        (["--resolved-equals", "1"], 0),
        (["--resolved-equals", "0"], 1),
    ],
)
def test_threshold_flags_exit_codes(flags, expected, capsys) -> None:
    code = script.run(["--json", *flags], batches=[_history()], now=NOW)
    assert code == expected
    out = capsys.readouterr().out
    assert json.loads(out)["resolved_keys"] == 1
    assert "sub-1" not in out and TENANT not in out


def test_unreadable_table_and_bad_rows_exit_2(capsys) -> None:
    def broken():
        raise script.MeasurementError("observation table unreadable")
        yield  # pragma: no cover

    assert script.run(["--json"], batches=broken(), now=NOW) == 2
    assert script.run(["--json"], batches=[[{"current_key": "x"}]], now=NOW) == 2
    assert script.run(["--json"], now=NOW) == 2  # no table uri
    capsys.readouterr()


def test_with_source_reports_per_label_counts_without_ids(capsys) -> None:
    def fetch(subscriptions):
        assert subscriptions == ["sub-1"]
        return [], True

    code = script.run(
        ["--json", "--with-source", "--connection", "demo=sub-1"],
        batches=[_history()],
        fetch=fetch,
        now=NOW,
    )
    assert code == 0
    source = json.loads(capsys.readouterr().out)["source"]
    assert source["demo"]["open_keys_absent_from_fetch"] == 3
    assert source["demo"]["fetch_complete"] is True


def test_open_keys_scope_fetches_only_subscriptions_of_open_keys(capsys) -> None:
    seen = []

    def fetch(subscriptions):
        seen.append(subscriptions)
        return [], True

    code = script.run(
        ["--json", "--with-source", "--connection", "all=@open-keys"],
        batches=[_history()],
        fetch=fetch,
        now=NOW,
    )
    assert code == 0
    assert seen == [["sub-1"]]
    assert json.loads(capsys.readouterr().out)["source"]["all"]["scope_subscriptions"] == 1
