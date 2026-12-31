"""ES256 signature over the gate attestation: modes, forgery, tamper and downgrade."""

from __future__ import annotations

import base64
import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest
import test_inventory_sql_routing as routing
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from fabric.product_publisher import ProductPublicationSafetyError
from intelligence.inventory.attestation_signing import (
    DOMAIN_PREFIX,
    ENV_SIGNATURE_MODE,
    ENV_SIGNER_CLIENT_ID,
    ENV_SIGNING_KEY_ID,
    LocalEs256Signer,
    LocalEs256Verifier,
    SignatureMode,
    SignatureUnavailable,
    canonical_bytes,
    parse_key_id,
    sign_document,
    signing_from_environment,
    verify_document,
)
from intelligence.inventory.gate_attestation import (
    ATTESTATION_DOCUMENT,
    verify_gate_attestation,
    versioned_attestation_document,
)
from intelligence.inventory.product_authority import InventoryProductAuthority
from intelligence.inventory.publisher_gate import (
    GATE_VERSION,
    GateMode,
    InventoryCandidateGate,
)
from storage.onelake_documents import DocumentConflictError, OneLakeDocumentStore
from storage.product_reads import ProductReadError

product = routing.product

KEY_URL = "https://example-attest.vault.azure.net/keys/inventory-attestation"
KID = f"{KEY_URL}/0123456789abcdef0123456789abcdef"
OTHER_KID = f"{KEY_URL}/fedcba9876543210fedcba9876543210"
KEY = parse_key_id(KEY_URL)
VERDICT_LOG = "inventory_attestation_verdict"


class _Signer(LocalEs256Signer):
    def __init__(self, private_key: ec.EllipticCurvePrivateKey, kid: str = KID) -> None:
        super().__init__(private_key, kid)
        self.calls = 0

    def sign(self, message: bytes) -> tuple[str, bytes]:
        self.calls += 1
        return super().sign(message)


class _Verifier(LocalEs256Verifier):
    def __init__(self, keys: dict[str, ec.EllipticCurvePublicKey]) -> None:
        super().__init__(KEY, keys)
        self.calls = 0

    def verify(self, kid: str, message: bytes, signature: bytes) -> None:
        self.calls += 1
        super().verify(kid, message, signature)


class _Unreachable:
    key_name = KEY.name

    def verify(self, kid: str, message: bytes, signature: bytes) -> None:
        raise SignatureUnavailable("down")


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture
def private_key() -> ec.EllipticCurvePrivateKey:
    return _key()


@pytest.fixture
def signer(private_key) -> _Signer:
    return _Signer(private_key)


@pytest.fixture
def verifier(private_key) -> _Verifier:
    return _Verifier({KID: private_key.public_key()})


def _document(product: Any, **overrides: Any) -> dict[str, Any]:
    return {
        "gate_version": GATE_VERSION, "generation": product.generation, "outcome": "passed",
        "product_hash": product.manifest.product_hash, "mode": "enforce", "attempt": 1,
        "recorded_at": "2026-12-01T14:30:40+00:00", **overrides,
    }


def _write(product: Any, name: str, document: dict[str, Any]) -> None:
    path = Path(product.root) / "generations" / product.generation / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _clear(product: Any) -> None:
    for name in (ATTESTATION_DOCUMENT, versioned_attestation_document(GATE_VERSION)):
        (Path(product.root) / "generations" / product.generation / name).unlink(missing_ok=True)


def _authority(product: Any, verifier: Any, mode: SignatureMode) -> InventoryProductAuthority:
    return InventoryProductAuthority(product.root, attestation_verifier=verifier, signature_mode=mode)


