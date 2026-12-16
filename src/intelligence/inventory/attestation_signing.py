"""Optional ES256 signature over the inventory gate attestation.

The publisher signs the immutable attestation document with a key only it may use; the
API verifies the signature against the pinned key. The signature is an additive
``signature`` object inside the document, so an API that predates it still reads the same
named keys and ignores it.

The mode gates behaviour, configuration presence does not: with mode ``off`` (the default)
nothing signs, nothing verifies and no Key Vault or credential call is made, even when the
key id and signer client id are configured. ``observe`` signs/verifies and logs one verdict
per read without refusing anything; ``required`` refuses every document whose signature
does not verify.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

from storage.product_reads import ProductReadError

_LOGGER = logging.getLogger(__name__)

ENV_SIGNING_KEY_ID = "AIOPS_INVENTORY_ATTESTATION_SIGNING_KEY_ID"
ENV_SIGNER_CLIENT_ID = "AIOPS_INVENTORY_ATTESTATION_SIGNER_CLIENT_ID"
ENV_SIGNATURE_MODE = "AIOPS_INVENTORY_ATTESTATION_SIGNATURE_MODE"

SIGNATURE_FIELD = "signature"
SIGNATURE_ALGORITHM = "ES256"
SIGNATURE_BYTES = 64
# Domain separation: a signature over these bytes is not valid for any other document kind.
DOMAIN_PREFIX = b"aiops.inventory.gate-attestation.v1\n"

VERDICT_VALID = "valid"
VERDICT_UNSIGNED = "unsigned"
VERDICT_INVALID = "invalid"
VERDICT_UNAVAILABLE = "unavailable"

_KEY_NAME = re.compile(r"[0-9A-Za-z-]{1,127}\Z")
_KEY_VERSION = re.compile(r"[0-9A-Za-z]{1,64}\Z")
_VAULT_SUFFIXES = (
    ".vault.azure.net",
    ".vault.azure.cn",
    ".vault.usgovcloudapi.net",
    ".vault.microsoftazure.de",
)


class SignatureMode(str, Enum):
    """How the attestation signature affects publishing and serving."""

    OFF = "off"
    OBSERVE = "observe"
    REQUIRED = "required"


class SignatureInvalid(Exception):
    """The signature, key or kid is definitively not acceptable."""


class SignatureUnavailable(Exception):
    """The verdict could not be reached (key service unreachable); never treated as valid."""


class AttestationSigner(Protocol):
    """Signs the attestation's signing bytes with a key only the publisher can use."""

    def sign(self, message: bytes) -> tuple[str, bytes]:
        """Return ``(kid, raw R||S signature)`` for ``message``."""


class AttestationVerifier(Protocol):
    """Verifies a signature against the configured, pinned key."""

    key_name: str

    def verify(self, kid: str, message: bytes, signature: bytes) -> None:
        """Return only if valid; raise ``SignatureInvalid`` or ``SignatureUnavailable``."""


@dataclass(frozen=True)
class KeyReference:
    """A versionless Key Vault key URL: the vault host and key name that signatures must name."""

    vault_host: str
    name: str

    @property
    def url(self) -> str:
        return f"https://{self.vault_host}/keys/{self.name}"

    def version_of(self, kid: Any) -> str:
        """The version segment of ``kid``, which must name exactly this vault and key."""
        try:
            parts = urlsplit(kid) if isinstance(kid, str) else None
        except ValueError:
            parts = None
        segments = parts.path.strip("/").split("/") if parts else []
        if (
            parts is None
            or parts.scheme != "https"
            or (parts.hostname or "").lower() != self.vault_host
            or parts.port is not None or parts.query or parts.fragment or parts.username
            or len(segments) != 3 or segments[0] != "keys" or segments[1] != self.name
            or not _KEY_VERSION.fullmatch(segments[2])
        ):
            raise SignatureInvalid("kid does not name the configured key")
        return segments[2]


