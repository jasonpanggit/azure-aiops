"""Prerequisite enforcement at mutation gates.

Every verb that authorizes a cloud mutation needs EITHER an immutable dependency
receipt with status PASSED OR a signed, exactly-scoped, expiring owner exception.
Absence of both fails closed.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from phase_03_8 import test_live_validator_cli as t
from scripts import validate_native_fabric_live as v

EXC = f"{t.EV}/exceptions/owner-exception-01.json"
ALL_PHASES = ("03.7", "11", "13")


@pytest.fixture
def cli(tmp_path, capsys):
    return t.make_cli(tmp_path, capsys)


# Each scenario builds the verb's fixtures WITHOUT a dependency receipt.


def _gate(cli: Any) -> SimpleNamespace:
    cs = t._rollout_set(cli.root, dependency=False)
    return SimpleNamespace(argv=t._gate_argv(cs), saved=cs.saved)


def _image(cli: Any) -> SimpleNamespace:
    fx = t.image_fixture(cli.root, dependency=False)
    return SimpleNamespace(argv=t._image_argv(fx), saved=fx.cs.saved)


def _start(cli: Any) -> SimpleNamespace:
    cs = t.activation(cli.root, dependency=False)
    t.shadow_start_obs(cli.root)
    return SimpleNamespace(argv=t._start_argv(cs), saved=cs.saved)


def _promotion(cli: Any) -> SimpleNamespace:
    fx = t.promotion_fixture(cli.root, dependency=False)
    return SimpleNamespace(argv=t._promotion_argv(fx), saved=fx.cs.saved)


def _drill(cli: Any) -> SimpleNamespace:
    fx = t.rollback_fixture(cli.root, dependency=False)
    t._drill_start_obs(cli.root)
    return SimpleNamespace(argv=t._drill_start_argv(fx.cs), saved=fx.cs.saved)


SCENARIOS = {
    "cloud-change-gate": _gate,
    "image-gate": _image,
    "stage-start": _start,
    "promotion-gate": _promotion,
    "kill-switch-drill": _drill,
}
VERB_PARAM = pytest.mark.parametrize("verb", sorted(SCENARIOS))


def _exception(
    cli: Any,
    verb: str,
    saved: str,
    *,
    prerequisites: tuple[str, ...] = ALL_PHASES,
    created: Any = None,
    expires: Any = None,
    status: str = "APPROVED",
    sign: bool = True,
    scope_verb: str | None = None,
    scope_saved: str | None = None,
    **extra: Any,
) -> str:
    created = created or t.NOW - timedelta(hours=1)
    body = {
        "status": status,
        "action_scope": {"verb": scope_verb or verb, "saved_plan_sha256": scope_saved or saved},
        "reason": "dev-phase-03-7-set-aside",
        "prerequisites": list(prerequisites),
        **extra,
    }
    doc = t.make(
        "fabric-iq-owner-exception.v1",
        body,
        created=created,
        expires=expires or created + timedelta(days=7),
        sign=sign,
    )
    return t.put(cli.root, EXC, doc)


def _with_exception(sc: SimpleNamespace) -> list[str]:
    return [*sc.argv, "--owner-exception", EXC]


def test_exactly_the_mutation_verbs_accept_an_owner_exception() -> None:
    carriers = {name for name, spec in t.REG["verbs"].items() if "--owner-exception" in spec["flags"]}
    assert carriers == set(v.MUTATION_VERBS) == set(SCENARIOS)
    spec = t.REG["schemas"]["fabric-iq-owner-exception.v1"]
    assert spec["signature_roles"] == ["owner"] and spec["fresh"] is True
    assert t.REG["limits"]["owner_exception_max_days"] == 14


@VERB_PARAM
def test_neither_receipt_nor_exception_fails_closed(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    t.blocked(cli(*sc.argv), "dependency_unqualified")


@VERB_PARAM
def test_a_passed_dependency_receipt_satisfies_the_gate(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    t.dependency_receipt(cli.root)
    report = t.passed(cli(*sc.argv))
    assert report["prerequisite_basis"] == "dependency_receipt"


@VERB_PARAM
def test_a_tampered_or_unqualified_receipt_does_not_satisfy_the_gate(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    receipt = t.dependency_receipt(cli.root)
    receipt["phases"][0]["plans"] = 99  # edited after the digest was recorded
    t.put(cli.root, t.PREFLIGHT, receipt)
    t.blocked(cli(*sc.argv), "digest_mismatch")
    # The schema admits only PASSED, so any other status is not a receipt at all.
    t.put(cli.root, t.PREFLIGHT, t.make("fabric-iq-dependency-preflight.v1", {"status": "HOLD", "phases": receipt["phases"]}, producer="plan-01"))
    t.blocked(cli(*sc.argv), "schema_invalid")


@VERB_PARAM
def test_a_receipt_is_rechecked_against_the_phase_files(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    t.dependency_receipt(cli.root)
    verification = cli.root / ".planning/phases/13-c/13-VERIFICATION.md"
    verification.write_text("---\nstatus: passed\n---\nedited after the receipt\n")
    t.blocked(cli(*sc.argv), "digest_mismatch")
    verification.write_text("---\nstatus: gaps_found\n---\nregressed\n")
    t.blocked(cli(*sc.argv), "dependency_unqualified")
    verification.unlink()
    t.blocked(cli(*sc.argv), "dependency_unqualified")


@VERB_PARAM
def test_a_changed_phase_count_invalidates_the_receipt_but_a_covering_exception_still_works(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    t.dependency_receipt(cli.root)
    (cli.root / ".planning/phases/11-b/11-03-PLAN.md").write_text("a new plan without a summary")
    t.blocked(cli(*sc.argv), "dependency_unqualified")
    _exception(cli, verb, sc.saved)
    assert t.passed(cli(*_with_exception(sc)))["prerequisite_basis"] == "owner_exception"


def test_a_hand_written_receipt_without_phase_files_is_rejected(cli) -> None:
    sc = SCENARIOS["image-gate"](cli)
    t.put(cli.root, t.PREFLIGHT, t.dependency_receipt_doc(cli.root))
    for child in (cli.root / ".planning/phases").iterdir():
        for file in child.iterdir():
            file.unlink()
    t.blocked(cli(*sc.argv), "dependency_unqualified")


@VERB_PARAM
def test_a_signed_scoped_owner_exception_satisfies_the_gate(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    _exception(cli, verb, sc.saved)
    report = t.passed(cli(*_with_exception(sc)))
    assert report["prerequisite_basis"] == "owner_exception"
    assert "owner_exception_scoped_signed_current" in {c["check"] for c in report["checks"]}


@VERB_PARAM
def test_an_owner_exception_stands_in_for_an_unusable_receipt(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    receipt = t.dependency_receipt(cli.root)
    receipt["phases"][0]["plans"] = 99
    t.put(cli.root, t.PREFLIGHT, receipt)
    _exception(cli, verb, sc.saved)
    t.passed(cli(*_with_exception(sc)))


@VERB_PARAM
def test_an_expired_owner_exception_is_rejected(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    _exception(cli, verb, sc.saved)
    t.blocked(cli(*_with_exception(sc), now=t.NOW + timedelta(days=8)), "expired")


@VERB_PARAM
def test_an_owner_exception_from_the_future_is_rejected(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    _exception(cli, verb, sc.saved, created=t.NOW + timedelta(days=1))
    t.blocked(cli(*_with_exception(sc)), "not_yet_valid")


@VERB_PARAM
@pytest.mark.parametrize(
    "scope",
    [
        {"scope_verb": "final-gate"},  # unknown verb is a schema error, below
        {"scope_saved": t.h("a-different-saved-plan")},
        {"prerequisites": ("11",)},
        {"prerequisites": ("03.7", "13")},
        {"expires": t.NOW + timedelta(days=30)},  # not an expiring exception: > 14 days
    ],
)
def test_a_wrongly_scoped_owner_exception_is_rejected(cli, verb, scope) -> None:
    sc = SCENARIOS[verb](cli)
    _exception(cli, verb, sc.saved, **scope)
    expected = "schema_invalid" if scope.get("scope_verb") == "final-gate" else "owner_exception_invalid"
    t.blocked(cli(*_with_exception(sc)), expected)


@VERB_PARAM
def test_an_owner_exception_for_another_verb_cannot_be_borrowed(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    other = next(name for name in sorted(SCENARIOS) if name != verb)
    _exception(cli, verb, sc.saved, scope_verb=other)
    t.blocked(cli(*_with_exception(sc)), "owner_exception_invalid")


@VERB_PARAM
def test_an_owner_exception_must_be_cryptographically_signed_by_an_owner(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    _exception(cli, verb, sc.saved, sign=False)
    t.blocked(cli(*_with_exception(sc)), "signature_invalid")
    # Signed by a key that is not the registered owner key.
    doc = json.loads((cli.root / EXC).read_text())
    doc.pop("signatures", None)
    doc["signatures"] = [t.sign_entry(doc, "owner", signed_at=t.iso(t.NOW - timedelta(minutes=55)), signing_key=Ed25519PrivateKey.generate())]
    t.put(cli.root, EXC, doc)
    t.blocked(cli(*_with_exception(sc)), "signature_unverified")
    # A real signature by an approver who is not registered as an owner.
    _exception(cli, verb, sc.saved)
    registry = t.approvers_doc()
    for item in registry["approvers"]:
        if item["approver_id"] == "approver-owner":
            item["roles"] = ["sre"]
    cli.manage_registry = False
    t.write_approvers(cli.root, registry)
    t.blocked(cli(*_with_exception(sc)), "approver_role_mismatch")


@VERB_PARAM
def test_a_held_or_missing_owner_exception_fails_closed(cli, verb) -> None:
    sc = SCENARIOS[verb](cli)
    _exception(cli, verb, sc.saved, status="HOLD")
    t.blocked(cli(*_with_exception(sc)), "status_not_executable")
    (cli.root / EXC).unlink()
    t.blocked(cli(*_with_exception(sc)), "input_missing")


def test_the_exception_path_is_declared_and_never_created_by_the_validator(cli) -> None:
    sc = _gate(cli)
    t.put(cli.root, f"{t.EV}/exceptions/nested/owner.json", "{}")
    t.blocked(cli(*sc.argv, "--owner-exception", f"{t.EV}/exceptions/nested/owner.json"), "path_unknown")
    t.blocked(cli(*sc.argv, "--owner-exception", f"{t.EV}/approvals/owner.json"), "path_unknown")
    assert not (cli.root / EXC).exists()


def test_real_phase_state_decides_which_prerequisites_an_exception_must_cover(cli) -> None:
    sc = _gate(cli)
    _exception(cli, "cloud-change-gate", sc.saved, prerequisites=("11",))
    t.blocked(cli(*_with_exception(sc)), "owner_exception_invalid")
    # When Phases 03.7/11/13 genuinely pass, no exception coverage is needed (but the
    # receipt is still the gate's evidence; the exception merely has nothing to waive).
    t._phases(cli.root)
    assert all(state["passed"] for state in v.inspect_dependency_state(cli.root))
    _exception(cli, "cloud-change-gate", sc.saved, prerequisites=("03.7",))
    t.passed(cli(*_with_exception(sc)))