class _CapturingPublisher:
    def __init__(self, root: Any, conflicts: tuple[str, ...] = ()) -> None:
        self.product_root = root
        self.documents: dict[str, dict[str, Any]] = {}
        self._conflicts = conflicts
        self._store = OneLakeDocumentStore(root)

    def create_generation_document(self, generation: str, name: str, payload: dict[str, Any]) -> None:
        if name in self._conflicts:
            raise DocumentConflictError(name)
        self.documents[name] = payload
        self._store.create_only(f"generations/{generation}/{name}", payload)


def _gate(product: Any, publisher: Any, **options: Any) -> InventoryCandidateGate:
    return InventoryCandidateGate(
        mode=GateMode.ENFORCE, reader=None, verifier=None, publisher=publisher,
        source_root=product.root, reference_services=lambda: (None, None), **options,
    )


def _result(product: Any) -> dict[str, Any]:
    return {
        "product_hash": product.manifest.product_hash, "mode": "enforce",
        "recorded_at": "2026-12-01T14:30:40+00:00",
    }


# -- Test 1: mode off is byte-identical and inert -------------------------------------------------

def test_off_without_signer_writes_the_unsigned_document(product, tmp_path) -> None:
    _clear(product)
    publisher = _CapturingPublisher(product.root)
    _gate(product, publisher)._attest(product.generation, _result(product), 1)
    assert publisher.documents[ATTESTATION_DOCUMENT] == _document(product)
    assert "signature" not in publisher.documents[ATTESTATION_DOCUMENT]
    stored = (Path(product.root) / "generations" / product.generation / ATTESTATION_DOCUMENT)
    assert json.loads(stored.read_text()) == _document(product)


@pytest.mark.parametrize("mode_value", ["off", None])
def test_mode_off_ignores_configured_key_and_signer(product, signer, verifier, mode_value) -> None:
    environ = {
        ENV_SIGNING_KEY_ID: KEY_URL, ENV_SIGNER_CLIENT_ID: "00000000-0000-0000-0000-000000000001",
    }
    if mode_value is not None:
        environ[ENV_SIGNATURE_MODE] = mode_value
    sys.modules.pop("intelligence.inventory.attestation_keyvault", None)
    credentials: list[Any] = []

    found_signer, found_verifier, mode = signing_from_environment(
        environ, credential_factory=lambda client_id: credentials.append(client_id),
        transport=pytest.fail,
    )
    assert (found_signer, found_verifier, mode) == (None, None, SignatureMode.OFF)
    assert credentials == []
    assert "intelligence.inventory.attestation_keyvault" not in sys.modules

    # Even handed a signer and verifier, the off mode neither signs nor verifies.
    _clear(product)
    publisher = _CapturingPublisher(product.root)
    gate = _gate(product, publisher, attestation_signer=signer, signature_mode=mode)
    gate._attest(product.generation, _result(product), 1)
    assert publisher.documents[ATTESTATION_DOCUMENT] == _document(product)
    assert signer.calls == 0

    _write(product, ATTESTATION_DOCUMENT, sign_document(_document(product), signer))
    signer.calls = 0
    assert verify_document({"signature": "garbage"}, verifier, mode) is None
    _authority(product, verifier, mode).read_gate_attestation(product.generation)
    assert verifier.calls == 0 and signer.calls == 0


# -- Test 1c: configuration fails closed -------------------------------------------------

@pytest.mark.parametrize("mode", ["observe", "required"])
@pytest.mark.parametrize(
    "key_id",
    [
        None, "", "not a url", "http://example-attest.vault.azure.net/keys/k",
        "https://evil.example.com/keys/k", "https://example-attest.vault.azure.net/keys/k/0123456789abcdef",
        "https://example-attest.vault.azure.net/secrets/k", "https://example-attest.vault.azure.net/keys/",
        "https://example-attest.vault.azure.net:8443/keys/k", "https://example-attest.vault.azure.net/keys/k?x=1",
    ],
)
def test_observe_and_required_refuse_a_missing_or_malformed_key_id(mode, key_id) -> None:
    environ = {ENV_SIGNATURE_MODE: mode}
    if key_id is not None:
        environ[ENV_SIGNING_KEY_ID] = key_id
    with pytest.raises(ValueError, match=ENV_SIGNING_KEY_ID):
        signing_from_environment(environ, credential_factory=lambda _: None)


