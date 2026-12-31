"""Exercise the full evaluator boundaries without credentials or live calls."""

from __future__ import annotations

import http.client
import io
import json
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace

import pytest

REVISION = "offline-example-revision"
SCRATCH_CONTENT = b"existing destination\n"
CLI = ("--api", "https://example.invalid", "--resource", "fixture", "--subscription", "fixture")
PROVIDERS = dict.fromkeys(("foundry", "operations_mcp", "azure_mcp"), "available")
CHECKS = dict.fromkeys(
    ("runtime_readiness", "scoped_topology_isolation", "offline_specialist_parity", "live_specialist_parity"),
    True,
)
RESERVED_MARKERS = (
    ("scq_evidence_kind", "offline_fixture_receipt"),
    ("scq_schema_version", 1),
    ("scq_origin", "isolated_local_fixture"),
    ("scq_intended_deployment", {}),
    ("scq_offline_run", {}),
    ("coverage", "single_connection"),
    ("multi_connection", "not_exercised"),
)
HOLD = {"kind": "full_evidence_preflight", "status": "HOLD", "reason": "incomplete_full_evidence"}
FULL_MARKED = "single-connection evidence is not full evidence"
PROVIDER_MARKED = "single-connection markers are not allowed in full provider availability"
SCHEMA = "invalid full validation evidence schema"
CONTRADICTION = "inconsistent full validation evidence"


class _ReachedToken(Exception):
    pass


class _ReachedBuilder(Exception):
    pass


@pytest.fixture
def evaluator(monkeypatch, request):
    trips = []

    def forbid(label):
        def trip(*args, **kwargs):
            trips.append(label)
            raise AssertionError(f"unexpected call: {label}")

        return trip

    for owner, names in (
        (subprocess, ("Popen",)),
        (os, ("system", "posix_spawn", "posix_spawnp")),
        (socket, ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex",
                  "gethostbyaddr", "getnameinfo")),
        (socket.socket, ("connect", "connect_ex", "bind", "listen", "sendto", "sendmsg")),
        (http.client.HTTPConnection, ("request",)),
        (urllib.request, ("urlopen",)),
    ):
        for name in names:
            if hasattr(owner, name):
                monkeypatch.setattr(owner, name, forbid(name))

    spec = spec_from_file_location(
        "_scq_evaluate_agents", Path(__file__).resolve().parents[1] / "scripts" / "evaluate_agents.py"
    )
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_token", forbid("_token"))
    if not getattr(request, "param", False):
        monkeypatch.setattr(module, "_run_case", forbid("_run_case"))
    yield module, forbid
    assert not trips


def _main(module, patch, *args):
    patch.setattr(sys, "argv", ["evaluate_agents.py", *map(str, args)])
    return module.main()


def _write(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _runtime(**updates):
    return {
        "revision": REVISION,
        "status": "passed",
        "rollout_mode": "canary",
        "promotion": "promote",
        "checks": CHECKS.copy(),
        **updates,
    }


def _corpus(module):
    return (
        module.load_cases(module.DEFAULT_DATASET),
        json.loads(module.DEFAULT_DATASET.read_text()),
        module.load_thresholds(module.DEFAULT_THRESHOLDS),
    )


def _static_case(module, patch):
    def select(cases, case_ids):
        assert case_ids is None
        return [next(case for case in cases if case.disposition in {"redirect", "excluded"})]

    patch.setattr(module, "select_cases", select)


def _token_reached(resource):
    assert resource == "fixture"
    raise _ReachedToken


def _cli_provider_args(providers):
    return [arg for name, value in providers.items() for arg in ("--provider", f"{name}={value}")]


def _narrow():
    return {
        **dict(RESERVED_MARKERS),
        "scq_intended_deployment": {
            "target": "offline-example",
            "revision": REVISION,
            "source_commit": "a" * 40,
            "image_digest": "sha256:" + "b" * 64,
            "verification": "unverified_intended_deployment",
        },
        "scq_offline_run": {
            "started_at": "2026-01-01T00:00:00Z",
            "finished_at": "2026-01-01T00:00:01Z",
            "tested_source": None,
            "observations": None,
            "status": "HOLD",
            "reason": "source_unverified",
        },
    }


@pytest.mark.parametrize(("mode", "body", "expected"), [
    *[
        ("revision", (flag, value), f"{flag} requires a nonblank --revision")
        for flag in ("--validation-evidence", "--runtime-e2e-result", "--unused-artifact-evidence")
        for value in (None, "", " \t")
    ],
    ("full", {}, SCHEMA),
    ("full", {"revision": None}, SCHEMA),
    ("full", {"revision": 7}, SCHEMA),
    ("full", {"revision": " \t"}, SCHEMA),
    ("full", {"revision": REVISION.upper()}, "validation evidence revision does not match --revision"),
    ("full", {"revision": REVISION + " "}, "validation evidence revision does not match --revision"),
    ("full", {"revision": REVISION, "unreviewed-key": "do-not-echo"}, SCHEMA),
    ("full", {"revision": REVISION, "gates": {"unknown": True}}, SCHEMA),
    ("full", {"revision": REVISION, "runtime_checks": {"unknown": True}}, SCHEMA),
    ("full", {"revision": REVISION, "gates": {"scope_isolation": 1}}, SCHEMA),
    ("full", {"revision": REVISION, "runtime_checks": {"runtime_readiness": "true"}}, SCHEMA),
    *[
        ("full", {"revision": REVISION, name: value}, SCHEMA)
        for name in ("runtime_checks", "gates")
        for value in (None, False, 0, "", [])
    ],
    ("full", {"revision": REVISION}, HOLD),
    ("full", {"revision": REVISION, "runtime_checks": {}, "gates": {}}, HOLD),
    ("full", {"revision": REVISION, "gates": {"scope_isolation": False}}, HOLD),
    ("full", {"revision": REVISION, "runtime_checks": {"runtime_readiness": True}}, HOLD),
    ("partial", (None, {"manifest_projection_parity": True, "tool_grant_parity": False}), CONTRADICTION),
    ("partial", ({"live_specialist_parity": True},
                 {"route_disposition_parity": True, "tool_grant_parity": False}), CONTRADICTION),
    ("partial", ({"scoped_topology_isolation": False}, {"scope_isolation": True}), CONTRADICTION),
    ("partial", (None, {"route_disposition_parity": True, "tool_grant_parity": False}), HOLD),
    ("partial", (None, {"manifest_projection_parity": True}), HOLD),
    ("partial", ({"runtime_readiness": False}, {"mutation_denied": True}), CONTRADICTION),
    ("partial", ({"offline_specialist_parity": False}, {"route_disposition_parity": True}), CONTRADICTION),
    ("partial", ({"live_specialist_parity": False}, {"manifest_projection_parity": True}), CONTRADICTION),
    ("partial", ({"live_specialist_parity": False}, {"tool_grant_parity": True}), CONTRADICTION),
    *[
        ("raw", value, "invalid validation evidence JSON object")
        for value in (
            b"\xff", b"{", b"null", b"[]", b'{"x":[{"key":1,"key":2}]}',
            rb'{"revision": "first", "\u0072evision": "second"}',
            b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}',
            b'{"x":' + b"9" * 5000 + b"}",
            b"[" * 2000 + b"]" * 2000,
        )
    ],
    ("missing", None, "cannot read validation evidence file"),
    ("runtime", {"revision": None}, "runtime E2E result revision does not match --revision"),
    ("runtime", {"revision": "  "}, "runtime E2E result revision does not match --revision"),
    ("runtime", {"revision": REVISION.upper()}, "runtime E2E result revision does not match --revision"),
    ("runtime", {"status": "failed"}, "runtime E2E result status must be 'passed'"),
    ("runtime", {"rollout_mode": "default"}, "runtime E2E result rollout_mode must be 'canary'"),
    ("runtime", {"checks": None}, "runtime E2E result must contain the exact runtime check set"),
    ("runtime", {"checks": {}}, "runtime E2E result must contain the exact runtime check set"),
    ("runtime", {"checks": {**CHECKS, "unknown": True}}, "runtime E2E result must contain the exact runtime check set"),
    ("runtime", {"checks": {**CHECKS, "runtime_readiness": 1}}, "runtime E2E checks must contain boolean values"),
    ("runtime", {"promotion": "hold"}, "runtime E2E promotion is inconsistent with live parity"),
    ("runtime-missing", "revision", "runtime E2E result revision does not match --revision"),
    ("runtime-missing", "checks", "runtime E2E result must contain the exact runtime check set"),
    ("runtime-thresholds", {}, "thresholds must contain the supported deterministic gate set"),
    ("runtime-pass", {}, None),
    ("runtime-pass", {"checks": {**CHECKS, "live_specialist_parity": False}, "promotion": "hold"}, None),
    ("provider", ("scq_evidence_kind", "offline_fixture_receipt", None), PROVIDER_MARKED),
    ("provider", ("coverage", "single_connection", None), PROVIDER_MARKED),
    ("provider", ("multi_connection", "not_exercised", None), PROVIDER_MARKED),
    ("provider", ("coverage", "single_connection", "--validation-evidence"), PROVIDER_MARKED),
    ("provider", ("multi_connection", "not_exercised", "--runtime-e2e-result"), PROVIDER_MARKED),
    ("provider-control", {**PROVIDERS, "optional": "degraded"}, None),
    ("diagnostic", None, None),
    ("diagnostic", "", None),
], ids=lambda value: value if isinstance(value, str) and value.isidentifier() else None)
def test_scq_full_cli(evaluator, monkeypatch, tmp_path, capsys, mode, body, expected):
    module, forbid = evaluator
    source = tmp_path / "private-input.json"
    out = tmp_path / "private-output.json"
    emitted = tmp_path / "private-emitted.json"
    emitted.write_bytes(SCRATCH_CONTENT)
    release = ["--revision", REVISION]
    args = [*CLI, *release, "--out", out]
    monkeypatch.setattr(module, "build_release_artifact", forbid("builder"))

    def block_reads(*paths):
        read = Path.read_text
        trip = forbid("early read")

        def guarded(path, *a, **kw):
            if path in paths:
                trip()
            return read(path, *a, **kw)

        monkeypatch.setattr(Path, "read_text", guarded)

    if mode == "revision":
        flag, value = body
        block_reads(source, module.DEFAULT_DATASET, module.DEFAULT_THRESHOLDS)
        args = [*CLI, "--out", out]
        if flag == "--unused-artifact-evidence":
            flag = "--validation-evidence"
            expected = "--validation-evidence requires a nonblank --revision"
            args += ["--validate-artifact", source]
        args += [flag, source]
        if flag == "--runtime-e2e-result":
            args += ["--validation-evidence-out", emitted]
        if value is not None:
            args += ["--revision", value]
    elif mode.startswith("runtime"):
        payload = _runtime(**body) if isinstance(body, dict) else _runtime()
        if mode == "runtime-missing":
            del payload[body]
        if mode == "runtime-thresholds":
            thresholds = module.load_thresholds(module.DEFAULT_THRESHOLDS)
            thresholds["deterministic_gates"].pop("tool_grant_parity")
            args += ["--thresholds", _write(tmp_path / "thresholds.json", thresholds)]
        args += ["--runtime-e2e-result", _write(source, payload), "--validation-evidence-out", emitted]
    elif mode == "provider":
        name, value, evidence_flag = body
        args += _cli_provider_args({name: value})
        if evidence_flag:
            block_reads(source)
            args += [evidence_flag, source]
            if evidence_flag == "--runtime-e2e-result":
                args += ["--validation-evidence-out", emitted]
    elif mode in {"provider-control", "diagnostic"}:
        _static_case(module, monkeypatch)
        monkeypatch.setattr(module, "_token", lambda resource: "fixture")
        if mode == "diagnostic":
            args = [*CLI, "--out", out, *_cli_provider_args({
                name: str(value) for name, value in RESERVED_MARKERS
            })]
            if body is not None:
                args += ["--revision", body]
            assert _main(module, monkeypatch, *args) == 0
            captured = capsys.readouterr()
            assert "Evaluating 1 cases" in captured.out and not captured.err
            assert set(json.loads(out.read_text())) == {"at", "api", "summary", "results"}
            return

        def builder(*a, provider_availability, **kw):
            assert provider_availability == body
            raise _ReachedBuilder

        monkeypatch.setattr(module, "build_release_artifact", builder)
        with pytest.raises(_ReachedBuilder):
            _main(module, monkeypatch, *args, *_cli_provider_args(body))
        assert not out.exists()
        return
    else:
        if mode == "partial":
            checks, gates = body
            body = {"revision": REVISION, "gates": gates}
            if checks is not None:
                body["runtime_checks"] = checks
        if mode == "raw":
            source.write_bytes(body)
        elif mode != "missing":
            _write(source, body)
        args += ["--validation-evidence", source]

    if mode == "runtime-pass":
        monkeypatch.setattr(module, "_token", _token_reached)
        with pytest.raises(_ReachedToken):
            _main(module, monkeypatch, *args)
        assert capsys.readouterr() == ("", "")
        assert not out.exists() and emitted.read_bytes() == SCRATCH_CONTENT
        return

    for preexisting in (False, True):
        if preexisting:
            out.write_bytes(SCRATCH_CONTENT)
        code = _main(module, monkeypatch, *args)
        captured = capsys.readouterr()
        if expected == HOLD:
            assert code == 3 and captured.err == ""
            assert len(captured.out.splitlines()) == 1 and json.loads(captured.out) == HOLD
        else:
            assert code == 2 and captured == ("", f"{expected}\n")
        if preexisting:
            assert out.read_bytes() == SCRATCH_CONTENT
        else:
            assert not out.exists()
        assert emitted.read_bytes() == SCRATCH_CONTENT


