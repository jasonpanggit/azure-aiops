"""Authenticated-approval tests for scripts/validate_native_fabric_live.py.

Signatures are verified cryptographically (Ed25519) against a trusted approver
registry.  Every key here is generated in memory for the test run and only the
public half is written to a tmp directory; no private key is persisted.
"""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from phase_03_8 import test_live_validator_cli as t
from scripts import validate_native_fabric_live as v

NETWORK = f"{t.EV}/readiness/network.v1.json"
SIGNED_AT = t.iso(t.NOW - timedelta(hours=2) + timedelta(minutes=5))


@pytest.fixture
def cli(tmp_path, capsys):
    return t.make_cli(tmp_path, capsys)


def _argv(cli: Any) -> list[str]:
    return t._readiness_set(cli.root)


def _network(cli: Any) -> dict[str, Any]:
    return json.loads((cli.root / NETWORK).read_text())


def _custom_registry(cli: Any, doc: Any) -> None:
    cli.manage_registry = False
    t.write_approvers(cli.root, doc)


def _resign(cli: Any, entries: Any) -> None:
    doc = t._network_doc()
    doc["signatures"] = entries(doc)
    t.put(cli.root, NETWORK, doc)


def test_valid_signatures_authenticate(cli) -> None:
    t.passed(cli(*_argv(cli)))


def test_signature_is_over_the_documented_canonical_bytes(cli) -> None:
    """Pin the wire format independently of the validator's own helper."""

    t.passed(cli(*_argv(cli)))
    doc = _network(cli)
    registry = json.loads((cli.root / v.APPROVERS_PATH).read_text())
    assert set(registry) == {"schema_version", "approvers"}
    assert registry["schema_version"] == "fabric-iq-approvers.v1"
    keys = {item["approver_id"]: item["public_key_ed25519"] for item in registry["approvers"]}
    for entry in doc["signatures"]:
        body = {k: x for k, x in doc.items() if k != "signatures"}
        claims = {"approval": body, "role": entry["role"], "signed_at": entry["signed_at"], "signer_id": entry["signer_id"]}
        message = b"aiops.fabric-iq.approval.v1\n" + json.dumps(
            claims, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[entry["signer_id"]]))
        public.verify(base64.b64decode(entry["signature"]), message)  # raises if the format drifts
        assert entry["signer_hash"] == v.sha256_bytes(entry["signer_id"].encode())


def test_tampered_payload_with_a_recomputed_digest_fails_the_signature(cli) -> None:
    argv = _argv(cli)
    doc = _network(cli)
    doc["dns_digest"] = t.h("attacker-edit")
    doc["content_sha256"] = v.content_digest(doc)
    for entry in doc["signatures"]:
        entry["signed_content_sha256"] = doc["content_sha256"]
    t.put(cli.root, NETWORK, doc)
    t.blocked(cli(*argv), "signature_unverified")


def test_signature_by_the_wrong_key_fails(cli) -> None:
    argv = _argv(cli)
    _resign(
        cli,
        lambda doc: [
            t.sign_entry(doc, "security", signed_at=SIGNED_AT, signing_key=Ed25519PrivateKey.generate()),
            t.sign_entry(doc, "sre", signed_at=SIGNED_AT),
        ],
    )
    t.blocked(cli(*argv), "signature_unverified")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda sig: "!!!",
        lambda sig: "AAAA",
        lambda sig: base64.b64encode(base64.b64decode(sig)[:63]).decode(),
        lambda sig: base64.b64encode(base64.b64decode(sig) + b"\x00").decode(),
        lambda sig: base64.b64encode(bytes([base64.b64decode(sig)[0] ^ 1]) + base64.b64decode(sig)[1:]).decode(),
        lambda sig: sig.rstrip("=") if sig.endswith("=") else sig + "=",
    ],
)
def test_malformed_or_corrupted_signatures_fail_closed(cli, mutate) -> None:
    argv = _argv(cli)
    doc = _network(cli)
    doc["signatures"][0]["signature"] = mutate(doc["signatures"][0]["signature"])
    t.put(cli.root, NETWORK, doc)
    t.blocked(cli(*argv), "signature_unverified")


def test_signer_hash_must_match_the_signer_identity(cli) -> None:
    argv = _argv(cli)
    doc = _network(cli)
    doc["signatures"][0]["signer_hash"] = t.h("someone-else")
    t.put(cli.root, NETWORK, doc)
    t.blocked(cli(*argv), "signature_invalid")


