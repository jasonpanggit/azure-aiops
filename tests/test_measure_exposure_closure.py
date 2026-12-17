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
SUB_1 = "11111111-aaaa-bbbb-cccc-000000000001"
SUB_2 = "22222222-aaaa-bbbb-cccc-000000000002"
REGISTRY = "/subscriptions/{sub}/resourcegroups/rg/providers/microsoft.containerregistry/registries/acr"


def _load() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "measure_exposure_closure.py"
    spec = importlib.util.spec_from_file_location("measure_exposure_closure", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load()


def _digest(n: int) -> str:
    return f"sha256:{n:064x}"


def _obs(
    n: int,
    cve: int,
    event: str,
    ingested: str,
    *,
    sub: str = SUB_1,
    family: str = "defender_image",
    kind: str = "container_image",
):
    target = _digest(n) if kind == "container_image" else f"/subscriptions/{sub}/vm-{n}"
    weakness = f"CVE-2026-{cve:04d}"
    return {
        "observation_id": f"obs-{n}-{cve}-{event}-{ingested}",
        "current_key": current_key_for(
            tenant_id=TENANT,
            target_id=target,
            target_kind=kind,
            weakness_kind="cve",
            weakness_id=weakness,
        ),
        "event": event,
        "event_time": ingested,
        "operation_succeeded": True if event == "resolved" else None,
        "source_sequence": "",
        "source_generation": "g",
        "ingested_at": ingested,
        "source_family": family,
        "connection_id": f"legacy:{sub}",
        "tenant_id": TENANT,
        "target_id": target,
        "target_kind": kind,
        "weakness_id": weakness,
        "weakness_kind": "cve",
    }


def _history():
    return [
        _obs(1, 1, "missing", "2026-12-16T12:00:00Z"),  # open, under a day
        _obs(2, 2, "missing", "2026-12-12T00:00:00Z"),  # open, 1 to 7 days, before cutoff
        _obs(3, 3, "missing", "2026-12-01T00:00:00Z"),  # open, over 7 days, before cutoff
        _obs(4, 4, "missing", "2026-12-10T00:00:00Z"),
        _obs(4, 4, "resolved", "2026-12-16T00:00:00Z"),  # resolved
        _obs(
            9, 9, "missing", "2026-12-16T00:00:00Z",
            family="azure_update_manager_missing", kind="server",
        ),
    ]


def _report():
    fold = script.ClosureFold()
    fold.add_batches([_history()[:2], _history()[2:]])
    return fold.report(now=NOW, cutoff=datetime(2026, 12, 15, tzinfo=UTC))


def test_counts_states_families_and_age_buckets() -> None:
    report, open_images = _report()
    assert report["current_keys"] == 5
    assert report["observation_rows"] == 6
    assert report["open_keys"] == 4
    assert report["resolved_keys"] == 1
    assert report["open_keys_by_source_family"] == {"aum": 1, "defender": 3}
    assert report["open_keys_by_target_kind"] == {"container_image": 3, "server": 1}
    assert report["open_image_keys"] == 3
    assert report["keys_by_last_write_age"] == {
        "lt_1d": 1,
        "1_to_7d": 3,
        "gt_7d": 1,
        "written_before_cutoff": 2,
        "unknown": 0,
    }
    assert sorted(open_images) == [
        (SUB_1, _digest(1), "CVE-2026-0001"),
        (SUB_1, _digest(2), "CVE-2026-0002"),
        (SUB_1, _digest(3), "CVE-2026-0003"),
    ]


def _assessment(n: int, status: str, cves: list[int], *, sub: str = SUB_1, digest: int | None = None):
    digest_id = _digest(digest if digest is not None else n)
    target = f"{REGISTRY.format(sub=sub)}/securityentitydata/repo-{digest_id}-{n}"
    return {
        "id": f"{target}/providers/microsoft.security/assessments/a{n}",
        "name": f"a{n}",
        "tenantId": TENANT,
        "subscriptionId": sub,
        "properties": {
            "status": {"code": status},
            "resourceDetails": {
                "ResourceProvider": "acr",
                "ResourceType": ".containerimage",
                "Id": target,
            },
            "resourceAdditionalData": json.dumps({"Digest": digest_id}),
            "additionalData": {
                "CvesDetails": json.dumps(
                    [{"CveId": f"CVE-2026-{cve:04d}", "Severity": "High"} for cve in cves]
                )
            },
        },
    }


def _open_keys():
    return [
        (SUB_1, _digest(1), "CVE-2026-0001"),  # digest fully healthy -> closable
        (SUB_1, _digest(2), "CVE-2026-0002"),  # digest still unhealthy for this CVE
        (SUB_1, _digest(2), "CVE-2026-0020"),  # CVE healthy on a still-unhealthy digest
        (SUB_1, _digest(3), "CVE-2026-0003"),  # digest absent from the fetch
        (SUB_1, _digest(4), "CVE-2026-0004"),  # digest present, CVE no longer reported
        (SUB_1, _digest(5), "CVE-2026-0005"),  # unhealthy row with no parseable CVE
        (SUB_2, _digest(6), "CVE-2026-0006"),  # subscription never fetched
        ("", _digest(7), "CVE-2026-0007"),  # connection id does not decode
    ]


def test_image_classification_separates_every_class_and_never_counts_held_as_absent() -> None:
    rows = [
        _assessment(1, "Healthy", [1]),
        _assessment(2, "Unhealthy", [2]),
        _assessment(12, "Healthy", [20], digest=2),
        _assessment(4, "Unhealthy", [40]),
        _assessment(14, "Unhealthy", [40], digest=4),
        _assessment(5, "Unhealthy", []),
        _assessment(15, "Healthy", [5], digest=5),
    ]

    counts = script.image_closure_counts(rows, _open_keys(), fetch_complete=True)

    assert counts["closable_by_inactive_row"] == 2
    assert counts["still_reported_active"] == 1
    assert counts["held_digest_unparsed"] == 1
    assert counts["cve_absent_candidates"] == 1
    assert counts["digest_absent_candidates"] == 2
    assert counts["scope_unmapped"] == 1
    assert counts["fetch_complete"] is True
    assert counts["open_image_keys_in_scope"] == 8
    assert set(counts["by_subscription"]) == {"s1", "s2"}
    assert counts["by_subscription"]["s1"]["closable_by_inactive_row"] == 2
    rendered = json.dumps(counts)
    assert SUB_1 not in rendered and SUB_2 not in rendered and TENANT not in rendered


def _run(argv, **kwargs):
    return script.run(argv, batches=[_history()], now=NOW, **kwargs)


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
    assert _run(["--json", *flags]) == expected
    out = capsys.readouterr().out
    assert json.loads(out)["resolved_keys"] == 1
    assert SUB_1 not in out and TENANT not in out


def test_baseline_round_trip_and_regressions(tmp_path, capsys) -> None:
    baseline = tmp_path / "baseline.json"
    assert _run(["--json", "--save-baseline", str(baseline)]) == 0
    assert _run(["--json", "--compare-baseline", str(baseline)]) == 0

    saved = json.loads(baseline.read_text())
    assert SUB_1 not in baseline.read_text()

    def compare(**changes) -> int:
        edited = tmp_path / "edited.json"
        edited.write_text(json.dumps({**saved, **changes}))
        return _run(["--json", "--compare-baseline", str(edited)])

    assert compare(current_keys=saved["current_keys"] + 1) == 1
    assert compare(resolved_keys=saved["resolved_keys"] + 1) == 1
    assert compare(open_keys_by_target_kind={"container_image": 1, "server": 5}) == 1
    # Open image keys may change freely: that is what closure does.
    assert compare(open_keys_by_target_kind={"container_image": 99, "server": 1}) == 0
    assert compare(open_keys_by_source_family={"aum": 1, "defender": 1}) == 0
    assert compare(open_keys_by_source_family={"aum": 2, "defender": 3}) == 1
    capsys.readouterr()


def test_unreadable_inputs_exit_2(tmp_path, capsys) -> None:
    def broken():
        raise script.MeasurementError("observation table unreadable")
        yield  # pragma: no cover

    assert script.run(["--json"], batches=broken(), now=NOW) == 2
    assert script.run(["--json"], batches=[[{"current_key": "x"}]], now=NOW) == 2
    assert script.run(["--json"], now=NOW) == 2  # no table uri
    missing = tmp_path / "missing.json"
    assert _run(["--json", "--compare-baseline", str(missing)]) == 2

    def failing(_subscriptions):
        raise script.MeasurementError("assessment fetch failed: RuntimeError")

    assert _run(["--json", "--with-source"], fetch=failing) == 2
    assert _run(["--json", "--require-closable-zero"]) == 2
    capsys.readouterr()


def test_with_source_fetches_only_open_key_subscriptions_and_asserts_closable(capsys) -> None:
    seen = []

    def fetch(subscriptions):
        seen.append(subscriptions)
        return [_assessment(1, "Healthy", [1])], True, False

    assert _run(["--json", "--with-source"], fetch=fetch) == 0
    source = json.loads(capsys.readouterr().out)["source"]
    assert seen == [[SUB_1]]
    assert source["closable_by_inactive_row"] == 1
    assert source["digest_absent_candidates"] == 2
    assert source["fetch_complete"] is True
    assert source["fetch_provider_verified"] is False

    assert _run(["--json", "--with-source", "--require-closable-zero"], fetch=fetch) == 1
    empty = lambda _subscriptions: ([], False, False)
    assert _run(["--json", "--with-source", "--require-closable-zero"], fetch=empty) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["source"]["fetch_complete"] is False