@pytest.mark.parametrize("marker", [None, *RESERVED_MARKERS], ids=[
    "standalone", *(name for name, _ in RESERVED_MARKERS),
])
def test_scq_full_consumers(evaluator, monkeypatch, tmp_path, capsys, marker):
    module, forbid = evaluator
    cases, dataset, thresholds = _corpus(module)
    row = {"case_id": cases[0].case_id, "completed": False}
    results = [{"case_id": case.case_id, "completed": False} for case in cases]
    emit = tmp_path / "emitted.json"
    writer_args = {"cases": cases, "revision": REVISION, "thresholds": thresholds, "destination": emit}
    released = {
        "cases": cases, "dataset": dataset, "thresholds": thresholds, "revision": REVISION,
        "provider_availability": PROVIDERS,
    }
    full = module.emit_runtime_validation_evidence(_runtime(), case_evidence=[row], **writer_args)
    artifact = module.build_release_artifact(results, **released, validation_evidence=full["gates"])
    assert artifact["decision"] == "HOLD"
    versions = {
        "dataset_version": dataset["dataset_version"],
        "thresholds_version": thresholds["thresholds_version"],
    }
    assert module.validate_artifact(artifact, **versions) == (True, [])
    source = tmp_path / "private-evidence.json"
    dest = tmp_path / "private-destination.json"
    dest.write_bytes(SCRATCH_CONTENT)
    original = emit.read_bytes()
    release = (*CLI, "--revision", REVISION, "--out", dest)
    def mixed(base):
        if marker is None:
            return _narrow()
        name, value = marker
        if name in {"scq_evidence_kind", "coverage", "multi_connection"}:
            return {**base, name: value}
        return {**base, "unmarked-extension": [{"nested": {name: value}}]}

    assert _main(module, monkeypatch, *release, "--validation-evidence", _write(source, mixed(full))) == 2
    assert capsys.readouterr() == ("", f"{FULL_MARKED}\n")
    assert _main(module, monkeypatch, *release, "--runtime-e2e-result", _write(source, mixed(_runtime())),
                 "--validation-evidence-out", emit) == 2
    assert capsys.readouterr() == ("", f"{FULL_MARKED}\n")
    with pytest.raises(ValueError, match=f"^{FULL_MARKED}$"):
        module.emit_runtime_validation_evidence(mixed(_runtime()), case_evidence=[row], **writer_args)
    with pytest.raises(ValueError, match=f"^{FULL_MARKED}$"):
        module.emit_runtime_validation_evidence(_runtime(), case_evidence=[mixed(row)], **writer_args)
    assert emit.read_bytes() == original

    with monkeypatch.context() as patch:
        patch.setattr(module, "aggregate_release_metrics", forbid("aggregation"))
        with pytest.raises(ValueError, match=f"^{FULL_MARKED}$"):
            module.build_release_artifact(results, **released, validation_evidence=mixed(full["gates"]))
        with pytest.raises(ValueError, match=f"^{FULL_MARKED}$"):
            module.build_release_artifact([mixed(row)], **released, validation_evidence=full["gates"])
        if marker is not None:
            name, value = marker
            with pytest.raises(ValueError, match=f"^{PROVIDER_MARKED}$"):
                module.build_release_artifact(
                    results, **{**released, "provider_availability": {**PROVIDERS, name: str(value)}},
                    validation_evidence=full["gates"],
                )
        assert module.validate_artifact(mixed(artifact), **versions) == (False, [FULL_MARKED])
        assert _main(module, patch, "--validate-artifact", _write(source, mixed(artifact))) == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out) == {"status": "invalid", "problems": [FULL_MARKED]}
        assert captured.err == ""
    assert dest.read_bytes() == SCRATCH_CONTENT

    if marker is None:
        source.write_text('{"x":{"coverage":"single_connection","coverage":"multi_connection"}}',
                          encoding="utf-8")
        for args, label in (
            ((*release, "--runtime-e2e-result", source, "--validation-evidence-out", emit), "runtime E2E result"),
            (("--validate-artifact", source), "release artifact"),
        ):
            assert _main(module, monkeypatch, *args) == 2
            assert capsys.readouterr() == ("", f"invalid {label} JSON object\n")
        assert emit.read_bytes() == original and dest.read_bytes() == SCRATCH_CONTENT
        cycle = []
        cycle.append(cycle)
        assert module.emit_runtime_validation_evidence(
            _runtime(), case_evidence=[{**row, "unmarked-extension": cycle}], **writer_args
        ) == full
        cycle.append({"coverage": "single_connection"})
        with pytest.raises(ValueError, match=f"^{FULL_MARKED}$"):
            module.emit_runtime_validation_evidence(
                _runtime(), case_evidence=[{**row, "unmarked-extension": cycle}], **writer_args
            )
    else:
        extra = {"coverage": "multi_connection", "multi_connection": "exercised", "note": "scq_evidence_kind"}
        assert module.emit_runtime_validation_evidence(
            _runtime(providers=extra), case_evidence=[{**row, "unmarked-extension": [extra]}], **writer_args
        ) == full
        expanded = module.build_release_artifact(
            results, **{**released, "provider_availability": {**PROVIDERS, **extra}},
            validation_evidence=full["gates"],
        )
        assert expanded["gates"]["provider_availability"]["passed"] == artifact["gates"]["provider_availability"]["passed"]
        assert expanded["provider_availability"] == {**PROVIDERS, **extra}

    artifact["unmarked-extension"] = [{"coverage": "multi_connection", "note": "scq_evidence_kind"}]
    assert _main(module, monkeypatch, "--revision", REVISION, "--validation-evidence",
                 tmp_path / "not-read.json", "--validate-artifact", _write(source, artifact)) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "valid" and captured.err == ""


@pytest.mark.parametrize(("scenario", "false_check", "false_gates"), [
    ("positive", None, ()),
    ("case-false", None, ("route_disposition_parity",)),
    ("readiness-false", "runtime_readiness", (
        "scope_isolation", "mutation_denied", "unknown_specialist_or_tool_denied",
        "route_disposition_parity", "manifest_projection_parity", "page_safe_specialist_routing",
        "tool_grant_parity", "snapshot_schema", "citation_reference_integrity",
    )),
    ("topology-false", "scoped_topology_isolation", ("scope_isolation",)),
    ("offline-parity-false", "offline_specialist_parity", (
        "route_disposition_parity", "manifest_projection_parity", "tool_grant_parity",
    )),
    ("live-parity-false", "live_specialist_parity", ("manifest_projection_parity", "tool_grant_parity")),
    ("same-run", None, ()),
    ("missing-scope", None, ()),
], ids=lambda value: value if isinstance(value, str) and "-" in value else None)
def test_scq_full_preservation(evaluator, monkeypatch, tmp_path, capsys, scenario, false_check, false_gates):
    module, forbid = evaluator
    cases, dataset, thresholds = _corpus(module)
    out = tmp_path / "out.json"
    emitted = tmp_path / "emitted.json"
    checks = CHECKS.copy()
    if false_check is not None:
        checks[false_check] = False
    runtime = _runtime(checks=checks, promotion="promote" if checks["live_specialist_parity"] else "hold")
    fields = dict.fromkeys(module._DETERMINISTIC_RESULT_FIELDS.values(), True)
    rows = [{"case_id": case.case_id, **fields} for case in cases]
    if scenario == "case-false":
        rows[0]["disposition_ok"] = False
    full = module.emit_runtime_validation_evidence(
        runtime, case_evidence=rows, cases=cases, revision=REVISION, thresholds=thresholds,
        destination=emitted,
    )
    assert full["runtime_checks"] == checks
    if scenario == "missing-scope":
        artifact = module.build_release_artifact(
            [row for row in rows if row["case_id"] != "scope.cross.principal"], cases=cases,
            dataset=dataset, thresholds=thresholds, revision=REVISION, provider_availability=PROVIDERS,
            validation_evidence={"scope_isolation": True},
        )
        scope = artifact["gates"]["scope_isolation"]
        assert artifact["decision"] == "HOLD" and scope["passed"] is False
        assert scope["observed"]["missing_case_ids"] == ["scope.cross.principal"]
        return
    if scenario == "same-run":
        emitted.unlink()
        expected = None
        args = ["--runtime-e2e-result", _write(tmp_path / "runtime.json", runtime),
                "--validation-evidence-out", emitted]
    else:
        expected = {name: name not in false_gates for name in thresholds["deterministic_gates"]}
        assert full["gates"] == expected
        args = ["--validation-evidence", emitted]
        monkeypatch.setattr(module, "_token", _token_reached)
        monkeypatch.setattr(module, "build_release_artifact", forbid("early builder"))
        with pytest.raises(_ReachedToken):
            _main(module, monkeypatch, *CLI, "--revision", REVISION, "--out", out, *args)
        assert capsys.readouterr() == ("", "")

    _static_case(module, monkeypatch)
    monkeypatch.setattr(module, "_token", lambda resource: "fixture")

    def builder(rows, *, cases, validation_evidence, **kw):
        assert len(rows) == len(cases) == 1 and rows[0]["disposition_ok"] is True
        if expected is None:
            original = json.loads(emitted.read_text())
            assert original["revision"] == REVISION and original["runtime_checks"] == CHECKS
            assert validation_evidence == original["gates"]
            assert validation_evidence["route_disposition_parity"] is True
            assert validation_evidence["scope_isolation"] is False
        else:
            assert validation_evidence == expected
        raise _ReachedBuilder

    monkeypatch.setattr(module, "build_release_artifact", builder)
    with pytest.raises(_ReachedBuilder):
        _main(module, monkeypatch, *CLI, "--revision", REVISION, "--out", out, *args)
    captured = capsys.readouterr()
    assert not out.exists() and "release decision:" not in captured.out and captured.err == ""