def test_off_ignores_a_malformed_key_id_and_other_modes_are_refused() -> None:
    assert signing_from_environment({ENV_SIGNING_KEY_ID: "garbage"}) == (None, None, SignatureMode.OFF)
    with pytest.raises(ValueError, match=ENV_SIGNATURE_MODE):
        signing_from_environment({ENV_SIGNATURE_MODE: "enforce"})


def test_only_a_publisher_with_a_signer_client_id_gets_a_signer() -> None:
    api = signing_from_environment(
        {ENV_SIGNATURE_MODE: "observe", ENV_SIGNING_KEY_ID: KEY_URL}, credential_factory=lambda _: None
    )
    assert api[0] is None and api[1] is not None and api[2] is SignatureMode.OBSERVE
    publisher = signing_from_environment(
        {ENV_SIGNATURE_MODE: "required", ENV_SIGNING_KEY_ID: KEY_URL, ENV_SIGNER_CLIENT_ID: "c"},
        credential_factory=lambda _: None,
    )
    assert publisher[0] is not None and publisher[1] is not None


# -- Test 2 and 3: the signed document ------------------------------------------------------------

def test_signed_document_carries_an_es256_signature_over_domain_separated_bytes(
    product, signer, private_key
) -> None:
    document = _document(product)
    signed = sign_document(document, signer)
    envelope = signed.pop("signature")
    assert signed == document
    assert set(envelope) == {"alg", "kid", "sig"}
    assert envelope["alg"] == "ES256" and envelope["kid"] == KID
    raw = base64.urlsafe_b64decode(envelope["sig"] + "=" * (-len(envelope["sig"]) % 4))
    assert len(raw) == 64 and "=" not in envelope["sig"]
    message = DOMAIN_PREFIX + json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    assert canonical_bytes(sign_document(document, signer)) == message
    private_key.public_key().verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        message, ec.ECDSA(hashes.SHA256()),
    )


def test_an_older_verifier_accepts_the_signed_document(product, signer) -> None:
    signed = sign_document(_document(product), signer)
    attestation = verify_gate_attestation(
        signed, generation=product.generation, product_hash=product.manifest.product_hash
    )
    assert attestation.generation == product.generation


# -- Test 4: required rejects forgeries -----------------------------------------------------------

def _valid(product: Any, signer: _Signer) -> dict[str, Any]:
    return sign_document(_document(product), signer)