def test_an_expired_approver_key_is_rejected_and_a_live_one_accepted(cli) -> None:
    argv = _argv(cli)
    _custom_registry(cli, t.approvers_doc(expires={"approver-security": t.iso(t.NOW - timedelta(days=1))}))
    t.blocked(cli(*argv), "approver_key_expired")
    _custom_registry(cli, t.approvers_doc(expires={"approver-security": t.iso(t.NOW + timedelta(days=30))}))
    t.passed(cli(*argv))


def test_a_key_that_expired_before_it_signed_is_rejected(cli) -> None:
    argv = _argv(cli)
    # Only reachable inside the clock-skew window: "now" precedes the recorded
    # signing time, and the key expires between the two.
    signed = v.parse_timestamp(SIGNED_AT)
    _custom_registry(cli, t.approvers_doc(expires={"approver-security": t.iso(signed - timedelta(seconds=30))}))
    t.blocked(cli(*argv, now=signed - timedelta(seconds=60)), "approver_key_expired")


def test_a_signer_registered_for_another_role_is_rejected(cli) -> None:
    argv = _argv(cli)
    doc = t.approvers_doc()
    for item in doc["approvers"]:
        if item["approver_id"] == "approver-security":
            item["roles"] = ["governance"]
    _custom_registry(cli, doc)
    t.blocked(cli(*argv), "approver_role_mismatch")


def test_one_key_cannot_sign_two_roles_on_the_same_artifact(cli) -> None:
    argv = _argv(cli)
    _resign(
        cli,
        lambda doc: [
            t.sign_entry(doc, "security", signed_at=SIGNED_AT, approver_id="approver-shared"),
            t.sign_entry(doc, "sre", signed_at=SIGNED_AT, approver_id="approver-shared"),
        ],
    )
    t.blocked(cli(*argv), "approver_key_reused")


def test_a_key_registered_under_two_identities_is_a_registry_defect(cli) -> None:
    argv = _argv(cli)
    doc = t.approvers_doc()
    doc["approvers"][1]["public_key_ed25519"] = doc["approvers"][0]["public_key_ed25519"]
    _custom_registry(cli, doc)
    t.blocked(cli(*argv), "approver_registry_invalid")
    doc = t.approvers_doc()
    doc["approvers"][1]["approver_id"] = doc["approvers"][0]["approver_id"]
    _custom_registry(cli, doc)
    t.blocked(cli(*argv), "approver_registry_invalid")


def test_an_unregistered_signer_is_rejected(cli) -> None:
    argv = _argv(cli)
    doc = t.approvers_doc()
    doc["approvers"] = [item for item in doc["approvers"] if item["approver_id"] != "approver-sre"]
    _custom_registry(cli, doc)
    t.blocked(cli(*argv), "approver_unknown")


def _bad_registries() -> list[Any]:
    good = t.approvers_doc()
    first = good["approvers"][0]
    return [
        "not json",
        "[]",
        "{}",
        {**good, "schema_version": "other"},
        {**good, "extra": 1},
        {**good, "approvers": []},
        {**good, "approvers": [{**first, "public_key_ed25519": "AAAA"}]},
        {**good, "approvers": [{**first, "public_key_ed25519": "!!not-base64!!"}]},
        {**good, "approvers": [{**first, "roles": []}]},
        {**good, "approvers": [{**first, "roles": ["a", "a"]}]},
        {**good, "approvers": [{**first, "expires_at": "tomorrow"}]},
        {**good, "approvers": [{**first, "unexpected": True}]},
        {**good, "approvers": [{k: x for k, x in first.items() if k != "roles"}]},
    ]


@pytest.mark.parametrize("index", range(13))
def test_a_missing_or_unusable_registry_fails_closed(cli, index) -> None:
    argv = _argv(cli)
    cli.manage_registry = False
    t.blocked(cli(*argv), "approver_registry_invalid")  # absent
    t.put(cli.root, v.APPROVERS_PATH, _bad_registries()[index])
    t.blocked(cli(*argv), "approver_registry_invalid")


def test_a_symlinked_registry_path_fails_closed(cli, tmp_path) -> None:
    argv = _argv(cli)
    cli.manage_registry = False
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps(t.approvers_doc()))
    registry = cli.root / v.APPROVERS_PATH
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.symlink_to(target)
    t.blocked(cli(*argv), "approver_registry_invalid")


def test_validate_document_without_a_root_cannot_authenticate(cli) -> None:
    doc = t._network_doc()
    with pytest.raises(v.ValidatorError) as caught:
        v.validate_document(doc, "fabric-iq-network-readiness.v1", t.REG, t.NOW)
    assert caught.value.code == "approver_registry_invalid"