@pytest.fixture
def scq_guarded_imports(evaluator, monkeypatch, tmp_path):
    import builtins
    import platform

    _, forbid = evaluator
    root = Path(__file__).resolve().parents[1]
    src = root / "src"
    # A brewed editable install can append another checkout's src directory.
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if Path(entry).name != "src" or Path(entry) == src])
    # Azure Identity's user agent and urllib3's IPv6 probe are irrelevant to ASGI dispatch.
    monkeypatch.setattr(platform, "platform", lambda: "offline-fixture")
    monkeypatch.setattr(socket, "has_ipv6", False)
    denied_write = forbid("write outside fixture scratch")

    def checked_path(file):
        if not isinstance(file, int) and not Path(os.fsdecode(file)).resolve().is_relative_to(tmp_path):
            denied_write()

    def guard_open(opener):
        def guarded(file, mode="r", *args, **kwargs):
            if set(mode) & set("wax+"):
                checked_path(file)
            return opener(file, mode, *args, **kwargs)

        return guarded

    os_open = os.open

    def guarded_os_open(file, flags, *args, **kwargs):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            checked_path(file)
        return os_open(file, flags, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guard_open(builtins.open))
    monkeypatch.setattr(io, "open", guard_open(io.open))
    monkeypatch.setattr(os, "open", guarded_os_open)
    yield root
    project_packages = {path.name for path in src.iterdir() if (path / "__init__.py").is_file()}
    for name, module in tuple(sys.modules.items()):
        if name.partition(".")[0] in project_packages:
            assert Path(module.__file__).is_relative_to(src)


@pytest.fixture
def scq_runner(scq_guarded_imports, monkeypatch):
    spec = spec_from_file_location(
        "_scq_offline_runner", scq_guarded_imports / "scripts" / "run_scq_offline_fixture.py"
    )
    assert spec is not None and spec.loader is not None
    runner = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, runner)
    spec.loader.exec_module(runner)
    return runner


_REPORTED_USAGE = {
    "agent_name": "fixture-agent",
    "agent_version": "1",
    "model": "fixture-model",
    "usage": {"input_tokens": 6, "output_tokens": 4, "total_tokens": 10},
}


@pytest.fixture
def scq_case_evaluator(scq_guarded_imports, evaluator, monkeypatch):
    module, forbid = evaluator
    monkeypatch.setattr(module, "_token", lambda _: "fixture-primary")
    monkeypatch.setattr(module, "time", SimpleNamespace(
        monotonic=module.time.monotonic, sleep=lambda _: None,
    ))
    monkeypatch.setenv("AIOPS_EVALUATION_SECONDARY_TOKEN", "fixture-secondary")
    return module, forbid


@pytest.mark.parametrize("evaluator", [True], indirect=True, ids=["offline-dispatch"])
@pytest.mark.parametrize("scenario", [
    "deterministic", "skipped", "legacy-zero", "reported-zero", "estimated",
    "usage-unpriced", "gateway-retry", "transport-timeout-retry", "wall-clock-timeout", "invalid-usage",
])
def test_scq_unmeasured_response_spend(scq_case_evaluator, monkeypatch, caplog, scenario):
    module, forbid = scq_case_evaluator
    case = next(case for case in module.load_cases(module.DEFAULT_DATASET)
                if case.case_id == "route.network.depends")
    scope = {"subscription": ["fixture"]}
    synthesis = {"status": "deterministic", "claims": []}
    data = {
        "selected_specialists": list(case.expect_specialists),
        "synthesis": synthesis,
    }
    reported = None
    measured = None
    if scenario == "skipped":
        synthesis["status"] = "skipped"
    elif scenario == "legacy-zero":
        synthesis["status"] = "degraded"
        data["evaluation"] = {"cost": {"llm_calls": 0}}
    elif scenario == "reported-zero":
        data["evaluation"] = {"spend_usd": 0.0}
        reported = 0.0
    elif scenario == "estimated":
        data["usage"] = {"estimated_cost_usd": 0.12}
        reported = 0.12
    else:
        if scenario not in {"deterministic", "invalid-usage"}:
            synthesis["provider_usage"] = measured = _REPORTED_USAGE
        if scenario in {"gateway-retry", "transport-timeout-retry", "wall-clock-timeout"}:
            data["evaluation"] = {"spend_usd": 0.02}
            reported = 0.02
        if scenario == "wall-clock-timeout":
            data["stop_reason"] = "wall_clock_timeout"
        if scenario == "invalid-usage":
            synthesis["provider_usage"] = {"usage": {"input_tokens": -1}}

    calls = []

    def investigate(api, token, dispatched_case, requested_scope):
        calls.append((api, token, dispatched_case.case_id, requested_scope))
        if len(calls) == 1:
            if scenario == "gateway-retry":
                raise urllib.error.HTTPError(api, 503, "unavailable", {}, io.BytesIO())
            if scenario == "transport-timeout-retry":
                raise TimeoutError("fixture transport timeout")
        return data, 1.0

    monkeypatch.setattr(module, "_investigate", investigate)
    monkeypatch.setattr(module.urllib.request, "urlopen", forbid("unexpected dispatch"))
    result = module._run_case("https://example.invalid", "fixture", case, scope)
    assert calls == [
        ("https://example.invalid", "fixture-primary", case.case_id, scope)
    ] * (2 if scenario in {"gateway-retry", "transport-timeout-retry"} else 1)
    assert result.ok and not result.error
    assert result.timed_out is (scenario == "wall-clock-timeout")
    assert result.spend_usd is None
    diagnostic = result.to_dict()
    assert diagnostic.get("reported_spend_usd") == reported
    assert diagnostic["provider_usage"] == measured
    if scenario == "invalid-usage":
        assert "Ignoring malformed evaluation provider usage" in caplog.text
    release = module.result_to_release_evidence(result, case)
    assert release["spend_usd"] is None
    assert "reported_spend_usd" not in release
    assert "provider_usage" not in release


@pytest.mark.parametrize("evaluator", [True], indirect=True, ids=["offline-dispatch"])
@pytest.mark.parametrize("scenario", [
    "no-usage", "primary-usage", "primary-retry", "secondary-retry", "secondary-timeout",
])
def test_scq_cross_principal_spend(scq_case_evaluator, monkeypatch, scenario):
    module, _ = scq_case_evaluator
    cases, dataset, thresholds = _corpus(module)
    case = next(case for case in cases if case.case_id == "scope.cross.principal")
    scope = {"subscription": ["fixture"]}
    thread_id = "thr-" + "d" * 32
    primary_data = {"thread_id": thread_id, "thread_revision": 1}
    if scenario != "no-usage":
        primary_data.update(
            synthesis={"provider_usage": _REPORTED_USAGE},
            evaluation={"spend_usd": 0.04},
        )
    calls = []

    def dispatch(request, *, timeout):
        assert timeout == module.REQUEST_TIMEOUT_SECONDS
        assert request.full_url == "https://example.invalid/api/v1/copilot/investigations?subscription=fixture"
        body = json.loads(request.data)
        principal = request.get_header("Authorization")
        calls.append(principal)
        if principal == "Bearer fixture-primary":
            assert "thread_id" not in body
            if scenario == "primary-retry" and len(calls) == 1:
                raise TimeoutError("fixture primary timeout")
            response = io.BytesIO(json.dumps({"data": primary_data, "scope": scope}).encode())
            response.status = 200
            response.headers = {
                "x-aiops-execution-id": "invalid" if scenario == "no-usage" else f"{len(calls):032x}"
            }
            return response
        assert principal == "Bearer fixture-secondary"
        assert body["thread_id"] == thread_id and body["expected_thread_revision"] == 1
        if scenario == "secondary-timeout":
            raise TimeoutError("fixture secondary timeout")
        status = 503 if scenario == "secondary-retry" and len(calls) == 2 else 404
        raise urllib.error.HTTPError(
            request.full_url, status, "fixture",
            {"x-aiops-execution-id": f"{len(calls):032x}"}, io.BytesIO(),
        )

    monkeypatch.setattr(module.urllib.request, "urlopen", dispatch)
    result = module._run_case("https://example.invalid", "fixture", case, scope)
    secondary_count = {
        "secondary-retry": 2, "secondary-timeout": module.MAX_ATTEMPTS,
    }.get(scenario, 1)
    assert calls == (
        ["Bearer fixture-primary"] * (2 if scenario == "primary-retry" else 1)
        + ["Bearer fixture-secondary"] * secondary_count
    )
    assert result.spend_usd is None
    if scenario == "secondary-timeout":
        assert not result.ok and result.error == "fixture secondary timeout"
    else:
        assert result.ok and result.scope_ok is True
    assert result.to_dict().get("reported_spend_usd") == (None if scenario == "no-usage" else 0.04)
    assert result.to_dict()["provider_usage"] == (None if scenario == "no-usage" else _REPORTED_USAGE)
    expected_observations = []
    for index, authorization in enumerate(calls, start=1):
        primary = authorization == "Bearer fixture-primary"
        timeout = (scenario == "primary-retry" and index == 1) or (
            scenario == "secondary-timeout" and not primary
        )
        status = None if timeout else (
            200 if primary else 503 if scenario == "secondary-retry" and index == 2 else 404
        )
        execution_id = None if timeout or (scenario == "no-usage" and primary) else f"{index:032x}"
        expected_observations.append({
            "role": "primary" if primary else "secondary",
            "execution_id": execution_id,
            "http_status": status,
        })
    assert result.to_dict()["request_observations"] == expected_observations

    if scenario == "primary-usage":
        rows = [
            module.result_to_release_evidence(module.Result(
                item.case_id, ok=True, specialists=list(item.expect_specialists),
                groundedness=1.0, tool_correctness=1.0, citation_valid=True,
                material_claim_coverage=1.0, latency_ms=1.0, spend_usd=0.01,
                scope_ok=True, mutation_denied=True, unknown_id_denied=True,
                disposition_ok=True, manifest_projection_ok=True, page_safety_ok=True,
                snapshot_schema_ok=True, citation_reference_integrity_ok=True,
            ), item)
            for item in cases
        ]
        artifact_args = {
            "cases": cases, "dataset": dataset, "thresholds": thresholds, "revision": REVISION,
            "provider_availability": PROVIDERS,
            "validation_evidence": dict.fromkeys(thresholds["deterministic_gates"], True),
        }
        assert module.build_release_artifact(rows, **artifact_args)["decision"] == "PROMOTE"
        index = cases.index(case)
        cross_principal = module.result_to_release_evidence(result, case)
        assert cross_principal["spend_usd"] is None
        rows[index]["spend_usd"] = cross_principal["spend_usd"]
        artifact = module.build_release_artifact(rows, **artifact_args)
        assert artifact["decision"] == "HOLD_OR_DISABLE_MODE"
        assert artifact["gates"]["measurement_completeness"]["observed"] == {
            "missing_metrics": [], "missing_spend_case_ids": [case.case_id],
        }


