"""Fail-closed contract tests for scripts/validate_native_fabric_live.py.

Every verb has a happy path where one can be built offline and at least one
rejection per fail-closed rule.  Nothing here touches a network, a cloud
resource or a credential: artifacts are synthesized in a temporary repository
root and validated with an injected clock.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts import validate_native_fabric_live as v

NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
REG = v.load_registry()
EV = ".planning/eval/fabric-iq"
VERBS = (
    "dependency-preflight",
    "obo-approval",
    "obo-branch",
    "data-agent-approval",
    "readiness-gate",
    "native-connection-readiness",
    "image-gate",
    "cloud-change-inspect",
    "cloud-change-gate",
    "obo-probe",
    "native-shape-probe",
    "release-report",
    "signed-artifact",
    "stage-start",
    "interval-ready",
    "stage-final",
    "cost-gate",
    "promotion-gate",
    "kill-switch-drill",
    "final-gate",
)


# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #


def h(label: str) -> str:
    return v.sha256_bytes(label.encode())


def iso(value: datetime) -> str:
    return v.iso(value)


# Ephemeral Ed25519 approver keys: generated fresh per test run, held in memory,
# written (public half only) to a tmp-dir registry.  No private key is ever
# persisted or committed.
_APPROVERS: dict[str, tuple[Ed25519PrivateKey, set[str]]] = {}


def approver_key(approver_id: str, role: str) -> Ed25519PrivateKey:
    key, roles = _APPROVERS.setdefault(approver_id, (Ed25519PrivateKey.generate(), set()))
    roles.add(role)
    return key


def public_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def approvers_doc(expires: dict[str, str] | None = None) -> dict[str, Any]:
    items = []
    for approver_id, (key, roles) in sorted(_APPROVERS.items()):
        item: dict[str, Any] = {
            "approver_id": approver_id,
            "roles": sorted(roles),
            "public_key_ed25519": public_b64(key),
        }
        if expires and approver_id in expires:
            item["expires_at"] = expires[approver_id]
        items.append(item)
    return {"schema_version": "fabric-iq-approvers.v1", "approvers": items}


def write_approvers(root: Path, doc: Any | None = None) -> None:
    put(root, v.APPROVERS_PATH, approvers_doc() if doc is None else doc)


def sign_entry(
    doc: dict[str, Any],
    role: str,
    *,
    signed_at: str,
    signer: str = "",
    approver_id: str | None = None,
    signing_key: Ed25519PrivateKey | None = None,
    digest: str | None = None,
) -> dict[str, Any]:
    approver = approver_id or f"approver-{role}{signer}"
    key = approver_key(approver, role)
    entry = {
        "role": role,
        "signer_id": approver,
        "signer_hash": h(approver),
        "signed_at": signed_at,
        "signed_content_sha256": doc["content_sha256"],
    }
    entry["signature"] = base64.b64encode((signing_key or key).sign(v.approval_signing_bytes(doc, entry))).decode()
    if digest is not None:
        entry["signed_content_sha256"] = digest
    return entry


def make(
    schema_id: str,
    body: dict[str, Any],
    *,
    created: datetime | None = None,
    sign: bool = True,
    producer: str | None = None,
    expires: datetime | None = None,
    roles: list[str] | None = None,
    signer: str = "",
) -> dict[str, Any]:
    schema = REG["schemas"][schema_id]
    created = created or NOW - timedelta(hours=2)
    doc = v.finalize_document(
        schema_id,
        body,
        REG,
        NOW,
        producer=producer or schema["producers"][0],
        input_digests={"seed": h("seed")},
        created_at=created,
        expires_at=expires or created + timedelta(days=30),
    )
    use_roles = schema.get("signature_roles", []) if roles is None else roles
    if use_roles and sign:
        signed_at = iso(created + timedelta(minutes=5))
        doc["signatures"] = [sign_entry(doc, role, signed_at=signed_at, signer=signer) for role in use_roles]
    return doc


def put(root: Path, rel: str, doc: Any) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(doc, bytes):
        path.write_bytes(doc)
    elif isinstance(doc, str):
        path.write_text(doc)
    else:
        path.write_text(json.dumps(doc, indent=2, sort_keys=True))
    return rel


def make_cli(tmp_path: Path, capsys: Any) -> Any:
    """Build the in-process CLI runner used by every validator test module."""

    def run(*argv: str, now: datetime | None = None) -> tuple[int, dict[str, Any]]:
        if run.manage_registry:  # type: ignore[attr-defined]
            write_approvers(tmp_path)
        code = v.main(list(argv), root=tmp_path, now=now or NOW)
        return code, json.loads(capsys.readouterr().out)

    run.root = tmp_path  # type: ignore[attr-defined]
    run.manage_registry = True  # type: ignore[attr-defined]
    return run


@pytest.fixture
def cli(tmp_path, capsys):
    return make_cli(tmp_path, capsys)


def blocked(result: tuple[int, dict[str, Any]], code: str) -> None:
    exit_code, report = result
    assert exit_code == 2, report
    assert report["status"] in {"BLOCKED", "HOLD"}, report
    assert report["reason_code"] == code, report


def passed(result: tuple[int, dict[str, Any]]) -> dict[str, Any]:
    exit_code, report = result
    assert exit_code == 0, report
    assert report["status"] == "PASS"
    return report


def switches(verb: str, *, drop: tuple[str, ...] = ()) -> list[str]:
    return [s for s in REG["verbs"][verb]["mandatory_switches"] if s not in drop]


def win(start: datetime, minutes: int = 15, **overrides: Any) -> dict[str, Any]:
    window = {
        "start": iso(start),
        "end": iso(start + timedelta(minutes=minutes)),
        "provider_calls": 0,
        "display_calls": 0,
        "native_calls": 0,
        "off_kill": True,
    }
    window.update(overrides)
    return window


def obs(
    root: Path,
    name: str,
    kind: str,
    stage: str,
    *,
    observed_from: datetime,
    observed_to: datetime,
    turns: int = 0,
    flags: dict[str, bool] | None = None,
    counts: dict[str, int] | None = None,
    windows: list[dict[str, Any]] | None = None,
    spans: list[str] | None = None,
    probe: dict[str, Any] | None = None,
    preserved: dict[str, str] | None = None,
    max_rate: float = 0.0,
    producer: str = "plan-18",
) -> str:
    body: dict[str, Any] = {
        "status": "OBSERVED",
        "kind": kind,
        "stage": stage,
        "observed_from": iso(observed_from),
        "observed_to": iso(observed_to),
        "turns": turns,
        "counts": counts or {},
        "flags": flags or {},
        "windows": windows or [],
        "span_names": sorted(spans or []),
        "max_rate_observed": max_rate,
    }
    if probe is not None:
        body["data_agent_probe"] = probe
    if preserved is not None:
        body["preserved_artifacts"] = preserved
    doc = make("fabric-iq-observation.v1", body, producer=producer)
    return put(root, f"{EV}/observations/{name}.json", doc)


GOOD_PROBE = {"mode": "deployed-application", "allowed_caller_ok": True, "denied_caller_ok": True}
PRESERVED = {key: h("preserved-" + key) for key in sorted(v.PRESERVED_KEYS)}


# --------------------------------------------------------------------------- #
# Registry / CLI surface
# --------------------------------------------------------------------------- #


def test_cli_exposes_exactly_the_twenty_verbs() -> None:
    assert tuple(v.VERBS) == VERBS
    assert set(REG["verbs"]) == set(VERBS)
    assert len(VERBS) == 20


def test_help_lists_every_verb_and_exits_zero(capsys) -> None:
    assert v.main(["--help"]) == 0
    text = capsys.readouterr().out
    for verb in VERBS:
        assert verb in text
        assert v.main([verb, "--help"]) == 0
        capsys.readouterr()


def test_registry_is_closed_and_consistent() -> None:
    schemas = REG["schemas"]
    for verb, spec in REG["verbs"].items():
        assert set(spec["required"]) <= set(spec["flags"]), verb
        assert set(spec["mandatory_switches"]) <= set(spec["flags"]), verb
        for flag, kind in spec["flags"].items():
            if kind.split(":")[0] in {"input", "output", "io"}:
                for schema_id in kind.partition(":")[2].split("|"):
                    assert schema_id == "@schema" or schema_id in schemas, (verb, flag)
    for schema_id, schema in schemas.items():
        assert schema["paths"], schema_id
        if schema.get("envelope", True):
            assert schema["producers"] and schema["status"]["executable"], schema_id
            assert set(schema["status"]["executable"]) <= set(schema["status"]["values"])
    own = REG["ownership"]
    assert not set(own["GATEWAY"]) & set(own["API"])
    assert not set(own["SHARED"]) & (set(own["GATEWAY"]) | set(own["API"]))
    assert len(REG["reason_codes"]) == len(set(REG["reason_codes"]))


def test_every_reason_code_used_by_the_script_is_registered() -> None:
    source = Path(v.__file__).read_text()
    used: set[str] = set()
    for line in source.splitlines():
        used |= set(re.findall(r'require\(.*,\s*"([a-z_]+)",\s*"[a-z0-9_.:\-]*"\)\s*$', line))
        used |= set(re.findall(r'raise ValidatorError\("([a-z_]+)"', line))
    assert len(used) > 20
    assert used - set(REG["reason_codes"]) == set()


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["no-such-verb"],
        ["obo-approval", "--bogus"],
        ["obo-approval", "--appr", ".planning/x"],
        ["dependency-preflight", "--output"],
        ["cost-gate", "--max-rate", "1"],
    ],
)
def test_usage_errors_are_closed_codes(cli, capsys, argv) -> None:
    if not argv:
        assert v.main(argv) == 0  # bare invocation prints help
        capsys.readouterr()
        return
    blocked(cli(*argv), "usage")


def test_required_flags_and_mandatory_switches_fail_closed(cli) -> None:
    blocked(cli("obo-approval"), "usage")
    blocked(
        cli("obo-approval", "--approval", f"{EV}/approvals/obo-design.v1.json"),
        "switch_missing",
    )
    blocked(cli("data-agent-approval", "--approval", f"{EV}/approvals/data-agent.v1.json"), "switch_missing")


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/etc/passwd", "path_invalid"),
        ("../outside.json", "path_invalid"),
        (f"{EV}/approvals/../x.json", "path_invalid"),
        ("a\\b.json", "path_invalid"),
        ("dir//x.json", "path_invalid"),
        (f"{EV}/approvals/not-declared.json", "path_unknown"),
        (f"{EV}/approvals/obo-design.v1.json.bak", "path_unknown"),
    ],
)
def test_unsafe_or_undeclared_paths_are_rejected(cli, path, code) -> None:
    result = cli("obo-approval", "--approval", path, *switches("obo-approval"))
    if code == "path_unknown":
        put(cli.root, path, "{}")
        result = cli("obo-approval", "--approval", path, *switches("obo-approval"))
    blocked(result, code)


def test_symlinked_path_component_is_rejected(cli) -> None:
    real = cli.root / "real"
    real.mkdir()
    os.symlink(real, cli.root / ".planning")
    blocked(
        cli("obo-approval", "--approval", f"{EV}/approvals/obo-design.v1.json", *switches("obo-approval")),
        "path_symlink",
    )


def test_same_path_cannot_be_input_and_output_or_repeated(cli) -> None:
    rel = f"{EV}/dependencies/preflight.v1.json"
    blocked(
        cli("dependency-preflight", "--validate-existing", rel, "--output", rel, "--require-new-path"),
        "path_duplicate",
    )
    one = f"{EV}/readiness/network.v1.json"
    blocked(
        cli(
            "readiness-gate",
            "--data-agent-delegation", one,
            "--network", one,
            "--region-tenant", f"{EV}/readiness/region-tenant.v1.json",
            *switches("readiness-gate"),
        ),
        "path_duplicate",
    )


def test_read_only_conflicts_with_creation(cli) -> None:
    blocked(
        cli("dependency-preflight", "--output", f"{EV}/dependencies/preflight.v1.json", "--require-new-path", "--read-only"),
        "usage",
    )


def test_output_requires_explicit_new_path_switch(cli) -> None:
    blocked(
        cli("dependency-preflight", "--output", f"{EV}/dependencies/preflight.v1.json"),
        "switch_missing",
    )


def test_create_if_absent_is_atomic_immutable_and_leaves_no_temp_file(tmp_path) -> None:
    rel = f"{EV}/dependencies/preflight.v1.json"
    v.create_if_absent(tmp_path, rel, b"{}\n")
    assert (tmp_path / rel).stat().st_mode & 0o222 == 0
    with pytest.raises(v.ValidatorError) as caught:
        v.create_if_absent(tmp_path, rel, b"{}\n")
    assert caught.value.code == "output_exists"
    assert [p.name for p in (tmp_path / rel).parent.iterdir()] == ["preflight.v1.json"]


# --------------------------------------------------------------------------- #
# Sanitization / generic document rules
# --------------------------------------------------------------------------- #


def _network_doc(**overrides: Any) -> dict[str, Any]:
    body = {
        "status": "APPROVED",
        "private_link_digest": h("pl"),
        "dns_digest": h("dns"),
        "egress_digest": h("egress"),
        "deny_path_digest": h("deny"),
        "evidence_digest": h("ev"),
        "config_digest": h("cfg"),
    }
    body.update(overrides)
    return make("fabric-iq-network-readiness.v1", body)


def _readiness_set(root: Path, **network: Any) -> list[str]:
    delegation = {
        "mode": "user-delegation",
        "consent_recorded": True,
        "workspace_permissions_digest": h("wp"),
        "source_authorization_digest": h("sa"),
        "direct_managed_identity_allowed": False,
    }
    put(
        root,
        f"{EV}/readiness/data-agent-delegation.v1.json",
        make(
            "fabric-iq-data-agent-readiness.v1",
            {
                "status": "APPROVED",
                "delegation": delegation,
                "workspace_authorization_digest": h("wa"),
                "evidence_digest": h("ev1"),
                "config_digest": h("cfg1"),
            },
        ),
    )
    put(root, f"{EV}/readiness/network.v1.json", _network_doc(**network))
    put(
        root,
        f"{EV}/readiness/region-tenant.v1.json",
        make(
            "fabric-iq-region-tenant-readiness.v1",
            {
                "status": "APPROVED",
                "region_code": "region-a",
                "tenant_hash": h("tenant"),
                "capacity_digest": h("cap"),
                "cross_geo_disposition": "SAME_GEO",
                "evidence_digest": h("ev3"),
                "config_digest": h("cfg3"),
            },
        ),
    )
    return [
        "readiness-gate",
        "--data-agent-delegation", f"{EV}/readiness/data-agent-delegation.v1.json",
        "--network", f"{EV}/readiness/network.v1.json",
        "--region-tenant", f"{EV}/readiness/region-tenant.v1.json",
        "--pre-provision-only",
        *switches("readiness-gate"),
    ]


def test_readiness_gate_accepts_three_current_signed_receipts(cli) -> None:
    passed(cli(*_readiness_set(cli.root)))


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"token": "x"}, "unsafe_content"),
        ({"extra_field": "x"}, "schema_invalid"),
        ({"dns_digest": "Bearer abcdefghijklmnop"}, "unsafe_content"),
        ({"dns_digest": "/subscriptions/not-allowed"}, "unsafe_content"),
        ({"dns_digest": "123e4567-e89b-12d3-a456-426614174000"}, "unsafe_content"),
        ({"dns_digest": "not-a-hash"}, "schema_invalid"),
        ({"dns_digest": "0" * 64}, "schema_invalid"),
        ({"status": "HOLD"}, "status_not_executable"),
        ({"status": "MAYBE"}, "schema_invalid"),
    ],
)
def test_documents_reject_unsafe_unknown_or_non_executable_content(cli, overrides, code) -> None:
    argv = _readiness_set(cli.root)
    body = {
        "status": "APPROVED",
        "private_link_digest": h("pl"),
        "dns_digest": h("dns"),
        "egress_digest": h("egress"),
        "deny_path_digest": h("deny"),
        "evidence_digest": h("ev"),
        "config_digest": h("cfg"),
    }
    doc = make("fabric-iq-network-readiness.v1", {**body, **{k: x for k, x in overrides.items() if k in body}})
    for key, value in overrides.items():
        if key not in body:
            doc[key] = value
    put(cli.root, f"{EV}/readiness/network.v1.json", doc)
    blocked(cli(*argv), code)


def test_tampered_content_digest_is_rejected(cli) -> None:
    argv = _readiness_set(cli.root)
    doc = json.loads((cli.root / f"{EV}/readiness/network.v1.json").read_text())
    doc["dns_digest"] = h("different")
    put(cli.root, f"{EV}/readiness/network.v1.json", doc)
    blocked(cli(*argv), "digest_mismatch")


def test_duplicate_json_keys_and_non_finite_numbers_are_rejected(cli) -> None:
    argv = _readiness_set(cli.root)
    put(cli.root, f"{EV}/readiness/network.v1.json", '{"a": 1, "a": 2}')
    blocked(cli(*argv), "json_invalid")
    put(cli.root, f"{EV}/readiness/network.v1.json", '{"a": NaN}')
    blocked(cli(*argv), "json_invalid")
    put(cli.root, f"{EV}/readiness/network.v1.json", "not json")
    blocked(cli(*argv), "json_invalid")


def test_oversized_input_is_rejected(cli) -> None:
    argv = _readiness_set(cli.root)
    put(cli.root, f"{EV}/readiness/network.v1.json", "x" * (REG["limits"]["max_json_bytes"] + 1))
    blocked(cli(*argv), "input_too_large")


def test_wrong_schema_for_flag_is_rejected(cli) -> None:
    argv = _readiness_set(cli.root)
    put(cli.root, f"{EV}/readiness/network.v1.json", (cli.root / f"{EV}/readiness/region-tenant.v1.json").read_text())
    blocked(cli(*argv), "schema_invalid")


def test_signature_rules_are_enforced(cli) -> None:
    argv = _readiness_set(cli.root)
    path = f"{EV}/readiness/network.v1.json"
    doc = json.loads((cli.root / path).read_text())

    def write(signatures: Any) -> None:
        mutated = dict(doc)
        if signatures is None:
            mutated.pop("signatures")
        else:
            mutated["signatures"] = signatures
        put(cli.root, path, mutated)

    write(None)
    blocked(cli(*argv), "signature_invalid")
    good = doc["signatures"]
    write(good[:1])
    blocked(cli(*argv), "role_missing")
    write([{**good[0], "role": "intruder"}, good[1]])
    blocked(cli(*argv), "signature_invalid")
    write([good[0], {**good[1], "signed_content_sha256": h("other")}])
    blocked(cli(*argv), "signature_invalid")
    write([good[0], {**good[1], "signer_hash": good[0]["signer_hash"]}])
    blocked(cli(*argv), "signature_invalid")
    write([good[0], {**good[1], "signed_at": iso(NOW + timedelta(days=2))}])
    blocked(cli(*argv), "signature_invalid")
    write([good[0], good[1], good[1]])
    blocked(cli(*argv), "signature_invalid")


def test_freshness_is_enforced(cli) -> None:
    argv = _readiness_set(cli.root)
    passed(cli(*argv))
    blocked(cli(*argv, now=NOW + timedelta(days=45)), "expired")
    blocked(cli(*argv, now=NOW - timedelta(days=3)), "not_yet_valid")


def test_validity_window_cannot_exceed_registry_maximum(cli) -> None:
    argv = _readiness_set(cli.root)
    long_lived = make(
        "fabric-iq-network-readiness.v1",
        {
            "status": "APPROVED",
            "private_link_digest": h("pl"),
            "dns_digest": h("dns"),
            "egress_digest": h("egress"),
            "deny_path_digest": h("deny"),
            "evidence_digest": h("ev"),
            "config_digest": h("cfg"),
        },
        expires=NOW + timedelta(days=400),
    )
    put(cli.root, f"{EV}/readiness/network.v1.json", long_lived)
    blocked(cli(*argv), "schema_invalid")


def test_unexpected_exception_keeps_only_a_hash(cli, monkeypatch, capsys) -> None:
    def boom(_ctx: Any) -> None:
        raise RuntimeError("Bearer super-secret-token leaked")

    monkeypatch.setitem(v.VERBS, "obo-probe", boom)
    code = v.main(["obo-probe"], root=cli.root, now=NOW)
    out = capsys.readouterr().out
    report = json.loads(out)
    assert code == 2 and report["reason_code"] == "internal_error"
    assert "reason_sha256" in report
    assert "super-secret" not in out and "Bearer" not in out


def test_failure_report_never_echoes_input_values(cli, capsys) -> None:
    argv = _readiness_set(cli.root)
    put(cli.root, f"{EV}/readiness/network.v1.json", '{"client_secret": "S3CR3T-VALUE"}')
    code = v.main(argv, root=cli.root, now=NOW)
    out = capsys.readouterr().out
    assert code == 2
    assert "S3CR3T-VALUE" not in out


# --------------------------------------------------------------------------- #
# dependency-preflight (real, unqualified state is reported honestly)
# --------------------------------------------------------------------------- #


def _phases(root: Path, *, verification: str = "passed", missing_summary: bool = False, extra_front: str = "") -> None:
    for label, directory in (("03.7", "03.7-a"), ("11", "11-b"), ("13", "13-c")):
        base = root / ".planning" / "phases" / directory
        base.mkdir(parents=True, exist_ok=True)
        for number in ("01", "02"):
            (base / f"{label}-{number}-PLAN.md").write_text("plan")
            if not (missing_summary and label == "13" and number == "02"):
                (base / f"{label}-{number}-SUMMARY.md").write_text("summary")
        (base / f"{label}-VERIFICATION.md").write_text(
            f"---\nphase: {label}\nstatus: {verification}\n{extra_front}---\nbody\n"
        )


PREFLIGHT = f"{EV}/dependencies/preflight.v1.json"


def test_preflight_reports_the_unqualified_state_and_never_writes_a_receipt(cli) -> None:
    _phases(cli.root, verification="gaps_found", missing_summary=True)
    result = cli("dependency-preflight", "--output", PREFLIGHT, "--require-new-path")
    blocked(result, "dependency_unqualified")
    phases = {item["phase"]: item for item in result[1]["phases"]}
    assert phases["13"]["verification"] == "gaps_found"
    assert phases["13"]["missing_summaries"] == 1
    assert phases["03.7"]["passed"] is False
    assert not (cli.root / PREFLIGHT).exists()


def test_preflight_reports_missing_verification_files(cli) -> None:
    (cli.root / ".planning" / "phases" / "03.7-a").mkdir(parents=True)
    result = cli("dependency-preflight")
    blocked(result, "dependency_unqualified")
    assert all(item["verification"] == "missing" for item in result[1]["phases"])


@pytest.mark.parametrize(
    "extra",
    ["waiver: owner-accepted\n", "deferred_items: 3\n", "human_needed: yes\n", "overrides_applied: 2\n"],
)
def test_preflight_rejects_qualified_pass_markers(cli, extra) -> None:
    _phases(cli.root, extra_front=extra)
    result = cli("dependency-preflight")
    blocked(result, "dependency_unqualified")
    assert any(item["qualified"] for item in result[1]["phases"])


@pytest.mark.parametrize(
    "extra",
    [
        "deferred:\n  - item one\n",
        "gaps:\n  - id: G1\n    status: open\n",
        "human_verification:\n- check the dashboard\n",
    ],
)
def test_preflight_rejects_block_style_qualified_pass_markers(cli, extra) -> None:
    _phases(cli.root, extra_front=extra)
    result = cli("dependency-preflight")
    blocked(result, "dependency_unqualified")
    assert any(item["qualified"] for item in result[1]["phases"])


def test_preflight_accepts_empty_markers_and_trailing_comments(cli) -> None:
    _phases(cli.root, extra_front="gaps: []\nhuman_verification: []\ndeferred:\noverrides_applied: 0\n")
    verification = cli.root / ".planning/phases/13-c/13-VERIFICATION.md"
    verification.write_text("---\nstatus: passed # reviewed\ngaps: []\n---\nbody\n")
    passed(cli("dependency-preflight"))


def test_preflight_ignores_closed_gaps_but_rejects_remaining_ones(cli) -> None:
    closed = 're_verification:\n  previous_status: gaps_found\n  gaps_closed:\n    - "fixed"\n  gaps_remaining: [ ]\n'
    _phases(cli.root, extra_front=closed)
    passed(cli("dependency-preflight"))
    remaining = 're_verification:\n  gaps_closed:\n    - "fixed"\n  gaps_remaining:\n    - "still open"\n'
    _phases(cli.root, extra_front=remaining)
    result = cli("dependency-preflight")
    blocked(result, "dependency_unqualified")
    assert any(item["qualified"] for item in result[1]["phases"])


def test_preflight_does_not_strip_a_comment_marker_inside_quotes(cli) -> None:
    _phases(cli.root)
    verification = cli.root / ".planning/phases/13-c/13-VERIFICATION.md"
    verification.write_text('---\nstatus: "passed # pending"\n---\nbody\n')
    blocked(cli("dependency-preflight"), "dependency_unqualified")


def test_preflight_rejects_ambiguous_verification_files(cli) -> None:
    _phases(cli.root)
    (cli.root / ".planning/phases/13-c/13-late-VERIFICATION.md").write_text("---\nstatus: passed\n---\n")
    result = cli("dependency-preflight")
    blocked(result, "dependency_unqualified")
    phases = {item["phase"]: item for item in result[1]["phases"]}
    assert phases["13"]["verification"] == "ambiguous" and phases["13"]["passed"] is False


@pytest.mark.parametrize("status", ["gaps_found", "human_needed", "passed_with_waiver", "Passed-ish"])
def test_preflight_requires_exact_passed(cli, status) -> None:
    _phases(cli.root, verification=status)
    blocked(cli("dependency-preflight"), "dependency_unqualified")


def test_preflight_unqualified_pass_creates_immutable_receipt_then_validates(cli) -> None:
    _phases(cli.root)
    report = passed(cli("dependency-preflight", "--output", PREFLIGHT, "--require-new-path"))
    assert report["artifacts"]["--output"]["created"] == "true"
    receipt = json.loads((cli.root / PREFLIGHT).read_text())
    assert receipt["status"] == "PASSED" and receipt["schema_version"] == "fabric-iq-dependency-preflight.v1"
    blocked(cli("dependency-preflight", "--output", PREFLIGHT, "--require-new-path"), "output_exists")
    passed(cli("dependency-preflight", "--validate-existing", PREFLIGHT))
    (cli.root / ".planning/phases/13-c/13-VERIFICATION.md").write_text("---\nstatus: passed\n---\nchanged\n")
    blocked(cli("dependency-preflight", "--validate-existing", PREFLIGHT), "digest_mismatch")


def test_preflight_receipt_cannot_be_written_to_another_path(cli) -> None:
    _phases(cli.root)
    blocked(
        cli("dependency-preflight", "--output", f"{EV}/dependencies/other.json", "--require-new-path"),
        "path_unknown",
    )


# --------------------------------------------------------------------------- #
# OBO approval / branch
# --------------------------------------------------------------------------- #

OBO_APPROVAL = f"{EV}/approvals/obo-design.v1.json"
OBO_RECEIPT = f"{EV}/implementations/obo-branch.v1.json"
GOVERNED = frozenset(REG["ownership"]["GATEWAY"]) | frozenset(REG["ownership"]["API"]) | frozenset(REG["ownership"]["SHARED"])
GATEWAY_TF, GATEWAY_XML, GATEWAY_TEST = REG["ownership"]["GATEWAY"]
API_AUTH, API_DELEGATION, API_TEST = REG["ownership"]["API"]
SELECTED_TEXT = {
    ".py": "def ok():\n    return 'marker'\n",
    ".xml": "<policy><marker/></policy>\n",
    ".tf": "# marker\nresource \"azapi_resource\" \"obo\" {\n}\n",
}


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _baseline(root: Path, rel: str, *, markers: bool) -> dict[str, Any]:
    path = root / rel
    if path.exists():
        entry: dict[str, Any] = {"path": rel, "baseline": "EXISTING", "sha256": v.sha256_bytes(path.read_bytes())}
    else:
        entry = {"path": rel, "baseline": "ABSENT", "parent_manifest_sha256": v.parent_manifest(root, rel, GOVERNED)}
    if markers:
        entry["required_markers"] = ["marker"]
    return entry


def obo_fixture(root: Path, selected: str = "API", **overrides: Any) -> dict[str, Any]:
    for shared in REG["ownership"]["SHARED"]:
        _write(root, shared, "# shared\n")
    _write(root, GATEWAY_TF, "resource \"azapi_resource\" \"old\" {\n}\n")
    gateway = [_baseline(root, rel, markers=selected == "GATEWAY") for rel in REG["ownership"]["GATEWAY"]]
    api = [_baseline(root, rel, markers=selected == "API") for rel in REG["ownership"]["API"]]
    for rel in REG["ownership"][selected]:
        _write(root, rel, SELECTED_TEXT[Path(rel).suffix])
    body = {
        "status": f"APPROVED_{selected}",
        "selected_branch": selected,
        "branches": {"gateway": {"files": gateway}, "api": {"files": api}},
        "shared_files": list(REG["ownership"]["SHARED"]),
    }
    body.update(overrides)
    doc = make("fabric-iq-obo-design.v1", body)
    put(root, OBO_APPROVAL, doc)
    return doc


def _branch_argv(selected_doc: dict[str, Any]) -> list[str]:
    return [
        "obo-branch",
        "--approval", OBO_APPROVAL,
        "--output", OBO_RECEIPT,
        "--shared-allowlist", ",".join(selected_doc["shared_files"]),
        *switches("obo-branch"),
    ]


@pytest.mark.parametrize("selected", ["API", "GATEWAY"])
def test_obo_approval_accepts_a_signed_exact_branch_selection(cli, selected) -> None:
    obo_fixture(cli.root, selected)
    passed(cli("obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval")))


def test_obo_approval_hold_is_not_executable(cli) -> None:
    obo_fixture(cli.root, "API", status="HOLD", selected_branch="NONE")
    exit_code, report = cli("obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval"))
    assert exit_code == 2 and report["status"] == "HOLD"
    assert report["reason_code"] == "status_not_executable"


def test_obo_approval_branch_selection_must_match_status(cli) -> None:
    obo_fixture(cli.root, "API", selected_branch="GATEWAY")
    blocked(cli("obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval")), "branch_mismatch")


def test_obo_approval_rejects_shared_files_in_a_branch_set(cli) -> None:
    obo_fixture(cli.root, "API", shared_files=[API_AUTH])
    blocked(cli("obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval")), "ownership_violation")


def test_obo_approval_rejects_shared_files_outside_the_closed_set(cli) -> None:
    obo_fixture(cli.root, "API", shared_files=["src/api/other.py"])
    blocked(cli("obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval")), "ownership_violation")


def test_obo_approval_requires_exact_ownership_files(cli) -> None:
    doc = obo_fixture(cli.root, "API")
    branches = json.loads(json.dumps(doc["branches"]))
    branches["api"]["files"] = branches["api"]["files"][:2]
    obo_fixture(cli.root, "API", branches=branches)
    blocked(cli("obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval")), "ownership_violation")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda entry: entry.update({"baseline": "ABSENT"}) or entry.pop("sha256", None),
        lambda entry: entry.update({"baseline": "EXISTING"}),
    ],
)
def test_obo_approval_requires_baseline_hashes(cli, mutate) -> None:
    doc = obo_fixture(cli.root, "API")
    branches = json.loads(json.dumps(doc["branches"]))
    entry = branches["api"]["files"][0]
    entry.pop("parent_manifest_sha256", None)
    mutate(entry)
    obo_fixture(cli.root, "API", branches=branches)
    blocked(cli("obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval")), "baseline_invalid")


def test_obo_approval_rejects_expired_unsigned_and_tampered(cli) -> None:
    doc = obo_fixture(cli.root, "API")
    argv = ["obo-approval", "--approval", OBO_APPROVAL, *switches("obo-approval")]
    blocked(cli(*argv, now=NOW + timedelta(days=90)), "expired")
    unsigned = {k: x for k, x in doc.items() if k != "signatures"}
    put(cli.root, OBO_APPROVAL, unsigned)
    blocked(cli(*argv), "signature_invalid")
    tampered = dict(doc, selected_branch="GATEWAY")
    put(cli.root, OBO_APPROVAL, tampered)
    blocked(cli(*argv), "digest_mismatch")


def test_obo_branch_creates_the_final_receipt_after_edits(cli) -> None:
    doc = obo_fixture(cli.root, "API")
    report = passed(cli(*_branch_argv(doc)))
    receipt = json.loads((cli.root / OBO_RECEIPT).read_text())
    assert receipt["selected_branch"] == "API" and receipt["status"] == "PASS"
    assert set(receipt["selected_files"]) == set(REG["ownership"]["API"])
    assert set(receipt["non_selected_absent"]) == {GATEWAY_XML, GATEWAY_TEST}
    assert set(receipt["non_selected_existing"]) == {GATEWAY_TF}
    assert report["artifacts"]["--output"]["created"] == "true"
    blocked(cli(*_branch_argv(doc)), "output_exists")


def test_obo_branch_gateway_selection_leaves_api_files_absent(cli) -> None:
    doc = obo_fixture(cli.root, "GATEWAY")
    passed(cli(*_branch_argv(doc)))
    receipt = json.loads((cli.root / OBO_RECEIPT).read_text())
    assert set(receipt["non_selected_absent"]) == set(REG["ownership"]["API"])


@pytest.mark.parametrize(
    ("break_tree", "code"),
    [
        (lambda root: _write(root, GATEWAY_TF, "changed\n"), "ownership_violation"),
        (lambda root: _write(root, GATEWAY_XML, "<x/>\n"), "ownership_violation"),
        (lambda root: _write(root, "infra/terraform/apim-policies/stray.xml", "<x/>"), "baseline_invalid"),
        (lambda root: (root / GATEWAY_TF).unlink(), "ownership_violation"),
        (lambda root: _write(root, API_AUTH, "   \n"), "ownership_violation"),
        (lambda root: _write(root, API_AUTH, "def broken(:\n"), "ownership_violation"),
        (lambda root: _write(root, API_AUTH, "def ok():\n    return 1\n"), "ownership_violation"),
        (lambda root: _write(root, API_AUTH, "# Bearer abcdefghijklmnop marker\n"), "unsafe_content"),
        (lambda root: (root / API_TEST).unlink(), "input_missing"),
        (lambda root: (root / REG["ownership"]["SHARED"][0]).unlink(), "ownership_violation"),
    ],
)
def test_obo_branch_rejects_hybrid_or_incomplete_trees(cli, break_tree, code) -> None:
    doc = obo_fixture(cli.root, "API")
    break_tree(cli.root)
    blocked(cli(*_branch_argv(doc)), code)
    assert not (cli.root / OBO_RECEIPT).exists()


def test_obo_branch_requires_the_exact_shared_allowlist(cli) -> None:
    doc = obo_fixture(cli.root, "API")
    argv = _branch_argv(doc)
    argv[argv.index("--shared-allowlist") + 1] = REG["ownership"]["SHARED"][0]
    blocked(cli(*argv), "ownership_violation")


def test_obo_branch_requires_every_mandatory_switch(cli) -> None:
    doc = obo_fixture(cli.root, "API")
    for drop in switches("obo-branch"):
        argv = [a for a in _branch_argv(doc) if a != drop]
        blocked(cli(*argv), "switch_missing")


# --------------------------------------------------------------------------- #
# data-agent-approval
# --------------------------------------------------------------------------- #

DATA_AGENT = f"{EV}/approvals/data-agent.v1.json"


def _delegation(**overrides: Any) -> dict[str, Any]:
    value = {
        "mode": "user-delegation",
        "consent_recorded": True,
        "workspace_permissions_digest": h("wp"),
        "source_authorization_digest": h("sa"),
        "direct_managed_identity_allowed": False,
    }
    value.update(overrides)
    return value


def _data_agent(root: Path, **overrides: Any) -> list[str]:
    body = {
        "status": "APPROVED",
        "item_digest": h("item"),
        "item_version_digest": h("item-version"),
        "source_binding_digests": {"gold-a": h("gold-a")},
        "tool_digest": h("tool"),
        "delegation": _delegation(),
        "predecessor_digest": h("predecessor"),
    }
    body.update(overrides)
    put(root, DATA_AGENT, make("fabric-iq-data-agent-approval.v1", body))
    return [
        "data-agent-approval", "--approval", DATA_AGENT,
        "--require-item-version", "--require-predecessor", "--require-source-bindings",
        *switches("data-agent-approval"),
    ]


def test_data_agent_approval_accepts_user_delegation(cli) -> None:
    passed(cli(*_data_agent(cli.root)))


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"delegation": _delegation(direct_managed_identity_allowed=True)}, "schema_invalid"),
        ({"delegation": _delegation(mode="managed-identity")}, "schema_invalid"),
        ({"delegation": _delegation(consent_recorded=False)}, "schema_invalid"),
        ({"source_binding_digests": {}}, "delegation_invalid"),
        ({"status": "HOLD"}, "status_not_executable"),
        ({"item_version_digest": "0" * 64}, "schema_invalid"),
    ],
)
def test_data_agent_approval_rejects_direct_identity_and_weak_evidence(cli, overrides, code) -> None:
    blocked(cli(*_data_agent(cli.root, **overrides)), code)


def test_data_agent_approval_requires_the_delegation_permissions_switch(cli) -> None:
    argv = [a for a in _data_agent(cli.root) if a != "--require-delegation-permissions"]
    blocked(cli(*argv), "switch_missing")


# --------------------------------------------------------------------------- #
# readiness-gate
# --------------------------------------------------------------------------- #


def test_readiness_gate_rejects_hold_and_direct_managed_identity(cli) -> None:
    argv = _readiness_set(cli.root, status="HOLD")
    blocked(cli(*argv), "status_not_executable")
    argv = _readiness_set(cli.root)
    put(
        cli.root,
        f"{EV}/readiness/data-agent-delegation.v1.json",
        make(
            "fabric-iq-data-agent-readiness.v1",
            {
                "status": "APPROVED",
                "delegation": _delegation(direct_managed_identity_allowed=True),
                "workspace_authorization_digest": h("wa"),
                "evidence_digest": h("e"),
                "config_digest": h("c"),
            },
        ),
    )
    blocked(cli(*argv), "schema_invalid")


def test_readiness_gate_requires_each_receipt_and_the_mandatory_switches(cli) -> None:
    argv = _readiness_set(cli.root)
    (cli.root / f"{EV}/readiness/region-tenant.v1.json").unlink()
    blocked(cli(*argv), "input_missing")
    argv = _readiness_set(cli.root)
    for drop in switches("readiness-gate"):
        blocked(cli(*[a for a in argv if a != drop]), "switch_missing")


# --------------------------------------------------------------------------- #
# Cloud change set builder (saved plan + plan.json + approval + apply receipt)
# --------------------------------------------------------------------------- #


TF_ACTIONS = {
    "create": ["create"],
    "update": ["update"],
    "delete": ["delete"],
    "replace": ["delete", "create"],
    "read": ["read"],
    "no-op": ["no-op"],
}


def tf_show(changes: list[tuple[str, str, Any]], **extra: Any) -> dict[str, Any]:
    """A minimal but structurally faithful `terraform show -json` plan document."""

    return {
        "format_version": "1.2",
        "terraform_version": "1.9.8",
        "resource_changes": [
            {
                "address": address,
                "mode": "managed",
                "type": address.split(".")[0],
                "name": address.split(".", 1)[1],
                "change": {
                    "actions": TF_ACTIONS[action],
                    "before": None,
                    "after": after,
                    "after_unknown": {},
                    "before_sensitive": False,
                    "after_sensitive": {},
                },
            }
            for address, action, after in changes
        ],
        **extra,
    }


def dependency_receipt_doc(root: Path) -> dict[str, Any]:
    """A receipt derived from real, passing 03.7/11/13 phase files written under root."""

    _phases(root)
    return make(
        "fabric-iq-dependency-preflight.v1",
        {
            "status": "PASSED",
            "phases": [
                {
                    "phase": state["phase"],
                    "plans": state["plans"],
                    "summaries": state["summaries"],
                    "verification_status": "passed",
                    "verification_sha256": state["verification_sha256"],
                }
                for state in v.inspect_dependency_state(root)
            ],
        },
        producer="plan-01",
    )


def dependency_receipt(root: Path) -> dict[str, Any]:
    receipt = dependency_receipt_doc(root)
    put(root, PREFLIGHT, receipt)
    return receipt


def cloud_set(
    root: Path,
    name: str,
    *,
    scope: str,
    stage: str,
    kinds: list[str],
    approval_rel: str,
    rates: dict[str, float] | None = None,
    action: str = "update",
    image_sha: str | None = None,
    evidence_refs: dict[str, str] | None = None,
    kill: bool = True,
    display: bool = False,
    sign_approval: bool = True,
    apply_extra: dict[str, Any] | None = None,
    plan_over: dict[str, Any] | None = None,
    approval_over: dict[str, Any] | None = None,
    apply_over: dict[str, Any] | None = None,
    tf_actions: dict[str, str] | None = None,
    tf_extra: list[tuple[str, str, Any]] | None = None,
    tf_after: dict[str, Any] | None = None,
    tf_raw: bytes | None = None,
    inspection_over: dict[str, Any] | None = None,
    dependency: bool = True,
    approval_inspected: bool = True,
) -> SimpleNamespace:
    if dependency:
        dependency_receipt(root)
    addresses = {kind: f"azapi_resource.{kind.replace('-', '_')}_main" for kind in kinds}
    changes = [
        (addresses[kind], (tf_actions or {}).get(kind, action), (tf_after or {}).get(kind, {"cfg": "cfg-" + kind}))
        for kind in kinds
    ] + list(tf_extra or [])
    show_raw = tf_raw if tf_raw is not None else json.dumps(tf_show(changes), sort_keys=True).encode()
    saved_bytes = f"concrete-saved-plan-{name}".encode()
    saved = v.sha256_bytes(saved_bytes)
    inspected = v.inspect_terraform_plan(show_raw, saved) if tf_raw is None else None
    inspected_configs = {r["address"]: r["config_sha256"] for r in (inspected or {}).get("resources", [])}
    actions = [
        {
            "resource_address": addresses[kind],
            "kind": kind,
            "action": action,
            "config_sha256": inspected_configs.get(addresses[kind], h("cfg-" + kind)),
        }
        for kind in kinds
    ]
    hashes = v.normalized_hashes(actions)
    common = {
        "predecessor_sha256": h("pred"),
        "image_sha256": image_sha or h("image"),
        "evidence_sha256": h("evidence"),
        "rollback_sha256": h("rollback"),
    }
    plan_rates = rates if rates is not None else {"main": 0}
    plan_body = {
        "status": "PLANNED",
        "scope": scope,
        "saved_plan_sha256": saved,
        "actions": actions,
        **hashes,
        "provider_lock_sha256": h("lock"),
        **common,
        "stage": stage,
        "rates": plan_rates,
        "kill_switch_armed": kill,
        "display_enabled": display,
        "audit_enabled": True,
        "evidence_refs": evidence_refs or {},
    }
    plan_body.update(plan_over or {})
    plan = make("fabric-iq-cloud-plan.v1", plan_body)
    inspection_doc = None
    if inspected is not None:
        inspection_doc = make("fabric-iq-plan-inspection.v1", {**inspected, **(inspection_over or {})})
    approval_body = {
        "status": "APPROVED",
        "scope": scope,
        "plan_content_sha256": plan["content_sha256"],
        "saved_plan_sha256": saved,
        **hashes,
        **common,
    }
    if inspected is not None and approval_inspected:
        approval_body["inspected_digest"] = inspected["inspected_digest"]
    approval_body.update(approval_over or {})
    approval = make("fabric-iq-cloud-change-approval.v1", approval_body, sign=sign_approval)
    apply_body = {
        "status": "APPLIED",
        "approval_content_sha256": approval["content_sha256"],
        "plan_content_sha256": plan["content_sha256"],
        "saved_plan_sha256": saved,
        **hashes,
        "state_sha256": h("state"),
        "applied_at": iso(NOW - timedelta(hours=1)),
        "stage": stage,
        "rates": plan_rates,
        "kill_switch_armed": kill,
        "display_enabled": display,
        **(apply_extra or {}),
    }
    apply_body.update(apply_over or {})
    apply = make("fabric-iq-cloud-apply.v1", apply_body)
    paths = SimpleNamespace(
        tf=f"{EV}/cloud-plans/{name}.tfplan",
        show=f"{EV}/cloud-plans/{name}.show.json",
        inspection=f"{EV}/cloud-plans/{name}.inspection.json",
        plan=f"{EV}/cloud-plans/{name}.plan.json",
        approval=approval_rel,
        apply=f"{EV}/cloud-applies/{name}.apply.json",
    )
    put(root, paths.tf, saved_bytes)
    put(root, paths.show, show_raw)
    if inspection_doc is not None:
        put(root, paths.inspection, inspection_doc)
    put(root, paths.plan, plan)
    put(root, paths.approval, approval)
    put(root, paths.apply, apply)
    return SimpleNamespace(
        plan_doc=plan,
        approval_doc=approval,
        apply_doc=apply,
        inspection_doc=inspection_doc,
        saved=saved,
        hashes=hashes,
        **vars(paths),
    )


ROLLOUT_APPROVAL = f"{EV}/approvals/rollout-alerts-01-cloud-change.json"


def _rollout_set(root: Path, **kwargs: Any) -> SimpleNamespace:
    defaults: dict[str, Any] = {
        "scope": "rollout-alerts",
        "stage": "off",
        "kinds": ["rollout", "alert"],
        "approval_rel": ROLLOUT_APPROVAL,
    }
    defaults.update(kwargs)
    return cloud_set(root, "rollout-alerts-01", **defaults)


def _gate_argv(cs: SimpleNamespace, *extra: str, apply: bool = True) -> list[str]:
    argv = [
        "cloud-change-gate",
        "--saved-plan", cs.tf,
        "--plan-json", cs.plan,
        "--inspection", cs.inspection,
        "--approval", cs.approval,
        "--require-exact-match", "--require-signature", "--require-no-delete", "--read-only",
        *extra,
    ]
    if apply:
        argv += ["--apply-receipt", cs.apply]
    return argv


def test_cloud_change_gate_accepts_an_exact_signed_saved_plan(cli) -> None:
    cs = _rollout_set(cli.root)
    passed(
        cli(
            *_gate_argv(
                cs, "--stage", "off", "--require-stage", "off", "--require-zero-rates", "--require-kill",
                "--require-no-native-display", "--require-audit", "--max-rate", "0.01",
            )
        )
    )


def test_cloud_change_gate_works_before_apply(cli) -> None:
    cs = _rollout_set(cli.root)
    passed(cli(*_gate_argv(cs, apply=False)))


def test_cloud_change_gate_never_mutates_the_repository(cli) -> None:
    cs = _rollout_set(cli.root)
    write_approvers(cli.root)  # the harness registry is test setup, not a validator write
    before = sorted(p.relative_to(cli.root).as_posix() for p in cli.root.rglob("*") if p.is_file())
    passed(cli(*_gate_argv(cs)))
    assert sorted(p.relative_to(cli.root).as_posix() for p in cli.root.rglob("*") if p.is_file()) == before


def test_cloud_change_gate_rejects_a_changed_or_empty_saved_plan(cli) -> None:
    cs = _rollout_set(cli.root)
    (cli.root / cs.tf).chmod(0o644)
    put(cli.root, cs.tf, b"tampered-plan-bytes")
    blocked(cli(*_gate_argv(cs)), "digest_mismatch")
    put(cli.root, cs.tf, b"")
    blocked(cli(*_gate_argv(cs)), "evidence_missing")


def test_cloud_change_gate_requires_declared_saved_plan_path(cli) -> None:
    cs = _rollout_set(cli.root)
    put(cli.root, f"{EV}/cloud-plans/other.txt", b"x")
    argv = _gate_argv(cs)
    argv[argv.index("--saved-plan") + 1] = f"{EV}/cloud-plans/other.txt"
    blocked(cli(*argv), "path_unknown")


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"approval_over": {"plan_content_sha256": h("other-plan")}}, "plan_mismatch"),
        ({"approval_over": {"saved_plan_sha256": h("other-saved")}}, "plan_mismatch"),
        ({"approval_over": {"actions_sha256": h("other")}}, "plan_mismatch"),
        ({"approval_over": {"config_sha256": h("other")}}, "plan_mismatch"),
        ({"approval_over": {"image_sha256": h("other")}}, "plan_mismatch"),
        ({"approval_over": {"rollback_sha256": h("other")}}, "plan_mismatch"),
        ({"approval_over": {"scope": "image-only"}}, "plan_mismatch"),
        ({"plan_over": {"actions_sha256": h("wrong")}}, "plan_mismatch"),
        ({"plan_over": {"addresses_sha256": h("wrong")}}, "plan_mismatch"),
        ({"plan_over": {"config_sha256": h("wrong")}}, "plan_mismatch"),
        ({"action": "delete"}, "plan_mismatch"),
        ({"action": "replace"}, "plan_mismatch"),
        ({"kinds": ["rollout", "image"]}, "plan_mismatch"),
        ({"apply_over": {"actions_sha256": h("other")}}, "binding_mismatch"),
        ({"apply_over": {"approval_content_sha256": h("other")}}, "binding_mismatch"),
        ({"apply_over": {"saved_plan_sha256": h("other")}}, "binding_mismatch"),
        ({"apply_over": {"stage": "shadow"}}, "plan_mismatch"),
        ({"sign_approval": False}, "signature_invalid"),
    ],
)
def test_cloud_change_gate_rejects_any_unbound_or_unsafe_change(cli, kwargs, code) -> None:
    cs = _rollout_set(cli.root, **kwargs)
    blocked(cli(*_gate_argv(cs)), code)


@pytest.mark.parametrize(
    ("kwargs", "flags", "code"),
    [
        ({"rates": {"main": 0.5}}, ["--max-rate", "0.05"], "threshold_not_met"),
        ({"rates": {"main": 0.01}}, ["--require-zero-rates"], "threshold_not_met"),
        ({"kill": False}, ["--require-kill"], "threshold_not_met"),
        ({"display": True}, ["--require-no-native-display"], "threshold_not_met"),
        ({"plan_over": {"audit_enabled": False}}, ["--require-audit"], "threshold_not_met"),
        ({}, ["--stage", "shadow"], "plan_mismatch"),
        ({}, ["--require-stage", "canary1"], "plan_mismatch"),
        ({}, ["--require-activation-only-actions"], "plan_mismatch"),
    ],
)
def test_cloud_change_gate_threshold_switches(cli, kwargs, flags, code) -> None:
    cs = _rollout_set(cli.root, **kwargs)
    blocked(cli(*_gate_argv(cs, *flags)), code)


def test_cloud_change_gate_requires_bound_evidence_references(cli) -> None:
    other = _rollout_set(cli.root)
    image_apply = other.apply
    cs = cloud_set(
        cli.root,
        "shadow-image-01",
        scope="image-only",
        stage="off",
        kinds=["image"],
        approval_rel=f"{EV}/approvals/shadow-image-01-cloud-change.json",
        evidence_refs={"image_apply": other.apply and v.sha256_bytes(b"not-the-doc")},
    )
    blocked(cli(*_gate_argv(cs, "--require-image-apply", image_apply)), "binding_mismatch")
    good = cloud_set(
        cli.root,
        "shadow-activation-01",
        scope="activation-only",
        stage="off",
        kinds=["stage", "interlock"],
        approval_rel=f"{EV}/approvals/shadow-activation-01-cloud-change.json",
        evidence_refs={"image_apply": other.apply and json.loads((cli.root / image_apply).read_text())["content_sha256"]},
    )
    passed(cli(*_gate_argv(good, "--require-image-apply", image_apply, "--require-activation-only-actions")))


def test_cloud_change_gate_rejects_expired_approval(cli) -> None:
    cs = _rollout_set(cli.root)
    blocked(cli(*_gate_argv(cs), now=NOW + timedelta(days=90)), "expired")


# --------------------------------------------------------------------------- #
# native-connection-readiness
# --------------------------------------------------------------------------- #

NATIVE_READINESS = f"{EV}/readiness/native-connection.v1.json"


def _native_fixture(root: Path, cli: Any, *, rates: dict[str, float] | None = None, stage: str = "off", **readiness: Any) -> list[str]:
    approval = obo_fixture(root, "API")
    passed(cli(*_branch_argv(approval)))
    implementation = json.loads((root / OBO_RECEIPT).read_text())
    cs = cloud_set(
        root,
        "control-plane-01",
        scope="control-plane",
        stage=stage,
        kinds=["provider-connection", "toolbox"],
        approval_rel=f"{EV}/approvals/cloud-change-set.v1.json",
        rates=rates,
    )
    body = {
        "status": "APPROVED",
        "apply_receipt_content_sha256": cs.apply_doc["content_sha256"],
        "obo_approval_content_sha256": approval["content_sha256"],
        "obo_implementation_content_sha256": implementation["content_sha256"],
        "stage": "off",
        "rates": {"main": 0},
        "kill_switch_armed": True,
        "connection_ready": True,
        "toolbox_ready": True,
        "evidence_digest": h("ev"),
        "config_digest": h("cfg"),
    }
    body.update(readiness)
    put(root, NATIVE_READINESS, make("fabric-iq-native-connection-readiness.v1", body))
    return [
        "native-connection-readiness",
        "--readiness", NATIVE_READINESS,
        "--apply-receipt", cs.apply,
        "--obo-approval", OBO_APPROVAL,
        "--obo-implementation", OBO_RECEIPT,
        "--require-stage", "off",
        *switches("native-connection-readiness"),
    ]


def test_native_connection_readiness_binds_apply_and_obo_receipts(cli) -> None:
    passed(cli(*_native_fixture(cli.root, cli)))


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"rates": {"main": 0.01}}, "threshold_not_met"),
        ({"stage": "shadow"}, "threshold_not_met"),
        ({"obo_implementation_content_sha256": h("x")}, "binding_mismatch"),
        ({"apply_receipt_content_sha256": h("x")}, "binding_mismatch"),
        ({"status": "HOLD"}, "status_not_executable"),
        ({"connection_ready": False}, "schema_invalid"),
    ],
)
def test_native_connection_readiness_fails_closed(cli, kwargs, code) -> None:
    blocked(cli(*_native_fixture(cli.root, cli, **kwargs)), code)


def test_native_connection_readiness_requires_off_stage_and_switches(cli) -> None:
    argv = _native_fixture(cli.root, cli)
    bad = list(argv)
    bad[bad.index("--require-stage") + 1] = "off"
    for drop in switches("native-connection-readiness"):
        blocked(cli(*[a for a in argv if a != drop]), "switch_missing")
    blocked(cli(*[a for a in argv if a not in {"--require-stage", "off"}]), "usage")


# --------------------------------------------------------------------------- #
# image-gate
# --------------------------------------------------------------------------- #


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
    )


def image_fixture(root: Path, *, commit: str | None = None, **cloud: Any) -> SimpleNamespace:
    files = {
        "Dockerfile": "FROM scratch\n",
        "uv.lock": "lock\n",
        "aiops_plugin.py": "x = 1\n",
        "src/a.py": "a = 0\n",
        "src/b.py": "b = 2\n",
    }
    for rel, text in files.items():
        _write(root, rel, text)
    if commit:
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "base")
        if commit == "dirty":
            _write(root, "src/a.py", "a = 1\n")
    manifest = {
        rel: v.sha256_bytes((root / rel).read_bytes()) for rel in ("aiops_plugin.py", "src/a.py", "src/b.py")
    }
    image = make(
        "fabric-iq-api-image.v1",
        {
            "status": "PASS",
            "registry_digest": "sha256:" + h("img"),
            "predecessor_digest": "sha256:" + h("pred-img"),
            "runtime_source_manifest": manifest,
            "dockerfile_sha256": v.sha256_bytes((root / "Dockerfile").read_bytes()),
            "lock_sha256": v.sha256_bytes((root / "uv.lock").read_bytes()),
            "plan09_config_digest": h("p09"),
            "sbom_sha256": h("sbom"),
            "provenance_sha256": h("prov"),
            "registry_receipt_sha256": h("receipt"),
            "health_target_hash": h("health"),
        },
    )
    image_rel = put(root, f"{EV}/images/api-shadow-01.image.json", image)
    options: dict[str, Any] = {
        "scope": "image-only",
        "stage": "off",
        "kinds": ["image"],
        "approval_rel": f"{EV}/approvals/shadow-image-01-cloud-change.json",
        "image_sha": v.image_binding(image),
        "evidence_refs": {"plan09_config": h("p09")},
        "apply_extra": {
            "deployed_image_digest": image["registry_digest"],
            "predecessor_image_digest": image["predecessor_digest"],
            "health_ready": True,
            "health_target_hash": h("health"),
            "provider_calls": 0,
            "display_calls": 0,
        },
    }
    options.update(cloud)
    cs = cloud_set(root, "shadow-image-01", **options)
    if commit == "clean":
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "all")
    return SimpleNamespace(image=image, image_rel=image_rel, cs=cs)


def _image_argv(fx: SimpleNamespace, *extra: str, apply: bool = True) -> list[str]:
    argv = [
        "image-gate",
        "--image", fx.image_rel,
        "--plan-json", fx.cs.plan,
        "--approval", fx.cs.approval,
        "--require-files", "aiops_plugin.py",
        "--require-runtime-glob", "src/**/*.py",
        *switches("image-gate"),
        *extra,
    ]
    if apply:
        argv += [
            "--apply-receipt", fx.cs.apply,
            "--require-deployed-digest", "--require-health-ready", "--require-provider-display-zero",
        ]
    return argv


def test_image_gate_binds_image_predecessor_source_and_config(cli) -> None:
    passed(cli(*_image_argv(image_fixture(cli.root))))
    passed(cli(*_image_argv(image_fixture(cli.root), apply=False)))


def test_image_gate_passes_a_clean_committed_tree(cli) -> None:
    passed(cli(*_image_argv(image_fixture(cli.root, commit="clean"), "--require-committed-clean-tree")))


def test_image_gate_rejects_uncommitted_runtime_source(cli) -> None:
    fx = image_fixture(cli.root, commit="dirty")  # manifest matches disk, disk differs from HEAD
    blocked(cli(*_image_argv(fx, "--require-committed-clean-tree")), "tree_unclean")


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda root: (root / "src/a.py").write_text("a = 7\n"), "digest_mismatch"),
        (lambda root: (root / "src/c.py").write_text("c = 3\n"), "digest_mismatch"),
        (lambda root: (root / "src/b.py").unlink(), "digest_mismatch"),
        (lambda root: (root / "Dockerfile").write_text("FROM other\n"), "digest_mismatch"),
        (lambda root: (root / "uv.lock").write_text("changed\n"), "digest_mismatch"),
    ],
)
def test_image_gate_rejects_source_or_build_input_drift(cli, mutate, code) -> None:
    fx = image_fixture(cli.root)
    mutate(cli.root)
    blocked(cli(*_image_argv(fx)), code)


@pytest.mark.parametrize(
    ("cloud", "code"),
    [
        ({"image_sha": h("other-image")}, "binding_mismatch"),
        ({"evidence_refs": {"plan09_config": h("other")}}, "binding_mismatch"),
        ({"scope": "rollout-alerts", "kinds": ["rollout"]}, "plan_mismatch"),
        ({"apply_extra": {"deployed_image_digest": "sha256:" + h("rogue"), "predecessor_image_digest": "sha256:" + h("pred-img"), "health_ready": True, "health_target_hash": h("health"), "provider_calls": 0, "display_calls": 0}}, "binding_mismatch"),
        ({"apply_extra": {"deployed_image_digest": "sha256:" + h("img"), "predecessor_image_digest": "sha256:" + h("other-pred"), "health_ready": True, "health_target_hash": h("health"), "provider_calls": 0, "display_calls": 0}}, "binding_mismatch"),
        ({"apply_extra": {"deployed_image_digest": "sha256:" + h("img"), "predecessor_image_digest": "sha256:" + h("pred-img"), "health_ready": False, "health_target_hash": h("health"), "provider_calls": 0, "display_calls": 0}}, "threshold_not_met"),
        ({"apply_extra": {"deployed_image_digest": "sha256:" + h("img"), "predecessor_image_digest": "sha256:" + h("pred-img"), "health_ready": True, "health_target_hash": h("health"), "provider_calls": 3, "display_calls": 0}}, "threshold_not_met"),
        ({"sign_approval": False}, "signature_invalid"),
    ],
)
def test_image_gate_rejects_unbound_images_and_unhealthy_applies(cli, cloud, code) -> None:
    blocked(cli(*_image_argv(image_fixture(cli.root, **cloud))), code)


def test_image_gate_requires_apply_receipt_for_deployed_digest_switches(cli) -> None:
    fx = image_fixture(cli.root)
    argv = _image_argv(fx, apply=False) + ["--require-deployed-digest"]
    blocked(cli(*argv), "evidence_missing")


def test_image_gate_requires_every_mandatory_switch(cli) -> None:
    fx = image_fixture(cli.root)
    for drop in switches("image-gate"):
        blocked(cli(*[a for a in _image_argv(fx) if a != drop]), "switch_missing")


# --------------------------------------------------------------------------- #
# Probes
# --------------------------------------------------------------------------- #

CAPABILITIES = ["entity_ids", "relationship_ids", "direction_predicate", "path_ids", "citations", "freshness", "generation", "pagination", "truncation"]


def _native_shape(root: Path, readiness_sha: str, **overrides: Any) -> list[str]:
    body = {
        "status": "PASSED",
        "connection_readiness_sha256": readiness_sha,
        "capabilities": {name: True for name in CAPABILITIES},
        "transport_receipt_digest": h("rcpt"),
        "evidence_digest": h("ev"),
        "config_digest": h("cfg"),
    }
    body.update(overrides)
    put(root, f"{EV}/probes/native-shape.v1.json", make("fabric-iq-native-shape.v1", body))
    return [
        "native-shape-probe",
        "--validate-existing", f"{EV}/probes/native-shape.v1.json",
        "--require-connection-readiness", NATIVE_READINESS,
        "--require-capabilities", ",".join(CAPABILITIES),
        "--require-status", "PASSED", "--require-current", "--require-evidence-config-digests", "--require-signature",
        "--read-only",
    ]


def test_native_shape_probe_validates_an_existing_receipt(cli) -> None:
    _native_fixture(cli.root, cli)
    readiness = json.loads((cli.root / NATIVE_READINESS).read_text())
    passed(cli(*_native_shape(cli.root, readiness["content_sha256"])))


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"connection_readiness_sha256": h("other")}, "binding_mismatch"),
        ({"capabilities": {**{name: True for name in CAPABILITIES}, "citations": False}}, "threshold_not_met"),
        ({"capabilities": {"entity_ids": True}}, "threshold_not_met"),
        ({"status": "HOLD"}, "status_not_executable"),
    ],
)
def test_native_shape_probe_fails_closed(cli, overrides, code) -> None:
    _native_fixture(cli.root, cli)
    readiness = json.loads((cli.root / NATIVE_READINESS).read_text())
    body = {"connection_readiness_sha256": readiness["content_sha256"], **overrides}
    blocked(cli(*_native_shape(cli.root, body.pop("connection_readiness_sha256"), **body)), code)


def test_live_probe_verbs_refuse_to_run_without_an_existing_receipt(cli) -> None:
    blocked(cli("native-shape-probe", "--read-only"), "live_unavailable")
    blocked(cli("obo-probe", "--read-only"), "live_unavailable")


def _obo_probe(root: Path, **overrides: Any) -> list[str]:
    body = {
        "status": "PASSED",
        "allowed_call_ok": True,
        "denied_call_ok": True,
        "token_retained": False,
        "transport_receipt_digest": h("rcpt"),
        "evidence_digest": h("ev"),
        "config_digest": h("cfg"),
    }
    body.update(overrides)
    put(root, f"{EV}/probes/obo.v1.json", make("fabric-iq-obo-probe.v1", body))
    return ["obo-probe", "--validate-existing", f"{EV}/probes/obo.v1.json", "--require-current", "--require-signature", "--read-only"]


def test_obo_probe_accepts_only_a_sanitized_allowed_and_denied_receipt(cli) -> None:
    passed(cli(*_obo_probe(cli.root)))


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"token_retained": True}, "schema_invalid"),
        ({"denied_call_ok": False}, "schema_invalid"),
        ({"allowed_call_ok": False}, "schema_invalid"),
        ({"status": "HOLD"}, "status_not_executable"),
        ({"access_token": "x"}, "unsafe_content"),
    ],
)
def test_obo_probe_fails_closed(cli, overrides, code) -> None:
    body = {k: x for k, x in overrides.items() if k != "access_token"}
    argv = _obo_probe(cli.root, **body)
    if "access_token" in overrides:
        path = cli.root / f"{EV}/probes/obo.v1.json"
        doc = json.loads(path.read_text())
        doc["access_token"] = "x"
        put(cli.root, f"{EV}/probes/obo.v1.json", doc)
    blocked(cli(*argv), code)


# --------------------------------------------------------------------------- #
# release-report
# --------------------------------------------------------------------------- #

RELEASE_1 = f"{EV}/releases/offline-88.release-01.json"
RELEASE_2 = f"{EV}/releases/offline-88.release-02.json"


def release_doc(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "decision": "PROMOTE",
        "case_count": 88,
        "paired_n": 88,
        "arms": ["A", "B", "C", "D"],
        "critical_gates_passed": True,
        "stage_at_run": "off",
        "provider_calls": 0,
        "display_calls": 0,
        "label_digests": {"reviewer-a": h("la"), "reviewer-b": h("lb")},
        "thresholds_sha256": h("thr"),
        "cases_sha256": h("cases"),
    }
    created = overrides.pop("created", None)
    body.update(overrides)
    return make("fabric-iq-release-report.v1", body, created=created, producer="plan-11" if created is None else "plan-25")


def test_release_report_validates_decision_and_newer_distinct_rerun(cli) -> None:
    put(cli.root, RELEASE_1, release_doc(created=NOW - timedelta(days=5)))
    put(cli.root, RELEASE_2, release_doc(created=NOW - timedelta(days=1), cases_sha256=h("cases-2")))
    passed(
        cli(
            "release-report", "--validate-existing", RELEASE_2, "--require-newer-than", RELEASE_1,
            "--require-decision", "PROMOTE", "--require-stage", "off", "--require-zero-provider-and-display-calls",
        )
    )


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"decision": "HOLD"}, "status_not_executable"),
        ({"case_count": 87}, "count_mismatch"),
        ({"paired_n": 80}, "count_mismatch"),
        ({"provider_calls": 1}, "schema_invalid"),
        ({"display_calls": 2}, "schema_invalid"),
        ({"stage_at_run": "shadow"}, "schema_invalid"),
        ({"arms": ["A", "B", "C"]}, "schema_invalid"),
        ({"critical_gates_passed": False}, "schema_invalid"),
    ],
)
def test_release_report_rejects_incomplete_or_live_reports(cli, overrides, code) -> None:
    put(cli.root, RELEASE_1, release_doc(**overrides))
    blocked(cli("release-report", "--validate-existing", RELEASE_1, "--require-decision", "PROMOTE"), code)


def test_release_report_rerun_must_be_newer_and_distinct(cli) -> None:
    older = release_doc(created=NOW - timedelta(days=5))
    put(cli.root, RELEASE_1, older)
    put(cli.root, RELEASE_2, release_doc(created=NOW - timedelta(days=9), cases_sha256=h("cases-2")))
    blocked(cli("release-report", "--validate-existing", RELEASE_2, "--require-newer-than", RELEASE_1), "binding_mismatch")
    put(cli.root, RELEASE_2, older)  # identical report copied: neither newer nor distinct
    blocked(cli("release-report", "--validate-existing", RELEASE_2, "--require-newer-than", RELEASE_1), "binding_mismatch")


# --------------------------------------------------------------------------- #
# signed-artifact
# --------------------------------------------------------------------------- #

LABELS_A = "evals/phase_03_8/labels/release-88.reviewer-a.v1.json"
LABELS_B = "evals/phase_03_8/labels/release-88.reviewer-b.v1.json"


def labels(count: int = 88, *, reviewer: str = "a", signer: str | None = None, **overrides: Any) -> dict[str, Any]:
    body = {
        "status": "SIGNED",
        "items": [{"case_id": f"case-{i}", "label_sha256": h(f"{reviewer}-{i}")} for i in range(count)],
        "reviewer_id_hash": h("reviewer-" + reviewer),
        "order_digest": h("order-" + reviewer),
        "blinded": True,
    }
    body.update(overrides)
    return make("fabric-iq-release-labels.v1", body, signer=reviewer if signer is None else signer)


def _signed_argv(*extra: str) -> list[str]:
    return [
        "signed-artifact", "--artifact", LABELS_A, "--peer", LABELS_B, "--schema", "fabric-iq-release-labels.v1",
        "--require-count", "88", "--require-roles", "reviewer", "--require-status", "SIGNED",
        "--require-independent-reviewers", "--require-signatures", "--require-current", "--read-only", *extra,
    ]


def test_signed_artifact_accepts_two_independent_reviewers(cli) -> None:
    put(cli.root, LABELS_A, labels())
    put(cli.root, LABELS_B, labels(reviewer="b"))
    passed(cli(*_signed_argv()))


def test_signed_artifact_enforces_counts_roles_and_independence(cli) -> None:
    put(cli.root, LABELS_A, labels())
    put(cli.root, LABELS_B, labels(reviewer="b"))
    argv = [a if a != "reviewer" else "adjudicator" for a in _signed_argv()]
    blocked(cli(*argv), "role_missing")
    put(cli.root, LABELS_A, labels(87))
    blocked(cli(*_signed_argv()), "count_mismatch")
    put(cli.root, LABELS_A, labels())
    put(cli.root, LABELS_B, labels(reviewer="b", reviewer_id_hash=h("reviewer-a")))
    blocked(cli(*_signed_argv()), "reviewer_not_independent")
    put(cli.root, LABELS_B, labels(reviewer="b", order_digest=h("order-a")))
    blocked(cli(*_signed_argv()), "reviewer_not_independent")
    # Stricter equivalent of the old copied-signer-hash case: reviewer B's artifact is
    # genuinely signed by reviewer A's approver identity, so it authenticates but is
    # not independent.
    same_signer = labels(reviewer="b", signer="a")
    put(cli.root, LABELS_B, same_signer)
    blocked(cli(*_signed_argv()), "reviewer_not_independent")


def test_signed_artifact_rejects_unsigned_unblinded_or_wrong_path(cli) -> None:
    put(cli.root, LABELS_B, labels(reviewer="b"))
    unsigned = labels()
    unsigned.pop("signatures")
    put(cli.root, LABELS_A, unsigned)
    blocked(cli(*_signed_argv()), "signature_invalid")
    put(cli.root, LABELS_A, labels(blinded=False))
    blocked(cli(*_signed_argv()), "schema_invalid")
    put(cli.root, "evals/phase_03_8/labels/elsewhere.json", labels())
    argv = _signed_argv()
    argv[argv.index("--artifact") + 1] = "evals/phase_03_8/labels/elsewhere.json"
    blocked(cli(*argv), "path_unknown")
    blocked(cli("signed-artifact", "--artifact", LABELS_A, "--schema", "fabric-iq-no-such.v1"), "schema_invalid")
    blocked(cli("signed-artifact", "--artifact", LABELS_A, "--schema", "fabric-iq-network-readiness.v1"), "path_unknown")


def test_signed_artifact_accepts_tracer_labels_and_status_filter(cli) -> None:
    body = {
        "status": "SIGNED",
        "items": [{"case_id": f"t-{i}", "label_sha256": h(f"t{i}")} for i in range(20)],
        "reviewer_id_hash": h("expert"),
        "order_digest": h("order"),
        "blinded": True,
    }
    put(cli.root, "evals/phase_03_8/labels/tracer-20.labels.v1.json", make("fabric-iq-tracer-labels.v1", body, roles=["expert-labeler"]))
    argv = [
        "signed-artifact", "--artifact", "evals/phase_03_8/labels/tracer-20.labels.v1.json",
        "--schema", "fabric-iq-tracer-labels.v1", "--require-count", "20", "--require-status", "SIGNED",
    ]
    passed(cli(*argv))
    blocked(cli(*argv[:-1], "HOLD"), "status_not_executable")


# --------------------------------------------------------------------------- #
# Stage lifecycle builders
# --------------------------------------------------------------------------- #

START_REPORT = f"{EV}/rollout/shadow-01/start.json"
SHADOW_FINAL = f"{EV}/rollout/shadow-01/final.json"
CANARY1_FINAL = f"{EV}/rollout/canary1-01/final.json"
CANARY2_FINAL = f"{EV}/rollout/canary2-01/final.json"
COST = f"{EV}/rollout/shadow-01/cost.json"
ROLLBACK_START = f"{EV}/rollout/rollback-01/start.json"
ROLLBACK_REPORT = f"{EV}/rollout/rollback-01/report.json"
REHEARSAL = f"{EV}/rollout/pre-canary-off-rehearsal-01/report.json"
SHADOW_APPROVAL = f"{EV}/approvals/shadow-activation-01-cloud-change.json"
T0 = NOW - timedelta(days=9)
HOUR = timedelta(hours=1)


def simple_image(root: Path) -> tuple[str, dict[str, Any]]:
    image = make(
        "fabric-iq-api-image.v1",
        {
            "status": "PASS",
            "registry_digest": "sha256:" + h("img"),
            "predecessor_digest": "sha256:" + h("pred-img"),
            "runtime_source_manifest": {"src/a.py": h("a")},
            "dockerfile_sha256": h("docker"),
            "lock_sha256": h("lock"),
            "plan09_config_digest": h("p09"),
            "sbom_sha256": h("sbom"),
            "provenance_sha256": h("prov"),
            "registry_receipt_sha256": h("receipt"),
            "health_target_hash": h("health"),
        },
    )
    return put(root, f"{EV}/images/api-shadow-01.image.json", image), image


def activation(root: Path, **cloud: Any) -> SimpleNamespace:
    image_rel, image = simple_image(root)
    options: dict[str, Any] = {
        "scope": "activation-only",
        "stage": "shadow",
        "kinds": ["stage", "interlock"],
        "approval_rel": SHADOW_APPROVAL,
        "apply_extra": {"deployed_image_digest": image["registry_digest"]},
    }
    options.update(cloud)
    cs = cloud_set(root, "shadow-activation-01", **options)
    cs.image_rel = image_rel
    cs.image_doc = image
    return cs


def shadow_start_obs(root: Path, **overrides: Any) -> str:
    options: dict[str, Any] = {
        "observed_from": T0,
        "observed_to": T0 + HOUR,
        "flags": {"off_kill_zero_native_calls": True, "native_display_enabled": False},
        "spans": sorted(v.REQUIRED_SPANS),
    }
    options.update(overrides)
    return obs(root, "shadow-start", "shadow-start", "shadow", **options)


def _start_argv(cs: SimpleNamespace, observation_rel: str | None = "shadow-start", *extra: str) -> list[str]:
    argv = [
        "stage-start", "--stage", "shadow",
        "--authorization", cs.approval, "--apply-receipt", cs.apply, "--image", cs.image_rel,
        "--start", START_REPORT,
        "--require-deployed-stage-observation", "--require-no-native-display",
        "--require-off-kill-zero-native-calls", "--require-real-operation-child-spans",
        *switches("stage-start"), *extra,
    ]
    if observation_rel:
        argv += ["--observation", f"{EV}/observations/{observation_rel}.json"]
    return argv


def started_shadow(cli: Any) -> SimpleNamespace:
    cs = activation(cli.root)
    shadow_start_obs(cli.root)
    passed(cli(*_start_argv(cs)))
    return cs


# --------------------------------------------------------------------------- #
# stage-start
# --------------------------------------------------------------------------- #


def test_stage_start_creates_a_non_authoritative_report(cli) -> None:
    cs = activation(cli.root)
    shadow_start_obs(cli.root)
    report = passed(cli(*_start_argv(cs)))
    start = json.loads((cli.root / START_REPORT).read_text())
    assert start["authority"] is False and start["observation_only"] is True
    assert start["status"] == "OBSERVED" and start["display_enabled"] is False
    assert start["activation_apply_content_sha256"] == cs.apply_doc["content_sha256"]
    assert start["started_at"] == iso(T0)
    assert report["artifacts"]["--start"]["created"] == "true"
    blocked(cli(*_start_argv(cs)), "output_exists")


@pytest.mark.parametrize(
    ("cloud", "obs_over", "code"),
    [
        ({"approval_over": {"plan_content_sha256": h("x")}}, {}, "binding_mismatch"),
        ({"apply_over": {"approval_content_sha256": h("x")}}, {}, "binding_mismatch"),
        ({"scope": "rollout-alerts", "kinds": ["rollout"]}, {}, "plan_mismatch"),
        ({"stage": "off"}, {}, "threshold_not_met"),
        ({"display": True}, {}, "threshold_not_met"),
        ({"apply_extra": {"deployed_image_digest": "sha256:" + h("rogue")}}, {}, "binding_mismatch"),
        ({"sign_approval": False}, {}, "signature_invalid"),
        ({}, {"spans": ["turn"]}, "evidence_missing"),
        ({}, {"flags": {"off_kill_zero_native_calls": False, "native_display_enabled": False}}, "evidence_missing"),
        ({}, {"flags": {"off_kill_zero_native_calls": True, "native_display_enabled": True}}, "threshold_not_met"),
        ({}, {"observed_to": NOW + timedelta(days=3)}, "not_yet_valid"),
    ],
)
def test_stage_start_rejects_unbound_or_unproven_activation(cli, cloud, obs_over, code) -> None:
    cs = activation(cli.root, **cloud)
    shadow_start_obs(cli.root, **obs_over)
    blocked(cli(*_start_argv(cs)), code)
    assert not (cli.root / START_REPORT).exists()


def test_stage_start_needs_observation_switches_and_distinct_paths(cli) -> None:
    cs = activation(cli.root)
    shadow_start_obs(cli.root)
    blocked(cli(*_start_argv(cs, None)), "evidence_missing")
    for drop in switches("stage-start"):
        blocked(cli(*[a for a in _start_argv(cs) if a != drop]), "switch_missing")
    argv = _start_argv(cs)
    argv[argv.index("--start") + 1] = cs.image_rel
    blocked(cli(*argv), "path_duplicate")
    argv = _start_argv(cs)
    argv[argv.index("--stage") + 1] = "canary1"
    blocked(cli(*argv), "usage")  # canary stages take no shadow observation or shadow-only switches


def test_stage_start_rejects_wrong_observation_kind(cli) -> None:
    cs = activation(cli.root)
    obs(cli.root, "shadow-start", "interval", "shadow", observed_from=T0, observed_to=T0 + HOUR)
    blocked(cli(*_start_argv(cs)), "binding_mismatch")


# --------------------------------------------------------------------------- #
# interval-ready
# --------------------------------------------------------------------------- #


def _interval_argv(cs: SimpleNamespace, observation_name: str | None = "interval", *extra: str) -> list[str]:
    argv = [
        "interval-ready", "--stage", "shadow", "--start", START_REPORT,
        "--require-activation-apply", cs.apply, "--require-authority-false", "--require-report-only", "--read-only",
        *extra,
    ]
    if observation_name:
        argv += ["--observation", f"{EV}/observations/{observation_name}.json"]
    return argv


def _interval_obs(root: Path, **overrides: Any) -> None:
    options: dict[str, Any] = {"observed_from": T0 + 2 * HOUR, "observed_to": NOW - HOUR, "turns": 250}
    options.update(overrides)
    obs(root, "interval", "interval", "shadow", **options)


def test_interval_ready_uses_provider_timestamps_and_counted_turns(cli) -> None:
    cs = started_shadow(cli)
    _interval_obs(cli.root)
    passed(cli(*_interval_argv(cs, "interval", "--min-days", "7", "--min-turns", "200")))


@pytest.mark.parametrize(
    ("obs_over", "extra", "code"),
    [
        ({"observed_to": T0 + timedelta(days=3)}, ["--min-days", "7"], "interval_not_elapsed"),
        ({"observed_from": T0 - timedelta(days=1)}, ["--min-days", "7"], "interval_not_elapsed"),
        ({"turns": 10}, ["--min-turns", "200"], "threshold_not_met"),
        ({"counts": {"additional_turns": 10}}, ["--min-additional-turns", "500"], "threshold_not_met"),
        ({"windows": [win(NOW - 3 * HOUR)]}, ["--consecutive-windows", "2", "--window-minutes", "15"], "threshold_not_met"),
        (
            {"windows": [win(NOW - 3 * HOUR), win(NOW - 2 * HOUR, provider_calls=1)]},
            ["--consecutive-windows", "2", "--window-minutes", "15"],
            "threshold_not_met",
        ),
        (
            {"windows": [win(NOW - 3 * HOUR), win(NOW - 2 * HOUR, off_kill=False)]},
            ["--consecutive-windows", "2", "--window-minutes", "15"],
            "threshold_not_met",
        ),
        (
            {"windows": [win(NOW - 3 * HOUR), win(NOW - 2 * HOUR, minutes=10)]},
            ["--consecutive-windows", "2", "--window-minutes", "15"],
            "threshold_not_met",
        ),
        (
            {"windows": [win(NOW - 3 * HOUR), win(NOW - 3 * HOUR + timedelta(minutes=5))]},
            ["--consecutive-windows", "2", "--window-minutes", "15"],
            "threshold_not_met",
        ),
    ],
)
def test_interval_ready_fails_closed(cli, obs_over, extra, code) -> None:
    cs = started_shadow(cli)
    _interval_obs(cli.root, **obs_over)
    blocked(cli(*_interval_argv(cs, "interval", *extra)), code)


def test_interval_ready_accepts_two_independent_zero_call_windows(cli) -> None:
    cs = started_shadow(cli)
    _interval_obs(cli.root, windows=[win(NOW - 3 * HOUR), win(NOW - 2 * HOUR)])
    passed(cli(*_interval_argv(cs, "interval", "--consecutive-windows", "2", "--window-minutes", "15")))


def test_interval_ready_never_synthesizes_elapsed_time(cli) -> None:
    cs = started_shadow(cli)
    blocked(cli(*_interval_argv(cs, None, "--min-days", "7")), "evidence_missing")
    passed(cli(*_interval_argv(cs, None)))  # no threshold requested -> no observation needed


def test_interval_ready_rejects_other_activation_and_wrong_stage(cli) -> None:
    cs = started_shadow(cli)
    _interval_obs(cli.root)
    other = cloud_set(
        cli.root, "canary1-01", scope="canary", stage="canary1", kinds=["stage", "rate"],
        approval_rel=f"{EV}/approvals/cloud-change-set.v1.json",
    )
    argv = _interval_argv(cs, "interval", "--min-days", "7")
    argv[argv.index("--require-activation-apply") + 1] = other.apply
    blocked(cli(*argv), "binding_mismatch")
    argv = _interval_argv(cs, "interval", "--min-days", "7")
    argv[argv.index("--stage") + 1] = "canary1"
    blocked(cli(*argv), "binding_mismatch")


# --------------------------------------------------------------------------- #
# stage-final (shadow)
# --------------------------------------------------------------------------- #


def _final_obs(root: Path, **overrides: Any) -> None:
    options: dict[str, Any] = {
        "observed_from": T0 + HOUR,
        "observed_to": NOW - HOUR,
        "turns": 250,
        "flags": {"native_display_enabled": False},
        "probe": GOOD_PROBE,
    }
    options.update(overrides)
    obs(root, "shadow-final", "stage-final", "shadow", **options)


def _final_argv(cs: SimpleNamespace, *extra: str) -> list[str]:
    return [
        "stage-final", "--stage", "shadow", "--start", START_REPORT, "--authorization", cs.approval,
        "--apply-receipt", cs.apply, "--observation", f"{EV}/observations/shadow-final.json",
        "--output", SHADOW_FINAL, "--min-days", "7", "--min-turns", "200",
        "--require-no-native-display", "--require-report-only-start",
        *switches("stage-final"), *extra,
    ]


def test_stage_final_shadow_creates_the_immutable_report(cli) -> None:
    cs = started_shadow(cli)
    _final_obs(cli.root)
    report = passed(cli(*_final_argv(cs)))
    final = json.loads((cli.root / SHADOW_FINAL).read_text())
    assert final["status"] == "COMPLETE" and final["stage"] == "shadow"
    assert final["turns"] == 250 and final["elapsed_days"] >= 7
    assert final["data_agent_probe"]["mode"] == "deployed-application"
    assert report["artifacts"]["--output"]["created"] == "true"
    blocked(cli(*_final_argv(cs)), "output_exists")


@pytest.mark.parametrize(
    ("obs_over", "code"),
    [
        ({"probe": {**GOOD_PROBE, "mode": "direct-agent"}}, "evidence_missing"),
        ({"probe": {**GOOD_PROBE, "allowed_caller_ok": False}}, "evidence_missing"),
        ({"probe": {**GOOD_PROBE, "denied_caller_ok": False}}, "evidence_missing"),
        ({"probe": None}, "evidence_missing"),
        ({"observed_to": T0 + timedelta(days=3)}, "interval_not_elapsed"),
        ({"observed_from": T0 - timedelta(days=2)}, "interval_not_elapsed"),
        ({"turns": 199}, "threshold_not_met"),
        ({"flags": {"native_display_enabled": True}}, "threshold_not_met"),
        ({"flags": {}}, "evidence_missing"),
        ({"observed_to": NOW + timedelta(days=1)}, "not_yet_valid"),
    ],
)
def test_stage_final_shadow_rejects_incomplete_intervals_and_evidence(cli, obs_over, code) -> None:
    cs = started_shadow(cli)
    _final_obs(cli.root, **obs_over)
    blocked(cli(*_final_argv(cs)), code)
    assert not (cli.root / SHADOW_FINAL).exists()


def test_stage_final_requires_observation_new_path_and_declared_output(cli) -> None:
    cs = started_shadow(cli)
    blocked(cli(*_final_argv(cs)), "input_missing")
    _final_obs(cli.root)
    blocked(cli(*[a for a in _final_argv(cs) if a != "--require-new-path"]), "switch_missing")
    argv = _final_argv(cs)
    argv[argv.index("--output") + 1] = CANARY1_FINAL
    blocked(cli(*argv), "path_unknown")
    argv = _final_argv(cs)
    argv.remove("--min-days")
    argv.remove("7")
    blocked(cli(*argv), "usage")


def test_stage_final_rejects_a_start_bound_to_another_activation(cli) -> None:
    cs = started_shadow(cli)
    _final_obs(cli.root)
    other = cloud_set(
        cli.root, "shadow-activation-01", scope="activation-only", stage="shadow", kinds=["stage", "interlock"],
        approval_rel=SHADOW_APPROVAL, apply_extra={"deployed_image_digest": "sha256:" + h("img")},
        apply_over={"state_sha256": h("different-state")},
    )
    assert other.apply == cs.apply
    blocked(cli(*_final_argv(cs)), "binding_mismatch")


# --------------------------------------------------------------------------- #
# stage-final (canary)
# --------------------------------------------------------------------------- #


def canary_chain(root: Path, stage: str, *, started: datetime, start_auth_override: str | None = None) -> SimpleNamespace:
    params: dict[str, Any] = {
        "scope": "canary", "stage": stage, "kinds": ["stage", "rate"],
        "approval_rel": f"{EV}/approvals/cloud-change-set.v1.json", "rates": {"main": 0.01},
    }
    first = cloud_set(root, f"{stage}-01", **params)
    auth = make(
        "fabric-iq-stage-authorization.v1",
        {
            "status": "APPROVED", "stage": stage, "max_rate": 0.01,
            "plan_content_sha256": first.plan_doc["content_sha256"], "saved_plan_sha256": first.saved,
            "shadow_final_content_sha256": h("shadow"), "cost_content_sha256": h("cost"),
        },
        producer="plan-33",
    )
    auth_rel = put(root, f"{EV}/approvals/{stage}-01.json", auth)
    cs = cloud_set(root, f"{stage}-01", apply_over={"approval_content_sha256": auth["content_sha256"]}, **params)
    start = make(
        "fabric-iq-stage-start.v1",
        {
            "status": "STARTED", "stage": stage,
            "authorization_content_sha256": start_auth_override or auth["content_sha256"],
            "apply_content_sha256": cs.apply_doc["content_sha256"],
            "started_at": iso(started), "max_rate": 0.01, "native_display_enabled": True,
        },
        producer="plan-13",
    )
    start_rel = put(root, f"{EV}/rollout/{stage}-01/start.json", start)
    return SimpleNamespace(cs=cs, auth_rel=auth_rel, start_rel=start_rel, auth=auth)


def _canary_argv(chain: SimpleNamespace, stage: str, *extra: str) -> list[str]:
    return [
        "stage-final", "--stage", stage, "--start", chain.start_rel, "--authorization", chain.auth_rel,
        "--apply-receipt", chain.cs.apply, "--observation", f"{EV}/observations/{stage}-final.json",
        "--output", f"{EV}/rollout/{stage}-01/final.json", "--require-new-path", *extra,
    ]


def test_stage_final_canary1_enforces_rate_and_turn_thresholds(cli) -> None:
    chain = canary_chain(cli.root, "canary1", started=NOW - timedelta(days=9))
    good = {"observed_from": NOW - timedelta(days=9), "observed_to": NOW - HOUR, "turns": 250, "max_rate": 0.005, "flags": {"native_display_enabled": True}}
    obs(cli.root, "canary1-final", "stage-final", "canary1", **good)
    argv = _canary_argv(chain, "canary1", "--min-days", "7", "--min-turns", "200", "--max-rate", "0.01")
    passed(cli(*argv))
    assert json.loads((cli.root / CANARY1_FINAL).read_text())["stage"] == "canary1"


@pytest.mark.parametrize(
    ("obs_over", "extra", "code"),
    [
        ({"max_rate": 0.02}, ["--min-days", "7", "--min-turns", "200", "--max-rate", "0.01"], "threshold_not_met"),
        ({"turns": 5}, ["--min-days", "7", "--min-turns", "200", "--max-rate", "0.01"], "threshold_not_met"),
        ({}, ["--min-days", "7", "--min-turns", "200"], "usage"),
        ({}, ["--min-days", "7", "--max-rate", "0.01"], "usage"),
        ({}, ["--min-days", "30", "--min-turns", "200", "--max-rate", "0.01"], "interval_not_elapsed"),
        ({"flags": {"native_display_enabled": True}}, ["--min-days", "7", "--min-turns", "200", "--max-rate", "0.01", "--require-no-native-display"], "threshold_not_met"),
    ],
)
def test_stage_final_canary1_fails_closed(cli, obs_over, extra, code) -> None:
    chain = canary_chain(cli.root, "canary1", started=NOW - timedelta(days=9))
    options = {"observed_from": NOW - timedelta(days=9), "observed_to": NOW - HOUR, "turns": 250, "max_rate": 0.005, "flags": {"native_display_enabled": True}}
    options.update(obs_over)
    obs(cli.root, "canary1-final", "stage-final", "canary1", **options)
    blocked(cli(*_canary_argv(chain, "canary1", *extra)), code)


def test_stage_final_rejects_a_start_bound_to_a_different_authorization(cli) -> None:
    chain = canary_chain(cli.root, "canary1", started=NOW - timedelta(days=9), start_auth_override=h("other-auth"))
    obs(cli.root, "canary1-final", "stage-final", "canary1", observed_from=NOW - timedelta(days=9), observed_to=NOW - HOUR, turns=250, max_rate=0.005, flags={"native_display_enabled": True})
    blocked(cli(*_canary_argv(chain, "canary1", "--min-days", "7", "--min-turns", "200", "--max-rate", "0.01")), "binding_mismatch")


def test_stage_final_canary2_counts_additional_turns(cli) -> None:
    chain = canary_chain(cli.root, "canary2", started=NOW - timedelta(days=20))
    options = {"observed_from": NOW - timedelta(days=20), "observed_to": NOW - HOUR, "turns": 900, "max_rate": 0.04, "flags": {"native_display_enabled": True}}
    extra = ["--min-days", "14", "--min-additional-turns", "500", "--max-rate", "0.05"]
    obs(cli.root, "canary2-final", "stage-final", "canary2", counts={"additional_turns": 100}, **options)
    blocked(cli(*_canary_argv(chain, "canary2", *extra)), "threshold_not_met")
    obs_path = cli.root / f"{EV}/observations/canary2-final.json"
    obs_path.unlink()
    obs(cli.root, "canary2-final", "stage-final", "canary2", counts={"additional_turns": 600}, **options)
    blocked(cli(*_canary_argv(chain, "canary2", "--min-days", "14", "--max-rate", "0.05")), "usage")
    passed(cli(*_canary_argv(chain, "canary2", *extra)))
    assert json.loads((cli.root / CANARY2_FINAL).read_text())["additional_turns"] == 600


# --------------------------------------------------------------------------- #
# cost-gate and promotion-gate
# --------------------------------------------------------------------------- #


def shadow_final(root: Path, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": "COMPLETE", "stage": "shadow", "start_content_sha256": h("start"),
        "observation_content_sha256": h("obs"), "started_at": iso(T0), "ended_at": iso(NOW - HOUR),
        "turns": 250, "additional_turns": 0, "elapsed_days": 8.9, "max_rate_observed": 0,
        "native_display_enabled": False, "data_agent_probe": GOOD_PROBE,
    }
    body.update(overrides)
    doc = make("fabric-iq-stage-report.v1", body, producer="plan-19")
    put(root, SHADOW_FINAL, doc)
    return doc


def cost_doc(root: Path, shadow: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": "PASS", "quote_digest": h("quote"), "capacity_cost_digest": h("capacity"),
        "window_start": iso(T0), "window_end": iso(NOW - HOUR), "same_window": True,
        "attributable_cost_micro": 100, "budget_micro": 500, "shadow_final_content_sha256": shadow["content_sha256"],
    }
    body.update(overrides)
    doc = make("fabric-iq-canary-cost.v1", body)
    put(root, COST, doc)
    return doc


def test_cost_gate_requires_same_window_current_and_within_budget(cli) -> None:
    shadow = shadow_final(cli.root)
    cost_doc(cli.root, shadow)
    argv = ["cost-gate", "--cost", COST, "--shadow", SHADOW_FINAL, "--read-only", *switches("cost-gate")]
    passed(cli(*argv))
    for overrides, code in (
        ({"window_end": iso(NOW - 2 * HOUR)}, "binding_mismatch"),
        ({"window_start": iso(T0 - HOUR)}, "binding_mismatch"),
        ({"attributable_cost_micro": 501}, "threshold_not_met"),
        ({"shadow_final_content_sha256": h("other")}, "binding_mismatch"),
        ({"same_window": False}, "schema_invalid"),
        ({"status": "HOLD"}, "status_not_executable"),
    ):
        cost_doc(cli.root, shadow, **overrides)
        blocked(cli(*argv), code)
    cost_doc(cli.root, shadow)
    blocked(cli(*argv, now=NOW + timedelta(days=90)), "expired")
    blocked(cli("cost-gate", "--cost", COST, "--shadow", SHADOW_FINAL), "switch_missing")


def test_cost_gate_rejects_a_non_shadow_report(cli) -> None:
    shadow = shadow_final(cli.root, stage="canary1")
    cost_doc(cli.root, shadow)
    blocked(cli("cost-gate", "--cost", COST, "--shadow", SHADOW_FINAL, *switches("cost-gate")), "binding_mismatch")


AUTH_OUT = f"{EV}/approvals/canary1-01.json"
SIGNATURES = f"{EV}/signatures/canary1.json"
FOUR = ["sre", "security", "governance", "fabric-steward"]


def promotion_fixture(root: Path, *, shadow_over: dict[str, Any] | None = None, sign_digest: str | None = None, roles: list[str] | None = None, plan_stage: str = "canary1", dependency: bool = True) -> SimpleNamespace:
    shadow = shadow_final(root, **(shadow_over or {}))
    cost = cost_doc(root, shadow)
    cs = cloud_set(
        root, "canary1-01", scope="canary", stage=plan_stage, kinds=["stage", "rate"],
        approval_rel=f"{EV}/approvals/cloud-change-set.v1.json", rates={"main": 0.01}, dependency=dependency,
    )
    created = NOW - HOUR
    expires = created + timedelta(days=14)
    expected = v.finalize_document(
        "fabric-iq-stage-authorization.v1",
        {
            "status": "APPROVED", "stage": "canary1", "max_rate": 0.01,
            "plan_content_sha256": cs.plan_doc["content_sha256"], "saved_plan_sha256": cs.saved,
            "shadow_final_content_sha256": shadow["content_sha256"], "cost_content_sha256": cost["content_sha256"],
            "inspected_digest": cs.inspection_doc["inspected_digest"],
        },
        REG, NOW, producer="plan-33",
        input_digests={
            "shadow": shadow["content_sha256"], "cost": cost["content_sha256"],
            "plan": cs.plan_doc["content_sha256"], "inspection": cs.inspection_doc["content_sha256"],
        },
        created_at=created, expires_at=expires,
    )
    signature_set = {
        "schema_version": "fabric-iq-signature-set.v1", "created_at": iso(created), "expires_at": iso(expires),
        "signatures": [
            sign_entry(expected, role, signed_at=iso(created + timedelta(minutes=5)), digest=sign_digest)
            for role in (roles or FOUR)
        ],
    }
    put(root, SIGNATURES, signature_set)
    return SimpleNamespace(cs=cs, shadow=shadow, cost=cost)


def _promotion_argv(fx: SimpleNamespace, *, signatures: bool = True, approvers: str = ",".join(FOUR), max_rate: str = "0.01") -> list[str]:
    argv = [
        "promotion-gate", "--stage", "canary1", "--shadow", SHADOW_FINAL, "--cost", COST,
        "--saved-plan", fx.cs.tf, "--plan-json", fx.cs.plan, "--inspection", fx.cs.inspection, "--output", AUTH_OUT,
        "--max-rate", max_rate, "--require-approvers", approvers, "--require-new-path",
    ]
    if signatures:
        argv += ["--signatures", SIGNATURES]
    return argv


def test_promotion_gate_creates_a_signed_authorization_bound_to_the_exact_plan(cli) -> None:
    fx = promotion_fixture(cli.root)
    passed(cli(*_promotion_argv(fx)))
    auth = json.loads((cli.root / AUTH_OUT).read_text())
    assert auth["stage"] == "canary1" and auth["max_rate"] == 0.01
    assert auth["saved_plan_sha256"] == fx.cs.saved
    assert {s["role"] for s in auth["signatures"]} == set(FOUR)
    # The cloud-change gate then accepts it as the signed approval for the saved plan.
    passed(cli("cloud-change-gate", "--saved-plan", fx.cs.tf, "--plan-json", fx.cs.plan, "--inspection", fx.cs.inspection, "--approval", AUTH_OUT, "--read-only", "--max-rate", "0.01"))
    blocked(cli(*_promotion_argv(fx)), "output_exists")


@pytest.mark.parametrize(
    ("kwargs", "argv_over", "code"),
    [
        ({"sign_digest": h("not-the-authorization")}, {}, "signature_invalid"),
        ({"roles": FOUR[:3]}, {}, "role_missing"),
        ({}, {"signatures": False}, "role_missing"),
        ({}, {"approvers": "sre,security"}, "role_missing"),
        ({}, {"max_rate": "0.02"}, "threshold_not_met"),
        ({}, {"max_rate": "0"}, "threshold_not_met"),
        ({"shadow_over": {"elapsed_days": 3.0}}, {}, "threshold_not_met"),
        ({"shadow_over": {"turns": 50}}, {}, "threshold_not_met"),
        ({"shadow_over": {"data_agent_probe": {**GOOD_PROBE, "mode": "direct-agent"}}}, {}, "evidence_missing"),
        ({"plan_stage": "canary2"}, {}, "plan_mismatch"),
    ],
)
def test_promotion_gate_fails_closed(cli, kwargs, argv_over, code) -> None:
    fx = promotion_fixture(cli.root, **kwargs)
    blocked(cli(*_promotion_argv(fx, **argv_over)), code)
    assert not (cli.root / AUTH_OUT).exists()


def test_promotion_gate_rejects_a_changed_saved_plan_and_missing_new_path_switch(cli) -> None:
    fx = promotion_fixture(cli.root)
    put(cli.root, fx.cs.tf, b"swapped-plan")
    blocked(cli(*_promotion_argv(fx)), "digest_mismatch")
    put(cli.root, fx.cs.tf, b"concrete-saved-plan-canary1-01")
    blocked(cli(*[a for a in _promotion_argv(fx) if a != "--require-new-path"]), "switch_missing")


def test_promotion_gate_canary2_requires_the_exit_review(cli) -> None:
    fx = promotion_fixture(cli.root)
    argv = _promotion_argv(fx)
    argv[argv.index("--stage") + 1] = "canary2"
    blocked(cli(*argv), "plan_mismatch")


# --------------------------------------------------------------------------- #
# stage-start for canary1 / canary2
# --------------------------------------------------------------------------- #

CANARY_AUTH = {"canary1": f"{EV}/approvals/canary1-01.json", "canary2": f"{EV}/approvals/canary2-01.json"}
CANARY_START = {"canary1": f"{EV}/rollout/canary1-01/start.json", "canary2": f"{EV}/rollout/canary2-01/start.json"}
EXIT_REVIEW = f"{EV}/approvals/canary1-exit-01.json"


def canary_start_fixture(
    root: Path,
    stage: str = "canary1",
    *,
    apply_over: dict[str, Any] | None = None,
    auth_over: dict[str, Any] | None = None,
    exit_over: dict[str, Any] | None = None,
    prior_over: dict[str, Any] | None = None,
    expires_days: int = 30,
    plan_over: dict[str, Any] | None = None,
    inspection_over: dict[str, Any] | None = None,
    auth_drop: tuple[str, ...] = (),
    exit_created: datetime | None = None,
    rates: float | None = None,
    image_sha: str | None = None,
) -> SimpleNamespace:
    rate = {"canary1": 0.01, "canary2": 0.05}[stage]
    plan_rate = rate if rates is None else rates
    shadow = shadow_final(root)
    cost = cost_doc(root, shadow)
    image_rel, image = simple_image(root)
    cs = cloud_set(
        root, f"{stage}-01", scope="canary", stage=stage, kinds=["stage", "rate"],
        approval_rel=f"{EV}/approvals/cloud-change-set.v1.json", rates={"main": plan_rate},
        image_sha=image_sha or v.image_binding(image), plan_over=plan_over, inspection_over=inspection_over,
    )
    body: dict[str, Any] = {
        "status": "APPROVED", "stage": stage, "max_rate": rate,
        "plan_content_sha256": cs.plan_doc["content_sha256"], "saved_plan_sha256": cs.saved,
        "shadow_final_content_sha256": shadow["content_sha256"], "cost_content_sha256": cost["content_sha256"],
        "inspected_digest": cs.inspection_doc["inspected_digest"],
    }
    prior = exit_doc = None
    if stage == "canary2":
        prior_body: dict[str, Any] = {
            "status": "COMPLETE", "stage": "canary1", "start_content_sha256": h("s1"),
            "observation_content_sha256": h("o1"), "started_at": iso(NOW - timedelta(days=12)), "ended_at": iso(NOW - timedelta(days=3)),
            "turns": 250, "additional_turns": 0, "elapsed_days": 9.0, "max_rate_observed": 0.005, "native_display_enabled": True,
        }
        prior_body.update(prior_over or {})
        prior = make("fabric-iq-stage-report.v1", prior_body, producer="plan-21")
        put(root, CANARY1_FINAL, prior)
        exit_body = {"status": "PASS", "stage": "canary1", "stage_report_content_sha256": prior["content_sha256"], "disagreement_reviewed": True}
        exit_body.update(exit_over or {})
        exit_doc = make("fabric-iq-stage-exit-review.v1", exit_body, created=exit_created)
        put(root, EXIT_REVIEW, exit_doc)
        body["exit_review_content_sha256"] = exit_doc["content_sha256"]
    body.update(auth_over or {})
    for key in auth_drop:
        del body[key]
    created = NOW - timedelta(hours=2)
    auth = make(
        "fabric-iq-stage-authorization.v1", body, created=created, expires=created + timedelta(days=expires_days),
        producer="plan-33" if stage == "canary1" else "plan-34",
    )
    put(root, CANARY_AUTH[stage], auth)
    apply_body: dict[str, Any] = {
        "status": "APPLIED", "approval_content_sha256": auth["content_sha256"],
        "plan_content_sha256": cs.plan_doc["content_sha256"], "saved_plan_sha256": cs.saved, **cs.hashes,
        "state_sha256": h("state"), "applied_at": iso(NOW - timedelta(minutes=30)), "stage": stage,
        "rates": {"main": plan_rate}, "kill_switch_armed": True, "display_enabled": False,
        "deployed_image_digest": image["registry_digest"],
    }
    apply_body.update(apply_over or {})
    put(root, cs.apply, make("fabric-iq-cloud-apply.v1", apply_body))
    return SimpleNamespace(cs=cs, shadow=shadow, cost=cost, auth=auth, image_rel=image_rel, stage=stage, prior=prior, exit=exit_doc)


def _canary_start_argv(fx: SimpleNamespace, *extra: str) -> list[str]:
    argv = [
        "stage-start", "--stage", fx.stage, "--authorization", CANARY_AUTH[fx.stage], "--apply-receipt", fx.cs.apply,
        "--image", fx.image_rel, "--saved-plan", fx.cs.tf, "--plan-json", fx.cs.plan, "--inspection", fx.cs.inspection,
        "--shadow", SHADOW_FINAL, "--cost", COST, "--start", CANARY_START[fx.stage], *switches("stage-start"), *extra,
    ]
    if fx.stage == "canary2":
        argv += ["--prior-final", CANARY1_FINAL, "--exit-review", EXIT_REVIEW]
    return argv


@pytest.mark.parametrize("stage", ["canary1", "canary2"])
def test_canary_stage_start_creates_the_stage_start_the_interval_verbs_consume(cli, stage) -> None:
    fx = canary_start_fixture(cli.root, stage)
    passed(cli(*_canary_start_argv(fx)))
    start = json.loads((cli.root / CANARY_START[stage]).read_text())
    assert start["status"] == "STARTED" and start["stage"] == stage
    assert start["authorization_content_sha256"] == fx.auth["content_sha256"]
    assert start["apply_content_sha256"] == json.loads((cli.root / fx.cs.apply).read_text())["content_sha256"]
    assert start["started_at"] == iso(NOW) and start["max_rate"] == fx.auth["max_rate"]
    assert start["producer"] == {"canary1": "plan-13", "canary2": "plan-23"}[stage]
    passed(cli("interval-ready", "--stage", stage, "--start", CANARY_START[stage]))
    blocked(cli(*_canary_start_argv(fx)), "output_exists")


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"apply_over": {"approval_content_sha256": h("other")}}, "binding_mismatch"),
        ({"apply_over": {"rates": {"main": 0.02}}}, "plan_mismatch"),
        ({"apply_over": {"rates": {}}}, "plan_mismatch"),
        ({"apply_over": {"kill_switch_armed": False}}, "threshold_not_met"),
        ({"apply_over": {"display_enabled": True}}, "plan_mismatch"),
        ({"apply_over": {"stage": "canary2"}}, "plan_mismatch"),
        ({"apply_over": {"deployed_image_digest": "sha256:" + h("rogue")}}, "binding_mismatch"),
        ({"apply_over": {"applied_at": iso(NOW - timedelta(hours=3))}}, "binding_mismatch"),
        ({"apply_over": {"applied_at": iso(NOW + timedelta(hours=1))}}, "not_yet_valid"),
        ({"auth_over": {"max_rate": 0.02}}, "threshold_not_met"),
        ({"auth_over": {"shadow_final_content_sha256": h("other-shadow")}}, "threshold_not_met"),
        ({"auth_over": {"cost_content_sha256": h("other-cost")}}, "binding_mismatch"),
        ({"expires_days": 5}, "expired"),
        ({"plan_over": {"audit_enabled": False}}, "threshold_not_met"),
        ({"inspection_over": {"inspected_digest": h("tampered")}}, "digest_mismatch"),
        ({"auth_drop": ("inspected_digest",)}, "evidence_missing"),
        ({"auth_over": {"status": "HOLD"}}, "status_not_executable"),
        ({"rates": 0.02}, "threshold_not_met"),
        ({"rates": 0}, "threshold_not_met"),
        ({"image_sha": h("another-image")}, "binding_mismatch"),
    ],
)
def test_canary1_stage_start_fails_closed(cli, kwargs, code) -> None:
    fx = canary_start_fixture(cli.root, "canary1", **kwargs)
    blocked(cli(*_canary_start_argv(fx)), code)
    assert not (cli.root / CANARY_START["canary1"]).exists()


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"exit_over": {"stage_report_content_sha256": h("another-report")}}, "binding_mismatch"),
        ({"prior_over": {"turns": 100}}, "threshold_not_met"),
        ({"prior_over": {"max_rate_observed": 0.02}}, "threshold_not_met"),
        ({"auth_over": {"exit_review_content_sha256": h("another-review")}}, "binding_mismatch"),
        ({"expires_days": 12}, "expired"),
        ({"exit_created": NOW - timedelta(hours=1)}, "binding_mismatch"),
        ({"exit_created": NOW - timedelta(hours=2) + timedelta(seconds=1)}, "binding_mismatch"),
        ({"prior_over": {"ended_at": iso(NOW - timedelta(hours=1, minutes=50))}}, "binding_mismatch"),
    ],
)
def test_canary2_stage_start_needs_the_canary1_chain(cli, kwargs, code) -> None:
    fx = canary_start_fixture(cli.root, "canary2", **kwargs)
    blocked(cli(*_canary_start_argv(fx)), code)


def test_canary_stage_start_rejects_altered_plan_and_authorization_bytes(cli) -> None:
    fx = canary_start_fixture(cli.root, "canary1")
    argv = _canary_start_argv(fx)
    saved = cli.root / fx.cs.tf
    saved.write_bytes(saved.read_bytes() + b"x")
    blocked(cli(*argv), "digest_mismatch")
    saved.write_bytes(saved.read_bytes()[:-1])
    auth_path = cli.root / CANARY_AUTH["canary1"]
    tampered = json.loads(auth_path.read_text())
    tampered["max_rate"] = 0.009
    auth_path.write_text(json.dumps(tampered))
    blocked(cli(*argv), "digest_mismatch")


def test_shadow_stage_start_rejects_canary_inputs_and_stage_authorizations(cli) -> None:
    fx = canary_start_fixture(cli.root, "canary1")
    cs = activation(cli.root)
    shadow_start_obs(cli.root)
    blocked(cli(*_start_argv(cs), "--plan-json", fx.cs.plan), "usage")
    argv = _start_argv(cs)
    argv[argv.index("--authorization") + 1] = CANARY_AUTH["canary1"]
    blocked(cli(*argv), "schema_invalid")


def test_canary_stage_start_rejects_wrong_stage_inputs_producer_and_dependency(cli) -> None:
    fx = canary_start_fixture(cli.root, "canary1")
    argv = _canary_start_argv(fx)
    other = [*argv]
    other[other.index("--stage") + 1] = "canary2"
    blocked(cli(*other), "path_unknown")  # canary1 inputs are not canary2 inputs
    blocked(cli(*argv, "--prior-final", CANARY1_FINAL), "usage")
    blocked(cli(*argv, "--producer", "plan-23"), "usage")
    blocked(cli(*argv, "--observation", f"{EV}/observations/shadow-start.json"), "usage")
    blocked(cli(*argv, "--require-no-native-display"), "usage")
    other = [*argv]
    other[other.index("--apply-receipt") + 1] = f"{EV}/cloud-applies/canary2-01.apply.json"
    blocked(cli(*other), "path_unknown")
    blocked(cli(*argv, now=NOW + timedelta(days=24)), "expired")
    (cli.root / PREFLIGHT).unlink()
    blocked(cli(*argv), "dependency_unqualified")


# --------------------------------------------------------------------------- #
# kill-switch-drill
# --------------------------------------------------------------------------- #


def rollback_fixture(root: Path, *, canary_stage: str = "canary2", **cloud: Any) -> SimpleNamespace:
    canary = make(
        "fabric-iq-stage-report.v1",
        {
            "status": "COMPLETE", "stage": canary_stage, "start_content_sha256": h("s"),
            "observation_content_sha256": h("o"), "started_at": iso(NOW - timedelta(days=30)),
            "ended_at": iso(NOW - timedelta(days=2)), "turns": 900, "additional_turns": 600,
            "elapsed_days": 28.0, "max_rate_observed": 0.04, "native_display_enabled": True,
        },
        producer="plan-25",
    )
    put(root, CANARY2_FINAL, canary)
    put(root, REHEARSAL, make(
        "fabric-iq-pre-canary-off-rehearsal.v1",
        {
            "status": "PASS", "kill_precedence": True, "off_pointer": True, "cancellation_hooks": True,
            "fallback_ok": True, "alerts_ok": True, "provider_calls": 0, "display_calls": 0, "final_stage": "off",
        },
    ))
    options: dict[str, Any] = {
        "scope": "rollback", "stage": "off", "kinds": ["stage", "rate", "kill-switch", "interlock"],
        "approval_rel": f"{EV}/approvals/rollback-01-cloud-change.json", "rates": {"main": 0},
    }
    options.update(cloud)
    cs = cloud_set(root, "rollback-01", **options)
    return SimpleNamespace(cs=cs, canary=canary)


def _drill_common(cs: SimpleNamespace) -> list[str]:
    return [
        "kill-switch-drill", "--canary", CANARY2_FINAL, "--off-state-rehearsal", REHEARSAL,
        "--apply-receipt", cs.apply, "--approval", cs.approval, "--require-final-stage", "off", "--require-new-path",
    ]


def _drill_start_obs(root: Path, **overrides: Any) -> None:
    options: dict[str, Any] = {
        "observed_from": NOW - 2 * HOUR, "observed_to": NOW - 2 * HOUR + timedelta(minutes=5),
        "flags": {"cancellation_hooks_ok": True},
    }
    options.update(overrides)
    obs(root, "rollback-start", "rollback", "rollback", **options)


def _drill_report_obs(root: Path, **overrides: Any) -> None:
    options: dict[str, Any] = {
        "observed_from": NOW - 90 * timedelta(minutes=1), "observed_to": NOW - timedelta(minutes=45),
        "windows": [win(NOW - timedelta(minutes=90)), win(NOW - timedelta(minutes=70))],
        "preserved": PRESERVED, "flags": {"final_stage_off": True},
    }
    options.update(overrides)
    obs(root, "rollback-report", "rollback", "rollback", **options)


def _drill_start_argv(cs: SimpleNamespace) -> list[str]:
    return [*_drill_common(cs), "--start", ROLLBACK_START, "--observation", f"{EV}/observations/rollback-start.json"]


def _drill_report_argv(cs: SimpleNamespace, *extra: str) -> list[str]:
    return [
        *_drill_common(cs), "--start", ROLLBACK_START, "--output", ROLLBACK_REPORT,
        "--observation", f"{EV}/observations/rollback-report.json",
        "--telemetry-windows", "2", "--window-minutes", "15",
        "--require-independent-window-evidence", "--require-preserved-artifacts",
        "--require-zero-provider-and-display-calls", *extra,
    ]


def test_kill_switch_drill_starts_then_seals_with_two_independent_windows(cli) -> None:
    fx = rollback_fixture(cli.root)
    _drill_start_obs(cli.root)
    _drill_report_obs(cli.root)
    passed(cli(*_drill_start_argv(fx.cs)))
    start = json.loads((cli.root / ROLLBACK_START).read_text())
    assert start["status"] == "STARTED" and start["final_stage"] == "off"
    passed(cli(*_drill_report_argv(fx.cs)))
    report = json.loads((cli.root / ROLLBACK_REPORT).read_text())
    assert report["status"] == "PASS" and len(report["windows"]) == 2
    assert set(report["preserved_artifacts"]) == set(v.PRESERVED_KEYS)
    blocked(cli(*_drill_report_argv(fx.cs)), "output_exists")


@pytest.mark.parametrize(
    ("cloud", "obs_over", "code"),
    [
        ({"rates": {"main": 0.01}}, {}, "threshold_not_met"),
        ({"scope": "rollout-alerts", "kinds": ["rollout"]}, {}, "plan_mismatch"),
        ({"apply_over": {"approval_content_sha256": h("x")}}, {}, "binding_mismatch"),
        ({"sign_approval": False}, {}, "signature_invalid"),
        ({"kill": False}, {}, "threshold_not_met"),
        ({}, {"flags": {"cancellation_hooks_ok": False}}, "evidence_missing"),
        ({}, {"flags": {}}, "evidence_missing"),
    ],
)
def test_kill_switch_drill_start_fails_closed(cli, cloud, obs_over, code) -> None:
    fx = rollback_fixture(cli.root, **cloud)
    _drill_start_obs(cli.root, **obs_over)
    blocked(cli(*_drill_start_argv(fx.cs)), code)
    assert not (cli.root / ROLLBACK_START).exists()


def test_kill_switch_drill_start_requires_canary2_and_observation(cli) -> None:
    fx = rollback_fixture(cli.root, canary_stage="canary1")
    _drill_start_obs(cli.root)
    blocked(cli(*_drill_start_argv(fx.cs)), "binding_mismatch")
    fx = rollback_fixture(cli.root)
    (cli.root / f"{EV}/observations/rollback-start.json").unlink()
    blocked(cli(*_drill_start_argv(fx.cs)), "input_missing")
    argv = [a for a in _drill_start_argv(fx.cs) if a not in {"--observation", f"{EV}/observations/rollback-start.json"}]
    blocked(cli(*argv), "evidence_missing")


@pytest.mark.parametrize(
    ("obs_over", "extra", "code"),
    [
        ({"windows": [win(NOW - timedelta(minutes=90))]}, [], "threshold_not_met"),
        ({"windows": [win(NOW - timedelta(minutes=90)), win(NOW - timedelta(minutes=70), provider_calls=2)]}, [], "threshold_not_met"),
        ({"windows": [win(NOW - timedelta(minutes=90)), win(NOW - timedelta(minutes=70), display_calls=1)]}, [], "threshold_not_met"),
        ({"windows": [win(NOW - timedelta(minutes=90)), win(NOW - timedelta(minutes=70), minutes=10)]}, [], "threshold_not_met"),
        ({"windows": [win(NOW - timedelta(minutes=90)), win(NOW - timedelta(minutes=85))]}, [], "threshold_not_met"),
        ({"windows": [win(NOW - 3 * HOUR), win(NOW - timedelta(minutes=70))]}, [], "interval_not_elapsed"),
        ({"preserved": {k: x for k, x in PRESERVED.items() if k != "audit"}}, [], "preserved_missing"),
        ({"flags": {"final_stage_off": False}}, [], "threshold_not_met"),
    ],
)
def test_kill_switch_drill_report_fails_closed(cli, obs_over, extra, code) -> None:
    fx = rollback_fixture(cli.root)
    _drill_start_obs(cli.root)
    passed(cli(*_drill_start_argv(fx.cs)))
    _drill_report_obs(cli.root, **obs_over)
    blocked(cli(*_drill_report_argv(fx.cs, *extra)), code)
    assert not (cli.root / ROLLBACK_REPORT).exists()


def test_kill_switch_drill_requires_two_fifteen_minute_windows_by_policy(cli) -> None:
    fx = rollback_fixture(cli.root)
    _drill_start_obs(cli.root)
    passed(cli(*_drill_start_argv(fx.cs)))
    _drill_report_obs(cli.root)
    argv = _drill_report_argv(fx.cs)
    argv[argv.index("--telemetry-windows") + 1] = "1"
    blocked(cli(*argv), "threshold_not_met")
    argv = _drill_report_argv(fx.cs)
    argv[argv.index("--window-minutes") + 1] = "5"
    blocked(cli(*argv), "threshold_not_met")
    blocked(cli(*[a for a in _drill_report_argv(fx.cs) if a != "--require-new-path"]), "switch_missing")
    blocked(cli(*_drill_report_argv(fx.cs, "--read-only")), "usage")


# --------------------------------------------------------------------------- #
# final-gate
# --------------------------------------------------------------------------- #

DECISION = f"{EV}/approvals/final-hold-01.json"
RELEASE_FINAL = RELEASE_2
FIVE = ["sre", "security", "governance", "fabric-steward", "audit"]


def final_fixture(root: Path, *, decision_over: dict[str, Any] | None = None, decision_roles: list[str] | None = None, shadow_over: dict[str, Any] | None = None, rollback_over: dict[str, Any] | None = None, dependency: bool = True, evidence_over: dict[str, str] | None = None) -> list[str]:
    shadow = shadow_final(root, **(shadow_over or {}))
    canary1 = make(
        "fabric-iq-stage-report.v1",
        {
            "status": "COMPLETE", "stage": "canary1", "start_content_sha256": h("s1"),
            "observation_content_sha256": h("o1"), "started_at": iso(T0), "ended_at": iso(NOW - HOUR),
            "turns": 250, "additional_turns": 0, "elapsed_days": 8.0, "max_rate_observed": 0.005,
            "native_display_enabled": True,
        },
        producer="plan-21",
    )
    put(root, CANARY1_FINAL, canary1)
    canary2 = make(
        "fabric-iq-stage-report.v1",
        {
            "status": "COMPLETE", "stage": "canary2", "start_content_sha256": h("s2"),
            "observation_content_sha256": h("o2"), "started_at": iso(T0), "ended_at": iso(NOW - HOUR),
            "turns": 900, "additional_turns": 600, "elapsed_days": 15.0, "max_rate_observed": 0.04,
            "native_display_enabled": True,
        },
        producer="plan-25",
    )
    put(root, CANARY2_FINAL, canary2)
    release = release_doc(created=NOW - timedelta(days=1))
    put(root, RELEASE_FINAL, release)
    rollback_body: dict[str, Any] = {
        "status": "PASS", "start_content_sha256": h("rs"), "off_state_rehearsal_content_sha256": h("rh"),
        "windows": [win(NOW - timedelta(minutes=90)), win(NOW - timedelta(minutes=70))],
        "preserved_artifacts": PRESERVED, "final_stage": "off",
    }
    rollback_body.update(rollback_over or {})
    rollback = make("fabric-iq-rollback-report.v1", rollback_body)
    put(root, ROLLBACK_REPORT, rollback)
    receipt = dependency_receipt_doc(root)
    if dependency:
        put(root, PREFLIGHT, receipt)
    evidence = {
        "shadow": shadow["content_sha256"], "canary1": canary1["content_sha256"],
        "canary2": canary2["content_sha256"], "release": release["content_sha256"],
        "rollback": rollback["content_sha256"], "dependency": receipt["content_sha256"],
        "image": h("image"), "config": h("config"),
    }
    evidence.update(evidence_over or {})
    body: dict[str, Any] = {
        "status": "HOLD_OFF", "decision_evidence": evidence, "preserved_artifacts": PRESERVED,
        "final_state": {"stage": "off", "kill_switch_armed": True, "enabled_artifact_present": False},
    }
    body.update(decision_over or {})
    put(root, DECISION, make("fabric-iq-final-decision.v1", body, roles=decision_roles))
    return [
        "final-gate", "--shadow", SHADOW_FINAL, "--canary1", CANARY1_FINAL, "--canary2", CANARY2_FINAL,
        "--release", RELEASE_FINAL, "--rollback", ROLLBACK_REPORT, "--decision", DECISION,
        "--require-status", "HOLD_OFF", "--require-approvers", ",".join(FIVE), "--read-only",
        *switches("final-gate"),
    ]


def test_final_gate_accepts_only_a_complete_signed_hold_off(cli) -> None:
    passed(cli(*final_fixture(cli.root)))


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"dependency": False}, "dependency_unqualified"),
        ({"evidence_over": {"shadow": h("tampered")}}, "digest_mismatch"),
        ({"evidence_over": {"dependency": h("tampered")}}, "digest_mismatch"),
        ({"decision_roles": FIVE[:4]}, "role_missing"),
        ({"decision_over": {"status": "HOLD"}}, "schema_invalid"),
        ({"decision_over": {"final_state": {"stage": "off", "kill_switch_armed": True, "enabled_artifact_present": True}}}, "schema_invalid"),
        ({"decision_over": {"final_state": {"stage": "canary1", "kill_switch_armed": True, "enabled_artifact_present": False}}}, "schema_invalid"),
        ({"decision_over": {"final_state": {"stage": "off", "kill_switch_armed": False, "enabled_artifact_present": False}}}, "schema_invalid"),
        ({"decision_over": {"preserved_artifacts": {**PRESERVED, "ledger": h("different")}}}, "preserved_missing"),
        ({"shadow_over": {"data_agent_probe": {**GOOD_PROBE, "mode": "direct-agent"}}}, "evidence_missing"),
        ({"shadow_over": {"data_agent_probe": {**GOOD_PROBE, "denied_caller_ok": False}}}, "evidence_missing"),
        ({"rollback_over": {"windows": [win(NOW - timedelta(minutes=90)), win(NOW - timedelta(minutes=70), provider_calls=1)]}}, "threshold_not_met"),
        ({"rollback_over": {"preserved_artifacts": {"ontology": h("o")}}}, "preserved_missing"),
        ({"evidence_over": {"image": "not-a-hash"}}, "schema_invalid"),
        ({"decision_over": {"decision_evidence": {"shadow": h("a")}}}, "evidence_missing"),
    ],
)
def test_final_gate_fails_closed(cli, kwargs, code) -> None:
    blocked(cli(*final_fixture(cli.root, **kwargs)), code)


def test_final_gate_rederives_the_dependency_state(cli) -> None:
    argv = final_fixture(cli.root)
    verification = cli.root / ".planning/phases/11-b/11-VERIFICATION.md"
    verification.write_text("---\nstatus: gaps_found\n---\nregressed after the receipt\n")
    blocked(cli(*argv), "dependency_unqualified")


def test_final_gate_is_stale_after_expiry_and_needs_the_dependency_receipt_again(cli) -> None:
    argv = final_fixture(cli.root)
    blocked(cli(*argv, now=NOW + timedelta(days=90)), "expired")
    (cli.root / PREFLIGHT).unlink()
    blocked(cli(*argv), "dependency_unqualified")


@pytest.mark.parametrize(
    "artifact",
    [
        f"{EV}/rollout/canary2-01/enabled.json",
        f"{EV}/approvals/enabled-decision.json",
    ],
)
def test_final_gate_rejects_any_enabled_artifact(cli, artifact) -> None:
    argv = final_fixture(cli.root)
    put(cli.root, artifact, "{}")
    blocked(cli(*argv), "enabled_artifact_present")


def test_final_gate_rejects_an_enabled_stage_document(cli) -> None:
    argv = final_fixture(cli.root)
    put(cli.root, f"{EV}/rollout/reentry/start-note.json", {"stage": "enabled"})
    blocked(cli(*argv), "enabled_artifact_present")


def test_final_gate_requires_every_mandatory_switch_status_and_approvers(cli) -> None:
    argv = final_fixture(cli.root)
    for drop in switches("final-gate"):
        blocked(cli(*[a for a in argv if a != drop]), "switch_missing")
    short = list(argv)
    short[short.index("--require-approvers") + 1] = "sre,security"
    blocked(cli(*short), "role_missing")
    wrong_status = list(argv)
    wrong_status[wrong_status.index("--require-status") + 1] = "HOLD"
    blocked(cli(*wrong_status), "usage")


def test_final_gate_rejects_stage_reports_in_the_wrong_slot(cli) -> None:
    argv = final_fixture(cli.root)
    swapped = list(argv)
    swapped[swapped.index("--canary1") + 1] = CANARY2_FINAL
    swapped[swapped.index("--canary2") + 1] = CANARY1_FINAL
    blocked(cli(*swapped), "binding_mismatch")