def test_verification_is_one_swappable_module_level_function(cli, monkeypatch) -> None:
    argv = _argv(cli)
    t.passed(cli(*argv))
    calls: list[str] = []

    def refuse(document: Any, entry: Any, approvers: Any, now: Any) -> str:
        calls.append(entry["role"])
        raise v.ValidatorError("signature_unverified", "swapped")

    monkeypatch.setattr(v, "verify_approval_signature", refuse)
    t.blocked(cli(*argv), "signature_unverified")
    assert calls, "the swapped verifier must be the one consulted"


# --------------------------------------------------------------------------- #
# Every verb that consumes a signed artifact authenticates it
# --------------------------------------------------------------------------- #


def _s_readiness(cli: Any) -> list[str]:
    return t._readiness_set(cli.root)


def _s_obo_approval(cli: Any) -> list[str]:
    t.obo_fixture(cli.root, "API")
    return ["obo-approval", "--approval", t.OBO_APPROVAL, *t.switches("obo-approval")]


def _s_obo_branch(cli: Any) -> list[str]:
    return t._branch_argv(t.obo_fixture(cli.root, "API"))


def _s_data_agent(cli: Any) -> list[str]:
    return t._data_agent(cli.root)


def _s_native_readiness(cli: Any) -> list[str]:
    return t._native_fixture(cli.root, cli)


def _s_native_shape(cli: Any) -> list[str]:
    t._native_fixture(cli.root, cli)
    sha = json.loads((cli.root / t.NATIVE_READINESS).read_text())["content_sha256"]
    return t._native_shape(cli.root, sha)


def _s_obo_probe(cli: Any) -> list[str]:
    return t._obo_probe(cli.root)


def _s_signed_artifact(cli: Any) -> list[str]:
    t.put(cli.root, t.LABELS_A, t.labels())
    t.put(cli.root, t.LABELS_B, t.labels(reviewer="b"))
    return t._signed_argv()


def _s_cloud_gate(cli: Any) -> list[str]:
    return t._gate_argv(t._rollout_set(cli.root))


def _s_image_gate(cli: Any) -> list[str]:
    return t._image_argv(t.image_fixture(cli.root))


def _s_stage_start(cli: Any) -> list[str]:
    cs = t.activation(cli.root)
    t.shadow_start_obs(cli.root)
    return t._start_argv(cs)


def _s_promotion(cli: Any) -> list[str]:
    return t._promotion_argv(t.promotion_fixture(cli.root))


def _s_drill(cli: Any) -> list[str]:
    cs = t.rollback_fixture(cli.root).cs
    t._drill_start_obs(cli.root)
    return t._drill_start_argv(cs)


def _s_final(cli: Any) -> list[str]:
    return t.final_fixture(cli.root)


SCENARIOS = {
    "readiness-gate": _s_readiness,
    "obo-approval": _s_obo_approval,
    "obo-branch": _s_obo_branch,
    "data-agent-approval": _s_data_agent,
    "native-connection-readiness": _s_native_readiness,
    "native-shape-probe": _s_native_shape,
    "obo-probe": _s_obo_probe,
    "signed-artifact": _s_signed_artifact,
    "cloud-change-gate": _s_cloud_gate,
    "image-gate": _s_image_gate,
    "stage-start": _s_stage_start,
    "promotion-gate": _s_promotion,
    "kill-switch-drill": _s_drill,
    "final-gate": _s_final,
}


@pytest.mark.parametrize("verb", sorted(SCENARIOS))
def test_every_signature_consuming_verb_authenticates(cli, verb) -> None:
    argv = SCENARIOS[verb](cli)
    assert argv[0] == verb
    cli.manage_registry = False
    t.write_approvers(cli.root)
    before = {p for p in cli.root.rglob("*") if p.is_file()}
    t.passed(cli(*argv))  # authenticates with the true registry
    for created in {p for p in cli.root.rglob("*") if p.is_file()} - before:
        created.unlink()  # creating verbs must be re-runnable for the negative cases
    # Missing registry: fail closed.
    (cli.root / v.APPROVERS_PATH).unlink()
    t.blocked(cli(*argv), "approver_registry_invalid")
    # Registry that does not hold the signers' keys: no signature verifies.
    forged = t.approvers_doc()
    for item in forged["approvers"]:
        item["public_key_ed25519"] = t.public_b64(Ed25519PrivateKey.generate())
    t.put(cli.root, v.APPROVERS_PATH, forged)
    t.blocked(cli(*argv), "signature_unverified")


def test_registry_file_is_never_created_by_the_validator(cli) -> None:
    cli.manage_registry = False
    argv = _argv(cli)
    t.blocked(cli(*argv), "approver_registry_invalid")
    assert not Path(cli.root / v.APPROVERS_PATH).exists()