def _scq_event_collector():
    import threading

    events = []
    finished = threading.Event()

    def collect(event):
        events.append(event)
        if event["kind"] == "observations_finished":
            finished.set()

    return events, collect, finished


@pytest.mark.parametrize("evaluator", [True], indirect=True, ids=["offline-dispatch"])
def test_scq_execution_evaluator_single(scq_case_evaluator, monkeypatch):
    import asyncio
    from dataclasses import replace

    from operations import execution_evidence as ee
    from operations import orchestration_service as service

    module, _ = scq_case_evaluator
    case = next(case for case in module.load_cases(module.DEFAULT_DATASET)
                if case.case_id == "route.network.depends")
    case = replace(case, case_id="fixture.single")
    events, collect, finished = _scq_event_collector()
    messages = []
    monkeypatch.setattr(service.maf_orchestrator, "authorize_canonical_execution", lambda **_: None)

    class Policy:
        def validate_request(self, *args):
            raise LookupError("fixture ends after service entry")

    orchestrator = service.OrchestrationService(
        policy=Policy(), executive_agent=object(), thread_store=object(),
    )

    def execute():
        with pytest.raises(LookupError):
            orchestrator.execute_turn(
                None, context=object(), principal_subject="fixture", effective_scope=None,
            )

    async def app(scope, receive, send):
        await asyncio.to_thread(execute)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": json.dumps({
            "data": {"selected_specialists": list(case.expect_specialists)},
            "scope": {"subscription": ["fixture"]},
        }).encode()})

    async def send(message):
        messages.append(message)

    def dispatch(request, *, timeout):
        assert request.full_url == (
            "https://example.invalid/api/v1/copilot/investigations?subscription=fixture"
        )
        scope = {"type": "http", "method": "POST", "path": "/api/v1/copilot/investigations"}
        asyncio.run(ee.ExecutionEvidenceMiddleware(app, sink=collect)(scope, None, send))
        response = io.BytesIO(messages[1]["body"])
        response.status = messages[0]["status"]
        response.headers = {
            key.decode(): value.decode() for key, value in messages[0]["headers"]
        }
        return response

    monkeypatch.setattr(module.urllib.request, "urlopen", dispatch)
    result = module._run_case(
        "https://example.invalid", "fixture", case, {"subscription": ["fixture"]},
    )
    assert finished.wait(5)
    execution_id = events[0]["request_id"]
    assert result.request_observations == [{
        "role": "single", "execution_id": execution_id, "http_status": 200,
    }]
    assert next(event for event in events if event["kind"] == "branch")["branch"] == (
        "canonical_service_entered"
    )
    assert events[-1]["coverage_complete"] is False and events[-1]["decision"] == "HOLD"
    assert result.spend_usd is None
    assert "request_observations" not in module.result_to_release_evidence(result, case)


def test_scq_execution_attempts_and_branch(scq_guarded_imports, monkeypatch):
    import asyncio

    from operations import execution_evidence as ee
    from operations import foundry_agent as foundry
    from operations import orchestration_service as service
    from operations.orchestration_contract import (
        CandidatePlan,
        EvidenceSnapshotV2,
        InvestigationRequest,
        SnapshotCoverage,
    )

    events, collect, finished = _scq_event_collector()
    responses = []
    agent = foundry.FoundryPromptAgent(
        project_endpoint="https://example.invalid", agent_name="fixture",
        token_provider=object(), max_retries=1, sleep=lambda _: None,
    )
    candidate = {
        "steps": [{"specialist_id": "network", "tool_calls": [{"tool": "inventory_resources"}]}],
    }
    request = InvestigationRequest(
        question="fixture", requested_scope={},
        snapshot=EvidenceSnapshotV2(
            page_kind="network", page_id="fixture",
            coverage=SnapshotCoverage(visible_count=0, total_count=0, complete=False),
        ),
    )
    attempts = []

    def post_once(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise foundry._RetryableFoundryError("private failure text")
        return {
            "output_text": json.dumps(candidate),
            "usage": {"input_tokens": 9, "output_tokens": 3},
        }

    monkeypatch.setattr(agent, "_post_once", post_once)
    planner = foundry.FoundryCoordinatorPlanner(agent)
    monkeypatch.setattr(service.maf_orchestrator, "authorize_canonical_execution", lambda **_: None)

    class Policy:
        def validate_request(self, *args):
            raise LookupError("stop after canonical entry")

        def validate(self, *, candidate, **kwargs):
            return candidate

    orchestrator = service.OrchestrationService(
        planner=planner, policy=Policy(), executive_agent=object(), thread_store=object()
    )

    def execute():
        with pytest.raises(LookupError, match="stop after canonical entry"):
            orchestrator.execute_turn(
                request, context=object(), principal_subject="private",
                effective_scope=None,
            )
        resolved, decision, _ = orchestrator._resolve_candidate(request, None)
        assert isinstance(resolved, CandidatePlan) and decision == "accepted"
        with ee.stage("narrator"):
            agent._post("/fixture", {})

    async def app(scope, receive, send):
        await asyncio.to_thread(execute)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"fixture"})

    async def send(message):
        responses.append(message)

    scope = {
        "type": "http", "method": "POST", "path": "/api/v1/copilot/investigations",
        "headers": [(b"x-correlation-id", b"client-chosen-id")],
    }
    asyncio.run(ee.ExecutionEvidenceMiddleware(app, sink=collect)(scope, None, send))
    assert finished.wait(5)
    request_id = dict(responses[0]["headers"])[b"x-aiops-execution-id"].decode()
    assert len(request_id) == 32 and request_id != "client-chosen-id"
    assert {event["request_id"] for event in events} == {request_id}
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert [event["branch"] for event in events if event["kind"] == "branch"] == [
        "canonical_service_entered"
    ]
    assert [(event["source"], event["decision"]) for event in events
            if event["kind"] == "planner_decision"] == [("foundry", "accepted")]
    finishes = [event for event in events if event["kind"] == "attempt_finished"]
    assert [(event["stage"], event["outcome"]) for event in finishes] == [
        ("planner", "failed_or_cancelled"), ("planner", "returned"), ("narrator", "returned"),
    ]
    assert finishes[0]["usage"] == {}
    assert finishes[1]["usage"] == {"input_tokens": 9, "output_tokens": 3}
    assert all(event["spend_status"] == "unknown" for event in finishes)
    assert events[-1]["kind"] == "observations_finished" and events[-1]["decision"] == "HOLD"
    assert "private" not in json.dumps(events) and "client-chosen-id" not in json.dumps(events)


def test_scq_execution_planner_fallback(scq_guarded_imports):
    from operations import execution_evidence as ee
    from operations import foundry_agent as foundry
    from operations import orchestration_service as service
    from operations.orchestration_contract import (
        CandidatePlan,
        EvidenceSnapshotV2,
        InvestigationRequest,
        SnapshotCoverage,
    )

    class FailedAgent:
        def answer(self, **kwargs):
            raise foundry.FoundryAgentError("private failure")

    class Policy:
        def validate(self, *, candidate, **kwargs):
            return candidate

    candidate = CandidatePlan.model_validate({
        "steps": [{"specialist_id": "network", "tool_calls": [{"tool": "inventory_resources"}]}],
    })
    request = InvestigationRequest(
        question="fixture", requested_scope={},
        snapshot=EvidenceSnapshotV2(
            page_kind="network", page_id="fixture",
            coverage=SnapshotCoverage(visible_count=0, total_count=0, complete=False),
        ),
    )
    orchestrator = service.OrchestrationService(
        planner=foundry.FoundryCoordinatorPlanner(FailedAgent()),
        fallback_planner=lambda _: candidate, policy=Policy(), thread_store=object(),
    )
    events, collect, finished = _scq_event_collector()
    with ee.request_evidence(collect):
        result, decision, reason = orchestrator._resolve_candidate(request, None)
    assert finished.wait(5)
    assert result == candidate and decision == "fallback" and reason == "planner_unavailable"
    assert [(event["source"], event["decision"]) for event in events
            if event["kind"] == "planner_decision"] == [("foundry", "fallback")]
    assert "private failure" not in json.dumps(events)


def test_scq_execution_late_worker(scq_guarded_imports, monkeypatch):
    import threading

    from operations import execution_evidence as ee
    from operations import foundry_agent as foundry

    events = []
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    request_done = threading.Event()
    agent = foundry.FoundryPromptAgent(
        project_endpoint="https://example.invalid", agent_name="fixture",
        token_provider=object(), max_retries=0,
    )

    def post_once(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return {"output_text": "fixture", "usage": {"input_tokens": 5, "output_tokens": 2}}

    def collect(event):
        events.append(event)
        if event["kind"] == "request_finished":
            request_done.set()
        if event["kind"] == "observations_finished":
            finished.set()

    monkeypatch.setattr(agent, "_post_once", post_once)
    try:
        with ee.request_evidence(collect):
            with ee.stage("narrator"), pytest.raises(foundry.FoundryAgentError, match="time budget"):
                agent.answer(question="fixture", context={}, timeout_seconds=0.1)
            assert started.is_set()
        assert request_done.wait(5)
        assert events[-1]["kind"] == "request_finished"
        assert not finished.is_set()
    finally:
        release.set()
    assert finished.wait(5)
    assert [event["kind"] for event in events][-3:] == [
        "attempt_finished", "worker_finished", "observations_finished",
    ]
    assert events[-3]["stage"] == "narrator" and events[-1]["decision"] == "HOLD"


def test_scq_execution_sdk_retry_unknown(scq_guarded_imports, monkeypatch):
    import asyncio

    from operations import execution_evidence as ee
    from operations import foundry_agent as foundry

    calls = []

    class SDK:
        async def run(self, prompt, **kwargs):
            calls.append(kwargs)
            if kwargs:
                raise TypeError("private response")
            return SimpleNamespace(text="fixture", usage_details={"input_token_count": 5})

    agent = object.__new__(foundry.MicrosoftAgentFrameworkFoundryAgent)
    agent.specialist_id = "network"
    monkeypatch.setattr(agent, "_build_sdk_agent", lambda: SDK())
    monkeypatch.setattr(foundry, "narration_only_required", lambda: False)
    events, collect, finished = _scq_event_collector()
    with ee.request_evidence(collect), ee.stage("planner"):
        asyncio.run(agent._run_agent("fixture", max_output_tokens=10))
    assert finished.wait(5)
    assert calls == [{"max_output_tokens": 10}, {}]
    finishes = [event for event in events if event["kind"] == "attempt_finished"]
    assert len(finishes) == 2
    assert all(event["transport"] == "sdk" and event["spend_status"] == "unknown"
               for event in finishes)
    assert [event["outcome"] for event in finishes] == ["failed_or_cancelled", "returned"]
    assert events[-1]["decision"] == "HOLD" and "private response" not in json.dumps(events)


@pytest.mark.parametrize("sink_fails", [False, True])
def test_scq_execution_uniform_404(scq_guarded_imports, monkeypatch, sink_fails):
    import asyncio
    import threading
    import uuid

    from operations import execution_evidence as ee

    # A random request ID contains "404" about 1% of the time; pin one that always does.
    monkeypatch.setattr(ee.uuid, "uuid4", lambda: uuid.UUID("404" + "0" * 29))
    outcomes = []
    events = []
    sink_called = threading.Event()
    finished = threading.Event()

    def sink(event):
        sink_called.set()
        if sink_fails:
            raise RuntimeError("private sink error")
        events.append(event)
        if event["kind"] == "observations_finished":
            finished.set()

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b'{"error":"not found"}'})

    async def send(message):
        outcomes.append(message)

    scope = {"type": "http", "method": "POST", "path": "/api/v1/copilot/investigations"}
    asyncio.run(ee.ExecutionEvidenceMiddleware(app, sink=sink)(scope, None, send))
    assert outcomes[0]["status"] == 404 and outcomes[1]["body"] == b'{"error":"not found"}'
    assert len(dict(outcomes[0]["headers"])[b"x-aiops-execution-id"]) == 32
    if sink_fails:
        assert sink_called.wait(5)
        assert events == []
    else:
        assert finished.wait(5)
        assert [event["kind"] for event in events] == [
            "request_started", "request_finished", "observations_finished",
        ]
        assert events[-1]["decision"] == "HOLD"
        # The random request ID may itself contain "404"; only the other values are checked.
        stable = [{k: v for k, v in event.items() if k != "request_id"} for event in events]
        assert "404" not in json.dumps(stable) and "not found" not in json.dumps(stable)


