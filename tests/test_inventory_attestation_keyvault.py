"""Key Vault REST signer and cached public-key verifier, against a fake transport only."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    Prehashed,
    decode_dss_signature,
)

from intelligence.inventory.attestation_keyvault import (
    API_VERSION,
    KeyVaultAttestationVerifier,
    KeyVaultEs256Signer,
    lazy_credential,
)
from intelligence.inventory.attestation_signing import (
    ENV_SIGNATURE_MODE,
    ENV_SIGNER_CLIENT_ID,
    ENV_SIGNING_KEY_ID,
    LocalEs256Signer,
    SignatureInvalid,
    SignatureMode,
    SignatureUnavailable,
    parse_key_id,
    sign_document,
    signing_from_environment,
    verify_document,
)
from storage.product_reads import ProductReadError

KEY_URL = "https://example-attest.vault.azure.net/keys/inventory-attestation"
VERSION = "0123456789abcdef0123456789abcdef"
KID = f"{KEY_URL}/{VERSION}"
KEY = parse_key_id(KEY_URL)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class FakeVault:
    """Records every request; serves one EC key version and signs digests with it."""

    def __init__(self, private_key: ec.EllipticCurvePrivateKey | None = None) -> None:
        self.private_key = private_key or ec.generate_private_key(ec.SECP256R1())
        self.requests: list[httpx.Request] = []
        self.key_attributes: dict[str, Any] = {"enabled": True}
        self.jwk_overrides: dict[str, Any] = {}
        self.status = 200
        self.error: Exception | None = None

    def jwk(self) -> dict[str, Any]:
        numbers = self.private_key.public_key().public_numbers()
        return {
            "kid": KID, "kty": "EC", "crv": "P-256", "key_ops": ["sign", "verify"],
            "x": _b64(numbers.x.to_bytes(32, "big")), "y": _b64(numbers.y.to_bytes(32, "big")),
            **self.jwk_overrides,
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"code": "x"}})
        if request.method == "POST" and request.url.path.endswith("/sign"):
            digest = base64.urlsafe_b64decode(json.loads(request.content)["value"] + "==")
            der = self.private_key.sign(digest, ec.ECDSA(Prehashed(hashes.SHA256())))
            r, s = decode_dss_signature(der)
            raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
            return httpx.Response(200, json={"kid": KID, "value": _b64(raw)})
        return httpx.Response(200, json={"key": self.jwk(), "attributes": self.key_attributes})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


class FakeCredential:
    def __init__(self) -> None:
        self.scopes: list[str] = []

    def get_token(self, scope: str) -> Any:
        self.scopes.append(scope)
        return SimpleNamespace(token="fake-token-value")


def _credential() -> tuple[Any, FakeCredential]:
    fake = FakeCredential()
    return lazy_credential("client-id", lambda _client_id: fake), fake


def _verifier(vault: FakeVault, **options: Any) -> tuple[KeyVaultAttestationVerifier, FakeCredential]:
    credential, fake = _credential()
    return KeyVaultAttestationVerifier(KEY, credential, transport=vault.transport, **options), fake


def _signed(vault: FakeVault, **document: Any) -> tuple[dict[str, Any], bytes, bytes]:
    signer = LocalEs256Signer(vault.private_key, KID)
    signed = sign_document({"generation": "g", "attempt": 1, **document}, signer)
    from intelligence.inventory.attestation_signing import canonical_bytes

    raw = base64.urlsafe_b64decode(signed["signature"]["sig"] + "==")
    return signed, canonical_bytes(signed), raw


# -- Test 1: the signer ---------------------------------------------------------------------------

def test_signer_posts_only_the_digest_and_returns_kid_and_signature() -> None:
    vault = FakeVault()
    credential, fake = _credential()
    signer = KeyVaultEs256Signer(KEY, credential, transport=vault.transport)
    message = b"message to sign"
    kid, raw = signer.sign(message)
    (request,) = vault.requests
    assert request.method == "POST" and request.url.path == "/keys/inventory-attestation/sign"
    assert request.url.params["api-version"] == API_VERSION
    assert request.headers["authorization"] == "Bearer fake-token-value"
    body = json.loads(request.content)
    assert body == {"alg": "ES256", "value": _b64(hashlib.sha256(message).digest())}
    assert fake.scopes == ["https://vault.azure.net/.default"]
    assert kid == KID and len(raw) == 64
    verifier, _ = _verifier(vault)
    verifier.verify(kid, message, raw)


def test_signer_failure_raises_without_leaking_the_token(caplog) -> None:
    vault = FakeVault()
    vault.status = 403
    credential, _ = _credential()
    with pytest.raises(RuntimeError) as raised:
        KeyVaultEs256Signer(KEY, credential, transport=vault.transport).sign(b"x")
    assert "fake-token-value" not in str(raised.value) + caplog.text


# -- Test 2: caching ------------------------------------------------------------------------------

def test_public_key_is_fetched_once_per_kid_until_the_ttl_expires() -> None:
    vault = FakeVault()
    clock = SimpleNamespace(now=1000.0)
    verifier, _ = _verifier(vault, ttl_seconds=60.0, clock=lambda: clock.now)
    _, message, raw = _signed(vault)
    verifier.verify(KID, message, raw)
    verifier.verify(KID, message, raw)
    assert len(vault.requests) == 1
    assert vault.requests[0].method == "GET"
    assert vault.requests[0].url.path == f"/keys/inventory-attestation/{VERSION}"
    clock.now += 61
    verifier.verify(KID, message, raw)
    assert len(vault.requests) == 2


def test_failed_fetches_are_not_cached() -> None:
    vault = FakeVault()
    vault.status = 503
    verifier, _ = _verifier(vault)
    _, message, raw = _signed(vault)
    with pytest.raises(SignatureUnavailable):
        verifier.verify(KID, message, raw)
    vault.status = 200
    verifier.verify(KID, message, raw)


# -- Test 3: the pin ------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "kid",
    [
        f"https://example-attacker.vault.azure.net/keys/inventory-attestation/{VERSION}",
        f"https://example-attest.vault.azure.net/keys/other-key/{VERSION}",
        f"http://example-attest.vault.azure.net/keys/inventory-attestation/{VERSION}",
        f"https://example-attest.vault.azure.net.evil.test/keys/inventory-attestation/{VERSION}",
        f"https://u@example-attest.vault.azure.net/keys/inventory-attestation/{VERSION}",
        KEY_URL,
        f"{KID}/extra",
        "",
    ],
)
def test_a_kid_for_another_vault_or_key_is_rejected_before_any_http_call(kid) -> None:
    vault = FakeVault()
    verifier, fake = _verifier(vault)
    _, message, raw = _signed(vault)
    with pytest.raises(SignatureInvalid):
        verifier.verify(kid, message, raw)
    assert vault.requests == [] and fake.scopes == []


# -- Test 4: unusable keys never verify -----------------------------------------------------------

@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (lambda v: v.key_attributes.update(enabled=False), "invalid"),
        (lambda v: v.key_attributes.update(exp=1), "invalid"),
        (lambda v: v.key_attributes.update(nbf=4_102_444_800), "invalid"),
        (lambda v: v.jwk_overrides.update(kty="RSA"), "invalid"),
        (lambda v: v.jwk_overrides.update(crv="P-384"), "invalid"),
        (lambda v: v.jwk_overrides.update(x="AAAA"), "invalid"),
        (lambda v: v.jwk_overrides.update(kid=KID.replace(VERSION, "f" * 32)), "invalid"),
        (lambda v: setattr(v, "status", 404), "invalid"),
        (lambda v: setattr(v, "status", 403), "unavailable"),
        (lambda v: setattr(v, "status", 500), "unavailable"),
        (lambda v: setattr(v, "error", httpx.ConnectError("down")), "unavailable"),
    ],
)
def test_unusable_keys_and_an_unreachable_vault_are_never_valid(setup, expected) -> None:
    vault = FakeVault()
    setup(vault)
    signed, _, _ = _signed(vault)
    verifier, _ = _verifier(vault)
    assert verify_document(signed, verifier, SignatureMode.OBSERVE) == expected
    with pytest.raises(ProductReadError):
        verify_document(signed, verifier, SignatureMode.REQUIRED)


def test_a_credential_failure_is_unavailable() -> None:
    vault = FakeVault()

    def broken(_client_id: Any) -> Any:
        raise RuntimeError("no identity")

    verifier = KeyVaultAttestationVerifier(KEY, lazy_credential(None, broken), transport=vault.transport)
    signed, _, _ = _signed(vault)
    assert verify_document(signed, verifier, SignatureMode.OBSERVE) == "unavailable"


# -- Test 5: credential selection -----------------------------------------------------------------

def test_the_signer_client_id_selects_the_managed_identity_credential() -> None:
    vault = FakeVault()
    chosen: list[Any] = []

    def factory(client_id: Any) -> Any:
        chosen.append(client_id)
        return FakeCredential()

    signer, _verifier_unused, mode = signing_from_environment(
        {ENV_SIGNATURE_MODE: "required", ENV_SIGNING_KEY_ID: KEY_URL, ENV_SIGNER_CLIENT_ID: "signer-id",
         "AZURE_CLIENT_ID": "api-id"},
        credential_factory=factory, transport=vault.transport,
    )
    assert chosen == [] and mode is SignatureMode.REQUIRED  # nothing is created at configuration time
    signer.sign(b"x")
    assert chosen == ["signer-id"]


def test_without_a_signer_client_id_the_api_identity_or_default_chain_is_used() -> None:
    vault = FakeVault()
    chosen: list[Any] = []

    def factory(client_id: Any) -> Any:
        chosen.append(client_id)
        return FakeCredential()

    for environ, expected in (({"AZURE_CLIENT_ID": "api-id"}, "api-id"), ({}, None)):
        chosen.clear()
        _, verifier, _ = signing_from_environment(
            {ENV_SIGNATURE_MODE: "observe", ENV_SIGNING_KEY_ID: KEY_URL, **environ},
            credential_factory=factory, transport=vault.transport,
        )
        _, message, raw = _signed(vault)
        verifier.verify(KID, message, raw)
        assert chosen == [expected]


# -- Test 6: mode off never reaches Key Vault -----------------------------------------------------

def test_mode_off_returns_before_the_adapter_is_imported_or_a_credential_is_made() -> None:
    sys.modules.pop("intelligence.inventory.attestation_keyvault", None)
    vault = FakeVault()
    chosen: list[Any] = []
    result = signing_from_environment(
        {ENV_SIGNING_KEY_ID: KEY_URL, ENV_SIGNER_CLIENT_ID: "signer-id", ENV_SIGNATURE_MODE: "off"},
        credential_factory=lambda client_id: chosen.append(client_id), transport=vault.transport,
    )
    assert result == (None, None, SignatureMode.OFF)
    assert chosen == [] and vault.requests == []
    assert "intelligence.inventory.attestation_keyvault" not in sys.modules


# -- Test 7: cryptography guard -------------------------------------------------------------------

def test_cryptography_is_importable_and_still_provided_by_a_declared_dependency() -> None:
    import cryptography  # noqa: F401

    vault = FakeVault()
    _, message, raw = _signed(vault)
    _verifier(vault)[0].verify(KID, message, raw)
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    dependencies = [dep.replace(" ", "").lower() for dep in pyproject["project"]["dependencies"]]
    assert any(dep.startswith(("pyjwt[crypto]", "cryptography")) for dep in dependencies), (
        "attestation verification relies on cryptography; it arrives through PyJWT[crypto]. "
        "Declaring it directly or adding azure-keyvault-keys needs the package legitimacy gate "
        "and a blocking human check first (plan 03.7-19, T-03.7-SC)"
    )