def _retarget(signed: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {**signed, **changes}


def _envelope(signed: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {**signed, "signature": {**signed["signature"], **changes}}


_FORGERIES = {
    "unsigned": lambda signed, product: {k: v for k, v in signed.items() if k != "signature"},
    "product_hash": lambda signed, product: _retarget(signed, product_hash="0" * 64),
    "generation": lambda signed, product: _retarget(signed, generation="other-generation"),
    "mode": lambda signed, product: _retarget(signed, mode="record"),
    "attempt": lambda signed, product: _retarget(signed, attempt=2),
    "added_field": lambda signed, product: _retarget(signed, extra="x"),
    "alg": lambda signed, product: _envelope(signed, alg="RS256"),
    "alg_none": lambda signed, product: _envelope(signed, alg="none"),
    "other_vault": lambda signed, product: _envelope(
        signed, kid=KID.replace("example-attest", "example-attacker")
    ),
    "other_key_name": lambda signed, product: _envelope(
        signed, kid=KID.replace("inventory-attestation", "other-key")
    ),
    "unknown_version": lambda signed, product: _envelope(signed, kid=OTHER_KID),
    "short_signature": lambda signed, product: _envelope(signed, sig="AAAA"),
    "bad_base64": lambda signed, product: _envelope(signed, sig="!!!!"),
    "signature_not_object": lambda signed, product: _retarget(signed, signature="x"),
}


@pytest.mark.parametrize("forgery", sorted(_FORGERIES))
def test_required_rejects_unsigned_tampered_and_misdirected_documents(
    product, signer, verifier, forgery
) -> None:
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, _FORGERIES[forgery](_valid(product, signer), product))
    with pytest.raises(ProductReadError):
        _authority(product, verifier, SignatureMode.REQUIRED).read_gate_attestation(product.generation)
    # The same document is still accepted with signing off: only the mode refuses it.
    if forgery not in {"product_hash", "generation"}:
        _authority(product, verifier, SignatureMode.OFF).read_gate_attestation(product.generation)


@pytest.mark.parametrize("forgery", ["product_hash", "generation", "mode", "attempt", "added_field"])
def test_a_changed_document_fails_the_signature_itself(product, signer, verifier, forgery) -> None:
    tampered = _FORGERIES[forgery](_valid(product, signer), product)
    assert verify_document(tampered, verifier, SignatureMode.OBSERVE) == "invalid"


def test_a_signature_from_another_key_is_rejected(product, verifier) -> None:
    forged = sign_document(_document(product), _Signer(_key()))
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, forged)
    with pytest.raises(ProductReadError):
        _authority(product, verifier, SignatureMode.REQUIRED).read_gate_attestation(product.generation)


def test_required_accepts_the_valid_signature(product, signer, verifier) -> None:
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, _valid(product, signer))
    attestation = _authority(product, verifier, SignatureMode.REQUIRED).read_gate_attestation(
        product.generation
    )
    assert attestation.product_hash == product.manifest.product_hash


def test_required_with_an_unreachable_key_service_fails_closed(product, signer) -> None:
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, _valid(product, signer))
    with pytest.raises(ProductReadError):
        _authority(product, _Unreachable(), SignatureMode.REQUIRED).read_gate_attestation(
            product.generation
        )
    assert verify_document(_valid(product, signer), _Unreachable(), SignatureMode.OBSERVE) == "unavailable"


# -- Test 5: an unsigned legacy marker does not hide a signed versioned one -----------------------

def test_required_serves_the_signed_marker_behind_an_unsigned_legacy_document(
    product, signer, verifier
) -> None:
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, _document(product))
    _write(product, versioned_attestation_document(GATE_VERSION), _valid(product, signer))
    authority = _authority(product, verifier, SignatureMode.REQUIRED)
    assert authority.read_gate_attestation(product.generation).generation == product.generation
    (Path(product.root) / "generations" / product.generation
     / versioned_attestation_document(GATE_VERSION)).unlink()
    with pytest.raises(ProductReadError):
        authority.read_gate_attestation(product.generation)


# -- Test 6 and 6b: observe logs one verdict per read ---------------------------------------------

def _verdicts(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(VERDICT_LOG)]


@pytest.mark.parametrize(
    ("verdict", "build"),
    [
        ("valid", lambda product, signer: _valid(product, signer)),
        ("unsigned", lambda product, signer: _document(product)),
        ("invalid", lambda product, signer: {**_valid(product, signer), "attempt": 9}),
    ],
)
def test_observe_serves_and_logs_exactly_one_verdict(
    product, signer, verifier, caplog, verdict, build
) -> None:
    document = build(product, signer)
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, document)
    with caplog.at_level(logging.INFO):
        _authority(product, verifier, SignatureMode.OBSERVE).read_gate_attestation(product.generation)
    lines = _verdicts(caplog)
    assert lines == [
        f"{VERDICT_LOG} verdict={verdict} generation={product.generation} key={KEY.name}"
    ]
    assert str(document["product_hash"]) not in lines[0]
    if isinstance(document.get("signature"), dict):
        assert document["signature"]["sig"] not in lines[0]