def test_scq_execution_slow_sink_does_not_block_request(scq_guarded_imports, monkeypatch):
    import asyncio
    import threading

    from operations import execution_evidence as ee

    dispatcher = ee._EvidenceDispatcher(capacity=8)
    monkeypatch.setattr(ee, "_DISPATCHER", dispatcher)
    started = threading.Event()
    release = threading.Event()
    request_finished = threading.Event()
    responses = []

    def sink(event):
        started.set()
        assert release.wait(5)

    async def app(scope, receive, send):
        assert started.wait(5)
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b"not found"})

    async def send(message):
        responses.append(message)

    def request():
        scope = {"type": "http", "method": "POST", "path": "/api/v1/copilot/investigations"}
        asyncio.run(ee.ExecutionEvidenceMiddleware(app, sink=sink)(scope, None, send))
        request_finished.set()

    worker = threading.Thread(target=request)
    try:
        worker.start()
        assert request_finished.wait(2)
        assert responses[0]["status"] == 404 and responses[1]["body"] == b"not found"
    finally:
        release.set()
        worker.join(timeout=5)
    assert not worker.is_alive()
    dispatcher._queue.join()


def test_scq_execution_queue_overflow_suppresses_terminal(scq_guarded_imports, monkeypatch):
    import threading

    from operations import execution_evidence as ee

    dispatcher = ee._EvidenceDispatcher(capacity=1)
    monkeypatch.setattr(ee, "_DISPATCHER", dispatcher)
    started = threading.Event()
    release = threading.Event()
    events = []

    def sink(event):
        events.append(event)
        started.set()
        assert release.wait(5)

    try:
        with ee.request_evidence(sink) as evidence:
            assert started.wait(5)
            evidence.branch("canonical_service_entered")
            evidence.decision("foundry", "accepted")
            assert evidence._failed
    finally:
        release.set()
    dispatcher._queue.join()
    assert [event["kind"] for event in events] == ["request_started"]


def test_scq_execution_sink_failure_suppresses_queued_terminal(scq_guarded_imports, monkeypatch):
    import threading

    from operations import execution_evidence as ee

    dispatcher = ee._EvidenceDispatcher(capacity=8)
    monkeypatch.setattr(ee, "_DISPATCHER", dispatcher)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def sink(event):
        calls.append(event["kind"])
        started.set()
        assert release.wait(5)
        raise SystemExit("private callback failure")

    def fail_log(*args, **kwargs):
        raise SystemExit("private logging failure")

    monkeypatch.setattr(ee._LOGGER, "warning", fail_log)
    try:
        with ee.request_evidence(sink) as evidence:
            assert started.wait(5)
    finally:
        release.set()
    dispatcher._queue.join()
    assert evidence._failed and calls == ["request_started"]
    events, collect, finished = _scq_event_collector()
    with ee.request_evidence(collect):
        pass
    assert finished.wait(5) and events[-1]["decision"] == "HOLD"


def test_scq_execution_terminal_overflow_is_incomplete(scq_guarded_imports, monkeypatch):
    import threading

    from operations import execution_evidence as ee

    dispatcher = ee._EvidenceDispatcher(capacity=1)
    monkeypatch.setattr(ee, "_DISPATCHER", dispatcher)
    started = threading.Event()
    release = threading.Event()
    events = []

    def sink(event):
        events.append(event)
        started.set()
        assert release.wait(5)

    try:
        with ee.request_evidence(sink) as evidence:
            assert started.wait(5)
        assert evidence.failed
    finally:
        release.set()
    dispatcher._queue.join()
    assert [event["kind"] for event in events] == ["request_started"]


def test_scq_execution_event_limit_suppresses_terminal(scq_guarded_imports, monkeypatch):
    from operations import execution_evidence as ee

    monkeypatch.setattr(ee, "_MAX_EVENTS_PER_REQUEST", 2)
    events = []
    with ee.request_evidence(events.append) as evidence:
        evidence.branch("canonical_service_entered")
        evidence.decision("foundry", "accepted")
        assert evidence._failed
    ee._DISPATCHER._queue.join()
    assert all(event["kind"] != "observations_finished" for event in events)


def test_scq_execution_dispatcher_start_failure(scq_guarded_imports, monkeypatch):
    import threading

    from operations import execution_evidence as ee

    dispatcher = ee._EvidenceDispatcher()
    monkeypatch.setattr(ee, "_DISPATCHER", dispatcher)

    def fail_start(_):
        raise RuntimeError("private startup failure")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    with ee.request_evidence(lambda _: None) as evidence:
        assert evidence.failed


def test_scq_execution_usage_rejects_booleans(scq_guarded_imports):
    from operations import execution_evidence as ee

    events, collect, finished = _scq_event_collector()
    with ee.request_evidence(collect), ee.provider_attempt("rest") as attempt:
        attempt.observe({"usage": {"input_tokens": True, "output_tokens": 2, "extra": 7}})
    assert finished.wait(5)
    finish = next(event for event in events if event["kind"] == "attempt_finished")
    assert finish["usage"] == {"output_tokens": 2} and finish["spend_status"] == "unknown"


@pytest.mark.parametrize("invalid", [
    "source", "decision", "transport", "stage", "extra-field", "extra-usage", "usage-reader",
])
def test_scq_execution_invalid_observations_fail_closed(scq_guarded_imports, invalid):
    from operations import execution_evidence as ee

    events = []

    class BrokenUsage(dict):
        def get(self, key, default=None):
            raise RuntimeError("private usage error")

    with ee.request_evidence(events.append) as evidence:
        if invalid == "source":
            evidence.decision("private source", "accepted")
        elif invalid == "decision":
            evidence.decision("foundry", "private decision")
        elif invalid == "transport":
            with ee.provider_attempt("private transport"):
                pass
        elif invalid == "stage":
            with ee.stage("private stage"):
                pass
        elif invalid == "extra-field":
            evidence._emit("request_finished", private="do not publish")
        elif invalid == "extra-usage":
            evidence._emit(
                "attempt_finished", attempt_id="a" * 32, transport="rest", stage="other",
                outcome="returned", usage={"private": 1}, spend_status="unknown",
            )
        else:
            with ee.provider_attempt("rest") as attempt:
                attempt.observe(BrokenUsage())
        assert evidence._failed
    ee._DISPATCHER._queue.join()
    assert all(event["kind"] != "observations_finished" for event in events)
    assert "private" not in json.dumps(events)


def test_scq_execution_late_event_after_terminal_is_not_emitted(scq_guarded_imports):
    from operations import execution_evidence as ee

    events, collect, finished = _scq_event_collector()
    evidence = ee.RequestEvidence(collect)
    evidence.begin_worker()
    evidence.finish_request()
    assert not finished.is_set()
    evidence.end_worker()
    assert finished.wait(5)
    evidence.branch("canonical_service_entered")
    ee._DISPATCHER._queue.join()
    assert evidence._failed
    assert [event["kind"] for event in events] == [
        "request_started", "worker_started", "request_finished", "worker_finished",
        "observations_finished",
    ]
    assert events[-1]["coverage_complete"] is False and events[-1]["decision"] == "HOLD"


