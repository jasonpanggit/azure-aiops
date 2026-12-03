"""Production benchmark evidence cannot be inferred from synthetic timings."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest
import yaml

from api.exposure_query import ExposureAuthorization
from fabric.sql_endpoint import FabricSqlReader, SqlEndpoint
from scripts import benchmark_exposure_read_model as benchmark
from scripts.benchmark_exposure_read_model import (
    DeterministicFabricSqlReader,
    DeterministicMemoryAdapter,
    generate_exposure_rows,
    run_fabric_sql_benchmark,
)

_TENANT = "11111111-1111-4111-8111-111111111111"
_CLIENT = "22222222-2222-4222-8222-222222222222"
_WORKSPACE = "33333333-3333-4333-8333-333333333333"
_LAKEHOUSE = "44444444-4444-4444-8444-444444444444"
_SUBSCRIPTION = "55555555-5555-4555-8555-555555555555"
_DATABASE = "66666666-6666-4666-8666-666666666666"
_OTHER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_SERVER = "current.datawarehouse.fabric.microsoft.com"


@pytest.fixture
def selected_fabric_config(tmp_path, monkeypatch):
    variables = {
        "AZURE_TENANT_ID": _TENANT,
        "AIOPS_DEPLOYMENT_TENANT_ID": _TENANT,
        "AZURE_CLIENT_ID": _CLIENT,
        "AZURE_SUBSCRIPTION_ID": _SUBSCRIPTION,
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": _SUBSCRIPTION,
        "FABRIC_WORKSPACE_ID": _WORKSPACE,
        "FABRIC_LAKEHOUSE_ID": _LAKEHOUSE,
    }
    for name in (
        "AIOPS_FABRIC_CONFIG",
        "AIOPS_FABRIC_CONFIG_JSON",
        "FABRIC_SQL_SERVER",
        "FABRIC_SQL_DATABASE",
        "FABRIC_SQL_SCHEMA",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    payload = {
        "fabric": {
            "workspace_id": _WORKSPACE,
            "lakehouse_id": _LAKEHOUSE,
            "auth": {
                "mode": "service_principal",
                "tenant_id": _TENANT,
                "client_id": _CLIENT,
            },
            "capacity": {"subscription_id": _SUBSCRIPTION},
            "sql_endpoint": {
                "server": _SERVER,
                "database": _DATABASE,
                "schema": "dbo",
            },
        }
    }
    path = tmp_path / "deployment.yaml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    state = {"credentials": [], "probes": [], "payload": payload, "path": path}

    def credential(auth):
        state["credentials"].append(auth)
        return object()

    def probe(endpoint, credential, *, endpoint_source):
        state["probes"].append((endpoint, credential, endpoint_source))
        return SimpleNamespace(
            to_dict=lambda: {
                "ready": True,
                "selected_production_adapter": "fabric_sql",
                "checks": [],
            }
        )

    monkeypatch.setattr(benchmark, "build_credential", credential)
    monkeypatch.setattr(benchmark, "probe_exposure_readiness", probe)
    return state


def test_production_probe_requires_explicit_deployment_config(
    selected_fabric_config, capsys
) -> None:
    assert benchmark.main(["--probe-production-adapter"]) == 1
    assert "AIOPS_FABRIC_CONFIG" in capsys.readouterr().err
    assert selected_fabric_config["credentials"] == []
    assert selected_fabric_config["probes"] == []


@pytest.mark.parametrize("selection", ["flag", "environment"])
def test_production_probe_uses_selected_deployment_config(
    selected_fabric_config, monkeypatch, selection
) -> None:
    state = selected_fabric_config
    args = ["--probe-production-adapter", "--json"]
    if selection == "environment":
        monkeypatch.setenv("AIOPS_FABRIC_CONFIG", str(state["path"]))
    else:
        args.extend(["--config", str(state["path"])])

    assert benchmark.main(args) == 0
    assert len(state["credentials"]) == 1
    assert state["probes"][0][0] == {
        "server": _SERVER,
        "database": _DATABASE,
        "schema": "dbo",
    }


def test_relative_production_config_is_resolved_from_working_directory(
    selected_fabric_config, monkeypatch
) -> None:
    state = selected_fabric_config
    monkeypatch.chdir(state["path"].parent)
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG", state["path"].name)

    assert benchmark.main(["--probe-production-adapter"]) == 0
    assert state["probes"][0][0]["server"] == _SERVER


@pytest.mark.parametrize(
    "variable",
    [
        "AZURE_TENANT_ID",
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_CLIENT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
    ],
)
def test_production_probe_rejects_stale_bindings_before_authentication(
    selected_fabric_config, monkeypatch, capsys, variable
) -> None:
    state = selected_fabric_config
    monkeypatch.setenv(variable, _OTHER)

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert variable in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


@pytest.mark.parametrize(
    "variable", ["AZURE_TENANT_ID", "AIOPS_DEPLOYMENT_TENANT_ID", "AZURE_CLIENT_ID"]
)
def test_production_probe_rejects_stale_managed_identity_bindings(
    selected_fabric_config, monkeypatch, capsys, variable
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"]["auth"] = {
        "mode": "managed_identity",
        "tenant_id": _TENANT,
        "managed_identity_client_id": _CLIENT,
    }
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")
    monkeypatch.setenv(variable, _OTHER)

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert variable in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


@pytest.mark.parametrize("user_assigned", [False, True])
def test_production_probe_accepts_matching_managed_identity(
    selected_fabric_config, monkeypatch, user_assigned
) -> None:
    state = selected_fabric_config
    auth = {"mode": "managed_identity", "tenant_id": _TENANT}
    if user_assigned:
        auth["managed_identity_client_id"] = _CLIENT
    else:
        monkeypatch.delenv("AZURE_CLIENT_ID")
    state["payload"]["fabric"]["auth"] = auth
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 0
    assert state["credentials"][0].mode == "managed_identity"


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("FABRIC_SQL_SERVER", "other.datawarehouse.fabric.microsoft.com"),
        ("FABRIC_SQL_DATABASE", _OTHER),
        ("FABRIC_SQL_SCHEMA", "other_schema"),
        ("FABRIC_SQL_SCHEMA", "DBO"),
    ],
)
def test_production_probe_rejects_conflicting_sql_endpoint_overrides(
    selected_fabric_config, monkeypatch, capsys, variable, value
) -> None:
    state = selected_fabric_config
    monkeypatch.setenv(variable, value)

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert variable in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


@pytest.mark.parametrize(
    ("field", "variable", "value"),
    [
        ("server", "FABRIC_SQL_SERVER", _SERVER),
        ("database", "FABRIC_SQL_DATABASE", _DATABASE),
    ],
)
def test_sql_endpoint_override_requires_matching_configured_metadata(
    selected_fabric_config, monkeypatch, capsys, field, variable, value
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"]["sql_endpoint"][field] = ""
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")
    for name in (
        "AZURE_TENANT_ID",
        "AIOPS_DEPLOYMENT_TENANT_ID",
        "AZURE_CLIENT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID",
        "FABRIC_WORKSPACE_ID",
        "FABRIC_LAKEHOUSE_ID",
    ):
        monkeypatch.delenv(name)
    monkeypatch.setenv(variable, value)

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert variable in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


def test_matching_sql_overrides_retain_the_selected_config_schema(
    selected_fabric_config, monkeypatch
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"]["sql_endpoint"]["schema"] = "custom_schema"
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")
    monkeypatch.setenv("FABRIC_SQL_SERVER", _SERVER.upper())
    monkeypatch.setenv("FABRIC_SQL_DATABASE", _DATABASE)

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 0
    endpoint, _, source = state["probes"][0]
    assert source == "environment"
    assert endpoint["schema"] == "custom_schema"


def test_database_name_override_must_match_exactly(
    selected_fabric_config, monkeypatch, capsys
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"]["sql_endpoint"]["database"] = "Warehouse"
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")
    monkeypatch.setenv("FABRIC_SQL_DATABASE", "warehouse")

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert "FABRIC_SQL_DATABASE" in capsys.readouterr().err
    assert state["credentials"] == []


def test_database_id_override_accepts_equivalent_uuid_case(
    selected_fabric_config, monkeypatch
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"]["sql_endpoint"]["database"] = _OTHER
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")
    monkeypatch.setenv("FABRIC_SQL_SERVER", _SERVER)
    monkeypatch.setenv("FABRIC_SQL_DATABASE", _OTHER.upper())

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 0
    assert state["probes"][0][0]["database"] == _OTHER.upper()


def test_production_probe_honors_complete_runtime_json_override(
    selected_fabric_config, monkeypatch
) -> None:
    state = selected_fabric_config
    stale = yaml.safe_load(state["path"].read_text(encoding="utf-8"))
    stale["fabric"]["auth"]["tenant_id"] = _OTHER
    stale["fabric"]["sql_endpoint"]["server"] = "stale.example"
    state["path"].write_text(yaml.safe_dump(stale), encoding="utf-8")
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", json.dumps(state["payload"]))

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 0
    assert state["credentials"][0].tenant_id == _TENANT
    assert state["probes"][0][0]["server"] == _SERVER


def test_complete_runtime_override_does_not_read_an_absent_fallback_file(
    selected_fabric_config, monkeypatch
) -> None:
    state = selected_fabric_config
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", json.dumps(state["payload"]))
    missing = state["path"].parent / "missing.yaml"

    assert benchmark.main(["--probe-production-adapter", "--config", str(missing)]) == 0
    assert state["probes"][0][0]["server"] == _SERVER


@pytest.mark.parametrize("alternate", [False, True])
def test_production_probe_tracks_the_selected_deployment(
    selected_fabric_config, monkeypatch, alternate
) -> None:
    state = selected_fabric_config
    fields = (
        {
            "tenant": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "client": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            "subscription": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            "workspace": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
            "lakehouse": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
        }
        if alternate
        else {
            "tenant": _TENANT,
            "client": _CLIENT,
            "subscription": _SUBSCRIPTION,
            "workspace": _WORKSPACE,
            "lakehouse": _LAKEHOUSE,
        }
    )
    fabric = state["payload"]["fabric"]
    fabric["auth"]["tenant_id"] = fields["tenant"]
    fabric["auth"]["client_id"] = fields["client"]
    fabric["capacity"]["subscription_id"] = fields["subscription"]
    fabric["workspace_id"] = fields["workspace"]
    fabric["lakehouse_id"] = fields["lakehouse"]
    for name, value in {
        "AZURE_TENANT_ID": fields["tenant"],
        "AIOPS_DEPLOYMENT_TENANT_ID": fields["tenant"],
        "AZURE_CLIENT_ID": fields["client"],
        "AZURE_SUBSCRIPTION_ID": fields["subscription"],
        "AIOPS_DEPLOYMENT_SUBSCRIPTION_ID": fields["subscription"],
        "FABRIC_WORKSPACE_ID": fields["workspace"],
        "FABRIC_LAKEHOUSE_ID": fields["lakehouse"],
        "AIOPS_FABRIC_CONFIG_JSON": json.dumps(state["payload"]),
    }.items():
        monkeypatch.setenv(name, value)

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 0
    assert state["credentials"][0].tenant_id == fields["tenant"]
    assert state["credentials"][0].client_id == fields["client"]


@pytest.mark.parametrize("source", ["runtime_json", "file"])
def test_production_probe_rejects_malformed_config_without_leaking_contents(
    selected_fabric_config, monkeypatch, capsys, source
) -> None:
    state = selected_fabric_config
    if source == "runtime_json":
        monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", '{"private-value":')
    else:
        state["path"].write_text("fabric: ['private-value'\n", encoding="utf-8")

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert "private-value" not in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


def test_production_probe_rejects_a_missing_config_file(
    selected_fabric_config, capsys
) -> None:
    state = selected_fabric_config
    missing = state["path"].parent / "missing.yaml"

    assert benchmark.main(["--probe-production-adapter", "--config", str(missing)]) == 1
    assert "unable to read or parse" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


def test_production_probe_rejects_unbound_deployment_template(
    selected_fabric_config, capsys
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"]["require_runtime_bindings"] = True
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert "AIOPS_FABRIC_CONFIG_JSON" in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


@pytest.mark.parametrize("section", ["workspace", "lakehouse", "exposure"])
def test_production_probe_rejects_incomplete_runtime_configuration(
    selected_fabric_config, monkeypatch, capsys, section
) -> None:
    state = selected_fabric_config
    fabric = state["payload"]["fabric"]
    if section == "workspace":
        del fabric["workspace_id"]
        monkeypatch.delenv("FABRIC_WORKSPACE_ID")
    elif section == "lakehouse":
        del fabric["lakehouse_id"]
        monkeypatch.delenv("FABRIC_LAKEHOUSE_ID")
    else:
        fabric["exposure"] = {"enabled": "invalid"}
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", json.dumps(state["payload"]))

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


@pytest.mark.parametrize("field", ["auth", "capacity", "sql_endpoint"])
def test_production_probe_rejects_malformed_config_sections(
    selected_fabric_config, capsys, field
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"][field] = ["private-value"]
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    error = capsys.readouterr().err
    assert f"fabric.{field}" in error
    assert "private-value" not in error
    assert state["credentials"] == []
    assert state["probes"] == []


@pytest.mark.parametrize("field", ["server", "database", "schema"])
def test_production_probe_rejects_non_string_sql_metadata(
    selected_fabric_config, capsys, field
) -> None:
    state = selected_fabric_config
    state["payload"]["fabric"]["sql_endpoint"][field] = ["private-value"]
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    error = capsys.readouterr().err
    assert f"fabric.sql_endpoint.{field}" in error
    assert "private-value" not in error
    assert state["credentials"] == []
    assert state["probes"] == []


@pytest.mark.parametrize("section", ["integer", "freshness", "shortcut"])
def test_invalid_runtime_configuration_does_not_echo_private_values(
    selected_fabric_config, capsys, section
) -> None:
    state = selected_fabric_config
    fabric = state["payload"]["fabric"]
    if section == "integer":
        fabric["write_workers"] = "private-value"
    elif section == "freshness":
        fabric["exposure"] = {
            "freshness_threshold_seconds": {"private-value": 60}
        }
    else:
        fabric["shortcuts"] = ["private-value"]
    state["path"].write_text(yaml.safe_dump(state["payload"]), encoding="utf-8")

    assert benchmark.main(
        ["--probe-production-adapter", "--config", str(state["path"])]
    ) == 1
    assert "private-value" not in capsys.readouterr().err
    assert state["credentials"] == []
    assert state["probes"] == []


def test_runtime_evidence_hashes_the_configuration_actually_used(
    selected_fabric_config, monkeypatch
) -> None:
    from scripts.validate_exposure_live import _runtime_evidence

    state = selected_fabric_config
    override = json.dumps(state["payload"], indent=2)
    monkeypatch.setenv("AIOPS_FABRIC_CONFIG_JSON", override)

    evidence = _runtime_evidence(state["path"])

    assert evidence["binding"]["config_digest"] == (
        "sha256:" + hashlib.sha256(override.encode("utf-8")).hexdigest()
    )
    assert state["probes"][0][0]["server"] == _SERVER


def test_runtime_evidence_hashes_selected_file_when_no_override_exists(
    selected_fabric_config
) -> None:
    from scripts.validate_exposure_live import _runtime_evidence

    state = selected_fabric_config
    contents = state["path"].read_bytes()

    evidence = _runtime_evidence(state["path"])

    assert evidence["binding"]["config_digest"] == (
        "sha256:" + hashlib.sha256(contents).hexdigest()
    )
    assert state["probes"][0][0]["server"] == _SERVER


def test_validator_runtime_mode_requires_an_explicit_config(
    selected_fabric_config, capsys
) -> None:
    from scripts.validate_exposure_live import main

    assert main(["--require-all", "--json"]) == 1
    assert "AIOPS_FABRIC_CONFIG" in capsys.readouterr().err
    assert selected_fabric_config["credentials"] == []
    assert selected_fabric_config["probes"] == []


def test_local_benchmark_does_not_require_fabric_configuration(
    selected_fabric_config, monkeypatch
) -> None:
    monkeypatch.setattr(benchmark, "run_local_benchmark", lambda **_kwargs: {"status": "pass"})

    assert benchmark.main(["--rows", "1", "--warmups", "1", "--measurements", "1"]) == 0
    assert selected_fabric_config["credentials"] == []
    assert selected_fabric_config["probes"] == []


def test_qualified_benchmark_reuses_the_probed_config_snapshot(
    selected_fabric_config, monkeypatch
) -> None:
    state = selected_fabric_config

    def probe_then_change_file(endpoint, credential, *, endpoint_source):
        state["probes"].append((endpoint, credential, endpoint_source))
        modified = yaml.safe_load(state["path"].read_text(encoding="utf-8"))
        modified["fabric"]["sql_endpoint"]["server"] = "changed.example"
        state["path"].write_text(yaml.safe_dump(modified), encoding="utf-8")
        return SimpleNamespace(to_dict=lambda: {"ready": True})

    readers = []

    def reader(endpoint, credential, *, endpoint_source):
        readers.append((endpoint, credential, endpoint_source))
        return object()

    monkeypatch.setattr(benchmark, "probe_exposure_readiness", probe_then_change_file)
    monkeypatch.setattr(benchmark, "require_exposure_ready", reader)
    monkeypatch.setattr(
        benchmark, "run_fabric_sql_benchmark", lambda *_args, **_kwargs: {"status": "pass"}
    )

    assert benchmark.main(
        [
            "--require-ready",
            "--config",
            str(state["path"]),
            "--tenant-id",
            _TENANT,
            "--connection-id",
            "connection",
            "--subscription-id",
            _SUBSCRIPTION,
            "--generation-id",
            "generation",
        ]
    ) == 0
    assert state["probes"][0][0]["server"] == _SERVER
    assert readers[0][0]["server"] == _SERVER


def _authorization() -> ExposureAuthorization:
    return ExposureAuthorization(
        subject="contract-only",
        tenant_id="benchmark-tenant",
        connection_ids=("benchmark-connection-1", "benchmark-connection-2"),
        scope={
            "subscription": tuple(
                f"00000000-0000-0000-0000-{index:012d}" for index in range(1, 5)
            ),
        },
    )


@pytest.mark.parametrize("rows", [10, 100])
def test_synthetic_sql_contract_never_claims_production_certification(rows):
    reader = DeterministicFabricSqlReader(
        DeterministicMemoryAdapter(generate_exposure_rows(rows)),
    )
    report = run_fabric_sql_benchmark(
        reader,
        _authorization(),
        generation_id="benchmark-generation-0001",
        expected_rows=rows,
        page_size=25,
        warmups=1,
        measurements=2,
    )
    assert report["status"] == "pass"
    assert report["adapter"]["adapter_id"] == "deterministic_fabric_sql_contract"
    assert report["adapter"]["production"] is False
    assert report["adapter"]["production_slo_evidence"] is False
    assert report["slo"]["production_certified"] is False


@pytest.mark.parametrize(
    ("expected_rows", "warmups", "measurements", "qualified"),
    [
        (100_000, 5, 20, True),
        (99_999, 5, 20, False),
        (100_000, 4, 20, False),
        (100_000, 5, 19, False),
        (100_001, 6, 21, True),
    ],
)
@pytest.mark.parametrize("injected_connection", [False, True])
@pytest.mark.parametrize("fault", ["none", "duplicate", "empty_kind", "slow", "memory"])
def test_production_qualification_requires_real_reader_size_and_samples(
    monkeypatch, expected_rows, warmups, measurements, qualified, injected_connection,
    fault,
):
    # Exercise only the evidence decision here; no fake SQL result is retained
    # as a live benchmark receipt.
    reader = FabricSqlReader(
        SqlEndpoint(server="benchmark.invalid", database="benchmark"),
        credential=None,
        connect=(lambda: None) if injected_connection else None,
    )
    monkeypatch.setattr(benchmark.ExposureQueryService, "list_page", lambda *a, **k: None)
    monkeypatch.setattr(
        benchmark, "_measure",
        lambda *a, **k: {"p95_ms": 2_000.0 if fault == "slow" else 1.0},
    )
    rss = iter((1, benchmark.RSS_BUDGET_BYTES + 2 if fault == "memory" else 1))
    monkeypatch.setattr(benchmark, "_rss_bytes", lambda: next(rss))
    counts = iter(
        (expected_rows, 0) if fault == "empty_kind" else (expected_rows - 1, 1)
    )

    def walk(*args, **kwargs):
        count = next(counts)
        return {
            "expected_total": count,
            "returned_count": count,
            "unique_count": count - 1 if fault == "duplicate" else count,
            "duplicate_count": 1 if fault == "duplicate" else 0,
            "omission_count": 1 if fault == "duplicate" else 0,
            "status": "fail" if fault == "duplicate" else "pass",
        }

    monkeypatch.setattr(benchmark, "_exact_service_walk", walk)
    report = run_fabric_sql_benchmark(
        reader,
        _authorization(),
        generation_id="benchmark-generation-0001",
        expected_rows=expected_rows,
        page_size=25,
        warmups=warmups,
        measurements=measurements,
    )
    assert report["adapter"]["production"] is (not injected_connection)
    assert report["adapter"]["production_slo_evidence"] is (
        qualified and not injected_connection
    )
    assert report["slo"]["production_certified"] is (
        qualified and not injected_connection and fault == "none"
    )
    assert report["slo"]["qualification_scope_satisfied"] is qualified
    assert report["status"] == (
        "pass" if (qualified or injected_connection) and fault == "none" else "fail"
    )