def test_observe_logs_unavailable_and_still_serves(product, signer, caplog) -> None:
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, _valid(product, signer))
    with caplog.at_level(logging.INFO):
        _authority(product, _Unreachable(), SignatureMode.OBSERVE).read_gate_attestation(
            product.generation
        )
    assert _verdicts(caplog) == [
        f"{VERDICT_LOG} verdict=unavailable generation={product.generation} key={KEY.name}"
    ]


# -- Test 7: required publisher supersedes an unsigned legacy marker ------------------------------

def test_required_publisher_writes_a_signed_marker_over_an_unsigned_passed_json(
    product, signer, verifier
) -> None:
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, _document(product, mode="record"))
    authority = _authority(product, verifier, SignatureMode.REQUIRED)
    publisher = _CapturingPublisher(product.root, conflicts=(ATTESTATION_DOCUMENT,))
    gate = _gate(
        product, publisher, admission_authority=authority, attestation_signer=signer,
        signature_mode=SignatureMode.REQUIRED,
    )
    gate._attest(product.generation, _result(product), 1)
    marker = publisher.documents[versioned_attestation_document(GATE_VERSION)]
    assert marker["signature"]["alg"] == "ES256"
    assert authority.read_gate_attestation(product.generation).mode == "enforce"


def test_required_publisher_fails_when_no_signer_is_available(product, verifier) -> None:
    _clear(product)
    _write(product, ATTESTATION_DOCUMENT, _document(product))
    authority = _authority(product, verifier, SignatureMode.REQUIRED)
    publisher = _CapturingPublisher(product.root, conflicts=(ATTESTATION_DOCUMENT,))
    gate = _gate(product, publisher, admission_authority=authority, signature_mode=SignatureMode.REQUIRED)
    with pytest.raises(ProductPublicationSafetyError):
        gate._attest(product.generation, _result(product), 1)


def test_required_publisher_checks_admission_after_the_first_write(product, verifier) -> None:
    _clear(product)
    authority = _authority(product, verifier, SignatureMode.REQUIRED)
    publisher = _CapturingPublisher(product.root)
    gate = _gate(product, publisher, admission_authority=authority, signature_mode=SignatureMode.REQUIRED)
    with pytest.raises(ProductPublicationSafetyError, match="not admissible"):
        gate._attest(product.generation, _result(product), 1)


@pytest.mark.parametrize("mode", [SignatureMode.OBSERVE, SignatureMode.REQUIRED])
def test_a_signing_failure_only_blocks_in_required_mode(product, verifier, mode) -> None:
    class _Failing:
        def sign(self, message: bytes) -> tuple[str, bytes]:
            raise RuntimeError("Key Vault signing of the inventory attestation failed")

    _clear(product)
    publisher = _CapturingPublisher(product.root)
    gate = _gate(
        product, publisher, admission_authority=_authority(product, verifier, mode),
        attestation_signer=_Failing(), signature_mode=mode,
    )
    if mode is SignatureMode.REQUIRED:
        with pytest.raises(RuntimeError, match="signing"):
            gate._attest(product.generation, _result(product), 1)
        assert publisher.documents == {}
        return
    gate._attest(product.generation, _result(product), 1)
    assert publisher.documents == {ATTESTATION_DOCUMENT: _document(product)}


def test_observe_publisher_signs_both_documents(product, signer, verifier) -> None:
    _clear(product)
    publisher = _CapturingPublisher(product.root)
    gate = _gate(
        product, publisher, admission_authority=_authority(product, verifier, SignatureMode.OBSERVE),
        attestation_signer=signer, signature_mode=SignatureMode.OBSERVE,
    )
    gate._attest(product.generation, _result(product), 1)
    assert publisher.documents[ATTESTATION_DOCUMENT]["signature"]["kid"] == KID
    assert verify_document(
        publisher.documents[ATTESTATION_DOCUMENT], verifier, SignatureMode.REQUIRED
    ) == "valid"