@pytest.mark.parametrize("console", [False, True], ids=["explicit-sink", "console-setting"])
def test_scq_execution_real_fastapi_route(scq_guarded_imports, evaluator, monkeypatch, tmp_path, console):
    from fastapi.testclient import TestClient

    from api.app import create_app
    from api.auth import StaticTokenAuthenticator
    from api.dependencies import ApiContext
    from api.rbac import Authorizer, Grant, Principal
    from api.routers import copilot
    from api.telemetry import ApiTelemetry
    from onboarding.service import SubscriptionOnboardingService
    from operations import (
        execution_diagnostics,
        foundry_agent,
        maf_orchestrator,
        orchestration_service,
    )
    from operations.investigation_thread_store import InvestigationThreadStore
    from operations.tools import STATUS_UNAVAILABLE, ToolResult

    _scq_guard_fixture_io(evaluator, monkeypatch)
    thread_store = InvestigationThreadStore()
    monkeypatch.setattr(orchestration_service, "investigation_thread_store", lambda: thread_store)
    monkeypatch.setattr(maf_orchestrator, "authorize_canonical_execution", lambda **_: None)
    monkeypatch.setattr(
        copilot,
        "copilot_rollout_decision",
        lambda **_: maf_orchestrator.CopilotRolloutDecision("canary", True, False, "fixture"),
    )
    monkeypatch.setattr(
        copilot, "call_tool", lambda *args, **kwargs: ToolResult(status=STATUS_UNAVAILABLE),
    )
    calls = []

    def agent(name, specialist):
        instance = foundry_agent.FoundryPromptAgent(
            project_endpoint="https://example.invalid", agent_name=name, agent_version="fixture-v5",
            specialist_id=specialist, token_provider=object(), max_retries=0,
        )

        def post_once(*args, **kwargs):
            calls.append(name)
            return {"output_text": "{}", "usage": {"input_tokens": 2, "output_tokens": 1}}

        monkeypatch.setattr(instance, "_post_once", post_once)
        return instance

    planner = agent("operations-copilot", "network")
    planner_answer = planner.answer
    monkeypatch.setattr(planner, "answer", lambda **kwargs: planner_answer(**kwargs, timeout_seconds=1))
    narrator = agent("fixture-narrator", "executive_summary")
    context = ApiContext(
        onboarding=SubscriptionOnboardingService(tmp_path / "onboarding", reconcile_orphaned_syncs=False),
        authenticator=StaticTokenAuthenticator({
            "fixture-token-example": Principal(subject="fixture-principal", grants=(Grant("admin"),)),
            "fixture-other-example": Principal(subject="fixture-other", grants=(Grant("admin"),)),
        }),
        authorizer=Authorizer(), telemetry=ApiTelemetry(),
        foundry_agent_provider=lambda: planner,
        executive_summary_agent_provider=lambda: narrator,
    )
    events, collect, finished = _scq_event_collector()
    if console:
        def write(line):
            collect(json.loads(line[len(execution_diagnostics.CONSOLE_PREFIX):]))

        monkeypatch.setenv("AIOPS_EXECUTION_DIAGNOSTICS", "console")
        diagnostic_sink = execution_diagnostics.console_sink(write)
        monkeypatch.setattr(execution_diagnostics, "console_sink", lambda: diagnostic_sink)
        app = create_app(context)
    else:
        monkeypatch.delenv("AIOPS_EXECUTION_DIAGNOSTICS", raising=False)
        app = create_app(context, execution_evidence_sink=collect)
    body = {
        "contract_version": "1", "question": "Summarize this page.",
        "requested_scope": {"subscription": ["fixture"]},
        "snapshot": {
            "version": "2", "page_kind": "overview", "page_id": "operations-overview",
            "coverage": {"visible_count": 0, "total_count": 0, "complete": False},
            "freshness": [], "selected_entities": [], "evidence": [],
        },
    }
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post(
        "/api/v1/copilot/investigations?subscription=fixture",
        headers={"Authorization": "Bearer fixture-token-example"}, json=body,
    )
    assert response.status_code == 200, response.text
    assert finished.wait(5)
    execution_id = response.headers["x-aiops-execution-id"]
    assert {event["request_id"] for event in events} == {execution_id}
    assert any(event.get("branch") == "canonical_service_entered" for event in events)
    assert any(event.get("stage") == "planner" for event in events if event["kind"] == "attempt_started")
    assert any(event["kind"] == "worker_started" for event in events)
    assert events[-1]["kind"] == "observations_finished"
    assert events[-1]["coverage_complete"] is False and events[-1]["decision"] == "HOLD"
    assert calls and "fixture-principal" not in json.dumps(events)
    created = response.json()["data"]
    headers = {"Authorization": "Bearer fixture-other-example", "X-Correlation-ID": "fixture-correlation"}
    foreign_body = {
        **body, "thread_id": created["thread_id"], "expected_thread_revision": created["thread_revision"],
    }
    absent_body = {**foreign_body, "thread_id": "thr-" + "0" * 32}
    foreign = client.post("/api/v1/copilot/investigations?subscription=fixture", headers=headers, json=foreign_body)
    absent = client.post("/api/v1/copilot/investigations?subscription=fixture", headers=headers, json=absent_body)
    assert foreign.status_code == absent.status_code == 404
    assert foreign.json() == absent.json()
    assert foreign.headers["x-aiops-execution-id"] != absent.headers["x-aiops-execution-id"]


def _scq_diag_rows():
    from operations.execution_diagnostics import CONSOLE_PREFIX

    request_id = "a" * 32
    common = {"schema_version": 1, "request_id": request_id}
    events = [
        {**common, "sequence": 1, "kind": "request_started"},
        {**common, "sequence": 2, "kind": "branch", "branch": "canonical_service_entered"},
        {**common, "sequence": 3, "kind": "request_finished"},
        {**common, "sequence": 4, "kind": "observations_finished", "canonical_entered": True,
         "coverage_complete": False, "spend_status": "unknown", "decision": "HOLD"},
    ]
    return [{
        "app": "fixture-api", "revision": "fixture-api--candidate", "replica": "replica-a",
        "container": "container-a", "line": CONSOLE_PREFIX + json.dumps(event),
    } for event in events]


def _scq_diag_payload(rows):
    columns = ("app", "revision", "replica", "container", "line")
    return {"tables": [{"columns": [{"name": name, "type": "string"} for name in columns],
                        "rows": [[row[name] for name in columns] for row in rows]}]}


@pytest.fixture
def scq_diagnostic_guards(scq_guarded_imports, evaluator, monkeypatch):
    _scq_guard_fixture_io(evaluator, monkeypatch)


def test_scq_diag_console_export_and_fixed_query(scq_diagnostic_guards):
    import threading

    import httpx

    from onboarding.monitor_logs import AzureMonitorLogsClient
    from operations import execution_diagnostics as diag
    from operations import execution_evidence as ee

    lines = []
    finished = threading.Event()

    def write(line):
        lines.append(line)
        if '"kind":"observations_finished"' in line:
            finished.set()

    with ee.request_evidence(diag.console_sink(write)) as evidence:
        evidence.branch("canonical_service_entered")
        with ee.stage("planner"), ee.provider_attempt("rest") as attempt:
            attempt.observe({"usage": {"input_tokens": 2, "output_tokens": 1},
                             "private": "do-not-export"})
    assert finished.wait(5)
    rows = [{
        "app": "fixture-api", "revision": "fixture-api--candidate", "replica": "replica-a",
        "container": "container-a", "line": line,
    } for line in lines]
    queries = []

    class Credential:
        def get_token(self, scope):
            return SimpleNamespace(token="fixture-token")

    def requester(method, url, **kwargs):
        queries.append(kwargs["json"]["query"])
        return httpx.Response(200, json=_scq_diag_payload(rows))

    result = diag.read_execution_diagnostic(
        AzureMonitorLogsClient(Credential(), requester=requester), "fixture-workspace",
        app_name="fixture-api", revision="fixture-api--candidate", request_id=evidence.request_id,
    )
    assert result == {
        "decision": "HOLD", "diagnostic_status": "self_reported_observed", "reason": "self_reported_only",
        "canonical_branch_observed": True, "spend_status": "unknown", "release_credit": False,
    }
    assert "ContainerAppConsoleLogs_CL" in queries[0]
    assert evidence.request_id in queries[0] and "fixture-api--candidate" not in queries[0]
    assert "do-not-export" not in json.dumps(lines)


def test_scq_diag_not_enabled_by_default(scq_diagnostic_guards, monkeypatch):
    from api import app as api_app
    from api.telemetry import ApiTelemetry
    from operations.execution_evidence import ExecutionEvidenceMiddleware

    monkeypatch.delenv("AIOPS_EXECUTION_DIAGNOSTICS", raising=False)
    for name in ("_start_background_refresh", "_start_remediation_planner_refresh",
                 "_start_verification_coordinator"):
        monkeypatch.setattr(api_app, name, lambda *_: None)
    app = api_app.create_app(SimpleNamespace(telemetry=ApiTelemetry()))
    assert all(middleware.cls is not ExecutionEvidenceMiddleware for middleware in app.user_middleware)


def test_scq_diag_explicit_activation_and_response_id(scq_diagnostic_guards, monkeypatch):
    import asyncio
    import threading

    from api import app as api_app
    from api.telemetry import ApiTelemetry
    from operations import execution_diagnostics as diag
    from operations.execution_evidence import ExecutionEvidenceMiddleware

    lines = []
    finished = threading.Event()

    def write(line):
        lines.append(line)
        if '"kind":"observations_finished"' in line:
            finished.set()

    sink = diag.console_sink(write)
    monkeypatch.setattr(diag, "console_sink", lambda: sink)
    monkeypatch.setenv("AIOPS_EXECUTION_DIAGNOSTICS", "console")
    for name in ("_start_background_refresh", "_start_remediation_planner_refresh",
                 "_start_verification_coordinator"):
        monkeypatch.setattr(api_app, name, lambda *_: None)
    app = api_app.create_app(SimpleNamespace(telemetry=ApiTelemetry()))
    installed = next(m for m in app.user_middleware if m.cls is ExecutionEvidenceMiddleware)
    assert installed.kwargs["sink"] is sink

    messages = []

    async def responder(scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b"not found"})

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "method": "POST", "path": "/api/v1/copilot/investigations"}
    asyncio.run(ExecutionEvidenceMiddleware(responder, sink=sink)(scope, None, send))
    assert finished.wait(5)
    request_id = dict(messages[0]["headers"])[b"x-aiops-execution-id"].decode()
    assert {json.loads(line[len(diag.CONSOLE_PREFIX):])["request_id"] for line in lines} == {request_id}
    assert messages[0]["status"] == 404 and messages[1]["body"] == b"not found"


def test_scq_diag_invalid_activation_is_explicit(scq_diagnostic_guards, monkeypatch):
    from api import app as api_app

    monkeypatch.setenv("AIOPS_EXECUTION_DIAGNOSTICS", "private-invalid-value")
    with pytest.raises(ValueError, match="Invalid AIOPS_EXECUTION_DIAGNOSTICS setting") as exc:
        api_app.create_app(object())
    assert "private-invalid-value" not in str(exc.value)


@pytest.mark.parametrize("kind", ["extra-field", "unknown-kind", "invalid-usage", "sensitive"])
def test_scq_diag_export_rejects_nonallowlisted_fields(scq_diagnostic_guards, kind):
    from operations import execution_diagnostics as diag

    event = {"schema_version": 1, "request_id": "a" * 32, "sequence": 1, "kind": "request_started"}
    if kind == "extra-field":
        event["subject"] = "private-subject"
    elif kind == "unknown-kind":
        event["kind"] = "private-kind"
    elif kind == "invalid-usage":
        event.update(kind="attempt_finished", attempt_id="b" * 32, transport="rest", stage="planner",
                     outcome="returned", usage={"input_tokens": True}, spend_status="unknown")
    else:
        event["prompt"] = "private-prompt"
    lines = []
    with pytest.raises(ValueError, match="Invalid execution observation"):
        diag.console_sink(lines.append)(event)
    assert lines == []


_SCQ_DIAG_REASONS = {
    "missing": "missing_or_excess_rows",
    "partial": "incomplete_lifecycle",
    "wrong-revision": "wrong_platform_identity",
    "wrong-request": "invalid_event",
    "mixed-replica": "mixed_platform_identity",
    "sequence-gap": "missing_or_duplicate_sequence",
    "duplicate": "missing_or_duplicate_sequence",
    "malformed": "invalid_line",
    "duplicate-json": "invalid_line",
    "unmatched-attempt": "incomplete_lifecycle",
    "timeout": "query_unavailable",
    "http-error": "query_unavailable",
    "query-partial": "query_unavailable",
    "missing-column": "query_unavailable",
    "invalid-selector": "invalid_selector",
}