def parse_key_id(value: str) -> KeyReference:
    """Parse the versionless key id from configuration; raise ``ValueError`` if malformed."""
    try:
        parts = urlsplit(value.strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{ENV_SIGNING_KEY_ID} must be a versionless Key Vault key URL") from exc
    segments = parts.path.strip("/").split("/")
    if (
        parts.scheme != "https" or port is not None or parts.query or parts.fragment
        or parts.username or not host.endswith(_VAULT_SUFFIXES)
        or host in _VAULT_SUFFIXES or host.startswith(".")
        or len(segments) != 2 or segments[0] != "keys" or not _KEY_NAME.fullmatch(segments[1])
    ):
        raise ValueError(f"{ENV_SIGNING_KEY_ID} must be a versionless Key Vault key URL")
    return KeyReference(vault_host=host, name=segments[1])


def canonical_bytes(document: Mapping[str, Any]) -> bytes:
    """Domain prefix plus the canonical JSON of the document without its signature."""
    unsigned = {key: value for key, value in document.items() if key != SIGNATURE_FIELD}
    body = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return DOMAIN_PREFIX + body


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(value: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign_document(document: Mapping[str, Any], signer: AttestationSigner) -> dict[str, Any]:
    """Return the document plus a ``signature`` over its canonical bytes."""
    kid, raw = signer.sign(canonical_bytes(document))
    if len(raw) != SIGNATURE_BYTES:
        raise ValueError("attestation signature must be 64 raw bytes")
    signed = {key: value for key, value in document.items() if key != SIGNATURE_FIELD}
    signed[SIGNATURE_FIELD] = {"alg": SIGNATURE_ALGORITHM, "kid": kid, "sig": _b64(raw)}
    return signed


def verify_es256(public_key: ec.EllipticCurvePublicKey, message: bytes, signature: bytes) -> None:
    """Verify a raw R||S ES256 signature locally; raise ``SignatureInvalid`` otherwise."""
    if len(signature) != SIGNATURE_BYTES:
        raise SignatureInvalid("signature has the wrong length")
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:], "big")
    try:
        public_key.verify(encode_dss_signature(r, s), message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise SignatureInvalid("signature does not verify") from exc


class LocalEs256Signer:
    """An in-process ES256 signer over a local P-256 key, for tests and local runs."""

    def __init__(self, private_key: ec.EllipticCurvePrivateKey, kid: str) -> None:
        self._private_key = private_key
        self.kid = kid

    def sign(self, message: bytes) -> tuple[str, bytes]:
        der = self._private_key.sign(message, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return self.kid, r.to_bytes(32, "big") + s.to_bytes(32, "big")


class LocalEs256Verifier:
    """Verifies against local public keys by kid, pinned to one key like the real verifier."""

    def __init__(self, key: KeyReference, public_keys: Mapping[str, ec.EllipticCurvePublicKey]) -> None:
        self._key = key
        self._public_keys = dict(public_keys)
        self.key_name = key.name

    def verify(self, kid: str, message: bytes, signature: bytes) -> None:
        self._key.version_of(kid)
        public_key = self._public_keys.get(kid)
        if public_key is None:
            raise SignatureInvalid("unknown key version")
        verify_es256(public_key, message, signature)


def _verdict(document: Mapping[str, Any], verifier: AttestationVerifier) -> str:
    envelope = document.get(SIGNATURE_FIELD)
    if envelope is None:
        return VERDICT_UNSIGNED
    if not isinstance(envelope, Mapping):
        return VERDICT_INVALID
    kid, sig = envelope.get("kid"), envelope.get("sig")
    if envelope.get("alg") != SIGNATURE_ALGORITHM or not isinstance(kid, str) or not isinstance(sig, str):
        return VERDICT_INVALID
    try:
        raw = _unb64(sig)
    except (ValueError, binascii.Error):
        return VERDICT_INVALID
    if len(raw) != SIGNATURE_BYTES:
        return VERDICT_INVALID
    try:
        verifier.verify(kid, canonical_bytes(document), raw)
    except SignatureUnavailable:
        return VERDICT_UNAVAILABLE
    except Exception:  # noqa: BLE001 - anything but a clean pass is not valid
        return VERDICT_INVALID
    return VERDICT_VALID


def verify_document(
    document: Mapping[str, Any],
    verifier: AttestationVerifier | None,
    mode: SignatureMode,
    *,
    generation: str = "",
) -> str | None:
    """Apply the signature policy; return the verdict, or ``None`` when mode is off.

    Mode ``off`` returns before touching the verifier. In ``observe`` every verdict is
    logged and nothing is refused; in ``required`` anything but ``valid`` raises
    ``ProductReadError`` so the caller treats the document like any inadmissible marker.
    """
    if mode is SignatureMode.OFF:
        return None
    if verifier is None:
        raise ProductReadError("Inventory attestation signature verifier is not configured")
    verdict = _verdict(document, verifier)
    _LOGGER.info(
        "inventory_attestation_verdict verdict=%s generation=%s key=%s",
        verdict, generation, verifier.key_name,
    )
    if mode is SignatureMode.REQUIRED and verdict != VERDICT_VALID:
        raise ProductReadError("Inventory product gate attestation signature is not admissible")
    return verdict


def signature_mode_from_environment(environ: Mapping[str, str]) -> SignatureMode:
    """The configured mode (default ``off``); any other value refuses to start."""
    raw = str(environ.get(ENV_SIGNATURE_MODE, "") or "").strip().lower() or SignatureMode.OFF.value
    try:
        return SignatureMode(raw)
    except ValueError as exc:
        raise ValueError(f"{ENV_SIGNATURE_MODE} must be one of off, observe, required") from exc


def signing_from_environment(
    environ: Mapping[str, str] | None = None,
    *,
    credential_factory: Any = None,
    transport: Any = None,
) -> tuple[AttestationSigner | None, AttestationVerifier | None, SignatureMode]:
    """The one gate for publisher and API: ``(signer, verifier, mode)`` from the environment.

    Mode ``off`` returns ``(None, None, OFF)`` before reading the key id or importing the
    Key Vault adapter. In ``observe``/``required`` a missing or malformed key id refuses to
    start. A signer exists only where a signer client id is configured (the publisher); the
    API has the key id alone and so only verifies.
    """
    import os

    environ = os.environ if environ is None else environ
    mode = signature_mode_from_environment(environ)
    if mode is SignatureMode.OFF:
        return None, None, mode
    key = parse_key_id(str(environ.get(ENV_SIGNING_KEY_ID, "") or ""))
    signer_client_id = str(environ.get(ENV_SIGNER_CLIENT_ID, "") or "").strip() or None
    identity_client_id = signer_client_id or str(environ.get("AZURE_CLIENT_ID", "") or "").strip() or None

    from .attestation_keyvault import (
        KeyVaultAttestationVerifier,
        KeyVaultEs256Signer,
        lazy_credential,
    )

    credential = lazy_credential(identity_client_id, credential_factory)
    verifier = KeyVaultAttestationVerifier(key, credential, transport=transport)
    signer = (
        KeyVaultEs256Signer(key, credential, transport=transport) if signer_client_id else None
    )
    return signer, verifier, mode


__all__ = [
    "ENV_SIGNATURE_MODE",
    "ENV_SIGNER_CLIENT_ID",
    "ENV_SIGNING_KEY_ID",
    "AttestationSigner",
    "AttestationVerifier",
    "KeyReference",
    "LocalEs256Signer",
    "LocalEs256Verifier",
    "SignatureInvalid",
    "SignatureMode",
    "SignatureUnavailable",
    "canonical_bytes",
    "parse_key_id",
    "sign_document",
    "signature_mode_from_environment",
    "signing_from_environment",
    "verify_document",
    "verify_es256",
]