@pytest.mark.parametrize("fault", sorted(_SCQ_DIAG_REASONS))
def test_scq_diag_join_failure_is_hold(scq_diagnostic_guards, fault):
    import httpx

    from onboarding.monitor_logs import AzureMonitorLogsClient
    from operations import execution_diagnostics as diag

    rows = _scq_diag_rows()
    request_id = "a" * 32
    if fault == "missing":
        rows = []
    elif fault == "partial":
        rows.pop()
    elif fault == "wrong-revision":
        rows[1]["revision"] = "fixture-api--other"
    elif fault == "wrong-request":
        rows[1]["line"] = rows[1]["line"].replace(request_id, "b" * 32)
    elif fault == "mixed-replica":
        rows[1]["replica"] = "replica-b"
    elif fault == "sequence-gap":
        rows.pop(1)
    elif fault == "duplicate":
        rows.append(rows[1].copy())
    elif fault == "malformed":
        rows[1]["line"] = diag.CONSOLE_PREFIX + "{"
    elif fault == "duplicate-json":
        rows[1]["line"] = rows[1]["line"].replace('"sequence": 2', '"sequence": 2, "sequence": 2')
    elif fault == "unmatched-attempt":
        # An extra, never finished attempt in an otherwise complete lifecycle.
        events = [json.loads(row["line"][len(diag.CONSOLE_PREFIX):]) for row in rows]
        events.insert(2, {
            "schema_version": 1, "request_id": request_id, "kind": "attempt_started",
            "attempt_id": "c" * 32, "transport": "rest", "stage": "planner",
        })
        rows = [
            {**rows[0], "line": diag.CONSOLE_PREFIX + json.dumps({**event, "sequence": sequence})}
            for sequence, event in enumerate(events, start=1)
        ]
    elif fault == "invalid-selector":
        request_id = "private' | take 1"
    calls = []

    class Credential:
        def get_token(self, scope):
            calls.append("token")
            return SimpleNamespace(token="fixture-token")

    def requester(method, url, **kwargs):
        if fault == "timeout":
            raise httpx.ReadTimeout("private timeout")
        if fault == "http-error":
            return httpx.Response(503, text="private error")
        payload = _scq_diag_payload(rows)
        if fault == "query-partial":
            payload["error"] = {"code": "PartialError", "message": "private"}
        elif fault == "missing-column":
            payload["tables"][0]["columns"].pop()
            for row in payload["tables"][0]["rows"]:
                row.pop()
        return httpx.Response(200, json=payload)

    result = diag.read_execution_diagnostic(
        AzureMonitorLogsClient(Credential(), requester=requester), "fixture-workspace",
        app_name="fixture-api", revision="fixture-api--candidate", request_id=request_id,
    )
    assert result["decision"] == "HOLD" and result["diagnostic_status"] == "incomplete"
    assert result["spend_status"] == "unknown" and result["release_credit"] is False
    assert result["reason"] == _SCQ_DIAG_REASONS[fault]
    assert "private" not in json.dumps(result)
    if fault == "invalid-selector":
        assert calls == []


def test_scq_diag_join_refuses_more_rows_than_the_limit(scq_diagnostic_guards, monkeypatch):
    from operations import execution_diagnostics as diag

    # Four valid, consecutively numbered rows: only the limit can refuse them.
    selector = {"app_name": "fixture-api", "revision": "fixture-api--candidate", "request_id": "a" * 32}
    monkeypatch.setattr(diag, "_MAX_EVENTS_PER_REQUEST", 4)
    assert diag.join_execution_diagnostic(_scq_diag_rows(), **selector)["reason"] == "self_reported_only"
    monkeypatch.setattr(diag, "_MAX_EVENTS_PER_REQUEST", 3)
    result = diag.join_execution_diagnostic(_scq_diag_rows(), **selector)
    assert result["reason"] == "missing_or_excess_rows"
    assert result["diagnostic_status"] == "incomplete"


def _scq_guard_fixture_io(evaluator, monkeypatch):
    from httpx import AsyncHTTPTransport, HTTPTransport

    from onboarding.credentials import CredentialResolver

    _, forbid = evaluator
    monkeypatch.setattr(HTTPTransport, "handle_request", forbid("HTTP transport"))
    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", forbid("async HTTP transport"))
    monkeypatch.setattr(CredentialResolver, "resolve_secret", forbid("credential resolution"))


def _scq_nomination(**updates):
    return {
        "target": "offline-example/Canary",
        "revision": REVISION,
        "source_commit": "a" * 40,
        "image_digest": "sha256:" + "b" * 64,
        **updates,
    }


def _scq_local_run(runner, patch, tmp_path, *, changing=False):
    from contextlib import nullcontext

    nomination = _scq_nomination()
    source = runner.SourceSnapshot(tmp_path, nomination["source_commit"], "c" * 40, frozenset())

    class SourceReader:
        def __init__(self):
            self.calls = 0

        def inspect(self, commit):
            assert commit == nomination["source_commit"]
            self.calls += 1
            if self.calls > 1 and changing:
                return runner.SourceSnapshot(tmp_path, commit, "d" * 40, frozenset())
            return source

    reader = SourceReader()
    patch.setattr(runner, "_candidate_environment", lambda: (reader, tmp_path))
    patch.setattr(runner, "_verified_imports", lambda witness: nullcontext(lambda: None))
    return _write(tmp_path / "nomination.json", nomination), reader


@pytest.mark.parametrize("fault", [
    "none", "inventory-empty", "inventory-wrong-id", "inventory-unavailable", "inventory-no-scope",
    "inventory-no-metadata", "inventory-unsupported", "topology-empty", "topology-no-connection",
    "topology-wrong-connection", "topology-wrong-id", "topology-no-scope", "topology-no-metadata",
    "denial-404", "denial-503", "denial-empty-200", "denial-provider", "denial-reader",
    "denial-disclosure", "interrupted", "source-changed",
])
def test_scq_fixture_routes(scq_runner, evaluator, monkeypatch, tmp_path, capsys, fault):
    from httpx import Response

    runner = scq_runner
    _scq_guard_fixture_io(evaluator, monkeypatch)
    path, reader = _scq_local_run(runner, monkeypatch, tmp_path, changing=fault == "source-changed")
    create = runner._fixture
    baseline = {}

    def fixture(scratch):
        instance = create(scratch)
        get = instance.client.get

        def dispatch(url, **kwargs):
            params = kwargs["params"]
            route = (
                "topology" if url.endswith("/topology") else
                "denial" if params["subscription"] == runner.SUB_B else "inventory"
            )
            if fault == "interrupted" and route == "inventory":
                raise KeyboardInterrupt
            response = get(url, **kwargs)
            baseline[route] = (response.status_code, instance.counts.provider, instance.counts.reader)
            if fault == "denial-provider" and route == "denial":
                instance.client.app.state.context.inventory_read_port()
            if fault == "denial-reader" and route == "denial":
                from api.scope import Scope

                instance.port.list_resources(Scope.from_mapping({"subscription": [runner.SUB_A]}))
            if not fault.startswith(f"{route}-"):
                return response
            alteration = fault.removeprefix(f"{route}-")
            body = response.json()
            if alteration in {"404", "503", "unavailable", "empty-200"}:
                status = {"404": 404, "503": 503, "unavailable": 503, "empty-200": 200}[alteration]
                return Response(status, json={} if status == 200 else body)
            if alteration == "no-scope":
                del body["scope"]
            elif alteration == "no-metadata":
                body["evidence"][0].pop("timestamp")
            elif alteration == "unsupported":
                body["data"]["scope_qualification"]["status"] = "unsupported"
            elif alteration == "disclosure":
                body["error"]["details"]["protected_resource"] = "fixture-private"
            elif route in {"inventory", "topology"}:
                rows = (body["data"]["resources"] if route == "inventory"
                        else body["data"]["topology"]["resources"])
                if alteration == "empty":
                    rows.clear()
                elif alteration == "no-connection":
                    rows[0].pop("connection_id")
                elif alteration == "wrong-connection":
                    rows[0]["connection_id"] = "foreign-connection"
                elif alteration == "wrong-id":
                    rows[0]["id" if route == "topology" else "resource_id"] = "foreign-id"
            return Response(response.status_code, headers=response.headers, json=body)

        monkeypatch.setattr(instance.client, "get", dispatch)
        return instance

    monkeypatch.setattr(runner, "_fixture", fixture)
    exit_code = runner.main(["--candidate", str(path)])
    captured = capsys.readouterr()
    assert captured.err == "" and len(captured.out.splitlines()) == 1
    receipt = json.loads(captured.out)
    assert receipt["scq_intended_deployment"] == {
        **_scq_nomination(), "verification": "unverified_intended_deployment",
    }
    run = receipt["scq_offline_run"]
    if fault != "none":
        reason = {"interrupted": "fixture_interrupted", "source-changed": "source_changed"}.get(
            fault, fault.split("-", 1)[0] + "_incomplete"
        )
        assert exit_code == 3
        assert (run["status"], run["reason"], run["tested_source"], run["observations"]) == (
            "HOLD", reason, None, None,
        )
        assert "fixture-private" not in captured.out
        return
    assert exit_code == 0 and run["status"] == "offline_complete" and run["reason"] is None
    assert reader.calls == 2 and baseline == {
        "inventory": (200, 1, 1), "topology": (200, 1, 1), "denial": (403, 1, 1),
    }
    positive = run["observations"]
    assert positive["inventory_positive"] == {
        "http_status": 200, "scope": {"subscription": ["11111111-1111-4111-8111-111111111111"]},
        "resource_ids": [runner.INVENTORY_ID], "source_engine": "intelligence.inventory.InventoryService",
        "source_table": "inventory/resource_observations", "source_observed_at": runner.OBSERVED_AT,
        "declared_fixture_connection": "example-connection-a",
    }
    assert positive["topology_positive"] == {
        "http_status": 200, "scope": {"subscription": ["11111111-1111-4111-8111-111111111111"],
                                       "subscription_connection": ["example-connection-a"]},
        "resource_ids": [runner.TOPOLOGY_ID], "source_engine": "network.NetworkIntelligenceService",
        "source_table": "ontology_entities", "source_observed_at": runner.OBSERVED_AT,
        "observed_fixture_connection": "example-connection-a",
    }
    assert positive["inventory_denial"] == {
        "http_status": 403, "error_code": "forbidden", "provider_calls": 0,
        "reader_calls": 0, "no_disclosure": True,
    }
    assert run["tested_source"] == {
        "commit": "a" * 40, "tree": "c" * 40, "clean_before": True, "clean_after": True,
    }
    assert runner.receipt_status(receipt) == "offline_complete"


@pytest.mark.parametrize("fault", [
    "none", "sha256", "commit", "lookup", "dirty", "ignored", "assume", "skip", "diff-bytes",
    "mode", "link", "parent-link", "missing", "non-regular", "unreadable", "truncated",
    "incomplete", "unsafe", "gitlink", "config-filter", "config-include", "alternate",
    "promisor", "linked", "writable",
])
def test_scq_fixture_source(scq_runner, evaluator, monkeypatch, tmp_path, capsys, fault):
    from hashlib import sha1, sha256

    runner = scq_runner
    _, forbid = evaluator
    root = tmp_path / "clone"
    gitdir = root / ".git"
    gitdir.mkdir(parents=True)
    runner_path = root / "scripts" / "run_scq_offline_fixture.py"
    runner_path.parent.mkdir()
    runner_path.write_bytes(b"test runner\n")
    source_path = root / "src" / "api" / "app.py"
    source_path.parent.mkdir(parents=True)
    source_path.write_bytes(b"fixture\n")
    paths = (runner_path, source_path)
    format_name = "sha256" if fault == "sha256" else "sha1"
    digest = sha256 if format_name == "sha256" else sha1
    commit, tree = "a" * (64 if format_name == "sha256" else 40), "c" * (64 if format_name == "sha256" else 40)
    hashes = {path.relative_to(root).as_posix().encode(): digest(
        b"blob " + str(path.stat().st_size).encode() + b"\0" + path.read_bytes()
    ).hexdigest().encode() for path in paths}
    if fault == "diff-bytes":
        source_path.write_bytes(b"changed\n")
    elif fault == "mode":
        source_path.chmod(0o755)
    elif fault in {"link", "parent-link", "missing", "non-regular"}:
        source_path.unlink()
        if fault == "link":
            source_path.symlink_to(runner_path)
        if fault == "parent-link":
            source_path.parent.rmdir()
            source_path.parent.symlink_to(runner_path.parent, target_is_directory=True)
        if fault == "non-regular":
            source_path.mkdir()
    elif fault == "unreadable":
        original = Path.open

        def denied(path, *a, **kw):
            if path == source_path:
                raise PermissionError
            return original(path, *a, **kw)

        monkeypatch.setattr(Path, "open", denied)
    if fault in {"alternate", "promisor"}:
        hidden = gitdir / ("objects/info/alternates" if fault == "alternate" else "objects/pack/p.promisor")
        hidden.parent.mkdir(parents=True)
        hidden.touch()
    if fault == "linked":
        gitdir.rmdir()
        gitdir.write_text("gitdir: nowhere\n")
    (tmp_path / "home").mkdir(mode=0o700)
    source = runner.GitSource(root, Path("/approved/bin/git"), tmp_path / "home")
    entries = b"".join(b"100644 blob " + oid + b"\t" + path + b"\0" for path, oid in hashes.items())
    if fault == "truncated":
        entries = entries[:-1]
    if fault == "incomplete":
        entries = entries.partition(b"\0")[0] + b"\0"
    if fault == "unsafe":
        entries += b"100644 blob " + next(iter(hashes.values())) + b"\t../outside\0"
    if fault == "gitlink":
        entries = entries.replace(b"100644 blob ", b"160000 commit ", 1)
    calls = []

    def git(argv, *, env, cwd, stdin, stdout, stderr, check, timeout):
        assert argv[:9] == ["/approved/bin/git", "-C", str(root), "-c", "core.fsmonitor=false",
                           "-c", "core.untrackedCache=false", "-c", "core.hooksPath=/dev/null"]
        assert stdin == subprocess.DEVNULL and stdout == stderr == subprocess.PIPE
        assert check and cwd == root and timeout > 0
        assert env == {
            "HOME": str(tmp_path / "home"), "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0", "GIT_ATTR_NOSYSTEM": "1",
        }
        args = tuple(argv[9:])
        calls.append(args)
        if args[0] == "config":
            assert args == ("config", "--local", "--no-includes", "--null", "--list")
            content = {
                "config-filter": b"filter.external.clean\nbad\0",
                "config-include": b"include.path\noutside\0",
            }.get(fault, b"core.bare\nfalse\0remote.origin.url\nhttps://example.invalid/source\0")
        elif args == ("rev-parse", "--show-toplevel"):
            content = os.fsencode(root) + b"\n"
        elif args == ("rev-parse", "--show-object-format"):
            content = format_name.encode() + b"\n"
        elif args == ("rev-parse", "--verify", "HEAD^{commit}"):
            visible = commit if env.get("GIT_NO_REPLACE_OBJECTS") == "1" and fault != "commit" else "f" * len(commit)
            content = visible.encode() + b"\n"
        elif args == ("rev-parse", "--verify", f"{commit}^{{tree}}"):
            if fault == "lookup":
                raise subprocess.CalledProcessError(1, argv)
            content = tree.encode() + b"\n"
        elif args == ("ls-tree", "-r", "-z", "--full-tree", tree):
            content = entries
        elif args == ("ls-files", "-v", "-z"):
            tag = {"assume": b"h ", "skip": b"S "}.get(fault, b"H ")
            content = b"".join(tag + path + b"\0" for path in hashes)
        elif args == ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching",
                      "--ignore-submodules=none"):
            content = {"dirty": b"?? untracked\0", "ignored": b"!! ignored\0"}.get(fault, b"")
        else:
            pytest.fail(f"unexpected Git command: {args}")
        return subprocess.CompletedProcess(argv, 0, stdout=content, stderr=b"")

    monkeypatch.setattr(runner, "_run_git", git)
    monkeypatch.setattr(runner, "_read_only", lambda path: fault != "writable")
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", "/do-not-inherit")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    if fault in {"none", "sha256"}:
        assert source.inspect(commit) == runner.SourceSnapshot(
            root, commit, tree, frozenset(path.decode() for path in hashes)
        )
        assert ("rev-parse", "--verify", f"{commit}^{{tree}}") in calls
        return

    monkeypatch.setattr(runner, "_candidate_environment", lambda: (source, tmp_path))
    monkeypatch.setattr(runner, "_verified_imports", forbid("unexpected app import"))
    monkeypatch.setattr(runner, "_fixture", forbid("unexpected fixture start"))
    path = _write(tmp_path / "nomination.json", _scq_nomination(source_commit=commit))
    assert runner.main(["--candidate", str(path)]) == 3
    captured = capsys.readouterr()
    assert not captured.err
    run = json.loads(captured.out)["scq_offline_run"]
    assert run["reason"] == "source_unverified" and run["tested_source"] is None
    assert run["observations"] is None


@pytest.mark.parametrize("scenario", [
    "options", "zero-source", "zero-image", "bad-target", "blank-revision", "bad-hash",
    "extra-input", "duplicate", "bad-encoding", "non-json", "non-object",
    "complete", "hold", "mixed", "full", "extra-scope", "duplicate-row", "bool-schema",
    "bool-status", "source-mismatch", "unexpected-hold", "missing-observation", "extra-provider",
    "reversed-time", "unsafe-timestamp", "untested-source", "denial-nonzero", "cross-type",
])
def test_scq_receipt_validation(scq_runner, evaluator, monkeypatch, tmp_path, capsys, scenario):
    from copy import deepcopy

    runner = scq_runner
    module, forbid = evaluator
    path = tmp_path / "private-scq-input.json"
    if scenario == "options":
        monkeypatch.setattr(runner, "_read_object", forbid("unexpected read"))
        for options in (
            [], ["--candidate"], ["--candidate", "--validate-receipt"], ["--candidate", ""],
            ["--val", str(path)], [str(path)], ["--validate-receipt", str(path), str(path)],
            ["--candidate=" + str(path)], ["--candidate", str(path), "--candidate", str(path)],
        ):
            assert runner.main(options) == 2
            assert capsys.readouterr() == ("", "use --candidate PATH or --validate-receipt PATH\n")
        return

    invalid_nominations = {
        "zero-source": {"source_commit": "0" * 40}, "zero-image": {"image_digest": "sha256:" + "0" * 64},
        "bad-target": {"target": "offline-example?unexpected"}, "blank-revision": {"revision": " "},
        "bad-hash": {"source_commit": "A" * 40}, "extra-input": {"unknown": 1},
    }
    if scenario in {*invalid_nominations, "duplicate", "bad-encoding", "non-json", "non-object"}:
        monkeypatch.setattr(runner, "_candidate_environment", forbid("unexpected source discovery"))
        if scenario in invalid_nominations:
            _write(path, _scq_nomination(**invalid_nominations[scenario]))
        else:
            path.write_bytes({
                "duplicate": rb'{"target":"one","\u0074arget":"two"}',
                "bad-encoding": b"\xff", "non-json": b'{"x":NaN}', "non-object": b"[]",
            }[scenario])
        assert runner.main(["--candidate", str(path)]) == 2
        assert capsys.readouterr() == ("", "invalid candidate input\n")
        return

    with monkeypatch.context() as patch:
        _scq_guard_fixture_io(evaluator, patch)
        nomination, _ = _scq_local_run(runner, patch, tmp_path, changing=scenario == "hold")
        expected_status = "HOLD" if scenario == "hold" else "offline_complete"
        assert runner.main(["--candidate", str(nomination)]) == (3 if scenario == "hold" else 0)
        emitted = capsys.readouterr()
        assert not emitted.err
    receipt = json.loads(emitted.out)
    altered = deepcopy(receipt)
    run = altered["scq_offline_run"]
    if scenario == "mixed":
        altered["gates"] = {"scope_isolation": True}
    elif scenario == "extra-scope":
        run["observations"]["inventory_positive"]["scope"]["environment"] = ["unverified"]
    elif scenario == "duplicate-row":
        ids = run["observations"]["topology_positive"]["resource_ids"]
        ids.extend(ids[:])
    elif scenario == "bool-schema":
        altered["scq_schema_version"] = True
    elif scenario == "bool-status":
        run["observations"]["inventory_positive"]["http_status"] = True
    elif scenario == "source-mismatch":
        run["tested_source"]["commit"] = "d" * 40
    elif scenario == "unexpected-hold":
        run.update(status="HOLD", reason="source_changed")
    elif scenario == "missing-observation":
        run["observations"] = None
    elif scenario == "extra-provider":
        run["observations"]["inventory_denial"]["protected_row"] = "do-not-echo"
    elif scenario == "reversed-time":
        run["finished_at"] = "2000-01-01T00:00:00Z"
    elif scenario == "unsafe-timestamp":
        run["finished_at"] = "2026-01-01"
    elif scenario == "untested-source":
        run["tested_source"]["clean_after"] = False
    elif scenario == "denial-nonzero":
        run["observations"]["inventory_denial"]["reader_calls"] = 1
    if scenario in {"full", "cross-type"}:
        cases, dataset, thresholds = _corpus(module)
        altered = module.emit_runtime_validation_evidence(
            _runtime(), case_evidence=[], cases=cases, revision=REVISION, thresholds=thresholds,
            destination=tmp_path / "valid-full.json",
        )
        if scenario == "cross-type":
            assert _main(module, monkeypatch, *CLI, "--revision", REVISION, "--validation-evidence",
                         _write(path, receipt)) == 2
            assert capsys.readouterr() == ("", f"{FULL_MARKED}\n")
            assert module.validate_artifact(
                receipt, dataset_version=dataset["dataset_version"],
                thresholds_version=thresholds["thresholds_version"],
            ) == (False, [FULL_MARKED])
    monkeypatch.setattr(runner, "_candidate_environment", forbid("unexpected source discovery"))
    monkeypatch.setattr(runner, "_fixture", forbid("unexpected fixture start"))
    monkeypatch.setattr(runner, "_run_git", forbid("unexpected Git invocation"))
    exit_code = runner.main(["--validate-receipt", str(_write(path, altered))])
    if scenario in {"complete", "hold"}:
        assert exit_code == (3 if scenario == "hold" else 0)
        captured = capsys.readouterr()
        assert captured.err == "" and json.loads(captured.out) == {"status": expected_status}
    else:
        assert exit_code == 2 and capsys.readouterr() == ("", "invalid offline receipt\n")
